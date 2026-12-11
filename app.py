from __future__ import annotations

import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from contextlib import suppress
from io import BytesIO
from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, render_template, request, send_file, send_from_directory
from werkzeug.utils import secure_filename

from desktop_settings import DesktopSettings
from portable_library import BUSY, DUPLICATE, UNAVAILABLE, FinderLibrary, key
from lecture_library import LectureLibrary, write_atomic
from output_naming import transcript_output_stem
from speaker_audio import ImportSpeakerAnalysis, detect_speaker_turns
from speaker_diarization import assign_speakers
from transcript_export import OUTPUT_MIME_TYPES, render_transcript
from transcript_timing import timed_cues
from transcript_review import find_text
from transcription_service import TranscriptionCancelled, TranscriptionService
from whisper_models import WHISPER_REPOS, WhisperDownloads

logger = logging.getLogger(__name__)
BASE_DIR = Path(__file__).resolve().parent
INTERFACE_TRANSLATIONS = json.loads((BASE_DIR / "static" / "i18n.it.json").read_text(encoding="utf-8"))
DATA_DIR = Path(os.getenv("TRANSCRIBER_DATA_DIR", BASE_DIR / "data")).resolve()
UPLOAD_DIR = Path(os.getenv("TRANSCRIBER_UPLOAD_DIR", DATA_DIR / "uploads")).resolve()
OUTPUT_DIR, PROCESSED_DIR = DATA_DIR / "transcriptions", DATA_DIR / "processed_audio"
DESKTOP_TOKEN = os.getenv("TRANSCRIBER_DESKTOP_TOKEN")
DESKTOP_EXECUTABLE = os.getenv("TRANSCRIBER_DESKTOP_EXECUTABLE")
BETA_CHANNEL = os.getenv("TRANSCRIBO_CHANNEL") == "beta"
SPEAKER_DETECTION_SUPPORTED = os.getenv("TRANSCRIBO_CAN_DIARIZE") == "1"
ARCHIVE_FOLDER = "Transcribo Beta" if BETA_CHANNEL else "Transcribo"
for directory in (UPLOAD_DIR, PROCESSED_DIR, DATA_DIR if DESKTOP_TOKEN else OUTPUT_DIR):
    directory.mkdir(parents=True, exist_ok=True)
ALLOWED_EXTENSIONS = {".mp3", ".m4a", ".wav", ".aac", ".flac", ".ogg", ".mp4", ".mov"}
MAX_PREPROCESSING_WORKERS = 4
DEFAULT_LANGUAGE = "en"
LANGUAGE_OPTIONS = {
    "en": "English", "it": "Italian", "fr": "French", "de": "German",
    "es": "Spanish", "pt": "Portuguese", "auto": "Auto detect",
}


def model_label(model: str) -> str:
    return model if model == "Nemotron" else f"Whisper {model}"


desktop_settings = DesktopSettings(DATA_DIR / "settings.json", set(LANGUAGE_OPTIONS), ARCHIVE_FOLDER) if DESKTOP_TOKEN else None
library = FinderLibrary(DATA_DIR / "lectures", desktop_settings) if DESKTOP_TOKEN else None


def transcript_part_heading() -> str:
    key = "Part {number}"
    if desktop_settings and desktop_settings.snapshot()["interface_language"] == "it":
        return INTERFACE_TRANSLATIONS[key]
    return key


def refresh_finder(entry_id: str, parent: Path | None) -> None:
    if not library:
        return
    try:
        library.publish_to_finder(entry_id, parent, part_heading=transcript_part_heading())
    except (OSError, ValueError) as error:
        if isinstance(library, FinderLibrary):
            library.warn((library.entry(entry_id) or {}).get("title", ""), str(error) if isinstance(error, ValueError) else UNAVAILABLE, entry_id)
        logger.exception("Could not save Finder files for lecture %s", entry_id)


def describe_media(file: Path, name: str) -> tuple[str, str]:
    extension = Path(name).suffix.lower()
    if extension in {".mp4", ".mov"}:
        try:
            output = subprocess.check_output(
                ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type:stream_disposition=attached_pic", "-of", "json", str(file)],
                stderr=subprocess.DEVNULL, timeout=15,
            )
            streams = json.loads(output).get("streams", [])
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError("This video file could not be opened.") from error
        if not any(item.get("codec_type") == "audio" for item in streams):
            raise ValueError("This video has no audio track to transcribe.")
        if any(item.get("codec_type") == "video" and not item.get("disposition", {}).get("attached_pic") for item in streams):
            return "video", "video/mp4" if extension == ".mp4" else "video/quicktime"
        return "audio", "audio/mp4"
    return "audio", mimetypes.guess_type(name)[0] or "application/octet-stream"


@dataclass
class Job:
    id: str
    group_id: str
    source_name: str
    source_path: str
    model: str
    language: str
    use_preprocessing: bool
    preprocessing_mode: str
    keep_processed_audio: bool
    merge_requested: bool
    merge_name: str
    compute_device: str
    preprocessing_sample_rate: str = "source"
    status: str = "queued"
    phase: str = "waiting"
    progress: float = 0.0
    preprocessing_progress: float = 0.0
    transcription_progress: float = 0.0
    transcript: str = ""
    output_file: str | None = None
    error: str | None = None
    device_fallback: bool = False
    remove_requested: bool = False
    created_at: float = field(default_factory=time.time)
    recording_id: str | None = None
    library_id: str | None = None
    recording_part: int = 0
    keep_media: bool = False
    media_kind: str = "audio"
    media_type: str = "audio/wav"
    cues: list[dict] = field(default_factory=list)
    distinguish_speakers: bool = False
    speakers: dict[str, str] = field(default_factory=dict)
    speaker_progress: int = 0
    speaker_failed: bool = False


