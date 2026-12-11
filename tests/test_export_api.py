import importlib
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


class ExportApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = tempfile.TemporaryDirectory()
        # No MLX/FFmpeg workers are needed to verify queueing and file exports.
        with patch.dict("os.environ", {"TRANSCRIBER_DATA_DIR": cls.data.name}), patch("threading.Thread.start"):
            cls.module = importlib.import_module("app")

    @classmethod
    def tearDownClass(cls):
        cls.data.cleanup()

    def setUp(self):
        self.files = tempfile.TemporaryDirectory()
        root = Path(self.files.name)
        self.uploads, self.outputs = root / "uploads", root / "outputs"
        self.uploads.mkdir()
        self.outputs.mkdir()
        with patch("threading.Thread.start"):
            self.manager = self.module.QueueManager()
        self.manager.service = Mock()
        self.manager.service.transcribe_prepared.return_value = "È una lezione <1> & 2."
        for name, value in (("manager", self.manager), ("UPLOAD_DIR", self.uploads), ("OUTPUT_DIR", self.outputs)):
            p = patch.object(self.module, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.files.cleanup)
        self.client = self.module.app.test_client()

    def create(self, *, merged=False):
        data = {"files": [(io.BytesIO(b"audio"), "Lezione.m4a")],
                "merge_requested": str(merged).lower(), "merge_name": "Lezioni unite.HTML"}
        if merged:
            data["files"].append((io.BytesIO(b"audio"), "Seconda.m4a"))
        return self.client.post("/api/jobs", data=data)

    def test_desktop_folder_is_selected_at_queue_time_and_exports_survive_a_change(self):
        settings_path = self.outputs.parent / "settings.json"
        desktop = self.module.DesktopSettings(settings_path, set(self.module.LANGUAGE_OPTIONS))
        token = "test-desktop-token"
        with patch.object(self.module, "desktop_settings", desktop), patch.object(self.module, "DESKTOP_TOKEN", token):
            self.assertEqual(self.client.get("/api/state").status_code, 403)
            self.assertEqual(self.client.get("/", headers={"X-Transcribo-Token": token}).status_code, 200)
            self.assertEqual(self.client.get("/api/state").status_code, 200)
            self.assertEqual(self.client.patch("/api/desktop/settings", json={"theme": "dark"},
                                              headers={"Origin": "http://untrusted.example"}).status_code, 403)
            origin = {"Origin": "http://localhost"}

            def create_desktop_job():
                return self.client.post("/api/jobs", headers=origin, data={
                    "files": (io.BytesIO(b"audio"), "Lezione.m4a"),
                    "preprocessing_sample_rate": "16000",
                })

            self.assertEqual(create_desktop_job().status_code, 409)
            with self.assertRaises(ValueError):
                desktop.update({"output_folder": str(self.outputs / "missing")})
            saved = self.client.patch("/api/desktop/settings", headers=origin, json={
                "output_folder": str(self.outputs), "language": "it", "theme": "dark", "interface_language": "it",
            })
            self.assertEqual(saved.status_code, 200)
            page = self.client.get("/").get_data(as_text=True)
            self.assertIn('<html lang="it">', page)
            self.assertIn('>Come usare Transcribo<', page)
            first = self.manager.jobs[create_desktop_job().json["jobs"][0]["id"]]
            self.assertEqual(first.language, "it")
            self.assertEqual(first.preprocessing_sample_rate, "source")
            new_folder = self.outputs.with_name("new folder")
            new_folder.mkdir()
            desktop.update({"output_folder": str(new_folder)})
            second = self.manager.jobs[create_desktop_job().json["jobs"][0]["id"]]
            for job in (first, second):
                self.finish(job)
            self.assertNotEqual(first.output_file, second.output_file)
            self.assertTrue((self.outputs / "Transcribo" / first.output_file).is_file())
            self.assertTrue((new_folder / "Transcribo" / second.output_file).is_file())
            result = self.client.get(f"/download/{first.output_file}?format=html")
            self.assertIn(b"&lt;1&gt;", result.data)
            reloaded = self.module.DesktopSettings(settings_path, set(self.module.LANGUAGE_OPTIONS))
            self.assertEqual(reloaded.snapshot(), {
                "output_folder": str(new_folder.resolve() / "Transcribo"), "language": "it",
                "theme": "dark", "interface_language": "it", "folder_available": True, "setup_complete": False,
                "enabled_models": None,
            })

    def test_beta_archive_and_model_selection_are_saved_separately(self):
        languages = set(self.module.LANGUAGE_OPTIONS)
        stable_path = self.outputs.parent / "stable.json"
        beta_path = self.outputs.parent / "beta.json"
        stable = self.module.DesktopSettings(stable_path, languages)
        beta = self.module.DesktopSettings(beta_path, languages, "Transcribo Beta")
        stable.update({"output_folder": str(self.outputs), "setup_complete": True})
        self.assertFalse(beta.snapshot()["setup_complete"])
        beta.update({"output_folder": str(self.outputs), "setup_complete": True, "enabled_models": ["Turbo"]})
        reloaded = self.module.DesktopSettings(beta_path, languages, "Transcribo Beta")
        self.assertEqual(reloaded.output_directory(), self.outputs.resolve() / "Transcribo Beta")
        self.assertEqual(reloaded.snapshot()["enabled_models"], ["Turbo"])
        self.assertEqual(stable.output_directory(), self.outputs.resolve() / "Transcribo")
        self.assertIsNone(stable.snapshot()["enabled_models"])
        with self.assertRaises(ValueError):
            beta.update({"enabled_models": ["Turbo", "Turbo"]})

    def test_history_trash_moves_a_whole_entry_and_preserves_finder_copies(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        entry_id = "a" * 32
        source = {"texts": ["First part", "Second part"], "title": "Merged", "language": "en", "merged": True}
        library.save_document(entry_id, source, created_at=1, model="Nemotron")
        original = self.outputs.parent / "sample.mp3"
        original.write_bytes(b"mp3")
        library.archive_media(entry_id, 0, original, "sample.mp3", "audio", "audio/mpeg")
        video = self.outputs.parent / "sample.mp4"
        video.write_bytes(b"mp4")
        library.archive_media(entry_id, 1, video, "sample.mp4", "video", "video/mp4")
        finder = library.publish_to_finder(entry_id, self.outputs, part_heading="Part")
        capture_id = "b" * 32
        capture = library.directory / capture_id
        capture.mkdir()
        (capture / "capture.json").write_text(json.dumps({"title": "Active", "created_at": 2, "status": "recording"}))
        trashed = self.outputs.parent / "trashed"

        def trash(command, *, check):
            self.assertEqual(command, ["/app/Transcribo", "--trash-history-entry", entry_id])
            self.assertTrue(check)
            (library.directory / entry_id).rename(trashed)

        with (
            patch.object(self.module, "library", library),
            patch.object(self.module, "DESKTOP_EXECUTABLE", "/app/Transcribo"),
            patch.object(self.module.subprocess, "run", side_effect=trash) as helper,
        ):
            self.assertEqual(self.client.delete(f"/api/library/{capture_id}").status_code, 409)
            helper.assert_not_called()
            self.assertEqual(self.client.delete(f"/api/library/{entry_id}").status_code, 200)
            self.assertEqual(self.client.delete(f"/api/library/{entry_id}").status_code, 404)
        self.assertTrue((trashed / "document.json").is_file())
        self.assertEqual(len(list(trashed.glob("media-*"))), 2)
        self.assertTrue(original.is_file())
        self.assertTrue(video.is_file())
        self.assertTrue((finder / "Merged.txt").is_file())

    def finish(self, job):
        self.manager._transcribe(job.id, Path(job.source_path))

    def test_finder_organizes_merged_media_in_order_and_reuses_the_owned_folder(self):
        data_dir = self.outputs.parent
        desktop = self.module.DesktopSettings(data_dir / "settings.json", set(self.module.LANGUAGE_OPTIONS))
        desktop.update({"output_folder": str(self.outputs)})
        archive = self.outputs.resolve() / "Transcribo"
        desktop.update({"output_folder": str(archive)})
        self.assertEqual(desktop.output_directory(), archive)
        occupied = archive / "Lezioni unite"
        occupied.mkdir()
        (occupied / "file.txt").write_text("Originale")
        library = self.module.LectureLibrary(data_dir / "lectures")
        with patch.object(self.module, "desktop_settings", desktop), patch.object(self.module, "library", library), patch.object(
            self.module, "describe_media", side_effect=[("video", "video/mp4"), ("audio", "audio/mpeg")],
        ):
            result = self.client.post("/api/jobs", data={
                "files": [(io.BytesIO(b"video"), "Prima.mp4"), (io.BytesIO(b"audio"), "Seconda.mp3")],
                "merge_requested": "true", "keep_media": "true", "merge_name": "Lezioni unite",
            })
            self.assertEqual(result.status_code, 201)
            for item in result.json["jobs"]:
                self.finish(self.manager.jobs[item["id"]])
            group = result.json["group_id"]
            endpoint = f"/api/library/{group}"
            expected = archive / "Lezioni unite (2)"
            self.assertEqual(self.client.get(endpoint + "/finder").json["path"], str(expected))
            self.assertEqual((expected / "01 - Prima.mp4").read_bytes(), b"video")
            self.assertEqual((expected / "02 - Seconda.mp3").read_bytes(), b"audio")
            self.assertEqual((occupied / "file.txt").read_text(), "Originale")
            text = (expected / "Lezioni unite.txt").read_text()
            self.assertIn("Part 2", text)
            self.assertEqual(self.client.post(endpoint + "/finder").json["path"], str(expected))
            self.assertEqual(len([file for file in expected.iterdir() if not file.name.startswith(".")]), 3)
            self.assertEqual(self.client.patch(endpoint, json={"title": "Lezione rinominata"}).status_code, 200)
            renamed = archive / "Lezione rinominata"
            self.assertEqual(self.client.get(endpoint + "/finder").json["path"], str(renamed))
            self.assertTrue((renamed / "01 - Prima.mp4").is_file())
            self.assertFalse(expected.exists())
            with self.client.get(f"/download/{self.manager.group_outputs[group]}?format=txt") as downloaded:
                self.assertEqual(downloaded.get_data(as_text=True), text)

    def test_video_audio_and_timings_survive_a_merged_import_and_part_retranscription(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")

        def decode(_audio, **kwargs):
            kwargs["on_words"]([
                {"word": "Prima", "startTime": 0.3, "endTime": 0.7},
                {"word": "frase.", "startTime": 0.7, "endTime": 1.0},
            ])
            return "Prima frase."

        self.manager.service.transcribe_prepared.side_effect = decode
        with patch.object(self.module, "library", library), patch.object(
            self.module, "describe_media", side_effect=[("video", "video/mp4"), ("audio", "audio/wav")],
        ):
            result = self.client.post("/api/jobs", data={
                "files": [(io.BytesIO(b"video" * 20), "Lezione.mp4"), (io.BytesIO(b"audio" * 20), "Domande.wav")],
                "merge_requested": "true", "keep_media": "true", "merge_name": "Lezione",
            })
            self.assertEqual(result.status_code, 201)
            jobs = [self.manager.jobs[item["id"]] for item in result.json["jobs"]]
            with self.client.get(f"/api/jobs/{jobs[0].id}/media", headers={"Range": "bytes=0-4"}) as preview:
                self.assertEqual((preview.status_code, preview.mimetype, preview.data), (206, "video/mp4", b"video"))
            for job in jobs:
                self.finish(job)
            for job in jobs:
                self.assertFalse(Path(job.source_path).exists())
            entry_id = self.manager.group_library_ids[result.json["group_id"]]
            url = f"/api/library/{entry_id}"
            entry = self.client.get(url).json
            self.assertEqual([item["kind"] for item in entry["media"]], ["video", "audio"])
            self.assertEqual(entry["parts"][1]["cues"], [{"from": 0, "to": 12, "start": 0.3, "end": 1.0}])
            with self.client.get(url + "/media/0", headers={"Range": "bytes=4-9"}) as media:
                self.assertEqual((media.status_code, media.mimetype), (206, "video/mp4"))
            with self.client.get(url + "/media/1?download=1") as media:
                self.assertIn("Domande.wav", media.headers["Content-Disposition"])

            response = self.client.post(url + "/transcribe", json={
                "part": 1, "model": "Turbo", "language": "en", "compute_device": "cpu",
                "use_preprocessing": True, "preprocessing_mode": "balanced", "keep_processed_audio": True,
            })
            self.assertEqual(response.status_code, 201)
            queued = self.manager.jobs[response.json["job"]["id"]]
            self.assertEqual((queued.language, queued.compute_device, queued.preprocessing_mode), ("en", "cpu", "balanced"))
            self.assertTrue(queued.keep_processed_audio)
            self.assertEqual(self.client.get(url).json["transcript"], entry["transcript"])
            job_audio = self.outputs / "clean.wav"
            job_audio.write_bytes(b"clean")
            self.manager.service.transcribe_prepared.side_effect = None
            self.manager.service.transcribe_prepared.return_value = "Questions in English."
            self.manager._transcribe(queued.id, job_audio)
            updated = self.client.get(url).json
            self.assertEqual([item["text"] for item in updated["parts"]], ["Prima frase.", "Questions in English."])
            self.assertEqual(updated["parts"][0]["cues"], entry["parts"][0]["cues"])
            self.assertEqual(updated["created_at"], entry["created_at"])

    def test_search_and_edit_keep_merged_playback_and_finder_in_sync(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        entry_id, other_id = "a" * 32, "b" * 32
        url = f"/api/library/{entry_id}"
        text = "🚀 Caffe\u0300.   Secondo caffè."
        second = text.index("Secondo")
        source = {"title": "Lezione", "language": "it", "texts": [text, "Caffè e tè."], "merged": True}
        cues = [
            [{"from": 0, "to": 9, "start": 2.0, "end": 4.0},
             {"from": second, "to": len(text), "start": 8.0, "end": 10.0}],
            [{"from": 0, "to": 11, "start": 1.0, "end": 2.0}],
        ]
        library.save_document(entry_id, source, created_at=2, model="Turbo", cues=cues)
        library.save_document(other_id, {"texts": ["Caffè."], "language": "it", "title": "Altra lezione"},
                              created_at=1, model="Turbo")
        video = self.outputs / "Lezione.mp4"
        video.write_bytes(b"mp4")
        library.archive_media(entry_id, 0, video, video.name, "video", "video/mp4")
        archive = library.publish_to_finder(entry_id, self.outputs, part_heading="Part {number}")
        with patch.object(self.module, "library", library):
            matches = self.client.get(url + "/search", query_string={"q": "CAFFE"}).json["matches"]
            self.assertEqual([(m["part"], m["match"], m["time"]) for m in matches],
                             [(0, "Caffe\u0300", 2.0), (0, "caffè", 8.0), (1, "Caffè", None)])
            all_matches = self.client.get("/api/library/search?q=caffe").json["matches"]
            self.assertEqual({match["id"] for match in all_matches}, {entry_id, other_id})
            old = self.client.get(url).json["parts"]
            revised = "🚀 Prima frase nuova.   Secondo caffè."
            edit = {"parts": [
                {"part": 0, "revision": old[0]["revision"], "text": revised},
                {"part": 1, "revision": old[1]["revision"], "text": "Caffè.\n\nRisposta."},
            ]}
            stale = {"parts": [edit["parts"][0], {**edit["parts"][1], "revision": "stale"}]}
            self.assertEqual(self.client.patch(url + "/transcript", json=stale).status_code, 409)
            self.assertEqual(self.client.get(url).json["parts"], old)
            self.assertEqual(self.client.patch(url + "/transcript", json=edit).status_code, 200)
            self.assertEqual(self.client.patch(url + "/transcript", json=edit).status_code, 409)
            parts = self.client.get(url).json["parts"]
            updated = parts[0]
            self.assertEqual(updated["text"], revised)
            self.assertEqual(updated["cues"][0]["start"], 2.0)
            self.assertEqual(updated["cues"][1]["from"], updated["text"].index("Secondo"))
            self.assertEqual(updated["cues"][1]["end"], 10.0)
            self.assertEqual(parts[1]["text"], "Caffè.\n\nRisposta.")
            self.assertEqual(parts[1]["cues"][0]["start"], 1.0)
            self.assertIn(updated["text"], (archive / "Lezione.txt").read_text())
            with self.client.get(url + "/transcript?format=txt") as export:
                self.assertEqual(export.status_code, 200)
                self.assertIn(updated["text"], export.get_data(as_text=True))
            self.assertEqual(self.client.get(url + "/search?q=nuova").json["matches"][0]["time"], 2.0)
            deletion = {"parts": [{"part": 0, "revision": updated["revision"], "text": "Secondo caffè."}]}
            self.assertEqual(self.client.patch(url + "/transcript", json=deletion).status_code, 200)
            remaining = self.client.get(url).json["parts"][0]
            self.assertEqual(remaining["cues"], [{"from": 0, "to": len("Secondo caffè."), "start": 8.0, "end": 10.0}])
            with patch.object(self.module, "library", None):
                self.assertEqual(self.client.get(url + "/search?q=nuova").status_code, 404)

    def test_stable_desktop_features_follow_mac_capabilities(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        settings = self.module.DesktopSettings(self.outputs.parent / "settings.json", set(self.module.LANGUAGE_OPTIONS))
        for supported in (False, True):
            with self.subTest(supported=supported), patch.multiple(
                self.module, library=library, desktop_settings=settings, BETA_CHANNEL=False,
                DESKTOP_EXECUTABLE="/Transcribo", SPEAKER_DETECTION_SUPPORTED=supported,
            ):
                page = self.client.get("/").get_data(as_text=True)
                for control in ("toggleLectureHistorySidebar", "lecturePartNavigator", "lectureSpeakerButton"):
                    self.assertIn(f'id="{control}"', page)
                for control in ("fileSpeakers", "quickLive", "liveSpeakers", "previewSpeakers"):
                    self.assertEqual(f'id="{control}"' in page, supported, control)

    def test_unmatched_speaker_analysis_preserves_existing_names_and_turns(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        entry_id = "e" * 32
        source = {"texts": ["Hello"], "language": "en", "title": "Interview"}
        cues = [[{"from": 0, "to": 5, "start": 0.1, "end": 0.8, "speaker": 1}]]
        library.save_document(entry_id, source, created_at=1, model="Nemotron", cues=cues,
                              speakers={"1": "Alice"}, speaker_profile="Low")
        parts = library.parts(library.entry(entry_id), source)
        self.manager.speaker_jobs[entry_id] = {"status": "running", "progress": 0}
        with patch.object(self.module, "library", library), patch.object(
            self.module, "detect_speaker_turns", return_value=([{"speaker": "other", "start": 3, "end": 4}], [0.0]),
        ):
            self.module.analyze_speakers(entry_id, parts, [], {0: self.outputs / "recording.wav"})
        entry = library.entry(entry_id)
        self.assertEqual(library.speaker_labels(entry), {"1": "Alice"})
        self.assertEqual(library.cues(entry), cues)
        self.assertEqual(library.speaker_profile(entry), "Low")
        self.assertEqual(self.manager.speaker_jobs[entry_id]["status"], "failed")

    def test_import_speakers_are_visible_before_completion_and_shared_by_merged_parts(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        ready = threading.Event()
        release = threading.Event()
        turns = [{"speaker": "a", "start": 0, "end": 1}, {"speaker": "b", "start": 1, "end": 2},
                 {"speaker": "b", "start": 2, "end": 3}, {"speaker": "a", "start": 3, "end": 4}]

        def detect(_, media, count, work_dir, *, stream, on_progress):
            stream.offsets = [0, 2]
            stream.turns = turns[:2]
            on_progress(40)
            ready.set()
            release.wait(3)
            return turns, [0, 2]

        previews = []

        def decode(_audio, **kwargs):
            ready.wait(3)
            kwargs["on_words"]([{"word": "Ciao", "startTime": 0.1, "endTime": 0.5},
                                {"word": "Salve", "startTime": 1.1, "endTime": 1.5}])
            kwargs["on_update"]("Ciao Salve", 60)
            previews.append(self.manager.snapshot()["jobs"][len(previews)])
            release.set()
            return "Ciao Salve"

        self.manager.service.transcribe_prepared.side_effect = decode
        with patch.multiple(self.module, library=library, BETA_CHANNEL=False, SPEAKER_DETECTION_SUPPORTED=True,
                            DESKTOP_EXECUTABLE="/Transcribo"), patch.object(
            self.module, "describe_media", return_value=("video", "video/mp4"),
        ), patch("speaker_audio.detect_speaker_turns", side_effect=detect) as detection:
            response = self.client.post("/api/jobs", data={
                "files": [(io.BytesIO(b"video"), "A.mp4"), (io.BytesIO(b"video"), "B.mp4")],
                "distinguish_speakers": "true", "merge_requested": "true", "model": "Turbo",
            })
            self.assertEqual(response.status_code, 201)
            for item in response.json["jobs"]:
                self.finish(self.manager.jobs[item["id"]])
            detection.assert_called_once()
            self.assertEqual(previews[0]["speaker_progress"], 40)
            self.assertEqual([[cue["speaker"] for cue in part["cues"]] for part in previews], [[1, 2], [2, 1]])
            entry = library.entry(response.json["group_id"])
            self.assertFalse(entry["has_audio"])
            self.assertEqual(library.speaker_profile(entry), "Fast32")
            self.assertEqual(library.speaker_labels(entry), {"1": "Speaker 1", "2": "Speaker 2"})
            self.assertEqual(library.cues(entry), [preview["cues"] for preview in previews])
            self.assertFalse(self.manager.import_analyses)

    def test_missing_speaker_model_keeps_the_file_transcript(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        with patch.multiple(self.module, library=library, BETA_CHANNEL=False, SPEAKER_DETECTION_SUPPORTED=True,
                            DESKTOP_EXECUTABLE="/Transcribo"), patch(
            "speaker_audio.detect_speaker_turns", side_effect=OSError("offline"),
        ), self.assertLogs(level="ERROR"):
            result = self.client.post("/api/jobs", data={
                "files": (io.BytesIO(b"audio"), "Lezione.wav"), "distinguish_speakers": "true",
            })
            job = self.manager.jobs[result.json["jobs"][0]["id"]]
            self.finish(job)
            self.assertEqual(job.status, "completed")
            self.assertTrue(job.speaker_failed)
            self.assertEqual(library.transcript(library.entry(job.id))["texts"], [job.transcript])

    def test_speakers_are_analyzed_across_saved_parts_and_renamed_in_exports(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        entry_id = "d" * 32
        url = f"/api/library/{entry_id}"
        source = {"title": "Consultation", "language": "en", "merged": True, "texts": ["Hello, doctor. Yes.", "Thank you."]}
        cues = [
            [{"from": 0, "to": 19, "start": 0.1, "end": 1.8}],
            [{"from": 0, "to": 10, "start": 0.1, "end": 0.9}],
        ]
        words = [
            [{"from": 0, "to": 14, "start": 0.1, "end": 0.9}, {"from": 15, "to": 19, "start": 1.2, "end": 1.8}],
            cues[1],
        ]
        # Use the actual character bounds to include punctuation in each turn.
        words[0][0]["to"] = source["texts"][0].index(" Yes.")
        words[0][1]["from"] = source["texts"][0].index("Yes.")
        words[0][1]["to"] = cues[0][0]["to"] = len(source["texts"][0])
        library.save_document(entry_id, source, created_at=1, model="Turbo", cues=cues, word_cues=words)
        for index, name in enumerate(("dialogue.mp4", "conclusion.mp3")):
            path = self.outputs / name
            path.write_bytes(b"synthetic test media")
            library.archive_media(entry_id, index, path, name, "video" if index == 0 else "audio", "video/mp4")
        archive = library.publish_to_finder(entry_id, self.outputs, part_heading="Part {number}")
        started = threading.Event()
        finish = threading.Event()

        def detect(_, media, part_count, work_dir, *, on_progress):
            assert list(media) == [0, 1]
            assert part_count == 2 and work_dir == self.uploads
            on_progress(54)
            started.set()
            assert finish.wait(3)
            return [
                {"speaker": "voice-a", "start": 0, "end": 1},
                {"speaker": "voice-b", "start": 1.1, "end": 2},
                {"speaker": "voice-a", "start": 3, "end": 4},
            ], [0.0, 3.0]

        with patch.multiple(self.module, library=library, BETA_CHANNEL=False, SPEAKER_DETECTION_SUPPORTED=True,
                            DESKTOP_EXECUTABLE="/Transcribo", detect_speaker_turns=detect):
            endpoint = url + "/speakers"
            response = self.client.post(endpoint)
            self.assertEqual(response.status_code, 202)
            self.assertEqual(response.json["progress"], 0)
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.client.get(endpoint).json["status"], "running")
                self.assertEqual(self.client.get(endpoint).json["progress"], 54)
                self.assertEqual(self.client.post(endpoint).status_code, 202)
                self.assertEqual(self.client.delete(url).status_code, 409)
            finally:
                finish.set()
                with self.manager.changed:
                    self.assertTrue(self.manager.changed.wait_for(
                        lambda: self.manager.speaker_jobs.get(entry_id, {}).get("status") != "running", 3))
            self.assertEqual(self.client.get(endpoint).json["status"], "completed")
            self.assertEqual(self.client.get(endpoint).json["progress"], 100)
            detail = self.client.get(url).json
            self.assertEqual(detail["speaker_analysis"]["profile"], "Fast32")
            self.assertEqual(detail["speakers"], {"1": "Speaker 1", "2": "Speaker 2"})
            self.assertEqual([[cue["speaker"] for cue in part["cues"]] for part in detail["parts"]], [[1, 2], [1]])
            self.assertEqual([part["text"] for part in detail["parts"]], source["texts"])
            self.assertEqual(self.client.patch(endpoint, json={"speaker": 1, "name": "\n"}).status_code, 400)
            response = self.client.patch(endpoint, json={"speaker": 1, "name": "Doctor <A>"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(self.client.get(url).json["speakers"]["1"], "Doctor <A>")
            self.assertEqual(library.speaker_labels(library.entry(entry_id))["1"], "Doctor <A>")
            self.assertIn("Doctor <A>: Hello, doctor.", (archive / "Consultation.txt").read_text())
            with self.client.get(url + "/transcript?format=html") as download:
                self.assertIn("Doctor &lt;A&gt;", download.get_data(as_text=True))
            with patch.object(self.module, "SPEAKER_DETECTION_SUPPORTED", False):
                self.assertFalse(self.client.get(endpoint).json["available"])
                self.assertEqual(self.client.post(endpoint).status_code, 409)
                self.assertEqual(self.client.get(url).json["speakers"]["1"], "Doctor <A>")

    def test_bookmarks_persist_and_can_be_renamed_after_recording(self):
        entry_id = "c" * 32
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        directory = library.directory / entry_id
        directory.mkdir(parents=True)
        capture = {"title": "Lecture", "created_at": 1, "status": "recording", "language": "en"}
        (directory / "capture.json").write_text(json.dumps(capture))
        url = f"/api/library/{entry_id}"
        with patch.object(self.module, "library", library):
            bookmark = self.client.post(url + "/bookmarks", json={"seconds": 2.75}).json["bookmarks"][0]
            self.assertEqual(self.client.post(url + "/bookmarks", json={"seconds": -1}).status_code, 400)
            capture["status"] = "completed"
            (directory / "capture.json").write_text(json.dumps(capture))
            self.assertEqual(self.client.post(url + "/bookmarks", json={"seconds": 3}).status_code, 400)
            response = self.client.patch(url + "/bookmarks", json={"id": bookmark["id"], "title": "Esempio"})
            self.assertEqual(response.status_code, 200)
            expected = [{**bookmark, "title": "Esempio"}]
            self.assertEqual(self.client.get(url).json["bookmarks"], expected)
            self.assertEqual(self.module.LectureLibrary(library.directory).bookmarks(entry_id), expected)

    def test_desktop_model_manager_reports_downloaded_weights_only(self):
        desktop = self.module.DesktopSettings(self.outputs.parent / "settings.json", set(self.module.LANGUAGE_OPTIONS))
        token = "test-desktop-token"
        origin = {"Origin": "http://localhost"}
        cache = self.outputs / "cached-turbo"
        cache.mkdir()
        (cache / "config.json").write_text("{}")
        models = self.module.WhisperDownloads()
        url = "/api/desktop/models"

        def fake_download(repo, *, local_files_only=False, allow_patterns=None):
            if repo.endswith("-mlx"):
                return str(self.outputs / "missing-large")
            if not local_files_only:
                self.assertIn("weights.npz", allow_patterns)
                (cache / "weights.npz").write_bytes(b"test weights")
            return str(cache)

        with patch.object(self.module, "desktop_settings", desktop), patch.object(self.module, "DESKTOP_TOKEN", token), \
                patch.object(self.module, "whisper_downloads", models), patch("whisper_models.snapshot_download", side_effect=fake_download):
            self.assertEqual(self.client.get(url).status_code, 403)
            self.client.get("/", headers={"X-Transcribo-Token": token})
            self.assertEqual(self.client.get(url).json, {"Large": "missing", "Turbo": "missing"})
            with patch("whisper_models.threading.Thread") as thread:
                result = self.client.post(url, headers=origin, json={"model": "Turbo"})
                self.assertEqual(result.json["Turbo"], "downloading")
                self.client.post(url, headers=origin, json={"model": "Turbo"})
                thread.assert_called_once()
            task = thread.call_args.kwargs
            task["target"](*task["args"])
            self.assertEqual(self.client.get(url).json, {"Large": "missing", "Turbo": "ready"})
            (cache / "weights.npz").unlink()
            self.assertEqual(self.client.get(url).json["Turbo"], "missing")

    def test_native_nemotron_uses_the_queue_controls_and_normal_exports(self):
        library = self.module.LectureLibrary(self.outputs.parent / "lectures")
        token = "test-desktop-token"
        origin = {"Origin": "http://localhost"}
        native_headers = {**origin, "X-Transcribo-Token": token}
        with patch.object(self.module, "DESKTOP_TOKEN", token), patch.object(self.module, "library", library):
            page = self.client.get("/", headers=native_headers)
            self.assertEqual(page.status_code, 200)
            result = self.client.post("/api/jobs", headers=origin, data={
                "files": (io.BytesIO(b"audio"), "Lezione.m4a"), "model": "Nemotron", "language": "pt",
            })
            self.assertEqual(result.status_code, 201)
            job = self.manager.jobs[result.json["jobs"][0]["id"]]
            self.assertEqual((job.model, job.language, job.compute_device), ("Nemotron", "pt", "coreml"))
            job.status, job.phase = "transcribing", "transcription"
            thread = threading.Thread(target=self.finish, args=(job,), daemon=True)
            thread.start()
            try:
                url = "/api/native/nemotron"
                self.assertEqual(self.client.get(url).status_code, 403)
                self.assertEqual(self.client.get(url, headers=native_headers).json, {"id": job.id, "language": "pt"})
                update = f"{url}/{job.id}"
                self.assertTrue(self.manager.pause(job.id))
                self.assertEqual(self.client.post(update, headers=native_headers, json={
                    "status": "running", "percent": 40, "text": "Prévia",
                }).json, {"action": "pause"})
                self.assertEqual((job.status, job.transcript), ("paused", "Prévia"))
                self.assertTrue(self.manager.resume(job.id))
                self.assertEqual(self.client.post(update, headers=native_headers, json={
                    "status": "completed", "text": "Versão final.",
                }).json, {"action": "continue"})
                thread.join(3)
                self.assertEqual((job.status, job.transcript), ("completed", "Versão final."))
                self.assertEqual(library.entry(job.id)["model"], "Nemotron")
                self.assertIn("Versão final.", (self.outputs / job.output_file).read_text())
                self.manager.service.transcribe_prepared.assert_not_called()
            finally:
                if thread.is_alive():
                    self.manager.stop(job.id)
                    thread.join(3)

    def test_recording_rename_survives_restart_and_whisper_keeps_the_audio(self):
        root = Path(self.files.name) / "lectures"
        library = self.module.LectureLibrary(root)
        entry_id = "a" * 32
        directory = root / entry_id
        directory.mkdir(parents=True)
        manifest = directory / "capture.json"
        manifest.write_text(json.dumps({
            "title": "Lecture", "created_at": 42, "status": "recording", "language": "es", "duration": 0,
        }))
        audio = directory / "audio.wav"
        audio.write_bytes(b"0" * 80)
        (directory / "live.txt").write_text("Testo in diretta.")
        url = f"/api/library/{entry_id}"

        with patch.object(self.module, "library", library):
            self.assertEqual(self.client.get(url + "/audio").status_code, 404)
            renamed = self.client.patch(url, json={"title": "Fisica / Lezione 1"})
            self.assertEqual(renamed.json["title"], "Fisica / Lezione 1")
            capture = json.loads(manifest.read_text())
            manifest.write_text(json.dumps({**capture, "status": "completed", "duration": 1.0}))
        with patch.object(self.module, "library", self.module.LectureLibrary(root)):
            self.assertEqual(self.client.get("/api/library").json["entries"][0]["title"], "Fisica / Lezione 1")
            self.assertEqual(self.client.get(url).json["transcript"].strip(), "Testo in diretta.")
            with self.client.get(url + "/audio?download=1", headers={"Range": "bytes=0-9"}) as response:
                self.assertEqual(response.status_code, 206)
                self.assertIn("Fisica _ Lezione 1.wav", response.headers["Content-Disposition"])

            first = self.client.post(url + "/transcribe")
            retry = self.client.post(url + "/transcribe")
            self.assertEqual((first.status_code, retry.status_code), (201, 200))
            self.assertEqual(first.json["job"]["id"], retry.json["job"]["id"])
            job = self.manager.jobs[first.json["job"]["id"]]
            self.assertEqual(job.language, "es")
            self.finish(job)

            self.assertTrue(audio.exists())
            self.assertFalse(Path(job.source_path).exists())
            self.assertEqual(self.client.get(url).json["model"], "Whisper Large")
            with self.client.get(url + "/transcript?format=html") as response:
                self.assertIn("<title>Fisica / Lezione 1</title>", response.get_data(as_text=True))
                self.assertIn("Fisica _ Lezione 1.html", response.headers["Content-Disposition"])
            self.assertEqual((directory / "live.txt").read_text(), "Testo in diretta.")

            self.assertEqual(self.client.post(url + "/transcribe", json={"model": []}).status_code, 400)
            turbo = self.client.post(url + "/transcribe", json={"model": "Turbo"}).json["job"]
            self.assertEqual((turbo["model"], turbo["language"]), ("Turbo", "es"))
            nemotron_url = url + "/nemotron-transcript"
            self.assertEqual(self.client.post(nemotron_url, json={"text": "Otro texto."}).status_code, 409)
            self.finish(self.manager.jobs[turbo["id"]])
            self.assertEqual(self.client.get(url).json["model"], "Whisper Turbo")

            self.assertEqual(self.client.post(nemotron_url, json={"text": " "}).status_code, 400)
            self.assertEqual(self.client.get(url).json["model"], "Whisper Turbo")
            self.assertEqual(self.client.post(nemotron_url, json={"text": "Otro texto."}).status_code, 200)
            entry = self.client.get(url).json
            self.assertEqual((entry["model"], entry["transcript"].strip()), ("Nemotron", "Otro texto."))
            self.assertEqual((entry["created_at"], entry["language"], entry["title"]), (42, "es", "Fisica / Lezione 1"))
            self.assertEqual(audio.read_bytes(), b"0" * 80)

    def test_a_completed_import_has_a_persistent_editable_title(self):
        library = self.module.LectureLibrary(Path(self.files.name) / "lectures")
        with patch.object(self.module, "library", library):
            queued = self.create().json["jobs"][0]
            self.finish(self.manager.jobs[queued["id"]])
            url = f"/api/library/{queued['id']}"
            self.assertEqual(self.client.patch(url, json={"title": "Nuovo titolo"}).status_code, 200)
            with self.client.get(url + "/transcript") as response:
                self.assertIn("Nuovo titolo.txt", response.headers["Content-Disposition"])
            self.assertEqual(self.client.get(url).json["has_audio"], False)

    def test_queue_needs_no_output_format(self):
        response = self.create()
        self.assertEqual(response.status_code, 201)
        job = next(iter(self.manager.jobs.values()))
        self.assertEqual(job.language, "en")
        self.assertNotIn("output_format", response.json["jobs"][0])
        self.finish(job)
        self.assertEqual(job.status, "completed")
        self.assertTrue(job.output_file.endswith(".txt"))

    def test_all_formats_for_single_and_merged_downloads(self):
        for merged in (False, True):
            response = self.create(merged=merged)
            self.assertEqual(response.status_code, 201)
            jobs = [self.manager.jobs[item["id"]] for item in response.json["jobs"]]
            for job in jobs:
                self.finish(job)
            name = self.manager.group_outputs[jobs[0].group_id] if merged else jobs[0].output_file
            self.assertTrue(name.endswith("_en_none.txt"))
            self.assertNotIn(".HTML_", name)
            saved_text = (self.outputs / name).read_text()
            calls = self.manager.service.transcribe_prepared.call_count
            for output_format, mime in (("txt", "text/plain"), ("md", "text/markdown"), ("html", "text/html")):
                with self.subTest(merged=merged, output_format=output_format):
                    download = self.client.get("/download/" + name, query_string={"format": output_format})
                    self.assertEqual(download.status_code, 200)
                    self.assertEqual(download.mimetype, mime)
                    self.assertIn("attachment;", download.headers["Content-Disposition"])
                    self.assertIn("." + output_format, download.headers["Content-Disposition"])
                    text = download.get_data(as_text=True)
                    download.close()
                    if merged:
                        self.assertEqual(text.count("# Part ") if output_format == "md" else text.count("Part "), 2)
                    if output_format == "html":
                        self.assertIn("È una lezione &lt;1&gt; &amp; 2.", text)
                    else:
                        self.assertIn("È una lezione <1> & 2.", text)
                    self.assertEqual(self.manager.service.transcribe_prepared.call_count, calls)
                    self.assertEqual((self.outputs / name).read_text(), saved_text)

    def test_mixed_languages_follow_each_file_through_transcription_and_export(self):
        response = self.client.post("/api/jobs", data={
            "files": [(io.BytesIO(b"audio"), filename) for filename in ("auto.m4a", "italian.m4a", "english.m4a")],
            "merge_requested": "true",
            "file_languages": ["auto", "IT", "en"],
        })
        self.assertEqual(response.status_code, 201)
        jobs = [self.manager.jobs[item["id"]] for item in response.json["jobs"]]
        self.assertEqual([(job.source_name, job.language) for job in jobs],
                         [("auto.m4a", "auto"), ("italian.m4a", "it"), ("english.m4a", "en")])
        self.manager.service.transcribe_prepared.side_effect = ["English text", "Testo italiano", "Detected text"]
        for job in reversed(jobs):
            self.finish(job)
        calls = self.manager.service.transcribe_prepared.call_args_list
        self.assertEqual([call.kwargs["language"] for call in calls], ["en", "it", "auto"])
        name = self.manager.group_outputs[jobs[0].group_id]
        self.assertEqual(name, "merged_lectures_mixed_none.txt")
        for output_format in ("txt", "md", "html"):
            with self.subTest(output_format=output_format):
                download = self.client.get("/download/" + name, query_string={"format": output_format})
                self.assertEqual(download.status_code, 200)
                text = download.get_data(as_text=True)
                download.close()
                self.assertLess(text.index("Detected text"), text.index("Testo italiano"))
                self.assertLess(text.index("Testo italiano"), text.index("English text"))
                if output_format == "html":
                    self.assertIn("<html>", text)
                    self.assertIn('<div class="transcript">Detected text</div>', text)
                    self.assertIn('<div class="transcript" lang="it">Testo italiano</div>', text)
                    self.assertIn('<div class="transcript" lang="en">English text</div>', text)

    def test_invalid_file_languages_are_rejected_before_saving_uploads(self):
        for languages in (["en"], ["en", "it", "fr"], ["en", "zz"]):
            with self.subTest(languages=languages):
                response = self.client.post("/api/jobs", data={
                    "files": [(io.BytesIO(b"audio"), name) for name in ("one.m4a", "two.m4a")],
                    "merge_requested": "true",
                    "file_languages": languages,
                })
                self.assertEqual(response.status_code, 400)
        self.assertEqual(list(self.uploads.iterdir()), [])
        self.assertFalse(self.manager.jobs)

    def test_invalid_download_format_is_rejected(self):
        response = self.client.get("/download/lecture.txt", query_string={"format": "../../other"})
        self.assertEqual(response.status_code, 400)

    def test_saved_names_do_not_overwrite_existing_transcripts(self):
        name = self.manager._unique_output_name("Lezione")
        (self.outputs / name).write_text("Existing", encoding="utf-8")
        self.assertEqual(self.manager._unique_output_name("Lezione"), "Lezione_2.txt")
        self.assertEqual((self.outputs / name).read_text(), "Existing")

    def test_exports_survive_queue_removal_and_a_new_manager(self):
        for merged in (False, True):
            response = self.create(merged=merged)
            jobs = [self.manager.jobs[item["id"]] for item in response.json["jobs"]]
            for job in jobs:
                self.finish(job)
            name = self.manager.group_outputs[jobs[0].group_id] if merged else jobs[0].output_file
            self.manager.cancel(jobs[0].id)
            with patch("threading.Thread.start"):
                fresh_manager = self.module.QueueManager()
            with patch.object(self.module, "manager", fresh_manager):
                for output_format in ("txt", "md", "html"):
                    download = self.client.get("/download/" + name, query_string={"format": output_format})
                    self.assertEqual(download.status_code, 200)
                    self.assertIn("È una lezione", download.get_data(as_text=True))
                    download.close()

    def test_missing_sources_and_legacy_txt_downloads(self):
        (self.outputs / "old.txt").write_text("Vecchia trascrizione", encoding="utf-8")
        for url in ("/download/old.txt", "/download/old.txt?format=txt"):
            download = self.client.get(url)
            self.assertEqual(download.status_code, 200)
            self.assertEqual(download.get_data(as_text=True), "Vecchia trascrizione")
            download.close()
        self.assertEqual(self.client.get("/download/old.txt?format=md").status_code, 404)
        self.assertEqual(self.client.get("/download/missing.txt?format=html").status_code, 404)

    def test_export_rejects_paths_outside_the_output_folder(self):
        for filename in ("../private.txt", "..%2Fprivate.txt", "folder/private.txt", "folder%5Cprivate.txt"):
            response = self.client.get("/download/" + filename, query_string={"format": "md"})
            self.assertEqual(response.status_code, 404)

    def test_merge_waits_for_success_and_exports_only_once_in_group_order(self):
        response = self.create(merged=True)
        first, second = [self.manager.jobs[item["id"]] for item in response.json["jobs"]]
        first.transcript, second.transcript = "Prima", "Seconda"
        first.status = "completed"
        self.manager._finish_group_if_ready(first.group_id)
        self.assertFalse(self.manager.group_outputs)
        second.status = "failed"
        self.manager._finish_group_if_ready(first.group_id)
        self.assertFalse(self.manager.group_outputs)
        second.status = "completed"
        self.manager.group_order[first.group_id].reverse()
        self.manager._finish_group_if_ready(first.group_id)
        self.manager._finish_group_if_ready(first.group_id)
        files = list(self.outputs.glob("*.txt"))
        self.assertEqual(len(files), 1)
        download = self.client.get("/download/" + files[0].name, query_string={"format": "md"})
        self.assertEqual(download.get_data(as_text=True), "# Part 1\n\nSeconda\n\n# Part 2\n\nPrima\n")
        download.close()


if __name__ == "__main__":
    unittest.main()
