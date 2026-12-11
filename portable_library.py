"""Finder-backed desktop History. Private IDs never come from a selected folder."""
from __future__ import annotations

import hashlib
import json
import math
import mimetypes
import re
import shutil
import tempfile
import unicodedata
import uuid
from pathlib import Path

from finder_archive import archive_name, copy_media
from lecture_library import LectureLibrary, write_atomic
from transcript_export import render_transcript

MEDIA = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".mp4", ".mov"}
META = ".transcribo.json"
MARK = ".transcribo-entry"
DUPLICATE = "This title is already in use. Choose a different one."
INVALID = "Use 1–120 characters without special filename characters or a leading or trailing dot."
UNAVAILABLE = "Library unavailable. Reconnect the drive or choose another folder."
CONFLICT = "The text in Finder has changed. Check Archive in Settings before saving."
AMBIGUOUS = "Multiple files without a clear order. Use a separate folder for each lesson."
DAMAGED = "The lesson metadata is invalid or incomplete."
MISSING = "Some files are missing. Check the original folder."
BUSY = "Wait for recording, transcription or library synchronization to finish."


def key(value):
    return unicodedata.normalize("NFC", value.strip()).casefold()


def validate(value):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= 120 or archive_name(value) != value.strip():
        raise ValueError(INVALID)
    return value.strip()


def save(path, data):
    raw = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if path.is_symlink():
        raise ValueError(DAMAGED)
    if not path.exists() or path.read_text(encoding="utf-8") != raw:
        write_atomic(path, raw)


def regular(file):
    return not file.is_symlink() and file.is_file()


def digest(file):
    if not regular(file):
        raise ValueError(MISSING)
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def child(folder, name, extensions):
    if (not isinstance(name, str) or Path(name).name != name or name.startswith(".")
            or Path(name).suffix.lower() not in extensions or (folder / name).is_symlink()):
        raise ValueError(DAMAGED)
    return folder / name


def directories(root):
    return [p for p in root.iterdir() if not p.name.startswith(".") and not p.is_symlink() and p.is_dir()]


def identifiable(folder):
    return any(regular(p) and (p.name in (META, MARK) or
               (not p.name.startswith(".") and p.suffix.lower() in MEDIA | {".txt"})) for p in folder.iterdir())


def marker(folder):
    path = folder / MARK
    if not regular(path) or path.stat().st_size != 32:
        return None
    token = path.read_text()
    return token if re.fullmatch("[0-9a-f]{32}", token) else None


def number(value):
    return type(value) in (float, int) and math.isfinite(value) and value >= 0


def document_from(raw, title, created, language):
    # Rebuild only the fields used for display/export. Never deserialize paths or export options.
    texts = raw["texts"]
    if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
        raise ValueError(DAMAGED)
    source = dict(title=title, language=language, texts=texts, merged=len(texts) > 1 or bool(raw.get("merged")))
    languages = raw.get("part_languages")
    if languages and isinstance(languages, list) and len(languages) == len(texts) and all(isinstance(x, str) for x in languages):
        source["part_languages"] = languages
    doc = dict(title=title, created_at=created, language=language, source=source,
               model=raw.get("model") if isinstance(raw.get("model"), str) else None)
    for field in ("cues", "word_cues"):
        parts = raw.get(field, [])
        if not isinstance(parts, list) or len(parts) > len(texts):
            raise ValueError(DAMAGED)
        for text, cues in zip(texts, parts):
            if not isinstance(cues, list):
                raise ValueError(DAMAGED)
            for cue in cues:
                if (not isinstance(cue, dict) or not number(cue.get("start")) or not number(cue.get("end"))
                        or type(cue.get("from")) != int or type(cue.get("to")) != int
                        or not 0 <= cue["from"] <= cue["to"] <= len(text)
                        or ("speaker" in cue and cue["speaker"] is not None and type(cue["speaker"]) != int)):
                    raise ValueError(DAMAGED)
        doc[field] = parts
    if "speakers" in raw:
        doc["speakers"] = {k: v for k, v in raw["speakers"].items() if k.isdecimal() and isinstance(v, str)}
        if raw.get("speaker_profile") in ("Low", "Fast32"):
            doc["speaker_profile"] = raw["speaker_profile"]
    return doc