class QueueManager:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.order: list[str] = []
        self.group_order: dict[str, list[str]] = {}
        self.group_outputs: dict[str, str] = {}
        self.group_library_ids: dict[str, str] = {}
        self.output_directories: dict[str, Path] = {}
        self.export_directories: dict[str, Path] = {}
        self.export_entries: dict[str, str] = {}
        self.cancel_events: dict[str, threading.Event] = {}
        self.pause_events: dict[str, threading.Event] = {}
        self.lock = threading.RLock()
        self.changed = threading.Condition(self.lock)
        self.service = TranscriptionService(PROCESSED_DIR)
        self.preprocessing_workers = 2
        self.prepared_audio: dict[str, Path] = {}
        self.native_job: Job | None = None
        self.native_result: tuple[str, str, list] | None = None
        self.pending_words: dict[str, list[dict]] = {}
        self.import_analyses: dict[str, tuple[ImportSpeakerAnalysis, int]] = {}
        self.speaker_jobs: dict[str, dict] = {}
        for slot in range(MAX_PREPROCESSING_WORKERS):
            threading.Thread(
                target=self._preprocessing_worker, args=(slot,), daemon=True,
                name=f"preprocessing-worker-{slot + 1}",
            ).start()
        threading.Thread(target=self._transcription_worker, daemon=True, name="transcription-worker").start()

    def add(self, jobs: list[Job], preprocessing_workers: int | None = None,
            output_directory: Path | None = None) -> None:
        with self.changed:
            if preprocessing_workers is not None:
                self.preprocessing_workers = max(1, min(MAX_PREPROCESSING_WORKERS, preprocessing_workers))
            if jobs:
                group_id = jobs[0].group_id
                self.group_order[group_id] = [job.id for job in jobs]
                if output_directory is not None:
                    self.output_directories[group_id] = output_directory
            for job in jobs:
                self.jobs[job.id] = job
                self.cancel_events[job.id] = threading.Event()
                self.pause_events[job.id] = threading.Event()
                self.order.append(job.id)
                if not job.use_preprocessing:
                    job.status = "ready"
                    job.phase = "ready"
                    job.preprocessing_progress = 100.0
                    self.prepared_audio[job.id] = Path(job.source_path)
            self.changed.notify_all()

    def cancel(self, job_id: str) -> bool:
        with self.changed:
            job = self.jobs.get(job_id)
            if not job:
                return False
            target_ids = list(self.group_order.get(job.group_id, [])) if job.merge_requested else [job_id]
            targets = [self.jobs[target_id] for target_id in target_ids if target_id in self.jobs]
            if not targets:
                return False
            for target in targets:
                if target.status in {"preprocessing", "transcribing", "pausing", "paused", "stopping"}:
                    self.cancel_events[target.id].set()
                    self.pause_events[target.id].clear()
                    target.remove_requested = True
                    target.status = "stopping"
                elif target.status in {"queued", "ready"}:
                    self.cancel_events[target.id].set()
                    audio = self.prepared_audio.pop(target.id, None)
                    if audio and target.use_preprocessing and not target.keep_processed_audio:
                        audio.unlink(missing_ok=True)
                    Path(target.source_path).unlink(missing_ok=True)
                    self._remove_job(target, finish_group=False)
                else:
                    Path(target.source_path).unlink(missing_ok=True)
                    self._remove_job(target, finish_group=False)
            self.changed.notify_all()
            return True

    def stop(self, job_id: str) -> bool:
        with self.changed:
            job = self.jobs.get(job_id)
            if not job or job.status not in {"preprocessing", "transcribing", "pausing", "paused"}:
                return False
            self.cancel_events[job_id].set()
            self.pause_events[job_id].clear()
            job.status = "stopping"
            self.changed.notify_all()
            return True

    def pause(self, job_id: str) -> bool:
        with self.changed:
            job = self.jobs.get(job_id)
            if not job or job.status not in {"preprocessing", "transcribing"}:
                return False
            self.pause_events[job_id].set()
            job.status = "pausing"
            self.changed.notify_all()
            return True

    def resume(self, job_id: str) -> bool:
        with self.changed:
            job = self.jobs.get(job_id)
            if not job or job.status not in {"pausing", "paused"}:
                return False
            self.pause_events[job_id].clear()
            job.status = "preprocessing" if job.phase == "preprocessing" else "transcribing"
            self.changed.notify_all()
            return True

    def _remove_job(self, job: Job, *, finish_group: bool = True) -> None:
        group_id = job.group_id
        self.jobs.pop(job.id, None)
        self.pending_words.pop(job.id, None)
        self.import_analyses.pop(job.id, None)
        self.cancel_events.pop(job.id, None)
        self.pause_events.pop(job.id, None)
        if job.id in self.order:
            self.order.remove(job.id)
        group_jobs = self.group_order.get(group_id, [])
        if job.id in group_jobs:
            group_jobs.remove(job.id)
        if not group_jobs:
            self.group_order.pop(group_id, None)
            self.output_directories.pop(group_id, None)
        elif finish_group:
            self._finish_group_if_ready(group_id)

    def reorder(self, requested_order: list[str]) -> bool:
        with self.changed:
            queued_ids = [job_id for job_id in self.order if self.jobs[job_id].status == "queued"]
            if len(requested_order) != len(queued_ids) or set(requested_order) != set(queued_ids):
                return False
            queued_positions = [index for index, job_id in enumerate(self.order) if self.jobs[job_id].status == "queued"]
            for index, job_id in zip(queued_positions, requested_order):
                self.order[index] = job_id
            positions = {job_id: index for index, job_id in enumerate(self.order)}
            for group_jobs in self.group_order.values():
                group_jobs.sort(key=lambda job_id: positions.get(job_id, len(positions)))
            self.changed.notify_all()
            return True

    def snapshot(self) -> dict[str, Any]:
        with self.lock:
            return {
                "jobs": [asdict(self.jobs[job_id]) for job_id in self.order],
                "merged_outputs": dict(self.group_outputs),
                "merged_library_ids": dict(self.group_library_ids),
                "preprocessing_workers": self.preprocessing_workers,
            }

    def _preprocessing_worker(self, slot: int) -> None:
        while True:
            with self.changed:
                job = self._wait_for_preprocessing_job(slot)
                job.status = "preprocessing"
                job.phase = "preprocessing"
                self.changed.notify_all()
            self._prepare(job.id)

    def _wait_for_preprocessing_job(self, slot: int) -> Job:
        while True:
            if slot < self.preprocessing_workers:
                candidate = next(
                    (self.jobs[job_id] for job_id in self.order if self.jobs[job_id].status == "queued"),
                    None,
                )
                if candidate:
                    return candidate
            self.changed.wait()

    def _prepare(self, job_id: str) -> None:
        with self.changed:
            job = self.jobs.get(job_id)
            if job is None:
                return

        def on_phase(phase: str, progress: float) -> None:
            with self.changed:
                job.preprocessing_progress = progress
                self.changed.notify_all()

        def on_pause_state(paused: bool) -> None:
            with self.changed:
                if job.status != "stopping":
                    job.status = "paused" if paused else "preprocessing"
                self.changed.notify_all()

        try:
            audio = self.service.prepare_audio(
                Path(job.source_path), preprocessing_mode=job.preprocessing_mode,
                preprocessing_sample_rate=job.preprocessing_sample_rate, on_phase=on_phase,
                should_cancel=self.cancel_events[job_id].is_set,
                should_pause=self.pause_events[job_id].is_set,
                on_pause_state=on_pause_state,
            )
            if self.cancel_events[job_id].is_set():
                if not job.keep_processed_audio:
                    audio.unlink(missing_ok=True)
                raise TranscriptionCancelled()
            with self.changed:
                self.prepared_audio[job_id] = audio
                job.preprocessing_progress = 100.0
                job.status = "ready"
                job.phase = "ready"
                self.changed.notify_all()
        except TranscriptionCancelled:
            with self.changed:
                if job.remove_requested:
                    self._remove_job(job, finish_group=False)
                else:
                    job.status = "cancelled"
                    job.phase = "cancelled"
                    job.error = None
                self.changed.notify_all()
            Path(job.source_path).unlink(missing_ok=True)
            self._finish_group_if_ready(job.group_id)
        except Exception as exc:
            with self.changed:
                job.error, job.status = str(exc), "failed"
                job.phase = "failed"
                self.changed.notify_all()
            Path(job.source_path).unlink(missing_ok=True)
            self._finish_group_if_ready(job.group_id)

    def _transcription_worker(self) -> None:
        while True:
            with self.changed:
                job = self._wait_for_ready_job()
                audio = self.prepared_audio.pop(job.id)
                job.status = "transcribing"
                job.phase = "transcription"
                self.changed.notify_all()
            self._transcribe(job.id, audio)

    def _wait_for_ready_job(self) -> Job:
        terminal = {"completed", "failed", "cancelled"}
        while True:
            first_pending = next(
                (self.jobs[job_id] for job_id in self.order if self.jobs[job_id].status not in terminal),
                None,
            )
            if first_pending and first_pending.status == "ready":
                return first_pending
            self.changed.wait()

    def _start_import_analysis(self, job: Job) -> ImportSpeakerAnalysis:
        # A merged document needs a single speaker timeline, including the parts
        # which have not yet reached the transcription worker.
        if job.id in self.import_analyses:
            return self.import_analyses[job.id][0]
        ids = self.group_order[job.group_id] if job.merge_requested else [job.id]
        media = {index: Path(self.jobs[key].source_path) for index, key in enumerate(ids)}

        def update():
            with self.changed:
                if job.id in self.import_analyses and not analysis.stopped.is_set():
                    self._update_import_speakers(job)
                    self.changed.notify_all()

        analysis = ImportSpeakerAnalysis(DESKTOP_EXECUTABLE, media, UPLOAD_DIR, update)
        for index, key in enumerate(ids):
            self.import_analyses[key] = (analysis, index)
        analysis.worker.start()
        return analysis

    def _update_import_speakers(self, job: Job, words: list[dict] | None = None) -> None:
        analysis, index = self.import_analyses[job.id]
        job.speaker_progress = analysis.progress
        if words is not None:
            self.pending_words[job.id] = timed_cues(job.transcript, words, group_words=False)
        timings = self.pending_words.get(job.id, [])
        if not timings or not analysis.turns or analysis.failed:
            return
        offset = analysis.offsets[index]
        if analysis.progress < 100:
            # Leave words beyond the analyzed audio unlabelled until the next update.
            through = max(turn["end"] for turn in analysis.turns) - offset
            timings = [cue for cue in timings if cue["end"] <= through]
        cues, labels = assign_speakers([timings], analysis.turns, [offset], texts=[job.transcript])
        job.cues, job.speakers = cues[0], labels

    def _transcribe(self, job_id: str, audio: Path) -> None:
        with self.changed:
            job = self.jobs.get(job_id)
            if job is None:
                return
        words = []
        analysis = None

        def on_update(text: str, progress: float) -> None:
            with self.changed:
                job.transcript = text
                if analysis:
                    self._update_import_speakers(job, words)
                job.progress = max(job.progress, min(99.0, progress))
                job.transcription_progress = max(job.transcription_progress, min(99.0, progress))
                self.changed.notify_all()

        def on_phase(phase: str, progress: float) -> None:
            with self.changed:
                job.phase = phase
                job.transcription_progress = progress
                job.progress = progress
                self.changed.notify_all()

        def on_pause_state(paused: bool) -> None:
            with self.changed:
                if job.status != "stopping":
                    job.status = "paused" if paused else "transcribing"
                self.changed.notify_all()

        try:
            if job.distinguish_speakers:
                with self.changed:
                    analysis = self._start_import_analysis(job)
            try:
                if job.model == "Nemotron":
                    final_text, words = self._transcribe_nemotron(job, audio)
                else:
                    final_text = self.service.transcribe_prepared(
                        audio, model=job.model, language=job.language, compute_device=job.compute_device,
                        on_update=on_update, on_phase=on_phase,
                        should_cancel=self.cancel_events[job_id].is_set,
                        should_pause=self.pause_events[job_id].is_set,
                        on_pause_state=on_pause_state,
                        on_words=words.extend if library else None,
                    )
            except RuntimeError as exc:
                if job.model == "Nemotron" or job.compute_device != "gpu" or not self.service.is_metal_gpu_error(exc):
                    raise
                with self.changed:
                    words.clear()
                    self.pending_words.pop(job.id, None)
                    job.cues, job.speakers = [], {}
                    job.compute_device = "cpu"
                    job.device_fallback = True
                    job.transcription_progress = 0.0
                    job.progress = 0.0
                    self.changed.notify_all()
                final_text = self.service.transcribe_prepared(
                    audio, model=job.model, language=job.language, compute_device="cpu",
                    on_update=on_update, on_phase=on_phase,
                    should_cancel=self.cancel_events[job_id].is_set,
                    should_pause=self.pause_events[job_id].is_set,
                    on_pause_state=on_pause_state,
                    on_words=words.extend if library else None,
                )
            if self.cancel_events[job_id].is_set():
                raise TranscriptionCancelled()
            cues = timed_cues(final_text, words)
            word_cues = timed_cues(final_text, words, group_words=False) if library and words else []
            if analysis:
                with self.changed:
                    job.transcript = final_text
                    self.pending_words[job.id] = word_cues
                    job.phase = "speakers"
                    self._update_import_speakers(job)
                    self.changed.notify_all()
                while analysis.worker.is_alive() or self.pause_events[job_id].is_set():
                    if self.cancel_events[job_id].wait(0.1):
                        raise TranscriptionCancelled()
                    paused = self.pause_events[job_id].is_set()
                    if paused != (job.status == "paused"):
                        on_pause_state(paused)
                if self.cancel_events[job_id].is_set():
                    raise TranscriptionCancelled()
                with self.changed:
                    self._update_import_speakers(job)
                    job.speaker_failed = analysis.failed or not word_cues or not job.speakers
                    if not job.speaker_failed:
                        cues = job.cues
                    else:
                        job.speakers = {}
            output_name = None
            if job.recording_id and library:
                entry = library.entry(job.recording_id)
                source = library.transcript(entry) or {"texts": [""], "title": entry["title"], "language": job.language}
                if source.get("merged"):
                    timings = library.cues(entry)
                    timings += [[] for _ in range(len(source["texts"]) - len(timings))]
                    exact_timings = library.word_cues(entry)
                    exact_timings += [[] for _ in range(len(source["texts"]) - len(exact_timings))]
                    source["texts"][job.recording_part] = final_text
                    timings[job.recording_part] = cues
                    exact_timings[job.recording_part] = word_cues
                    languages = source.get("part_languages", ["auto"] * len(source["texts"]))
                    languages[job.recording_part] = job.language
                    source["part_languages"] = languages
                    source["language"] = languages[0] if len(set(languages)) == 1 else "auto"
                else:
                    source.update(texts=[final_text], language=job.language)
                    timings = [cues]
                    exact_timings = [word_cues]
                library.save_document(job.recording_id, source, created_at=entry["created_at"],
                                      model=model_label(job.model), cues=timings, word_cues=exact_timings)
                refresh_finder(job.recording_id, desktop_settings.output_directory() if desktop_settings else None)
            elif not job.merge_requested:
                directory = self.output_directories.get(job.group_id, OUTPUT_DIR)
                organized = library is not None and job.group_id in self.output_directories
                output_name = self._unique_output_name(transcript_output_stem(
                    Path(job.source_name).stem,
                    job.language,
                    job.use_preprocessing,
                    job.preprocessing_mode,
                ), directory)
                source = self._transcript_source([final_text], title=Path(job.source_name).stem, language=job.language)
                if not organized:
                    self._save_transcript(directory, output_name, source)
                if library:
                    if job.keep_media:
                        self._archive_job_media(job, job.id, 0)
                    library.save_document(job.id, source, created_at=job.created_at, model=model_label(job.model),
                                          cues=[cues], word_cues=[word_cues],
                                          speaker_profile="Fast32" if job.distinguish_speakers else None)
                    if organized:
                        refresh_finder(job.id, directory)
            with self.changed:
                if library and not job.merge_requested:
                    job.library_id = job.recording_id or job.id
                if output_name and job.group_id in self.output_directories:
                    self.export_directories[output_name] = directory
                    if job.library_id:
                        self.export_entries[output_name] = job.library_id
                job.transcript, job.progress, job.output_file, job.status = final_text, 100.0, output_name, "completed"
                job.cues = cues
                if job.merge_requested and word_cues:
                    self.pending_words[job.id] = word_cues
                job.preprocessing_progress = 100.0
                job.transcription_progress = 100.0
                job.phase = "completed"
                self.changed.notify_all()
        except TranscriptionCancelled:
            with self.changed:
                if job.remove_requested:
                    self._remove_job(job, finish_group=False)
                else:
                    job.status = "cancelled"
                    job.phase = "cancelled"
                    job.error = None
                self.changed.notify_all()
        except Exception as exc:
            if library and job.keep_media and not job.merge_requested:
                with suppress(OSError):
                    library.discard_unpublished_media(job.id)
            with self.changed:
                job.error, job.status = str(exc), "failed"
                job.phase = "failed"
                self.changed.notify_all()
        finally:
            if analysis and analysis.worker.is_alive():
                analysis.stop()
            with self.changed:
                self.import_analyses.pop(job.id, None)
                if not job.merge_requested or job.status != "completed":
                    self.pending_words.pop(job.id, None)
            if job.use_preprocessing and not job.keep_processed_audio:
                audio.unlink(missing_ok=True)
            if not (job.merge_requested and job.keep_media and job.status == "completed"):
                Path(job.source_path).unlink(missing_ok=True)
            self._finish_group_if_ready(job.group_id)
            with self.changed:
                self.changed.notify_all()

    def _archive_job_media(self, job: Job, entry_id: str, part: int) -> None:
        library.archive_media(entry_id, part, Path(job.source_path), job.source_name, job.media_kind, job.media_type)

    def _transcribe_nemotron(self, job: Job, audio: Path) -> tuple[str, list]:
        destination = UPLOAD_DIR / f"{job.id}.nemotron.wav"
        cancelled = self.cancel_events[job.id].is_set
        try:
            self.service.prepare_nemotron_input(audio, destination, cancelled)
            with self.changed:
                self.native_job = job
                self.changed.notify_all()
                try:
                    self.changed.wait_for(lambda: self.native_result is not None or cancelled())
                    if cancelled():
                        raise TranscriptionCancelled()
                    result, text, words = self.native_result
                    if result == "failed":
                        raise RuntimeError(text)
                    return text, words
                finally:
                    self.native_job = None
                    self.native_result = None
                    self.changed.notify_all()
        finally:
            destination.unlink(missing_ok=True)

    def _finish_group_if_ready(self, group_id: str) -> None:
        with self.changed:
            if group_id in self.group_outputs:
                return
            jobs = [self.jobs[job_id] for job_id in self.group_order.get(group_id, [])]
            if not jobs or not all(job.status in {"completed", "failed", "cancelled"} for job in jobs):
                return
            if not jobs[0].merge_requested:
                return
            if any(job.status != "completed" for job in jobs):
                for job in jobs:
                    self.pending_words.pop(job.id, None)
                    if job.status == "completed":
                        Path(job.source_path).unlink(missing_ok=True)
                return
            first_job = jobs[0]
            directory = self.output_directories.get(group_id, OUTPUT_DIR)
            organized = library is not None and group_id in self.output_directories
            part_languages = [job.language.lower() for job in jobs]
            mixed = len(set(part_languages)) > 1
            filename = self._unique_output_name(transcript_output_stem(
                self._merged_output_stem(first_job.merge_name),
                "mixed" if mixed else part_languages[0],
                first_job.use_preprocessing,
                first_job.preprocessing_mode,
            ), directory, preserve_name=True)
            try:
                source = self._transcript_source(
                    [job.transcript for job in jobs], merged=True,
                    title=first_job.merge_name.strip() if isinstance(library, FinderLibrary) else self._merged_output_stem(first_job.merge_name),
                    language="auto" if mixed else part_languages[0], part_languages=part_languages,
                )
                if not organized:
                    self._save_transcript(directory, filename, source)
                if library:
                    for part, job in enumerate(jobs):
                        if job.keep_media:
                            self._archive_job_media(job, group_id, part)
                    library.save_document(group_id, source, created_at=first_job.created_at,
                                          model=model_label(first_job.model), cues=[job.cues for job in jobs],
                                          word_cues=[self.pending_words.get(job.id, []) for job in jobs],
                                          speaker_profile="Fast32" if first_job.distinguish_speakers else None)
                    self.group_library_ids[group_id] = group_id
                    if organized:
                        self.export_entries[filename] = group_id
            except OSError as exc:
                if library:
                    with suppress(OSError):
                        library.discard_unpublished_media(group_id)
                first_job.error, first_job.status, first_job.phase = str(exc), "failed", "failed"
                self.changed.notify_all()
                return
            finally:
                for job in jobs:
                    self.pending_words.pop(job.id, None)
                    Path(job.source_path).unlink(missing_ok=True)
            if group_id in self.output_directories:
                self.export_directories[filename] = directory
            self.group_outputs[group_id] = filename
            self.changed.notify_all()
        if organized:
            refresh_finder(group_id, directory)

    @staticmethod
    def _merged_output_stem(requested_name: str) -> str:
        # Keep the user-facing name (including spaces) while preventing it from
        # escaping the output directory or producing an invalid download name.
        stem = re.sub(r"(?:\.(?:txt|md|html))+$", "", (requested_name or "").strip(), flags=re.IGNORECASE)
        stem = re.sub(r'[\\/\x00-\x1f\x7f<>:"|?*]', "_", stem).strip(" .")
        return stem[:80].rstrip(" .") or "merged_lectures"

    @staticmethod
    def _transcript_source(texts: list[str], *, merged: bool = False, title: str = "Transcript",
                           language: str = "auto", part_languages: list[str] | None = None) -> dict:
        source = {"texts": texts, "merged": merged, "title": title, "language": language}
        if part_languages is not None:
            source["part_languages"] = part_languages
        return source

    @staticmethod
    def _save_transcript(directory: Path, filename: str, source: dict) -> None:
        # Keep structured parts on disk so later exports never need the audio or queue.
        sources = directory / ".sources"
        sources.mkdir(exist_ok=True)
        source_file = sources / f"{filename}.json"
        QueueManager._write_output(source_file, json.dumps(source, ensure_ascii=False))
        try:
            QueueManager._write_output(directory / filename, render_transcript(**source, part_heading=transcript_part_heading()))
        except OSError:
            source_file.unlink(missing_ok=True)
            raise

    _write_output = staticmethod(write_atomic)

    def _unique_output_name(self, stem: str, directory: Path | None = None, *, preserve_name: bool = False) -> str:
        directory = directory or OUTPUT_DIR
        safe = stem.strip("._") if preserve_name else secure_filename(stem).strip("._")
        safe = safe or "transcript"
        candidate, counter = f"{safe}.txt", 2
        while (candidate in self.export_directories or (directory / candidate).exists()
               or (directory / ".sources" / f"{candidate}.json").exists()):
            candidate, counter = f"{safe}_{counter}.txt", counter + 1
        return candidate


