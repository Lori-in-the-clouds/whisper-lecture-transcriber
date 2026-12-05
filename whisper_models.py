import logging
import threading
from pathlib import Path

from huggingface_hub import snapshot_download
from huggingface_hub.errors import LocalEntryNotFoundError


WHISPER_REPOS = {
    "Large": "mlx-community/whisper-large-v3-mlx",
    "Turbo": "mlx-community/whisper-large-v3-turbo",
}
MODEL_FILES = ("config.json", "weights.npz", "weights.safetensors")
logger = logging.getLogger(__name__)


def cached_whisper_model(model: str) -> Path | None:
    try:
        path = Path(snapshot_download(WHISPER_REPOS[model], local_files_only=True))
        if (path / "config.json").is_file() and any(
            file.is_file() and file.stat().st_size > 0 for file in (path / name for name in MODEL_FILES[1:])
        ):
            return path
    except (LocalEntryNotFoundError, OSError):
        pass
    return None


class WhisperDownloads:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.states: dict[str, str] = {}

    def snapshot(self) -> dict[str, str]:
        with self.lock:
            return {
                model: "downloading" if self.states.get(model) == "downloading"
                else "ready" if cached_whisper_model(model) is not None
                else self.states.get(model, "missing")
                for model in WHISPER_REPOS
            }

    def start(self, model: str) -> None:
        with self.lock:
            if self.states.get(model) == "downloading" or cached_whisper_model(model) is not None:
                return
            self.states[model] = "downloading"
            threading.Thread(target=self._download, args=(model,), daemon=True).start()

    def _download(self, model: str) -> None:
        state = "failed"
        try:
            snapshot_download(WHISPER_REPOS[model], allow_patterns=MODEL_FILES)
            if cached_whisper_model(model) is not None:
                state = "ready"
        except Exception:
            logger.exception("Could not download Whisper %s", model)
        finally:
            with self.lock:
                if state == "ready":
                    self.states.pop(model, None)
                else:
                    self.states[model] = state