def read_lesson(folder):
    meta = folder / META
    if meta.is_symlink():
        raise ValueError(DAMAGED)
    if meta.exists():
        if not regular(meta) or meta.stat().st_size > 128 * 1024**2:
            raise ValueError(DAMAGED)
        data = json.loads(meta.read_text(encoding="utf-8"))
        if data["version"] != 1 or not re.fullmatch("[0-9a-f]{32}", data["id"]):
            raise ValueError(DAMAGED)
        if marker(folder) not in (None, data["id"]):
            raise ValueError(DAMAGED)
    else:
        files = sorted((p for p in folder.iterdir() if regular(p) and not p.name.startswith(".")),
                       key=lambda p: key(p.name))
        media = [p for p in files if p.suffix.lower() in MEDIA]
        txt = [p for p in files if p.suffix.lower() == ".txt"]
        if not media and not txt:
            return None
        if len(txt) > 1 or (len(media) > 1 and not all(
                re.match(rf"^0*{i} - ", p.name) for i, p in enumerate(media, 1))):
            raise ValueError(AMBIGUOUS)
        data = dict(id=marker(folder) or uuid.uuid4().hex, created_at=folder.stat().st_mtime,
                    language="auto", media={str(i): p.name for i, p in enumerate(media)})
        if txt:
            if txt[0].stat().st_size > 32 * 1024**2:
                raise ValueError(DAMAGED)
            text = txt[0].read_text(encoding="utf-8-sig")
            texts = re.split(r"(?m)^-{17}\r?\n(?:Parte|Part) \d+\r?\n-{17}\r?\n", text)
            if len(texts) > 1 and not texts[0].strip():
                texts = [t.strip() for t in texts[1:]]
            else:
                texts = [text]
            if len(media) > len(texts):
                raise ValueError(AMBIGUOUS)
            data.update(transcript=txt[0].name, checksum=digest(txt[0]), texts=texts)
        elif len(media) > 1:
            raise ValueError(AMBIGUOUS)
    if not number(data["created_at"]) or not isinstance(data["language"], str):
        raise ValueError(DAMAGED)
    if data.get("duration") is not None and not number(data["duration"]):
        raise ValueError(DAMAGED)
    for part, name in data["media"].items():
        if not part.isdecimal() or str(int(part)) != part or int(part) >= len(data.get("texts", [""])):
            raise ValueError(DAMAGED)
        child(folder, name, MEDIA)
    if "transcript" in data:
        child(folder, data["transcript"], {".txt"})
        if not isinstance(data.get("checksum"), str):
            raise ValueError(DAMAGED)
    for item in data.get("bookmarks", []):
        if not (number(item["time"]) and isinstance(item["title"], str) and isinstance(item["id"], str)):
            raise ValueError(DAMAGED)
    return data