app = Flask(__name__)
manager = QueueManager()
whisper_downloads = WhisperDownloads()

if DESKTOP_TOKEN:
    app.config["TRUSTED_HOSTS"] = ["127.0.0.1"]


@app.before_request
def authorize_desktop_request():
    if not DESKTOP_TOKEN:
        return None
    if request.method not in {"GET", "HEAD"} and request.headers.get("Origin") != request.host_url.rstrip("/"):
        return jsonify({"error": "Invalid desktop request origin."}), 403
    token = request.cookies.get("transcribo_session", "")
    if request.endpoint in {"native_nemotron_job", "native_nemotron_update"}:
        token = request.headers.get("X-Transcribo-Token", "")
    elif request.endpoint == "index":
        token = request.headers.get("X-Transcribo-Token") or token
    if not secrets.compare_digest(token.encode(), DESKTOP_TOKEN.encode()):
        return jsonify({"error": "Invalid desktop session."}), 403
    if (isinstance(library, FinderLibrary) and library.progress["running"]
            and request.method not in {"GET", "HEAD"} and request.endpoint != "archive_status"
            and (request.path.startswith("/api/library") or request.endpoint == "create_jobs")):
        return jsonify({"error": BUSY}), 423
    return None


@app.get("/")
def index():
    preferences = desktop_settings.snapshot() if desktop_settings else None
    rendered = render_template(
        "index.html", language_options=LANGUAGE_OPTIONS, preferences=preferences,
        default_language=preferences["language"] if preferences else DEFAULT_LANGUAGE,
        translations=INTERFACE_TRANSLATIONS,
        auto_scan=not isinstance(library, FinderLibrary) or library.auto_scan(),
        file_speakers=bool(library and DESKTOP_EXECUTABLE and SPEAKER_DETECTION_SUPPORTED),
    )
    if not DESKTOP_TOKEN:
        return rendered
    response = app.make_response(rendered)
    response.set_cookie("transcribo_session", DESKTOP_TOKEN, httponly=True, samesite="Strict")
    response.headers["Cache-Control"] = "no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


