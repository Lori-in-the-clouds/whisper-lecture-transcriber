import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from finder_archive import archive_root


class DesktopSettings:
    def __init__(self, path: Path, languages: set[str], archive_folder: str = "Transcribo") -> None:
        self.path = path
        self.archive_folder = archive_folder
        self.languages = languages
        self.lock = RLock()
        self.values = {
            "language": "auto", "interface_language": "en", "theme": "system",
            "output_folder": None, "setup_complete": False, "enabled_models": None,
        }
        self.direct = False
        try:
            saved = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                self.direct = saved.pop("direct_library", False) is True
            self.values.update(self._validate(saved))
        except (OSError, ValueError):
            pass
        self.legacy_output_directory = None
        if self.values["output_folder"] and not self.direct:
            previous = Path(self.values["output_folder"])
            root = archive_root(previous, self.archive_folder)
            if root != previous and previous.is_dir() and os.access(previous, os.W_OK | os.X_OK):
                self.legacy_output_directory = previous
                try:
                    root.mkdir(exist_ok=True)
                except OSError:
                    pass

    def _validate(self, changes: dict) -> dict:
        if not isinstance(changes, dict) or changes.keys() - self.values.keys():
            raise ValueError("Invalid settings.")
        if "language" in changes:
            language = changes["language"]
            if not isinstance(language, str) or language not in self.languages:
                raise ValueError("Unsupported transcription language.")
        if "theme" in changes and changes["theme"] not in ("system", "light", "dark"):
            raise ValueError("Unsupported appearance.")
        if "interface_language" in changes and changes["interface_language"] not in ("en", "it"):
            raise ValueError("Unsupported interface language.")
        if "setup_complete" in changes and not isinstance(changes["setup_complete"], bool):
            raise ValueError("Invalid settings.")
        models = changes.get("enabled_models")
        if models is not None and (
            not isinstance(models, list)
            or any(model not in ("Large", "Turbo", "Nemotron") for model in models)
            or len(set(models)) != len(models)
        ):
            raise ValueError("Select supported transcription models.")
        if "output_folder" in changes:
            folder = changes["output_folder"]
            if folder is not None and (not isinstance(folder, str) or not Path(folder).is_absolute() or "\0" in folder):
                raise ValueError("Choose a valid folder.")
        return changes

    def snapshot(self) -> dict:
        with self.lock:
            values = self.values.copy()
            if values["output_folder"] and not self.direct:
                values["output_folder"] = str(archive_root(Path(values["output_folder"]), self.archive_folder))
            return {**values, "folder_available": self.output_directory() is not None}

    def output_directory(self) -> Path | None:
        with self.lock:
            value = self.values["output_folder"]
            path = (Path(value) if self.direct else archive_root(Path(value), self.archive_folder)) if value else None
            return path if path and path.is_dir() and os.access(path, os.W_OK | os.X_OK) else None

    def select_library(self, root: Path) -> dict:
        root.mkdir(exist_ok=True)
        return self.update({"output_folder": str(root)}, direct=True)

    def update(self, changes: dict, *, direct=False) -> dict:
        with self.lock:
            self._validate(changes)
            if changes.get("output_folder") is not None:
                folder = Path(changes["output_folder"]).resolve()
                try:
                    if not folder.is_dir():
                        raise OSError("Selected folder does not exist")
                    if not direct:
                        folder = archive_root(folder, self.archive_folder)
                    folder.mkdir(exist_ok=True)
                    with NamedTemporaryFile(prefix=".transcribo-", dir=folder):
                        pass
                except OSError as exc:
                    raise ValueError("Transcribo cannot write to that folder. Choose another folder.") from exc
                changes = {**changes, "output_folder": str(folder)}
            direct = direct if "output_folder" in changes else self.direct
            updated = self.values | changes
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.path.parent, delete=False) as handle:
                pending = Path(handle.name)
                try:
                    json.dump(updated | ({"direct_library": True} if direct else {}), handle)
                    handle.close()
                    pending.replace(self.path)
                finally:
                    pending.unlink(missing_ok=True)
            self.direct = direct
            self.values = updated
            return self.snapshot()
