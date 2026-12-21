"""Run with python -m unittest -v. All video fixtures are generated locally."""
import io
import json
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path

import lastframe as qc


class OfflineTests(unittest.TestCase):
    def test_timestamp_rounding(self):
        self.assertEqual(qc.clock(3599.9999), "01:00:00.000")
        self.assertEqual(qc.clock(1 / 25), "00:00:00.040")

    def test_interleaved_events(self):
        log = [
            "[Parsed_metadata_1 @ a] lavfi.black_start=0",
            "[silencedetect @ b] silence_start: -0.01",
            "[Parsed_metadata_2 @ a] lavfi.black_end=4e-2",
            "[silencedetect @ b] silence_end: 1.5 | silence_duration: 1.5",
            "[Parsed_metadata_1 @ a] lavfi.black_start=1.96",
        ]
        self.assertEqual(list(qc.intervals(log, 2)), [
            ("black", 0, 0.04), ("silence", 0, 1.5), ("black", 1.96, 2)
        ])

    def test_captions_touch_without_overlapping(self):
        text = ("\ufeff1\r\n00:00:00,000 --> 00:00:01,000\r\n<i>Hello</i>\r\n\r\n"
                "2\r\n00:00:01.000 --> 00:00:02.000\r\nWorld")
        self.assertEqual(qc.captions(text, 2, 5), ([], 2))

    def test_multiple_flags_per_cue(self):
        text = ("1\n00:00:00,000 --> 00:00:02,000\nHi\n\n"
                "2\n00:00:01,800 --> 00:00:02,200\nToo much text here")
        flags, count = qc.captions(text, 2, 20)
        self.assertEqual((len(flags), count), (1, 2))
        for word in ["Overlaps", "beyond", "characters/sec"]:
            self.assertIn(word, flags[0]["details"])
        self.assertNotIn("Too much text", str(flags))

    def test_reversed_empty_and_out_of_order(self):
        flags, _ = qc.captions("00:00:02,000 --> 00:00:03,000\nHi\n\n"
                               "00:00:01,000 --> 00:00:00,000", 4, 20)
        for word in ["End time", "empty", "out of order"]:
            self.assertIn(word, flags[0]["details"])

    def test_malformed_input(self):
        for text in ["", "not captions", "00:00:60,000 --> 00:01:02,000\nBad"]:
            with self.assertRaisesRegex(ValueError, "SRT block"):
                qc.captions(text, 2, 20)

    def test_html_escaping_and_no_overwrite(self):
        report = dict(
            video=dict(name='<script>alert("x")</script>.mp4', width=160, height=90,
                       duration=3, fps=25, codec="h264", audio=None),
            issues=[], settings=dict(db=-45, silence=1.5, cps=20), captions=None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            video = Path(tmp) / "movie.mp4"
            first = qc.save_report(report, video)
            page = first.read_text(encoding="utf-8")
            self.assertNotIn("<script>alert", page)
            self.assertIn("&lt;script&gt;", page)
            self.assertIn("No issues flagged", page)
            self.assertNotEqual(qc.save_report(report, video), first)
            with self.assertRaises(ValueError):
                qc.save_report(report, video, first)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg required")
class ExportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "test reel.mp4"

    def export(self, black=None, audio="sine=frequency=440:duration=3"):
        video = "color=c=yellow:size=160x90:rate=25:d=3"
        if black:
            video += f",drawbox=c=black:t=fill:enable='{black}'"
        cmd = ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", video]
        if audio:
            cmd += ["-f", "lavfi", "-i", audio, "-c:a", "aac"]
        subprocess.run(cmd + ["-c:v", "mpeg4", "-pix_fmt", "yuv420p", str(self.path)], check=True)

    def test_clean_video(self):
        self.export()
        self.assertEqual(qc.analyse(self.path)["issues"], [])

    def test_flash_last_frame_and_silence(self):
        self.export("eq(n,25)+eq(n,74)", "sine=duration=3,volume=0:enable='gte(t,1)'")
        report = qc.analyse(self.path)
        picture = [item for item in report["issues"] if item["kind"] == "black"]
        self.assertEqual([(item["start"], item["end"]) for item in picture],
                         [(1.0, 1.04), (2.96, 3.0)])
        self.assertEqual(picture[-1]["title"], "Black ending")
        silence = [item for item in report["issues"] if item["kind"] == "silence"]
        self.assertEqual(len(silence), 1)
        self.assertAlmostEqual(silence[0]["start"], 1, delta=0.06)
        self.assertAlmostEqual(silence[0]["end"], 3, delta=0.06)

    def test_audio_ends_early(self):
        self.export(audio="sine=duration=1")
        self.assertEqual(qc.analyse(self.path)["issues"][0]["title"], "Audio ends early")

    def test_missing_audio_json_and_exit_code(self):
        self.export(audio=None)
        captured = io.StringIO()
        with redirect_stdout(captured), redirect_stderr(io.StringIO()):
            code = qc.main([str(self.path), "--json", "--fail-on-findings"])
        self.assertEqual(code, 1)
        report = json.loads(captured.getvalue())
        self.assertEqual(report["issues"][0]["title"], "No audio track")
        self.assertNotIn(str(self.path.parent), str(report))
        self.assertFalse(list(self.path.parent.glob("*.html")))

    def test_errors_are_not_clean_passes(self):
        self.path.write_bytes(b"broken export")
        with redirect_stderr(io.StringIO()):
            self.assertEqual(qc.main([str(self.path), "--json"]), 2)
            self.assertEqual(qc.main([str(self.path), "--cps", "0"]), 2)


if __name__ == "__main__":
    unittest.main()