@app.route("/api/desktop/settings", methods=["GET", "PATCH"])
def preferences():
    if not desktop_settings:
        return jsonify({"error": "Desktop settings are unavailable."}), 404
    if request.method == "GET":
        return jsonify(desktop_settings.snapshot())
    try:
        changes = request.get_json(silent=True)
        if isinstance(library, FinderLibrary) and isinstance(changes, dict) and "output_folder" in changes:
            if library.root and changes["output_folder"] != str(library.root):
                return jsonify({"error": "Choose a folder in Archive settings."}), 409
            if library.root:
                changes.pop("output_folder")
            saved = desktop_settings.update(changes)
            library.root = library.current_root()
            return jsonify(saved)
        return jsonify(desktop_settings.update(changes))
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400
    except OSError:
        return jsonify({"error": "Transcribo could not save your settings."}), 500


@app.route("/api/desktop/models", methods=["GET", "POST"])
def desktop_models():
    if not desktop_settings:
        return "", 404
    if request.method == "POST":
        payload = request.get_json(silent=True)
        model = payload.get("model") if isinstance(payload, dict) else None
        if not isinstance(model, str) or model not in WHISPER_REPOS:
            return jsonify({"error": "Select a supported transcription model."}), 400
        whisper_downloads.start(model)
    return jsonify(whisper_downloads.snapshot())


def check_library_title(title, uid=None):
    if not isinstance(library, FinderLibrary):
        return
    library.check_title(title, uid)
    if any(job.merge_requested and key(job.merge_name) == key(title) and job.group_id != uid
           and job.status not in {"completed", "failed", "cancelled"} for job in manager.jobs.values()):
        raise ValueError(DUPLICATE)


@app.post("/api/archive/title")
def archive_title():
    if not isinstance(library, FinderLibrary):
        return "", 404
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid settings."}), 400
    try:
        with manager.changed:
            check_library_title(payload.get("title"), payload.get("id"))
        return jsonify({"ok": True})
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


def synchronize_archive(action, payload):
    try:
        if action in ("open", "transfer"):
            library.switch(payload.get("path"), transfer=action == "transfer")
        else:
            if action == "keep":
                library.resolve(payload.get("id", ""), action)
            library.scan()
        library.progress.update(checked=time.time(), error=None)
    except (ValueError, OSError) as exc:
        logger.warning("Cannot synchronize library: %s", exc)
        library.progress["error"] = str(exc) if isinstance(exc, ValueError) else UNAVAILABLE
    except Exception:
        logger.exception("Cannot synchronize library")
        library.progress["error"] = UNAVAILABLE
    finally:
        library.progress["running"] = False


