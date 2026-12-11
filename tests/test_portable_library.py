import json
import shutil
import tempfile
import unittest
from pathlib import Path

from desktop_settings import DesktopSettings
from lecture_library import LectureLibrary
from portable_library import CONFLICT, DUPLICATE, META, FinderLibrary


class PortableTests(unittest.TestCase):
    def setUp(self):
        tree = tempfile.TemporaryDirectory()
        self.addCleanup(tree.cleanup)
        self.base = Path(tree.name).resolve()
        self.first = self.base / "one"
        self.first.mkdir()
        self.second = self.base / "two"
        self.second.mkdir()
        self.settings = DesktopSettings(self.base / "settings.json", {"auto", "it"}, "Transcribo Beta")
        self.lib = FinderLibrary(self.base / "support" / "lectures", self.settings)
        self.lib.switch(str(self.first))
        self.root = self.settings.output_directory()
        self.uid = "e" * 32

    def publish(self, title="Physics", merged=False, uid=None, lib=None):
        uid = uid or self.uid
        lib = lib or self.lib
        texts = ["Hello.", "Test"] if merged else ["Hello."]
        cues = [[dict(start=0, end=3, speaker=1, **{"from": 0, "to": len(t)})] for t in texts]
        lib.save_document(uid, dict(title=title, language="it", texts=texts, merged=merged),
                          created_at=1, model="Nemotron", cues=cues, word_cues=cues,
                          speakers={"1": "Anna"}, speaker_profile="Fast32")
        lib.save_bookmarks(uid, [{"title": "Look here", "time": 1.0, "id": "point"}])
        for i in range(len(texts)):
            src = self.base / ("sample.mp4" if i else "sample.mp3")
            src.write_bytes(b"sample" + bytes([i]))
            lib.archive_media(uid, i, src, src.name, "video" if i else "audio", "video/mp4" if i else "audio/mpeg")
        return lib.publish_to_finder(uid, self.root, part_heading="Part {number}")

    def test_title_and_files(self):
        self.publish()
        self.lib.rename(self.uid, "Lezione 1")
        folder = self.root / "Lezione 1"
        self.assertTrue((folder / "Lezione 1.mp3").exists())
        self.assertTrue((folder / "Lezione 1.txt").exists())
        self.assertFalse((self.root / "Physics").exists())
        self.lib.scan()
        self.assertFalse(self.lib.issues)
        self.assertEqual(self.lib.entries()[0]["title"], folder.name)
        self.assertEqual(self.lib.entries()[0]["id"], self.uid)

    def test_conflicts_and_invalid_titles(self):
        folder = self.publish()
        (self.root / "Caffè").mkdir()
        for bad in ["caffe\u0300", "CAFFÈ", "   ", "../test", ".hidden", "X:Y", "name/1", "x"*121]:
            with self.assertRaises(ValueError):
                self.lib.rename(self.uid, bad)
        self.assertTrue((folder / "Physics.txt").exists())
        (folder / "New.txt").write_text("Don't replace")
        with self.assertRaises(ValueError):
            self.lib.rename(self.uid, "New")
        self.assertTrue((folder / "Physics.mp3").exists())
        self.assertEqual((folder / "New.txt").read_text(), "Don't replace")

    def test_switch_transfer_restart_and_restore(self):
        folder = self.publish(merged=True)
        self.lib.switch(str(self.second), True)
        entry, = self.lib.entries()
        self.assertNotEqual(entry["id"], self.uid)
        self.assertEqual(self.lib.bookmarks(entry["id"])[0]["title"], "Look here")
        self.assertEqual(self.lib.speaker_labels(entry), {"1": "Anna"})
        self.assertEqual(self.lib.speaker_profile(entry), "Fast32")
        self.assertEqual(self.lib.word_cues(entry)[1][0]["end"], 3)
        media = self.lib.media(entry["id"])
        self.assertEqual([x["name"] for x in media], ["01 - sample.mp3", "02 - sample.mp4"])
        self.assertEqual(self.lib.media_path(entry["id"], media[1]).read_bytes(), b"sample\x01")
        self.lib.rename(entry["id"], "New")
        self.assertTrue((folder / "Physics.txt").exists())
        self.assertTrue((self.lib.root / "New" / "New.txt").exists())
        self.lib.switch(str(self.first))
        self.assertEqual(self.lib.entries()[0]["title"], "Physics")
        self.assertIsNone(self.lib.entry(entry["id"]))
        self.lib.switch(str(self.second))
        self.lib.scan()
        self.assertEqual(len(self.lib.entries()), 1)
        self.assertFalse(self.lib.issues)

    def test_auto_discovery_and_ambiguous_files(self):
        self.publish()
        for title, files in {"Audio": ["one.mp3"], "Film": ["film.mp4", "notes.txt"],
                             "Notes": ["notes.txt"], "Unknown": ["a.zip"],
                             "Ambiguous": ["1.wav", "two.mp4"]}.items():
            folder = self.second / title
            folder.mkdir()
            for file in files:
                (folder / file).write_text("hello")
        self.lib.switch(str(self.second))
        self.assertEqual(self.lib.root, self.second)
        entries = {item["title"]: item for item in self.lib.entries()}
        self.assertEqual(set(entries), {"Audio", "Film", "Notes"})
        self.assertEqual(entries["Film"]["media"][0]["kind"], "video")
        self.assertFalse(entries["Audio"]["has_transcript"])
        self.assertFalse(entries["Notes"]["has_audio"])
        self.assertEqual(len(self.lib.issues), 1)
        self.assertEqual(self.lib.transcript(entries["Film"])["texts"], ["hello"])
        self.assertFalse((self.second / "Film" / META).exists())
        self.lib.rename(entries["Film"]["id"], "Fiction")
        self.assertTrue((self.second / "Fiction" / "Fiction.mp4").exists())
        self.lib = FinderLibrary(self.base / "support" / "lectures", DesktopSettings(self.base / "settings.json", {"auto"}, "Transcribo Beta"))
        self.lib.scan()
        self.assertEqual(len(self.lib.entries()), 3)
        self.assertEqual(self.lib.root, self.second)

    def test_external_edits_and_reconnect(self):
        folder = self.publish()
        target = self.root / "Physics 2"
        folder.rename(target)
        self.lib.scan()
        self.assertEqual(self.lib.entries()[0]["title"], "Physics 2")
        txt = target / "Physics 2.txt"
        txt.write_text("External")
        self.lib.scan()
        self.assertEqual(self.lib.issues[0]["reason"], CONFLICT)
        with self.assertRaises(ValueError):
            self.lib.publish_to_finder(self.uid, self.root, part_heading="Part {number}")
        self.assertEqual(txt.read_text(), "External")
        self.lib.resolve(self.uid, "keep")
        self.lib.scan()
        self.assertEqual(next(target.glob("Finder-*.txt")).read_text(), "External")
        self.assertIn("Hello", txt.read_text())
        self.assertFalse(self.lib.issues)
        self.root.rename(self.base / "offline")
        with self.assertRaises(ValueError):
            self.lib.scan()
        self.assertEqual(self.lib.entries()[0]["title"], "Physics 2")

    def test_legacy_migration_and_duplicate_resolution(self):
        old = LectureLibrary(self.lib.directory, "Transcribo Beta")
        first = self.publish(lib=old)
        self.publish(uid="d"*32, lib=old)
        self.lib.scan()
        self.assertTrue(any(x["reason"] == DUPLICATE for x in self.lib.issues))
        self.lib.rename("d"*32, "Other")
        self.lib.scan()
        self.assertTrue((first / META).exists())
        self.assertFalse(self.lib.issues)
        self.assertTrue((self.base / "support" / "before-portable-library" / self.uid / "document.json").exists())
        self.assertEqual(len(self.lib.entries()), 2)

    def test_invalid_folders_remain_untouched(self):
        folder = self.publish()
        (self.root / "escape").symlink_to(self.base)
        bad = self.root / "malformed"
        bad.mkdir()
        (bad / META).write_text("{")
        trick = self.root / "trick"
        trick.mkdir()
        info = json.loads((folder / META).read_text())
        info["id"] = "c"*32
        info["media"]["0"] = "../../sample.mp3"
        (trick / META).write_text(json.dumps(info))
        self.lib.scan()
        self.assertEqual(len(self.lib.issues), 2)
        self.assertEqual(len(self.lib.entries()), 1)
        self.assertEqual((bad / META).read_text(), "{")

    def test_no_resurrection_after_deletion(self):
        folder = self.publish()
        self.lib.forget(self.uid, self.lib.record(self.uid))
        shutil.move(self.lib.directory / self.uid, self.base / "trash")
        self.lib.scan()
        self.assertEqual(self.lib.entries(), [])
        self.assertTrue(folder.exists())

    def test_copy_refuses_occupied_destination(self):
        self.publish()
        dest = self.second / "Transcribo Beta"
        dest.mkdir()
        (dest / "preserve").write_bytes(b"original")
        with self.assertRaises(ValueError):
            self.lib.switch(str(self.second), True)
        self.assertEqual(self.settings.output_directory(), self.root)
        self.assertEqual((dest / "preserve").read_bytes(), b"original")

    def test_external_plain_rename_tracks_the_same_entry(self):
        folder = self.root / "Reading"
        folder.mkdir()
        (folder / "reading.txt").write_text("Notes")
        self.lib.scan()
        uid = self.lib.entries()[0]["id"]
        folder.rename(self.root / "Chapter 1")
        self.lib.scan()
        self.assertEqual(len(self.lib.entries()), 1)
        self.assertEqual(self.lib.entry(uid)["title"], "Chapter 1")
        self.assertTrue((self.root / "Chapter 1" / "Chapter 1.txt").exists())

    def test_voice_only_and_duplicate_default_titles(self):
        for uid in (self.uid, "f"*32):
            local = self.lib.directory / uid
            local.mkdir()
            (local / "capture.json").write_text(json.dumps(dict(id=uid, created_at=1, title="Lezione 12.30",
                  language="it", duration=5, status="completed")))
            (local / "audio.wav").write_bytes(b"sample"*100)
            self.lib.publish_to_finder(uid, self.root, part_heading="Part {number}")
        self.assertEqual({e["title"] for e in self.lib.entries()}, {"Lezione 12.30", "Lezione 12.30 (2)"})
        self.lib.switch(str(self.second), True)
        self.assertEqual(len(self.lib.entries()), 2)
        for e in self.lib.entries():
            self.assertTrue(e["is_recording"] and e["has_audio"] and not e["has_transcript"])
            self.assertEqual(e["duration"], 5)
            self.assertTrue((self.lib.root / e["title"] / (e["title"] + ".wav")).exists())

    def test_old_merged_plain_text_and_parts(self):
        folder = self.root / "Merged"
        folder.mkdir()
        (folder / "01 - One.mp4").write_bytes(b"movie")
        (folder / "02 - Two.mp3").write_bytes(b"audio")
        (folder / "Notes.txt").write_text("-----------------\nParte 1\n-----------------\n\nHello\n\n-----------------\nParte 2\n-----------------\n\nWorld")
        self.lib.scan()
        entry, = self.lib.entries()
        self.assertEqual(self.lib.transcript(entry)["texts"], ["Hello", "World"])
        self.assertEqual([x["kind"] for x in entry["media"]], ["video", "audio"])

    def test_finder_events_setting_survives_relaunch(self):
        self.lib.auto_scan(False)
        reopened = FinderLibrary(self.lib.directory, self.settings)
        self.assertFalse(reopened.auto_scan())

    def test_wrong_library_does_not_replace_history(self):
        self.publish()
        with self.assertRaises(ValueError):
            self.lib.switch(str(self.root / "Physics"))
        self.assertIsNotNone(self.lib.entry(self.uid))

    def test_block_duplicate_upload_and_pending_merge(self):
        from unittest.mock import patch
        import io
        import importlib
        with patch("threading.Thread.start"), patch.dict("os.environ", {"TRANSCRIBER_DATA_DIR": str(self.base)}):
            module = importlib.import_module("app")
            manager = module.QueueManager()
        self.publish()
        def queue(title):
            return client.post("/api/jobs", data={"merge_requested": "true", "merge_name": title,
                "files": [(io.BytesIO(b"x"), "a.mp3"), (io.BytesIO(b"y"), "b.mp3")]})
        with patch.multiple(module, manager=manager, desktop_settings=self.settings, library=self.lib,
                            DESKTOP_TOKEN=None, UPLOAD_DIR=self.base):
            client = module.app.test_client()
            self.assertEqual(queue("PHYSICS").json["error"], DUPLICATE)
            self.assertEqual(queue("Combination").status_code, 201)
            self.assertEqual(queue("combination").json["error"], DUPLICATE)
            self.assertEqual(client.post("/api/archive", json={"action": "open", "path": str(self.second)}).status_code, 409)
            self.assertEqual(client.patch("/api/library/" + self.uid, json={"title":"Combination"}).status_code, 400)
