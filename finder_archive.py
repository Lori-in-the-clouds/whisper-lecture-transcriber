from __future__ import annotations

import re
import shutil
from contextlib import suppress
from pathlib import Path
from tempfile import NamedTemporaryFile


def archive_root(parent: Path, folder_name: str = "Transcribo") -> Path:
    return parent if parent.name.casefold() == folder_name.casefold() else parent / folder_name


def archive_name(title: str) -> str:
    safe = re.sub(r'[\\/\x00-\x1f\x7f<>:"|?*]', "_", title).strip(" .")
    return safe.encode("utf-8")[:170].decode("utf-8", errors="ignore").rstrip(" .") or "Lecture"


def reserve_directory(root: Path, title: str) -> Path:
    index = 1
    while True:
        name = title if index == 1 else f"{title} ({index})"
        candidate = root / name
        try:
            candidate.mkdir()
            return candidate
        except FileExistsError:
            index += 1


def owned_directory(entry_id: str, record: dict) -> Path | None:
    value = record.get("directory")
    if not isinstance(value, str):
        return None
    directory = Path(value)
    if not directory.is_absolute() or directory.is_symlink():
        return None
    try:
        if (directory / ".transcribo-entry").read_text(encoding="utf-8") == entry_id:
            return directory
    except (OSError, UnicodeError):
        pass
    return None


def copy_media(source: Path, destination: Path) -> None:
    # Publish a complete copy. Finder edits to it cannot change the playback source.
    with NamedTemporaryFile(dir=destination.parent, prefix=".media-", delete=False) as handle:
        pending = Path(handle.name)
    try:
        shutil.copyfile(source, pending)
        pending.replace(destination)
    finally:
        pending.unlink(missing_ok=True)


def rename_directory(directory: Path, title: str) -> Path:
    target = reserve_directory(directory.parent, title)
    try:
        directory.rename(target)
    except OSError:
        with suppress(OSError):
            target.rmdir()
        raise
    return target


def next_file(directory: Path, name: str) -> str:
    path = Path(name)
    index = 1
    candidate = path.name
    while (directory / candidate).exists() or (directory / candidate).is_symlink():
        index += 1
        candidate = f"{path.stem} ({index}){path.suffix}"
    return candidate