@app.route("/api/archive", methods=["GET", "POST"])
def archive_status():
    if not isinstance(library, FinderLibrary):
        return "", 404
    if request.method == "POST":
        payload = request.get_json(silent=True)
        if isinstance(payload, dict) and type(payload.get("automatic")) is bool:
            try:
                return jsonify({"automatic": library.auto_scan(payload["automatic"])})
            except OSError:
                return jsonify({"error": "Transcribo could not save your settings."}), 500
        if not isinstance(payload, dict) or payload.get("action") not in ("open", "transfer", "scan", "keep"):
            return jsonify({"error": "Invalid settings."}), 400
        action = payload["action"]
        with manager.changed:
            if (library.progress["running"]
                    or any(j.status not in {"completed", "failed", "cancelled"} for j in manager.jobs.values())
                    or any(s.get("status") == "running" for s in manager.speaker_jobs.values())
                    or any(library_entry_busy(e) for e in library.entries())):
                return jsonify({"error": BUSY}), 409
            library.progress.update(running=True, action=action, done=0, total=0, error=None)
            threading.Thread(target=synchronize_archive, args=(action, payload), daemon=True).start()
    return jsonify({**library.progress, "issues": list(library.issues), "settings": desktop_settings.snapshot()})


@app.post("/api/jobs")
def create_jobs():
    files = request.files.getlist("files")
    if not files:
        return jsonify({"error": "Select at least one audio file."}), 400
    output_directory = None
    default_language = DEFAULT_LANGUAGE
    if desktop_settings:
        settings = desktop_settings.snapshot()
        if not settings["folder_available"]:
            return jsonify({"error": "Choose a writable transcripts folder in Settings."}), 409
        output_directory = Path(settings["output_folder"])
        default_language = settings["language"]
    model, language = request.form.get("model", "Large"), request.form.get("language", default_language)
    file_languages = [code.lower() for code in request.form.getlist("file_languages")]
    mode = request.form.get("preprocessing_mode", "light")
    use_preprocessing = request.form.get("use_preprocessing", "false") == "true"
    preprocessing_workers = None
    if use_preprocessing:
        try:
            preprocessing_workers = int(request.form.get("preprocessing_workers", "2"))
        except ValueError:
            return jsonify({"error": "Invalid preprocessing worker count."}), 400
    keep_processed = request.form.get("keep_processed_audio", "false") == "true"
    keep_media = bool(library and request.form.get("keep_media") == "true")
    distinguish_speakers = request.form.get("distinguish_speakers") == "true"
    if distinguish_speakers and not (library and DESKTOP_EXECUTABLE and SPEAKER_DETECTION_SUPPORTED):
        return jsonify({"error": SPEAKER_DETECTION_UNAVAILABLE}), 409
    merge_requested = request.form.get("merge_requested", "false") == "true"
    merge_name = request.form.get("merge_name", "merged_lectures")
    compute_device = request.form.get("compute_device", "gpu").lower()
    models = {"Turbo", "Large", "Nemotron"} if DESKTOP_TOKEN else {"Turbo", "Large"}
    if (model not in models or mode not in {"light", "balanced", "aggressive"}
            or compute_device not in {"gpu", "cpu"}
            or (preprocessing_workers is not None and preprocessing_workers not in range(1, 5))):
        return jsonify({"error": "Invalid configuration."}), 400
    if desktop_settings and settings["enabled_models"] is not None and model not in settings["enabled_models"]:
        return jsonify({"error": "Enable this model in Settings first."}), 409
    if not re.fullmatch(r"[a-zA-Z-]{2,12}|auto", language):
        return jsonify({"error": "Invalid language code."}), 400
    if file_languages and len(file_languages) != len(files):
        return jsonify({"error": "Provide one language for each audio file."}), 400
    if any(code not in LANGUAGE_OPTIONS for code in file_languages):
        return jsonify({"error": "Unsupported file language."}), 400
    invalid = [upload.filename or "audio" for upload in files if Path(upload.filename or "audio").suffix.lower() not in ALLOWED_EXTENSIONS]
    if invalid:
        return jsonify({"error": f"Unsupported format: {invalid[0]}"}), 400
    group_id, jobs = uuid.uuid4().hex, []
    languages = file_languages or [language] * len(files)
    if model == "Nemotron" and any(code not in LANGUAGE_OPTIONS for code in languages):
        return jsonify({"error": "Unsupported file language."}), 400
    stored = []
    try:
        for upload, file_language in zip(files, languages, strict=True):
            original = upload.filename or "audio"
            extension = Path(original).suffix.lower()
            job_id = uuid.uuid4().hex
            stored_path = UPLOAD_DIR / f"{job_id}{extension}"
            stored.append(stored_path)
            upload.save(stored_path)
            kind, media_type = describe_media(stored_path, original)
            jobs.append(Job(job_id, group_id, original, str(stored_path), model, file_language,
                            use_preprocessing, mode, keep_processed, merge_requested, merge_name,
                            "coreml" if model == "Nemotron" else compute_device,
                            keep_media=keep_media, media_kind=kind, media_type=media_type,
                            distinguish_speakers=distinguish_speakers))
    except (OSError, ValueError) as error:
        for path in stored:
            path.unlink(missing_ok=True)
        if isinstance(error, ValueError):
            return jsonify({"error": str(error)}), 400
        return jsonify({"error": "Could not save the selected media."}), 500
    with manager.changed:
        if isinstance(library, FinderLibrary):
            try:
                if library.progress["running"] or output_directory != library.root:
                    raise ValueError(BUSY)
                if merge_requested:
                    check_library_title(merge_name)
            except ValueError as exc:
                for path in stored:
                    path.unlink(missing_ok=True)
                return jsonify({"error": str(exc)}), 400
        manager.add(jobs, preprocessing_workers, output_directory)
    return jsonify({"group_id": group_id, "jobs": [asdict(job) for job in jobs]}), 201


@app.get("/api/native/nemotron")
def native_nemotron_job():
    if not DESKTOP_TOKEN:
        return "", 404
    with manager.changed:
        def pending():
            return (manager.native_job is not None and manager.native_result is None
                    and not manager.cancel_events[manager.native_job.id].is_set())

        if not manager.changed.wait_for(pending, timeout=20):
            return "", 204
        job = manager.native_job
        payload = {"id": job.id, "language": job.language}
        if job.distinguish_speakers:
            payload["distinguishSpeakers"] = True
        return jsonify(payload)


@app.post("/api/native/nemotron/<job_id>")
def native_nemotron_update(job_id: str):
    if not DESKTOP_TOKEN:
        return "", 404
    payload = request.get_json(silent=True)
    status = payload.get("status") if isinstance(payload, dict) else None
    text = payload.get("text", "") if isinstance(payload, dict) else ""
    percent = payload.get("percent", 0) if isinstance(payload, dict) else 0
    words = payload.get("words", []) if isinstance(payload, dict) else []
    if (status not in ("running", "completed", "failed") or not isinstance(text, str)
            or type(percent) is not int or not isinstance(words, list)):
        return "", 400
    with manager.changed:
        job = manager.native_job
        if not job or job.id != job_id or manager.cancel_events[job_id].is_set() or manager.native_result is not None:
            return jsonify({"action": "cancel"})
        if status != "running":
            manager.native_result = status, text, words
        else:
            paused = manager.pause_events[job_id].is_set()
            job.status = "paused" if paused else "transcribing"
            job.progress = job.transcription_progress = max(job.transcription_progress, min(99, percent))
            job.transcript = text
            if job.distinguish_speakers and words:
                manager._update_import_speakers(job, words)
        manager.changed.notify_all()
        return jsonify({"action": "pause" if status == "running" and paused else "continue"})


@app.delete("/api/jobs/<job_id>")
def cancel_job(job_id: str):
    if not manager.cancel(job_id):
        return jsonify({"error": "This item cannot be removed right now."}), 409
    return jsonify({"ok": True})


@app.post("/api/jobs/<job_id>/stop")
def stop_job(job_id: str):
    if not manager.stop(job_id):
        return jsonify({"error": "Only an active job can be stopped."}), 409
    return jsonify({"ok": True})


@app.post("/api/jobs/<job_id>/pause")
def pause_job(job_id: str):
    if not manager.pause(job_id):
        return jsonify({"error": "Only an active job can be paused."}), 409
    return jsonify({"ok": True})


@app.post("/api/jobs/<job_id>/resume")
def resume_job(job_id: str):
    if not manager.resume(job_id):
        return jsonify({"error": "Only a paused transcription can be resumed."}), 409
    return jsonify({"ok": True})


@app.patch("/api/queue")
def reorder_queue():
    payload = request.get_json(silent=True) or {}
    requested_order = payload.get("order")
    if not isinstance(requested_order, list) or not all(isinstance(item, str) for item in requested_order):
        return jsonify({"error": "Invalid queue order."}), 400
    if not manager.reorder(requested_order):
        return jsonify({"error": "The queue changed. Refresh and try again."}), 409
    return jsonify({"ok": True})