class FinderLibrary(LectureLibrary):
    def __init__(self, directory, settings):
        super().__init__(directory, settings.archive_folder)
        self.settings = settings
        self.directory.mkdir(exist_ok=True, parents=True)
        self.state_file = directory.parent / "library-index.json"
        self.state = self._read_json(self.state_file)
        self.issues = []
        self.progress = {"running": False, "done": 0, "total": 0}
        self.root = self.current_root()

    def auto_scan(self, enabled=None):
        if enabled is not None:
            self.state["auto_scan"] = enabled
            save(self.state_file, self.state)
        return self.state.get("auto_scan", True)

    def current_root(self):
        value = self.settings.snapshot()["output_folder"]
        return Path(value) if value else None

    def record(self, uid):
        return self._read_json(self.directory / uid / "finder.json")

    def entry(self, entry_id):
        if not isinstance(entry_id, str) or not re.fullmatch("[0-9a-f]{32}", entry_id):
            return None
        record = self.record(entry_id)
        scope = record.get("root")
        if scope and scope != str(self.root):
            return None
        return super().entry(entry_id)

    def finder_directory(self, entry_id):
        record = self.record(entry_id)
        if not record.get("directory") or not self.root or self.root.is_symlink():
            return None
        folder = Path(record["directory"])
        if folder.is_symlink() or folder.parent != self.root or not folder.is_dir():
            return None
        if record.get("plain") and not (folder / META).exists():
            return folder if folder.stat().st_ino == record.get("inode") else None
        token = record.get("key", entry_id)
        if marker(folder) == token:
            return folder
        if regular(folder / META) and self._read_json(folder / META).get("id") == token:
            return folder
        return None

    def media(self, entry_id, capture=None):
        items = super().media(entry_id, capture)
        record = self.record(entry_id)
        if not record.get("external"):
            return items
        folder = self.finder_directory(entry_id)
        if folder:
            for index, info in record["media"].items():
                if any(i["part"] == int(index) for i in items):
                    continue
                path = folder / info["name"]
                if regular(path):
                    kind = "video" if path.suffix.lower() in (".mp4", ".mov") else "audio"
                    items.append(dict(file=path.name, part=int(index), name=path.name, kind=kind,
                                      type=mimetypes.guess_type(path.name)[0] or kind + "/mp4"))
        return sorted(items, key=lambda x: x["part"])

    def media_path(self, uid, item):
        record = self.record(uid)
        info = record.get("media", {}).get(str(item["part"]))
        folder = self.finder_directory(uid)
        if folder and info and info["source"] == item["file"]:
            path = folder / info["name"]
            if regular(path):
                return path
        return super().media_path(uid, item)

    def check_title(self, value, uid=None):
        value = validate(value)
        if any(e["id"] != uid and key(e["title"]) == key(value) for e in self.entries()):
            raise ValueError(DUPLICATE)
        if uid and (not isinstance(uid, str) or not re.fullmatch("[0-9a-f]{32}", uid)):
            raise ValueError(INVALID)
        if self.root and self.root.is_dir():
            own = self.finder_directory(uid) if uid else None
            if any(key(p.name) == key(value) and p != own for p in self.root.iterdir()):
                raise ValueError(DUPLICATE)
        return value

    def rename(self, entry_id, title):
        with self.finder_lock:
            title = self.check_title(title, entry_id)
            if self.record(entry_id).get("directory"):
                self.publish_to_finder(entry_id, self.root, part_heading=self.heading, new_title=title)
            return super().rename(entry_id, title)

    @property
    def heading(self):
        return "Parte {number}" if self.settings.snapshot()["interface_language"] == "it" else "Part {number}"

    def warn(self, title, reason, uid=None):
        issue = dict(title=title, reason=reason, id=uid)
        if issue not in self.issues:
            self.issues.append(issue)

    def check_text(self, uid, folder, record):
        if not record.get("transcript"):
            return
        txt = child(folder, record["transcript"], {".txt"})
        if not regular(txt):
            raise ValueError(MISSING)
        if record.get("checksum") and digest(txt) != record["checksum"]:
            self.warn(folder.name, CONFLICT, uid)
            raise ValueError(CONFLICT)

    def _snapshot(self, uid, entry, record):
        data = dict(version=1, id=record["key"], title=record["title"], created_at=entry["created_at"],
                    language=entry["language"], duration=entry["duration"], recording=entry["is_recording"],
                    bookmarks=self.bookmarks(uid), model=entry["model"],
                    media={i: item["name"] for i, item in record["media"].items()})
        source = self.transcript(entry)
        if source:
            data.update(source)
            data.update(title=record["title"], transcript=record["transcript"], checksum=record["checksum"],
                        cues=self.cues(entry), word_cues=self.word_cues(entry))
            if self.has_speaker_analysis(entry):
                data.update(speakers=self.speaker_labels(entry), speaker_profile=self.speaker_profile(entry))
        return data

    def publish_to_finder(self, entry_id, parent, *, part_heading, new_title=None, migrate=False):
        with self.finder_lock:
            uid = entry_id
            entry = self.entry(uid)
            if not entry or entry["status"] not in ("completed", "interrupted"):
                return None
            root = self.root
            if not root or root.is_symlink() or root != self.settings.output_directory() or (parent and root != parent):
                raise ValueError(UNAVAILABLE)
            record = self.record(uid)
            folder = self.finder_directory(uid)
            if not folder and record.get("directory"):
                raise ValueError(MISSING)
            source = self.export_source(entry)
            media = self.media(uid)
            if not source and not media:
                return None
            if folder:
                self.check_text(uid, folder, record)
                if record.get("meta_digest") and digest(folder / META) != record["meta_digest"]:
                    raise ValueError(DAMAGED)
                if (folder / META).exists() and self._read_json(folder / META).get("id") != record.get("key", uid):
                    raise ValueError(DAMAGED)
                title = new_title or folder.name
                if migrate and not new_title:
                    title = archive_name(entry["title"])[:120].rstrip(" .")
                    self.check_title(title, uid)
                if title != folder.name:
                    self.check_title(title, uid)
            else:
                stem = archive_name(entry["title"])[:120].rstrip(" .")
                title = stem
                n = 1
                while True:
                    try:
                        self.check_title(title, uid)
                        folder = root / title
                        folder.mkdir()
                        break
                    except (ValueError, FileExistsError):
                        if new_title or migrate:
                            raise ValueError(DUPLICATE)
                        n += 1
                        title = stem.encode()[:145].decode(errors="ignore")[:108].rstrip(" .") + f" ({n})"
                record = {"media": {}, "key": uid}
            record.update(root=str(root), title=title)
            record.setdefault("key", uid)
            if not (folder / MARK).exists() and not (folder / META).exists():
                with (folder / MARK).open("x") as handle:
                    handle.write(record["key"])
            moves = []
            try:
                def move(old, new):
                    if old == new:
                        return
                    if new.is_symlink() or (new.exists() and not old.samefile(new)):
                        raise ValueError(DUPLICATE)
                    old.rename(new)
                    moves.append((new, old))

                if folder.name != title:
                    move(folder, root / title)
                    folder = root / title
                for item in media:
                    idx = str(item["part"])
                    old = record["media"].get(idx)
                    suffix = Path(item["file"]).suffix.lower()
                    name = title + suffix
                    if source and source.get("merged"):
                        name = old["name"] if old else f"{int(idx)+1:02d} - {archive_name(Path(item['name']).stem)}{suffix}"
                    target = child(folder, name, MEDIA)
                    if old:
                        previous = child(folder, old["name"], MEDIA)
                        if not regular(previous):
                            raise ValueError(MISSING)
                        move(previous, target)
                    else:
                        if target.exists():
                            raise ValueError(DUPLICATE)
                        copy_media(self.directory / uid / item["file"], target)
                    record["media"][idx] = dict(name=name, source=name if record.get("external") and old else item["file"])
                if source:
                    target = child(folder, title + ".txt", {".txt"})
                    if record.get("transcript"):
                        move(child(folder, record["transcript"], {".txt"}), target)
                    elif target.exists():
                        raise ValueError(DUPLICATE)
                    if not (migrate or new_title) or not target.exists():
                        text = render_transcript(**source, part_heading=part_heading)
                        if not target.exists() or target.read_bytes() != text.encode():
                            write_atomic(target, text)
                    record.update(transcript=target.name, checksum=digest(target))
                record.update(directory=str(folder), plain=False)
                save(folder / META, self._snapshot(uid, entry, record))
                record["meta_digest"] = digest(folder / META)
                save(self.directory / uid / "finder.json", record)
            except Exception:
                for before, after in reversed(moves):
                    before.rename(after)
                raise
            if title != entry["title"]:
                super().rename(uid, title)
            return folder

    def _index(self, folder, data, uid=None):
        title = folder.name
        created, language = data["created_at"], data["language"]
        doc = document_from(data, title, created, language) if "texts" in data else None
        if not doc and not data["media"]:
            raise ValueError(DAMAGED)
        uid = uid or uuid.uuid4().hex
        local = self.directory / uid
        local.mkdir(exist_ok=True)
        record = dict(root=str(self.root), directory=str(folder), key=data["id"], title=title,
                      plain=not (folder / META).exists(), external=True, inode=folder.stat().st_ino,
                      media={i: dict(name=name, source=name) for i, name in data["media"].items()})
        if not record["plain"]:
            record["meta_digest"] = digest(folder / META)
        if "transcript" in data:
            record.update(transcript=data["transcript"], checksum=data["checksum"])
        if doc:
            save(local / "document.json", doc)
        if data.get("recording") or not doc:
            save(local / "capture.json", dict(id=uid, status="completed", title=title, created_at=created,
                 language=language, duration=data.get("duration"), live_requested=False))
        save(local / "bookmarks.json", {"items": data.get("bookmarks", [])})
        save(local / "title.json", {"title": title})
        save(local / "finder.json", record)
        return uid

    def forget(self, uid, record):
        if record.get("directory"):
            self.state.setdefault("hidden", {}).setdefault(str(self.root), []).append(record["directory"] if record.get("plain") else record.get("key", uid))
            save(self.state_file, self.state)

    def prepare_legacy(self):
        # Keep the existing recordings and documents intact, including entries without a Finder copy.
        if not self.root:
            return
        for entry in self.entries():
            uid = entry["id"]
            record = self.record(uid)
            if record.get("root") or entry["status"] not in ("completed", "interrupted"):
                continue
            local = self.directory / uid
            backup = self.directory.parent / "before-portable-library" / uid
            backup.mkdir(parents=True, exist_ok=True)
            for p in local.iterdir():
                if regular(p) and p.suffix in (".json", ".txt") and not (backup / p.name).exists():
                    shutil.copy2(p, backup / p.name)
            previous = Path(record["directory"]).parent if record.get("directory") else self.root
            record.update(root=str(previous), legacy=True)
            save(local / "finder.json", record)

    def _scan_folder(self, folder, by_key, by_path, seen, titles, identities):
        token = marker(folder)
        uid = by_key.get(token) or by_path.get(str(folder))
        if not uid and not token:
            uid = identities.get(folder.stat().st_ino)
        if not uid and not identifiable(folder):
            return
        title = validate(folder.name)
        if not uid and regular(folder / META):
            if (folder / META).stat().st_size > 128 * 1024**2:
                raise ValueError(DAMAGED)
            token = self._read_json(folder / META).get("id")
            if isinstance(token, str):
                uid = by_key.get(token)
        hidden = self.state.get("hidden", {}).get(str(self.root), [])
        if str(folder) in hidden or token in hidden:
            return
        if uid:
            if uid in seen:
                raise ValueError(DUPLICATE)
            seen.add(uid)
            record = self.record(uid)
            if record.get("legacy"):
                if token == uid and str(folder) != record.get("directory") and not Path(record.get("directory", "")).exists():
                    record["directory"] = str(folder)
                    save(self.directory / uid / "finder.json", record)
                return
            expected = record["key"]
            if token and token != expected:
                raise ValueError(DAMAGED)
            if str(folder) != record["directory"]:
                if Path(record["directory"]).exists() and not folder.samefile(record["directory"]):
                    raise ValueError(DUPLICATE)
                record["directory"] = str(folder)
                save(self.directory / uid / "finder.json", record)
            if not self.finder_directory(uid):
                raise ValueError(MISSING)
            if record.get("meta_digest") and digest(folder / META) != record["meta_digest"]:
                data = read_lesson(folder)
                if data["id"] != expected:
                    raise ValueError(DAMAGED)
                if data.get("transcript"):
                    txt = child(folder, data["transcript"], {".txt"})
                    if digest(txt) != data.get("checksum"):
                        raise ValueError(DAMAGED)
                self._index(folder, data, uid)
                record = self.record(uid)
            if title != record["title"]:
                self.rename(uid, title)
                record = self.record(uid)
            self.check_text(uid, folder, record)
            if record.get("plain"):
                data = read_lesson(folder)
                if data:
                    data["id"] = expected
                    self._index(folder, data, uid)
            elif not regular(folder / META):
                raise ValueError(MISSING)
            if any(not regular(child(folder, item["name"], MEDIA)) for item in record["media"].values()):
                raise ValueError(MISSING)
        else:
            data = read_lesson(folder)
            if not data or data["id"] in self.state.get("hidden", {}).get(str(self.root), []):
                return
            if key(title) in titles:
                raise ValueError(DUPLICATE)
            uid = self._index(folder, data)
            titles.add(key(title))
            seen.add(uid)
            by_key[data["id"]] = uid
            self.check_text(uid, folder, self.record(uid))

    def scan(self):
        with self.finder_lock:
            if not self.root or self.root.is_symlink() or self.root != self.settings.output_directory():
                raise ValueError(UNAVAILABLE)
            self.issues = []
            self.prepare_legacy()
            by_key, by_path, seen = {}, {}, set()
            entries = self.entries()
            titles = {key(e["title"]) for e in entries}
            identities = {}
            for entry in entries:
                uid = entry["id"]
                record = self.record(uid)
                by_key[record.get("key", uid)] = uid
                if record.get("directory"):
                    by_path[record["directory"]] = uid
                    if record.get("plain") and record.get("inode"):
                        identities[record["inode"]] = uid
            folders = directories(self.root)
            self.progress.update(done=0, total=len(folders) + len(entries))
            size = 0
            for folder in folders:
                try:
                    self._scan_folder(folder, by_key, by_path, seen, titles, identities)
                    if identifiable(folder):
                        size += sum(p.stat().st_size for p in folder.iterdir() if regular(p))
                except (ValueError, KeyError, TypeError, AttributeError, OSError, OverflowError, RecursionError) as exc:
                    if str(exc) != CONFLICT:
                        reason = str(exc) if str(exc) in (AMBIGUOUS, MISSING, DUPLICATE, INVALID) else DAMAGED
                        self.warn(folder.name, reason, by_path.get(str(folder)))
                self.progress["done"] += 1
            for entry in entries:
                uid = entry["id"]
                record = self.record(uid)
                try:
                    if record.get("legacy"):
                        if record.get("directory") and not self.finder_directory(uid):
                            raise ValueError(MISSING)
                        if record.get("transcript") and not record.get("checksum"):
                            folder = self.finder_directory(uid)
                            path = child(folder, record["transcript"], {".txt"})
                            source = self.export_source(entry)
                            if source and regular(path) and all(path.read_bytes() != render_transcript(
                                    **source, part_heading=h).encode() for h in ("Part {number}", "Parte {number}")):
                                self.warn(entry["title"], CONFLICT, uid)
                                continue
                        self.publish_to_finder(uid, self.root, part_heading=self.heading, migrate=True)
                        record = self.record(uid)
                        record.pop("legacy", None)
                        save(self.directory / uid / "finder.json", record)
                    elif uid not in seen and record.get("directory"):
                        raise ValueError(MISSING)
                except (OSError, ValueError) as exc:
                    self.warn(entry["title"], str(exc) if isinstance(exc, ValueError) else MISSING, uid)
                finally:
                    self.progress["done"] += 1
            self.progress.update(count=len(self.entries()), size=size)

    def resolve(self, uid, action):
        with self.finder_lock:
            entry = self.entry(uid)
            folder = self.finder_directory(uid) if entry else None
            if not folder or not any(i["id"] == uid and i["reason"] == CONFLICT for i in self.issues):
                raise ValueError(MISSING)
            record = self.record(uid)
            path = child(folder, record["transcript"], {".txt"})
            # A fresh copy retains both versions, including any timed text.
            if not regular(path) or action != "keep":
                raise ValueError(CONFLICT)
            snapshot = digest(path)
            backup = folder / ("Finder-" + uuid.uuid4().hex[:8] + ".txt")
            with backup.open("xb") as out, path.open("rb") as src:
                shutil.copyfileobj(src, out)
            if digest(backup) != snapshot or digest(path) != snapshot:
                raise ValueError(CONFLICT)
            record.update(checksum=snapshot)
            save(self.directory / uid / "finder.json", record)
            self.publish_to_finder(uid, self.root, part_heading=self.heading)

    def destination(self, selected):
        if not isinstance(selected, str) or not Path(selected).is_absolute():
            raise ValueError(UNAVAILABLE)
        folder = Path(selected).resolve()
        if not folder.is_dir() or folder == self.directory.parent or self.directory.parent in folder.parents:
            raise ValueError(UNAVAILABLE)
        default = folder / self.archive_folder
        if key(folder.name) != key(self.archive_folder):
            if default.exists() or not any(identifiable(p) for p in directories(folder)):
                folder = default
        if (folder.is_symlink() or (folder / META).exists() or (folder / MARK).exists()
                or (self.root and folder != self.root and self.root in folder.parents)):
            raise ValueError(UNAVAILABLE)
        return folder

    def switch(self, selected, transfer=False):
        with self.finder_lock:
            dest = self.destination(selected)
            if transfer and dest == self.root:
                raise ValueError("Select an empty destination to copy the library.")
            if self.root != dest:
                self.prepare_legacy()
                if transfer:
                    self.scan()
                    if self.issues:
                        raise ValueError("Resolve the library warnings before copying.")
                    self._transfer(dest)
                self.settings.select_library(dest)
                self.root = dest
            self.scan()

    def _transfer(self, dest):
        if dest.exists() and any(dest.iterdir()):
            raise ValueError("Select an empty destination to copy the library.")
        folders = [self.finder_directory(entry["id"]) for entry in self.entries()]
        if not all(folders):
            raise ValueError(MISSING)
        self.progress.update(done=0, total=len(folders))
        with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".transcribo-copy-") as stage:
            pending = Path(stage) / "library"
            pending.mkdir()
            for folder in folders:
                target = pending / folder.name
                target.mkdir()
                for path in folder.iterdir():
                    if not regular(path):
                        raise ValueError(DAMAGED)
                    copied = target / path.name
                    shutil.copy2(path, copied)
                    if digest(path) != digest(copied):
                        raise ValueError(MISSING)
                self.progress["done"] += 1
            pending.rename(dest)
