import json
import tempfile
import unittest
from pathlib import Path

from lecture_library import LectureLibrary
from speaker_diarization import assign_speakers
from transcript_export import render_transcript
from transcript_timing import timed_cues


def word(text, start, end):
    return {"word": text, "startTime": start, "endTime": end}


def turn(speaker, start, end):
    return {"speaker": speaker, "start": start, "end": end}


class SpeakerDiarizationTests(unittest.TestCase):
    def test_completed_live_recording_keeps_speakers_and_renames(self):
        with tempfile.TemporaryDirectory() as temporary:
            library = LectureLibrary(Path(temporary))
            entry_id = "4" * 32
            capture = library.directory / entry_id
            capture.mkdir(parents=True)
            details = {"title": "Live", "created_at": 1, "language": "en", "status": "recording"}
            (capture / "capture.json").write_text(json.dumps(details))
            (capture / "live.txt").write_text("Hello. Goodbye.")
            (capture / "live-words.json").write_text(json.dumps([word("Hello", 0.1, 0.4), word("Goodbye", 1.1, 1.4)]))
            (capture / "live-speakers.json").write_text(json.dumps({"profile": "Low", "turns": [turn("1", 0, 0.5), turn("2", 1, 1.5)]}))
            library.finalize_live_speakers(library.entry(entry_id))
            self.assertFalse((capture / "document.json").exists())
            (capture / "capture.json").write_text(json.dumps({**details, "status": "completed"}))
            entry = library.entry(entry_id)
            library.finalize_live_speakers(entry)
            self.assertEqual(library.speaker_labels(entry), {"1": "Speaker 1", "2": "Speaker 2"})
            self.assertEqual(library.speaker_profile(entry), "Low")
            library.rename_speaker(entry, 1, "Doctor")
            library.finalize_live_speakers(entry)
            self.assertEqual(render_transcript(**library.export_source(entry)), "Doctor: Hello.\nSpeaker 2: Goodbye.\n")

    def test_live_smoothing_only_fills_a_short_gap_with_matching_neighbors(self):
        cues = [[{"from": i * 2, "to": i * 2 + 1, "start": i * .2, "end": i * .2 + .16} for i in range(3)]]
        ends = [turn("one", 0, .17), turn("one", .39, .6)]
        self.assertTrue(assign_speakers(cues, ends)[0][0][1]["uncertain"])
        result, _ = assign_speakers(cues, ends, smooth_live_gaps=True)
        self.assertEqual([cue["speaker"] for cue in result[0]], [1, 1, 1])
        for turns in ([ends[0], turn("two", .39, .6)],
                      ends + [turn("one", .2, .37), turn("two", .2, .37)]):
            result, _ = assign_speakers(cues, turns, smooth_live_gaps=True)
            self.assertTrue(result[0][1]["uncertain"])

    def test_speakers_follow_words_and_keep_ids_across_parts(self):
        first = "Uno due tre quattro."
        second = "Cinque sei."
        cues = [
            timed_cues(first, [word("Uno", 0.1, 0.2), word("due", 0.25, 0.5),
                               word("tre", 0.7, 0.8), word("quattro", 0.85, 1.1)], group_words=False),
            timed_cues(second, [word("Cinque", 0.1, 0.3), word("sei", 0.35, 0.5)], group_words=False),
        ]
        result, labels = assign_speakers(cues, [
            turn("voice-z", 6, 6.7), turn("voice-y", 0.55, 1.2), turn("voice-z", 0, 0.55),
        ], [0, 6], texts=[first, second])
        self.assertEqual(labels, {"1": "Speaker 1", "2": "Speaker 2"})
        self.assertEqual([(first[cue["from"]:cue["to"]], cue["speaker"]) for cue in result[0]],
                         [("Uno due", 1), ("tre quattro.", 2)])
        self.assertEqual(result[1], [{"from": 0, "to": len(second), "start": 0.1, "end": 0.5, "speaker": 1}])

    def test_competing_voices_are_uncertain_and_unavailable_parts_keep_existing_labels(self):
        cues = [[{"from": 0, "to": 4, "start": 0.0, "end": 2.0}],
                [{"from": 0, "to": 5, "start": 0.0, "end": 1.0, "speaker": 7}]]
        result, labels = assign_speakers(cues, [
            turn("one", 0, 2), turn("two", 0.1, 2),
        ], [0.0, None], approximate=[True, True])
        self.assertEqual(result[0], [{**cues[0][0], "uncertain": True}])
        self.assertEqual(result[1], cues[1])
        self.assertEqual(labels, {"7": "Speaker 7"})

    def test_rename_and_inline_edit_keep_attributed_exports_and_word_offsets(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            library = LectureLibrary(root / "library")
            entry_id = "a" * 32
            text = "  Uno due tre quattro.  "
            words = [word("Uno", 0.1, 0.2), word("due", 0.25, 0.5),
                     word("tre", 0.7, 0.8), word("quattro", 0.85, 1.1)]
            library.save_document(entry_id, {"texts": [text], "title": "Lezione", "language": "it"},
                                  created_at=1, model="Nemotron", cues=[timed_cues(text, words)],
                                  word_cues=[timed_cues(text, words, group_words=False)])
            entry = library.entry(entry_id)
            source = library.transcript(entry)
            precise = library.word_cues(entry, normalized=True, source=source)
            self.assertEqual(precise[0][0]["from"], 0)
            assigned, labels = assign_speakers(
                precise, [turn("one", 0, 0.6), turn("two", 0.6, 1.2)], texts=[text.strip()],
            )
            library.save_speakers(entry, assigned, labels)
            self.assertIsNone(library.speaker_profile(entry))  # Earlier betas have no profile.
            library.save_speakers(entry, assigned, labels, speaker_profile="Fast32")
            library.rename_speaker(entry, 1, "Doctor <team>")
            self.assertEqual(library.cues(entry)[0][0]["from"], 2)
            self.assertEqual(library.parts(entry, library.transcript(entry))[0]["cues"][0]["from"], 0)
            self.assertEqual(library.transcript(entry)["texts"], [text])
            self.assertEqual(render_transcript(**library.export_source(entry)),
                             "Doctor <team>: Uno due\nSpeaker 2: tre quattro.\n")
            self.assertEqual(render_transcript(**library.export_source(entry), output_format="md"),
                             "Doctor <team>: Uno due\nSpeaker 2: tre quattro.\n")
            html = render_transcript(**library.export_source(entry), output_format="html")
            self.assertIn('style="color:#1d4ed8"><strong>Doctor &lt;team&gt;:</strong> Uno due', html)
            self.assertIn('style="color:#9d174d"><strong>Speaker 2:</strong>', html)

            part = library.parts(entry, library.transcript(entry))[0]
            edited = library.edit_transcript(entry, [(0, library.review_revision(part), "Uno due tre nuovo.")])
            self.assertTrue(edited)
            self.assertEqual(library.speaker_profile(entry), "Fast32")
            self.assertEqual(library.speaker_labels(entry), {"1": "Doctor <team>", "2": "Speaker 2"})
            self.assertEqual(render_transcript(**library.export_source(entry)),
                             "Doctor <team>: Uno due\nSpeaker 2: tre nuovo.\n")
            self.assertEqual(library.word_cues(entry)[0][-1]["from"], len("Uno due tre "))
            self.assertEqual(library.word_cues(entry)[0][-1]["end"], 1.1)
            location = library.publish_to_finder(entry_id, root, part_heading="Part {number}")
            self.assertEqual((location / "Lezione.txt").read_text(),
                             "Doctor <team>: Uno due\nSpeaker 2: tre nuovo.\n")


if __name__ == "__main__":
    unittest.main()