@app.get("/api/state")
def state():
    return jsonify(manager.snapshot())


@app.get("/api/events")
def events():
    def stream():
        last_payload = ""
        while True:
            payload = json.dumps(manager.snapshot(), ensure_ascii=False)
            if payload != last_payload:
                yield f"data: {payload}\n\n"
                last_payload = payload
            else:
                yield ": keep-alive\n\n"
            with manager.changed:
                manager.changed.wait(timeout=2)
    return Response(stream(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})


@app.get("/api/library")
def library_index():
    if not library:
        return jsonify({"error": "History is available in the macOS app."}), 404
    with manager.changed:
        return jsonify({"entries": library.entries()})


def library_entry_busy(entry: dict) -> bool:
    entry_id = entry["id"]
    return entry["status"] not in {"completed", "interrupted"} or any(
        entry_id in (job.id, job.recording_id, job.group_id)
        and job.status not in {"completed", "failed", "cancelled"}
        for job in manager.jobs.values()
    )


SPEAKER_DETECTION_UNAVAILABLE = "Speaker detection requires macOS 15 or later."
SPEAKER_MEDIA_REQUIRED = "Keep or link a recording with a timed transcript to distinguish speakers."
SPEAKER_ANALYSIS_BUSY = "Wait for speaker analysis to finish."
SPEAKER_DETECTION_FAILED = "Could not distinguish speakers. Try again."


def speaker_analysis_status(entry: dict, parts: list[dict] | None = None) -> dict:
    state = manager.speaker_jobs.get(entry["id"])
    if state is None:
        state = {"status": "completed", "progress": 100} if library.has_speaker_analysis(entry) else {"status": "idle"}
    issue = None
    if not DESKTOP_EXECUTABLE or not SPEAKER_DETECTION_SUPPORTED:
        issue = SPEAKER_DETECTION_UNAVAILABLE
    elif not entry["has_audio"] or not entry["has_transcript"] or (
        parts is not None and not any(item["part"] < len(parts) and parts[item["part"]]["cues"] for item in entry["media"])
    ):
        issue = SPEAKER_MEDIA_REQUIRED
    result = {**state, "available": issue is None}
    if profile := library.speaker_profile(entry):
        result["profile"] = profile
    if issue is not None:
        result.setdefault("error", issue)
    return result


def finalize_live_speakers(entry: dict) -> None:
    try:
        library.finalize_live_speakers(entry)
    except OSError:
        logger.exception("Could not save live speakers for %s", entry["id"])


def analyze_speakers(entry_id: str, parts: list[dict], word_cues: list[list[dict]], media: dict[int, Path]) -> None:
    def report(progress: int) -> None:
        with manager.changed:
            manager.speaker_jobs[entry_id]["progress"] = progress

    failure = None
    try:
        turns, offsets = detect_speaker_turns(DESKTOP_EXECUTABLE, media, len(parts), UPLOAD_DIR, on_progress=report)
        exact = [index < len(word_cues) and bool(word_cues[index]) for index in range(len(parts))]
        timings = [word_cues[index] if exact[index] and index in media else part["cues"] for index, part in enumerate(parts)]
        cues, labels = assign_speakers(
            timings, turns, offsets, approximate=[not timed for timed in exact],
            texts=[part["text"] for part in parts],
        )
        # A nonempty model response may still miss every spoken word. Keep
        # existing names and timings instead of saving an all-uncertain result.
        matched = any(cue.get("speaker") for index in media for cue in cues[index])
        if cues is timings or not matched:
            failure = "No speaker turns could be matched to the transcript."
        else:
            with manager.changed:
                entry = library.entry(entry_id)
                if entry:
                    library.save_speakers(entry, cues, labels, speaker_profile="Fast32")
                    if entry["finder_available"]:
                        refresh_finder(entry_id, None)
    except Exception:
        logger.exception("Could not analyze speakers for lecture %s", entry_id)
        failure = SPEAKER_DETECTION_FAILED
    finally:
        with manager.changed:
            if failure:
                manager.speaker_jobs[entry_id] = {"status": "failed", "error": failure}
            else:
                manager.speaker_jobs.pop(entry_id, None)
            manager.changed.notify_all()


@app.route("/api/library/<entry_id>/speakers", methods=["GET", "POST", "PATCH"])
def library_speakers(entry_id: str):
    if not library:
        return "", 404
    with manager.changed:
        entry = library.entry(entry_id)
        if not entry:
            return jsonify({"error": "Lecture not found."}), 404
        finalize_live_speakers(entry)
        state = speaker_analysis_status(entry)
        if request.method == "GET":
            return jsonify(state)
        if state["status"] == "running":
            if request.method == "POST":
                return jsonify(state), 202
            return jsonify({"error": SPEAKER_ANALYSIS_BUSY}), 409
        if library_entry_busy(entry):
            return jsonify({"error": "Wait for the recording or transcription to finish."}), 409
        if request.method == "PATCH":
            payload = request.get_json(silent=True)
            if not isinstance(payload, dict) or type(payload.get("speaker")) is not int:
                return jsonify({"error": "Invalid speaker name."}), 400
            try:
                labels = library.rename_speaker(entry, payload["speaker"], payload.get("name"))
            except ValueError as error:
                return jsonify({"error": str(error)}), 400
            except OSError:
                logger.exception("Could not rename speaker for lecture %s", entry_id)
                return jsonify({"error": "Could not save the speaker name."}), 500
            if entry["finder_available"]:
                refresh_finder(entry_id, None)
            return jsonify({"speakers": labels})
        if not state["available"]:
            return jsonify({"error": state["error"]}), 409
        if any(job["status"] == "running" for job in manager.speaker_jobs.values()):
            return jsonify({"error": "Another recording is being analyzed. Try again when it finishes."}), 409
        source = library.transcript(entry)
        parts = library.parts(entry, source) if source else []
        media = {}
        for item in library.media(entry_id):
            if item["part"] < len(parts):
                media.setdefault(item["part"], library.media_path(entry_id, item))
        if not any(parts[index]["cues"] for index in media):
            return jsonify({"error": SPEAKER_MEDIA_REQUIRED}), 409
        word_cues = library.word_cues(entry, normalized=True, source=source)
        manager.speaker_jobs[entry_id] = {"status": "running", "progress": 0}
        try:
            threading.Thread(target=analyze_speakers, args=(entry_id, parts, word_cues, media),
                             daemon=True, name="speaker-analysis").start()
        except RuntimeError:
            manager.speaker_jobs.pop(entry_id, None)
            logger.exception("Could not start speaker analysis")
            return jsonify({"error": SPEAKER_DETECTION_FAILED}), 500
        return jsonify({"status": "running", "available": True, "progress": 0}), 202


@app.get("/api/library/search")
@app.get("/api/library/<entry_id>/search")
def library_search(entry_id: str | None = None):
    if not library:
        return "", 404
    query = request.args.get("q", "").strip()
    if not query or len(query) > 160:
        return jsonify({"matches": [], "truncated": False})
    with manager.changed:
        entry = library.entry(entry_id) if entry_id else None
        if entry_id and not entry:
            return jsonify({"error": "Lecture not found."}), 404
        entries = [entry] if entry_id else library.entries()
    matches = []
    limit = 1000 if entry_id else 100
    for entry in entries:
        base = {"id": entry["id"], "title": entry["title"]}
        if not entry_id and next(find_text(entry["title"], query), None):
            matches.append({**base, "part": None, "time": None})
            if len(matches) > limit:
                return jsonify({"matches": matches[:limit], "truncated": True})
        try:
            source = library.transcript(entry)
            parts = library.parts(entry, source) if source else []
        except OSError:
            continue
        playable_parts = {item["part"] for item in entry["media"]}
        for index, part in enumerate(parts):
            text = part["text"]
            cues = iter(part["cues"])
            cue = next(cues, None)
            for start, end in find_text(text, query):
                while cue and cue["to"] <= start:
                    cue = next(cues, None)
                time = cue["start"] if cue and cue["from"] < end and index in playable_parts else None
                matches.append({
                    **base, "part": index, "from": start, "to": end, "time": time,
                    "before": ("…" if start > 37 else "") + text[max(0, start - 37):start],
                    "match": text[start:end], "after": text[end:end + 49] + ("…" if end + 49 < len(text) else ""),
                })
                if len(matches) > limit:
                    return jsonify({"matches": matches[:limit], "truncated": True})
    return jsonify({"matches": matches, "truncated": False})


