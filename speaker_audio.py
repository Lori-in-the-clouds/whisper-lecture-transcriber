import json
import logging
import subprocess
import sys
import threading
import wave
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile


SAMPLE_RATE = 16_000
PROGRESS_PREFIX = b"TRANSCRIBO_DIARIZATION_PROGRESS="
TURNS_PREFIX = b"TRANSCRIBO_DIARIZATION_TURNS="


class ImportSpeakerAnalysis:
    """Run one streaming pass over a file or a merged group alongside the decoder."""

    def __init__(self, executable: str, media: dict[int, Path], work_dir: Path, on_update: Callable[[], None]):
        self.progress = 0
        self.failed = False
        self.turns = []
        self.offsets = []
        self.process = None
        self.stopped = threading.Event()
        self.on_update = on_update
        self.worker = threading.Thread(target=self._run, args=(executable, media, work_dir),
                                       name="import-speakers", daemon=True)

    def _run(self, executable, media, work_dir):
        try:
            self.turns, self.offsets = detect_speaker_turns(
                executable, media, len(media), work_dir, on_progress=self._progress, stream=self,
            )
            self.failed = not self.turns
            self._progress(100)
        except Exception:
            self.failed = True
            if not self.stopped.is_set():
                logging.exception("Speaker analysis failed during import")
        finally:
            self.process = None

    def _progress(self, percent):
        self.progress = percent
        self.on_update()

    def track(self, process):
        self.process = process
        if self.stopped.is_set():
            process.kill()

    def stop(self):
        self.stopped.set()
        process = self.process
        if process and process.poll() is None:
            process.kill()
        if self.worker.is_alive():
            self.worker.join()


def detect_speaker_turns(executable: str, media: dict[int, Path], part_count: int,
                         work_dir: Path, *, on_progress: Callable[[int], None] | None = None,
                         stream: ImportSpeakerAnalysis | None = None,
                         ) -> tuple[list[dict], list[float | None]]:
    """Analyze the saved parts on a shared timeline without altering their files."""
    offsets: list[float | None] = [None] * part_count
    latest = -1

    def report(progress: int) -> None:
        nonlocal latest
        if on_progress and progress > latest:
            latest = progress
            on_progress(progress)

    report(0)
    with TemporaryDirectory(prefix="speakers-", dir=work_dir) as temporary:
        audio = Path(temporary) / "lecture.wav"
        with wave.open(str(audio), "wb") as target:
            target.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
            for decoded, (index, source) in enumerate(sorted(media.items()), 1):
                offsets[index] = target.getnframes() / SAMPLE_RATE
                _append_audio(target, source, stream)
                report(10 * decoded // len(media))
        if stream:
            stream.offsets = offsets
        command = [executable, "--diarize-import" if stream else "--diarize-recording", str(audio)]
        # A file keeps the JSON channel independent while stderr is drained live.
        with TemporaryFile(dir=temporary) as output, subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.PIPE,
        ) as analysis:
            if stream:
                stream.track(analysis)
            for line in analysis.stderr:
                if stream and TURNS_PREFIX in line:
                    message, _, value = line.partition(TURNS_PREFIX)
                    stream.turns = json.loads(value)
                    stream.on_update()
                    line = message
                message, marker, value = line.rpartition(PROGRESS_PREFIX)
                if marker and value.strip().isdigit() and len(value.strip()) <= 3 and int(value) <= 100:
                    report(10 + 85 * int(value) // 100)
                    line = message
                if line:
                    sys.stderr.write(line.decode("utf-8", errors="replace"))
                    sys.stderr.flush()
            if analysis.wait():
                raise subprocess.CalledProcessError(analysis.returncode, command)
            output.seek(0)
            turns = json.load(output)["turns"]
        if not isinstance(turns, list):
            raise ValueError("Invalid diarization results.")
        return turns, offsets


def _append_audio(target: wave.Wave_write, source: Path, stream: ImportSpeakerAnalysis | None = None) -> None:
    command = [
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(source), "-map", "0:a:0",
    ]
    if stream and source.suffix.lower() in {".mp4", ".mov"}:
        command.extend(["-af", "aresample=async=1:first_pts=0"])
    command.extend(["-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "pipe:1"])
    with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE) as decoder:
        if stream:
            stream.track(decoder)
        for samples in iter(lambda: decoder.stdout.read(64 * 1024), b""):
            target.writeframesraw(samples)
        if decoder.wait():
            raise subprocess.CalledProcessError(decoder.returncode, command)
