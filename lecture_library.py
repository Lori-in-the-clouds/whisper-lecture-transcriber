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
            source = self.transcript(entry) if entry["has_transcript"] else None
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
                      cues: list[list[dict]] | None = None) -> None:
        directory = self.directory / entry_id
        directory.mkdir(parents=True, exist_ok=True)
        metadata = {key: source[key] for key in ("title", "language")}
        metadata.update(created_at=created_at, model=model, source=source, cues=cues or [])
        write_atomic(directory / "document.json", json.dumps(metadata, ensure_ascii=False))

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
        try:
            text = (directory / "live.txt").read_text(encoding="utf-8").strip()
            words = json.loads((directory / "live-words.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return []
        return [timed_cues(text, words)] if isinstance(words, list) else []

    def parts(self, entry: dict, source: dict) -> list[dict]:
        timings = self.cues(entry)
        languages = source.get("part_languages") or [source["language"]] * len(source["texts"])
        parts = []
        for index, raw in enumerate(source["texts"]):
            text = raw.strip()
            offset = len(raw) - len(raw.lstrip())
            cues = []
            if index < len(timings):
                for cue in timings[index]:
                    start, end = cue["from"] - offset, cue["to"] - offset
                    if 0 <= start < end <= len(text):
                        cues.append({**cue, "from": start, "to": end})
            parts.append({"text": text, "cues": cues, "language": languages[index]})
        return parts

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
        for index, _, replacement in changes:
            current = parts[index]
            updated = replacement.strip()
            timings[index] = retime_edited_text(current["text"], updated, current["cues"])
            source["texts"][index] = updated
        self.save_document(entry["id"], source, created_at=entry["created_at"], model=entry["model"], cues=timings)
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