@app.patch("/api/library/<entry_id>/transcript")
def edit_library_transcript(entry_id: str):
    if not library:
        return "", 404
    payload = request.get_json(silent=True)
    edited = payload.get("parts") if isinstance(payload, dict) else None
    if not isinstance(edited, list) or not edited:
        return jsonify({"error": "Invalid transcript changes."}), 400
    changes = {}
    for item in edited:
        if not isinstance(item, dict):
            return jsonify({"error": "Invalid transcript changes."}), 400
        part, revision, text = (item.get(key) for key in ("part", "revision", "text"))
        if (type(part) is not int or part in changes or not isinstance(revision, str)
                or not isinstance(text, str) or len(text) > 2_000_000 or re.search(r"[\x00\ud800-\udfff]", text)):
            return jsonify({"error": "Invalid transcript changes."}), 400
        changes[part] = (revision, text.replace("\r\n", "\n").replace("\r", "\n"))
    with manager.changed:
        entry = library.entry(entry_id)
        if not entry:
            return jsonify({"error": "Lecture not found."}), 404
        if manager.speaker_jobs.get(entry_id, {}).get("status") == "running":
            return jsonify({"error": SPEAKER_ANALYSIS_BUSY}), 409
        if library_entry_busy(entry):
            return jsonify({"error": "Wait for the recording or transcription to finish."}), 409
        try:
            if isinstance(library, FinderLibrary) and library.record(entry_id).get("directory"):
                folder = library.finder_directory(entry_id)
                if not folder:
                    raise ValueError(UNAVAILABLE)
                library.check_text(entry_id, folder, library.record(entry_id))
            if not library.edit_transcript(entry, [(part, *change) for part, change in changes.items()]):
                return jsonify({"error": "The transcript changed. Copy your edits before reopening it."}), 409
        except ValueError as error:
            return jsonify({"error": str(error)}), 400
        except OSError:
            return jsonify({"error": "Could not save the transcript."}), 500
        if entry["finder_available"]:
            refresh_finder(entry_id, None)
    return jsonify({"ok": True})


@app.route("/api/library/<entry_id>/bookmarks", methods=["POST", "PATCH"])
def library_bookmarks(entry_id: str):
    if not library:
        return "", 404
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid bookmark."}), 400
    with manager.changed:
        entry = library.entry(entry_id)
        if not entry:
            return jsonify({"error": "Lecture not found."}), 404
        bookmarks = library.bookmarks(entry_id)
        if request.method == "POST":
            seconds = payload.get("seconds")
            if (not entry["is_recording"] or entry["status"] not in {"recording", "paused"}
                    or type(seconds) not in (int, float) or not 0 <= seconds < 1e9):
                return jsonify({"error": "Invalid bookmark."}), 400
            if len(bookmarks) >= 500:
                return jsonify({"error": "This lecture already has 500 bookmarks."}), 409
            bookmarks.append({"id": uuid.uuid4().hex, "time": seconds, "title": ""})
        else:
            selected = next((item for item in bookmarks if item["id"] == payload.get("id")), None)
            title = payload.get("title")
            if not selected or not isinstance(title, str) or len(title) > 120 or any(ord(char) < 32 for char in title):
                return jsonify({"error": "Invalid bookmark."}), 400
            selected["title"] = title.strip()
        try:
            library.save_bookmarks(entry_id, bookmarks)
            if isinstance(library, FinderLibrary) and entry["finder_available"]:
                refresh_finder(entry_id, None)
        except OSError:
            return jsonify({"error": "Could not save the bookmark."}), 500
    return jsonify({"bookmarks": bookmarks})


@app.route("/api/library/<entry_id>", methods=["GET", "PATCH", "DELETE"])
def library_entry(entry_id: str):
    with manager.changed:
        return library_entry_locked(entry_id)


def library_entry_locked(entry_id: str):
    entry = library.entry(entry_id) if library else None
    if not entry:
        return jsonify({"error": "Lecture not found."}), 404
    if request.method == "DELETE":
        if manager.speaker_jobs.get(entry_id, {}).get("status") == "running":
            return jsonify({"error": SPEAKER_ANALYSIS_BUSY}), 409
        if library_entry_busy(entry):
            return jsonify({"error": "Wait for the recording or transcription to finish."}), 409
        if not DESKTOP_EXECUTABLE:
            return jsonify({"error": "Could not move this lecture to the Trash."}), 500
        with library.finder_lock:
            try:
                previous = library.record(entry_id) if isinstance(library, FinderLibrary) else None
                subprocess.run([DESKTOP_EXECUTABLE, "--trash-history-entry", entry_id], check=True)
                if previous:
                    library.forget(entry_id, previous)
            except (OSError, subprocess.SubprocessError):
                logger.exception("Could not move history entry %s to Trash", entry_id)
                return jsonify({"error": "Could not move this lecture to the Trash."}), 500
        for job in manager.jobs.values():
            if job.library_id == entry_id:
                job.library_id = None
                job.keep_media = False
            if job.recording_id == entry_id:
                job.recording_id = None
        for group, saved in list(manager.group_library_ids.items()):
            if saved == entry_id:
                del manager.group_library_ids[group]
                for job in manager.jobs.values():
                    if job.group_id == group:
                        job.keep_media = False
        for name, saved in list(manager.export_entries.items()):
            if saved == entry_id:
                del manager.export_entries[name]
        manager.speaker_jobs.pop(entry_id, None)
        manager.changed.notify_all()
        return jsonify({"ok": True})
    if request.method == "PATCH":
        payload = request.get_json(silent=True)
        try:
            title = payload.get("title") if isinstance(payload, dict) else None
            check_library_title(title, entry_id)
            entry = library.rename(entry_id, title)
        except OSError:
            return jsonify({"error": UNAVAILABLE}), 409
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if entry["finder_available"] and not isinstance(library, FinderLibrary):
            refresh_finder(entry_id, None)
    finalize_live_speakers(entry)
    source = library.transcript(entry)
    if source:
        entry["transcript"] = render_transcript(**source, part_heading=transcript_part_heading())
        entry["merged"] = source.get("merged", False)
        entry["parts"] = library.parts(entry, source)
        for part in entry["parts"]:
            part["revision"] = library.review_revision(part)
    entry["speakers"] = library.speaker_labels(entry)
    entry["speaker_analysis"] = speaker_analysis_status(entry, entry.get("parts"))
    entry["bookmarks"] = library.bookmarks(entry_id)
    return jsonify(entry)


@app.get("/api/library/<entry_id>/audio")
def library_audio(entry_id: str):
    return library_media(entry_id, 0)


@app.route("/api/library/<entry_id>/finder", methods=["GET", "POST"])
def library_finder(entry_id: str):
    entry = library.entry(entry_id) if library else None
    if not entry:
        return jsonify({"error": "Lecture not found."}), 404
    if request.method == "GET":
        path = library.finder_directory(entry_id)
        if path is None:
            return jsonify({"error": "The folder is unavailable. Organize this lecture again."}), 404
    else:
        parent = desktop_settings.output_directory() if desktop_settings else None
        finalize_live_speakers(entry)
        try:
            path = library.publish_to_finder(entry_id, parent, part_heading=transcript_part_heading())
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 409
        except OSError:
            return jsonify({"error": "Could not save this lecture in Finder."}), 500
        if path is None:
            if parent is None:
                return jsonify({"error": "Choose a writable transcripts folder in Settings."}), 409
            return jsonify({"error": "This lecture has no files to organize."}), 409
    return jsonify({"path": str(path)})


@app.route("/api/library/<entry_id>/media/<int:part>", methods=["GET", "POST"])
def library_media(entry_id: str, part: int):
    entry = library.entry(entry_id) if library else None
    if not entry:
        return jsonify({"error": "Recording not found."}), 404
    with manager.changed:
        item = next((item for item in library.media(entry_id) if item["part"] == part), None)
        if request.method == "POST":
            entry = library.entry(entry_id)
            if not entry:
                return jsonify({"error": "Recording not found."}), 404
            if manager.speaker_jobs.get(entry_id, {}).get("status") == "running":
                return jsonify({"error": SPEAKER_ANALYSIS_BUSY}), 409
            document = library.transcript(entry)
            if item or not document or part >= len(document["texts"]):
                return jsonify({"error": "This media cannot be linked to the transcript."}), 409
            upload = request.files.get("file")
            suffix = Path(upload.filename or "").suffix.lower() if upload else ""
            if suffix not in ALLOWED_EXTENSIONS:
                return jsonify({"error": "Select an audio or video file."}), 400
            temporary = UPLOAD_DIR / (uuid.uuid4().hex + suffix)
            try:
                upload.save(temporary)
                kind, media_type = describe_media(temporary, upload.filename)
                library.archive_media(entry_id, part, temporary, upload.filename, kind, media_type)
                if entry["finder_available"]:
                    refresh_finder(entry_id, None)
            except ValueError as error:
                return jsonify({"error": str(error)}), 400
            except OSError:
                return jsonify({"error": "Could not save the selected media."}), 500
            finally:
                temporary.unlink(missing_ok=True)
            return jsonify({"ok": True}), 201
    if not item:
        return jsonify({"error": "Recording not found."}), 404
    path = library.media_path(entry_id, item)
    stem = library.download_stem(entry["title"] if not part else Path(item["name"]).stem)
    return send_file(
        path, mimetype=item["type"], conditional=True,
        as_attachment=request.args.get("download") == "1",
        download_name=f"{stem}{path.suffix}",
    )


