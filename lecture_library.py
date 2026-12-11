from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock

from finder_archive import archive_name, archive_root, copy_media, next_file, owned_directory, rename_directory, reserve_directory
from transcript_export import render_transcript
from speaker_diarization import assign_speakers
from transcript_review import retime_edited_text
from transcript_timing import timed_cues


def write_atomic(path: Path, content: str) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        pending = Path(handle.name)
        try:
            handle.write(content)
            handle.close()
            pending.replace(path)
        finally:
            pending.unlink(missing_ok=True)


class LectureLibrary:
    def __init__(self, directory: Path, archive_folder: str = "Transcribo") -> None:
        self.directory = directory
        self.archive_folder = archive_folder
        self.finder_lock = RLock()
        self.document_lock = RLock()

    @staticmethod
    def _read_json(path: Path) -> dict:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return value if isinstance(value, dict) else {}

    def entry(self, entry_id: str) -> dict | None:
        if not re.fullmatch(r"[a-f0-9]{32}", entry_id):
            return None
        directory = self.directory / entry_id
        capture = self._read_json(directory / "capture.json")
        document = self._read_json(directory / "document.json")
        source = capture or document
        if not source:
            return None
        title = self._read_json(directory / "title.json").get("title", source["title"])
        live = directory / "live.txt"
        status = capture.get("status", "completed")
        media = self.media(entry_id, capture)
        return {
            "id": entry_id,
            "title": title,
            "created_at": source["created_at"],
            "duration": capture.get("duration"),
            "language": source.get("language", "auto"),
            "status": status,
            "is_recording": bool(capture),
            "live_error": capture.get("live_error") if not document else None,
            "capture_error": capture.get("capture_error"),
            "has_audio": bool(media),
            "media": [{key: value for key, value in item.items() if key != "file"} for item in media],
            "has_transcript": bool(document) or (live.is_file() and live.stat().st_size > 0),
            "model": document.get("model") or ("Nemotron" if live.is_file() else None),
            "finder_available": self.finder_directory(entry_id) is not None,
        }

    def entries(self) -> list[dict]:
        if not self.directory.is_dir():
            return []
        entries = [entry for directory in self.directory.iterdir() if (entry := self.entry(directory.name))]
        return sorted(entries, key=lambda entry: (entry["created_at"], entry["id"]), reverse=True)

    def rename(self, entry_id: str, title: str) -> dict | None:
        entry = self.entry(entry_id)
        if entry is None:
            return None
        if not isinstance(title, str) or not title.strip() or len(title.strip()) > 120 or re.search(r"[\x00-\x1f\x7f]", title):
            raise ValueError("Enter a title between 1 and 120 characters.")
        entry["title"] = title.strip()
        write_atomic(self.directory / entry_id / "title.json", json.dumps({"title": entry["title"]}, ensure_ascii=False))
        return entry

    def media(self, entry_id: str, capture: dict | None = None) -> list[dict]:
        directory = self.directory / entry_id
        capture = self._read_json(directory / "capture.json") if capture is None else capture
        items = self._read_json(directory / "media.json")
        valid = []
        wav = directory / "audio.wav"
        if capture.get("status") in {"completed", "interrupted"} and wav.is_file() and wav.stat().st_size > 44:
            valid.append({"part": 0, "name": wav.name, "file": wav.name, "kind": "audio", "type": "audio/wav"})
        for item in items.values():
            if not isinstance(item, dict) or type(item.get("part")) is not int:
                continue
            name = item.get("file")
            if isinstance(name, str) and Path(name).name == name and (directory / name).is_file():
                valid.append(item)
        return sorted(valid, key=lambda item: item["part"])

    def media_path(self, uid, item):
        return self.directory / uid / item["file"]

    def archive_media(self, entry_id: str, part: int, source: Path, name: str, kind: str, media_type: str) -> None:
        directory = self.directory / entry_id
        directory.mkdir(parents=True, exist_ok=True)
        manifest = directory / "media.json"
        items = self._read_json(manifest)
        previous = items.get(str(part))
        target = directory / ("media-" + uuid.uuid4().hex + source.suffix.lower())
        try:
            try:
                os.link(source, target)
            except OSError:
                shutil.copyfile(source, target)
            items[str(part)] = {"part": part, "name": name, "file": target.name, "kind": kind, "type": media_type}
            write_atomic(manifest, json.dumps(items, ensure_ascii=False))
        except OSError:
            target.unlink(missing_ok=True)
            raise
        if previous and isinstance(previous.get("file"), str) and Path(previous["file"]).name == previous["file"]:
            (directory / previous["file"]).unlink(missing_ok=True)

    def finder_directory(self, entry_id: str) -> Path | None:
        return owned_directory(entry_id, self._read_json(self.directory / entry_id / "finder.json"))

    def publish_to_finder(self, entry_id: str, parent: Path | None, *, part_heading: str) -> Path | None:
        with self.finder_lock:
            entry = self.entry(entry_id)
            if not entry or entry["status"] not in {"completed", "interrupted"}:
                return None
            directory = self.directory / entry_id
            manifest = directory / "finder.json"
            record = self._read_json(manifest)
            destination = owned_directory(entry_id, record)
            source = self.export_source(entry) if entry["has_transcript"] else None
            media = self.media(entry_id)
            if not source and not media:
                return None
            title = archive_name(entry["title"])
            if destination is None:
                if parent is None:
                    return None
                root = archive_root(parent, self.archive_folder)
                root.mkdir(exist_ok=True)
                destination = reserve_directory(root, title)
                try:
                    write_atomic(destination / ".transcribo-entry", entry_id)
                except OSError:
                    destination.rmdir()
                    raise
                record = {"directory": str(destination), "title": title, "media": {}}
                write_atomic(manifest, json.dumps(record))
            elif title != record.get("title"):
                destination = rename_directory(destination, title)
                record.update(directory=str(destination), title=title)
                write_atomic(manifest, json.dumps(record))

            for item in media:
                part = str(item["part"])
                previous = record["media"].get(part, {})
                if previous.get("source") == item["file"] and (destination / previous["name"]).is_file():
                    continue
                suffix = Path(item["file"]).suffix.lower()
                name = (f"{item['part'] + 1:02d} - {archive_name(Path(item['name']).stem)}"
                        if source and source.get("merged") else title)
                filename = next_file(destination, name + suffix)
                copy_media(directory / item["file"], destination / filename)
                record["media"][part] = {"source": item["file"], "name": filename}
                write_atomic(manifest, json.dumps(record))
            if source:
                filename = record.get("transcript") or next_file(destination, title + ".txt")
                write_atomic(destination / filename, render_transcript(**source, part_heading=part_heading))
                record["transcript"] = filename
                write_atomic(manifest, json.dumps(record))
            return destination

    def discard_unpublished_media(self, entry_id: str) -> None:
        directory = self.directory / entry_id
        if (directory / "document.json").is_file() or (directory / "capture.json").is_file():
            return
        for item in self.media(entry_id):
            (directory / item["file"]).unlink(missing_ok=True)
        (directory / "media.json").unlink(missing_ok=True)

    def save_document(self, entry_id: str, source: dict, *, created_at: float, model: str,
                      cues: list[list[dict]] | None = None,
                      word_cues: list[list[dict]] | None = None,
                      speakers: dict[str, str] | None = None, speaker_profile: str | None = None) -> None:
        directory = self.directory / entry_id
        directory.mkdir(parents=True, exist_ok=True)
        with self.document_lock:
            path = directory / "document.json"
            previous = self._read_json(path)
            metadata = {key: source[key] for key in ("title", "language")}
            timings = cues or []
            metadata.update(created_at=created_at, model=model, source=source, cues=timings)
            if word_cues is None:
                previous_texts = previous.get("source", {}).get("texts", [])
                previous_cues = previous.get("word_cues", [])
                if not previous and (live := directory / "live.txt").is_file():
                    previous_texts = [live.read_text(encoding="utf-8").strip()]
                    previous_cues = [self._live_cues(directory, group_words=False)]
                word_cues = [previous_cues[index] if index < len(previous_cues)
                             and index < len(previous_texts) and text == previous_texts[index] else []
                             for index, text in enumerate(source["texts"])]
            if any(word_cues):
                metadata["word_cues"] = word_cues
            annotated = [cue for part in timings for cue in part if cue.get("speaker") or cue.get("uncertain")]
            if annotated:
                profile = speaker_profile or previous.get("speaker_profile")
                if profile in {"Low", "Fast32"}:
                    metadata["speaker_profile"] = profile
                labels = previous.get("speakers", {}) if speakers is None else speakers
                numbers = sorted({cue["speaker"] for cue in annotated if cue.get("speaker")})
                metadata["speakers"] = {str(number): labels.get(str(number), f"Speaker {number}") for number in numbers}
            write_atomic(path, json.dumps(metadata, ensure_ascii=False))

    def transcript(self, entry: dict) -> dict | None:
        directory = self.directory / entry["id"]
        document = self._read_json(directory / "document.json")
        if document:
            source = document.get("source") or self._read_json(directory / "transcript.json")
            if source:
                return {**source, "title": entry["title"]}
        live = directory / "live.txt"
        if live.is_file():
            return {"texts": [live.read_text(encoding="utf-8").strip()], "title": entry["title"], "language": entry["language"]}
        return None

    def cues(self, entry: dict) -> list[list[dict]]:
        directory = self.directory / entry["id"]
        document = self._read_json(directory / "document.json")
        if document:
            return document.get("cues", [])
        return [self._live_cues(directory)]

    @staticmethod
    def _live_cues(directory: Path, *, group_words: bool = True) -> list[dict]:
        try:
            text = (directory / "live.txt").read_text(encoding="utf-8").strip()
            words = json.loads((directory / "live-words.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return timed_cues(text, words, group_words=group_words) if isinstance(words, list) else []

    @staticmethod
    def _normalized_cues(raw: str, cues: list[dict]) -> list[dict]:
        length = len(raw.strip())
        offset = len(raw) - len(raw.lstrip())
        return [{**cue, "from": cue["from"] - offset, "to": cue["to"] - offset} for cue in cues
                if 0 <= cue["from"] - offset < cue["to"] - offset <= length]

    def word_cues(self, entry: dict, *, normalized: bool = False, source: dict | None = None) -> list[list[dict]]:
        directory = self.directory / entry["id"]
        document = self._read_json(directory / "document.json")
        words = document.get("word_cues", []) if document else [self._live_cues(directory, group_words=False)]
        if not normalized:
            return words
        source = source if source is not None else self.transcript(entry)
        if not source:
            return []
        return [self._normalized_cues(raw, words[index]) if index < len(words) else []
                for index, raw in enumerate(source["texts"])]

    def parts(self, entry: dict, source: dict) -> list[dict]:
        timings = self.cues(entry)
        languages = source.get("part_languages") or [source["language"]] * len(source["texts"])
        parts = []
        for index, raw in enumerate(source["texts"]):
            text = raw.strip()
            cues = self._normalized_cues(raw, timings[index]) if index < len(timings) else []
            parts.append({"text": text, "cues": cues, "language": languages[index]})
        return parts

    def speaker_labels(self, entry: dict) -> dict[str, str]:
        document = self._read_json(self.directory / entry["id"] / "document.json")
        return document.get("speakers", {})

    def finalize_live_speakers(self, entry: dict) -> None:
        if not entry["is_recording"] or entry["status"] not in {"completed", "interrupted"}:
            return
        directory = self.directory / entry["id"]
        with self.document_lock:
            if (directory / "document.json").is_file() or not (directory / "live-speakers.json").is_file():
                return
            live = self._read_json(directory / "live-speakers.json")
            turns = live.get("turns")
            source = self.transcript(entry)
            if not isinstance(turns, list) or not turns or not source:
                return
            words = self.word_cues(entry, normalized=True, source=source)
            if not any(words):
                return
            cues, labels = assign_speakers(words, turns, texts=source["texts"],
                                           smooth_live_gaps=live.get("profile") == "Low")
            if cues is not words and labels:
                self.save_speakers(entry, cues, labels, speaker_profile=live.get("profile"))

    def speaker_profile(self, entry: dict) -> str | None:
        return self._read_json(self.directory / entry["id"] / "document.json").get("speaker_profile")

    def has_speaker_analysis(self, entry: dict) -> bool:
        return "speakers" in self._read_json(self.directory / entry["id"] / "document.json")

    def save_speakers(self, entry: dict, cues_by_part: list[list[dict]], speakers: dict[str, str],
                      *, speaker_profile: str | None = None) -> None:
        with self.document_lock:
            source = self.transcript(entry)
            if not source or len(cues_by_part) != len(source["texts"]):
                raise ValueError("Transcript not found.")
            raw_cues = []
            for raw, cues in zip(source["texts"], cues_by_part):
                offset = len(raw) - len(raw.lstrip())
                raw_cues.append([{**cue, "from": cue["from"] + offset, "to": cue["to"] + offset} for cue in cues])
            labels = {**speakers, **self.speaker_labels(entry)}
            self.save_document(entry["id"], source, created_at=entry["created_at"],
                               model=entry["model"], cues=raw_cues, speakers=labels, speaker_profile=speaker_profile)

    def rename_speaker(self, entry: dict, speaker: int, name: str) -> dict[str, str]:
        if not isinstance(name, str) or not name.strip() or len(name.strip()) > 80 or re.search(r"[\x00-\x1f\x7f]", name):
            raise ValueError("Enter a speaker name between 1 and 80 characters.")
        directory = self.directory / entry["id"]
        with self.document_lock:
            path = directory / "document.json"
            document = self._read_json(path)
            labels = document.get("speakers", {})
            if type(speaker) is not int or str(speaker) not in labels:
                raise ValueError("Speaker not found.")
            labels[str(speaker)] = name.strip()
            write_atomic(path, json.dumps(document, ensure_ascii=False))
            return labels

    def export_source(self, entry: dict, source: dict | None = None) -> dict | None:
        source = source if source is not None else self.transcript(entry)
        if not source:
            return source
        document = self._read_json(self.directory / entry["id"] / "document.json")
        if "speakers" not in document:
            return source
        timings = document.get("cues", [])
        return {**source, "speakers": document["speakers"],
                "speaker_cues": [self._normalized_cues(raw, timings[index]) if index < len(timings) else []
                                 for index, raw in enumerate(source["texts"])]}

    def edit_transcript(self, entry: dict, changes: list[tuple[int, str, str]]) -> bool:
        source = self.transcript(entry)
        if not source:
            raise ValueError("Transcript not found.")
        parts = self.parts(entry, source)
        if any(not 0 <= index < len(parts) for index, _, _ in changes):
            raise ValueError("Invalid transcript part.")
        if any(revision != self.review_revision(parts[index]) for index, revision, _ in changes):
            return False
        timings = self.cues(entry)
        timings.extend([] for _ in range(len(parts) - len(timings)))
        word_cues = self.word_cues(entry)
        word_cues.extend([] for _ in range(len(parts) - len(word_cues)))
        for index, _, replacement in changes:
            current = parts[index]
            updated = replacement.strip()
            timings[index] = retime_edited_text(current["text"], updated, current["cues"])
            word_cues[index] = retime_edited_text(current["text"], updated,
                                                self._normalized_cues(source["texts"][index], word_cues[index]))
            source["texts"][index] = updated
        self.save_document(entry["id"], source, created_at=entry["created_at"], model=entry["model"],
                           cues=timings, word_cues=word_cues)
        return True

    @staticmethod
    def review_revision(part: dict) -> str:
        return hashlib.sha256(json.dumps(part, ensure_ascii=False).encode()).hexdigest()

    def bookmarks(self, entry_id: str) -> list[dict]:
        record = self._read_json(self.directory / entry_id / "bookmarks.json")
        return record.get("items", [])

    def save_bookmarks(self, entry_id: str, bookmarks: list[dict]) -> None:
        write_atomic(self.directory / entry_id / "bookmarks.json", json.dumps({"items": bookmarks}, ensure_ascii=False))

    @staticmethod
    def download_stem(title: str) -> str:
        return re.sub(r'[\\/\x00-\x1f\x7f<>:"|?*]', "_", title).strip(" .") or "Lecture"