@app.get("/api/jobs/<job_id>/media")
def queued_media(job_id: str):
    if not library:
        return "", 404
    with manager.changed:
        job = manager.jobs.get(job_id)
        if not job:
            return "", 404
        if job.recording_id:
            return library_media(job.recording_id, job.recording_part)
        path = Path(job.source_path)
        if path.is_file():
            return send_file(path, mimetype=job.media_type, conditional=True)
        if job.library_id:
            return library_media(job.library_id, 0)
        group_id = manager.group_library_ids.get(job.group_id)
        if group_id:
            return library_media(group_id, manager.group_order[job.group_id].index(job_id))
    return "", 404


@app.get("/api/library/<entry_id>/transcript")
def library_export(entry_id: str):
    output_format = request.args.get("format", "txt")
    if output_format not in OUTPUT_MIME_TYPES:
        return jsonify({"error": "Unsupported download format."}), 400
    entry = library.entry(entry_id) if library else None
    if entry:
        finalize_live_speakers(entry)
    source = library.transcript(entry) if entry else None
    if not source:
        return jsonify({"error": "Transcript not found."}), 404
    content = render_transcript(**library.export_source(entry, source),
                                output_format=output_format, part_heading=transcript_part_heading())
    return send_file(
        BytesIO(content.encode("utf-8")), as_attachment=True,
        download_name=f"{library.download_stem(entry['title'])}.{output_format}",
        mimetype=OUTPUT_MIME_TYPES[output_format],
    )


@app.post("/api/library/<entry_id>/transcribe")
def transcribe_recording(entry_id: str):
    entry = library.entry(entry_id) if library else None
    if not entry or not entry["has_audio"]:
        return jsonify({"error": "Recording not found."}), 404
    payload = request.get_json(silent=True) if request.is_json else {}
    if not isinstance(payload, dict):
        return jsonify({"error": "Invalid configuration."}), 400
    model = payload.get("model", "Large")
    if model not in ("Large", "Turbo", "Nemotron"):
        return jsonify({"error": "Select a supported transcription model."}), 400
    enabled_models = desktop_settings.snapshot()["enabled_models"] if desktop_settings else None
    if enabled_models is not None and model not in enabled_models:
        return jsonify({"error": "Enable this model in Settings first."}), 409
    part = payload.get("part", 0)
    language = payload.get("language", entry["language"])
    mode = payload.get("preprocessing_mode", "light")
    device = payload.get("compute_device", "gpu")
    if (type(part) is not int or part < 0 or not isinstance(language, str) or language not in LANGUAGE_OPTIONS
            or mode not in ("light", "balanced", "aggressive") or device not in ("gpu", "cpu")):
        return jsonify({"error": "Invalid configuration."}), 400
    with manager.changed:
        if manager.speaker_jobs.get(entry_id, {}).get("status") == "running":
            return jsonify({"error": SPEAKER_ANALYSIS_BUSY}), 409
        for job in manager.jobs.values():
            if job.recording_id == entry_id and job.status not in {"completed", "failed", "cancelled"}:
                return jsonify({"job": asdict(job)}), 200
        media = next((item for item in library.media(entry_id) if item["part"] == part), None)
        document = library.transcript(entry)
        if not media or (document and part >= len(document["texts"])):
            return jsonify({"error": "Recording not found."}), 404
        job_id = uuid.uuid4().hex
        source = library.media_path(entry_id, media)
        temporary = UPLOAD_DIR / f"{job_id}{source.suffix}"
        try:
            try:
                os.link(source, temporary)
            except OSError:
                shutil.copyfile(source, temporary)
        except OSError:
            temporary.unlink(missing_ok=True)
            return jsonify({"error": "Could not open the saved recording for transcription."}), 500
        job = Job(
            id=job_id, group_id=job_id, source_name=f"{entry['title']}{source.suffix}", source_path=str(temporary),
            model=model, language=language, use_preprocessing=payload.get("use_preprocessing") is True,
            preprocessing_mode=mode, keep_processed_audio=payload.get("keep_processed_audio") is True,
            merge_requested=False, merge_name="", compute_device="coreml" if model == "Nemotron" else device,
            recording_id=entry_id, recording_part=part, media_kind=media["kind"], media_type=media["type"],
        )
        manager.add([job])
        return jsonify({"job": asdict(job)}), 201


@app.post("/api/library/<entry_id>/nemotron-transcript")
def save_nemotron_transcript(entry_id: str):
    entry = library.entry(entry_id) if library else None
    if not entry or not entry["has_audio"]:
        return jsonify({"error": "Recording not found."}), 404
    payload = request.get_json(silent=True)
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(text, str) or not text.strip():
        return jsonify({"error": "Nemotron could not find speech in this recording."}), 400
    with manager.changed:
        entry = library.entry(entry_id)
        if not entry:
            return jsonify({"error": "Recording not found."}), 404
        if manager.speaker_jobs.get(entry_id, {}).get("status") == "running":
            return jsonify({"error": SPEAKER_ANALYSIS_BUSY}), 409
        if any(job.recording_id == entry_id and job.status not in {"completed", "failed", "cancelled"}
               for job in manager.jobs.values()):
            return jsonify({"error": "This recording is already being transcribed."}), 409
        try:
            words = payload.get("words")
            cues = timed_cues(text, words) if isinstance(words, list) else []
            exact = timed_cues(text, words, group_words=False) if cues else []
            library.save_document(entry_id, {"texts": [text], "title": entry["title"], "language": entry["language"]},
                                  created_at=entry["created_at"], model="Nemotron", cues=[cues], word_cues=[exact])
            refresh_finder(entry_id, desktop_settings.output_directory() if desktop_settings else None)
        except OSError:
            return jsonify({"error": "Could not save the transcript."}), 500
    return jsonify({"ok": True})


@app.get("/download/<path:filename>")
def download(filename: str):
    directory = OUTPUT_DIR
    if desktop_settings:
        with manager.lock:
            directory = manager.export_directories.get(filename)
            entry_id = manager.export_entries.get(filename)
        if entry_id:
            return library_export(entry_id)
        directory = directory or desktop_settings.output_directory()
        if directory is None:
            return jsonify({"error": "Transcript not found."}), 404
        previous = desktop_settings.legacy_output_directory
        if previous and Path(filename).name == filename and not (directory / filename).is_file() and (previous / filename).is_file():
            directory = previous
    output_format = request.args.get("format")
    if output_format is not None:
        if output_format not in OUTPUT_MIME_TYPES:
            return jsonify({"error": "Unsupported download format."}), 400
        if Path(filename).name != filename or "\\" in filename:
            return jsonify({"error": "Transcript not found."}), 404
        source_path = directory / ".sources" / f"{filename}.json"
        if source_path.is_file():
            source = json.loads(source_path.read_text(encoding="utf-8"))
            content = render_transcript(**source, output_format=output_format, part_heading=transcript_part_heading())
            return send_file(
                BytesIO(content.encode("utf-8")), as_attachment=True,
                download_name=f"{Path(filename).stem}.{output_format}",
                mimetype=OUTPUT_MIME_TYPES[output_format],
            )
        # Existing TXT files remain downloadable even if they predate export sources.
        if output_format != "txt" or Path(filename).suffix.lower() != ".txt":
            return jsonify({"error": "The export source for this transcript is unavailable."}), 404
    mimetype = OUTPUT_MIME_TYPES.get(Path(filename).suffix.lower().lstrip("."))
    return send_from_directory(directory, filename, as_attachment=True, mimetype=mimetype)


@app.get("/health")
def health():
    details = manager.service.health()
    return jsonify({"status": "ok" if details.get("native_mlx") else "degraded", **details})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "7860")), threaded=True)
