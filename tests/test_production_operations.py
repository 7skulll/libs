"""Public contracts for reusable production operations."""
from __future__ import annotations

import importlib.util
import io
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest
import wave

from libs.content_kit import check_text_length, count_text
from libs.core.errors import BudgetExceededError, ContractViolationError, InputInvalidError
from libs.document_kit import parse_markdown_outline, render_pdf_region
from libs.image_kit import encode_image_to_limit, fit_text_in_box, plan_image_fit
from libs.media_kit import (
    AudioDucking,
    AudioTrack,
    change_audio_tempo,
    combine_bilingual_cues,
    composite_chroma_key,
    concatenate_audio,
    concatenate_videos,
    mix_audio_tracks,
    mux_video_audio,
    parse_subtitles,
    probe_media,
    read_subtitles,
    render_image_clip,
    schedule_subtitle_cues,
    write_webvtt,
)


class ProductionPureTests(unittest.TestCase):
    def test_text_measures_and_inclusive_bounds(self):
        text = "中文 don't 12,300.5 👩‍💻"
        counts = count_text(text)
        self.assertEqual((counts["cjk_chars"], counts["en_words"], counts["num_groups"]), (2, 1, 1))
        self.assertEqual(counts["social_count"], 7)
        self.assertEqual(check_text_length(text, minimum=7, maximum=7)["status"], "ok")
        self.assertEqual(check_text_length(text, maximum=5)["difference"], 2)
        self.assertEqual(check_text_length("", minimum=1, maximum=2)["status"], "under")
        with self.assertRaises(InputInvalidError):
            check_text_length(text, maximum=10, metric="unknown")

    def test_cover_focus_and_aligned_contain(self):
        cover = plan_image_fit((1000, 500), (100, 100), mode="cover", focus=(1, 0.5))
        self.assertEqual(cover["source_box"], (500, 0, 1000, 500))
        contain = plan_image_fit((500, 300), (240, 320), alignment=2)
        self.assertEqual(contain["resized_size"], (240, 144))
        self.assertEqual(contain["offset"], (0, 88))
        with self.assertRaises(InputInvalidError):
            plan_image_fit((500, 300), (239, 320), alignment=2)

    def test_subtitle_parse_and_bilingual_vtt_roundtrip(self):
        cues = parse_subtitles("\ufeff1\r\n00:00:00,100 --> 00:00:01,250\r\n甲\r\n乙",
                               subtitle_format="srt")
        result = combine_bilingual_cues(cues, ["English"], translation_first=True)
        self.assertEqual(result[0]["text"], "English\n甲\n乙")
        self.assertEqual(cues[0]["text"], "甲\n乙")
        with tempfile.TemporaryDirectory() as tmp:
            path = write_webvtt(result, Path(tmp) / "out.vtt")
            self.assertEqual(read_subtitles(path), result)
            with self.assertRaises(BudgetExceededError):
                read_subtitles(path, max_bytes=8)
        with self.assertRaises(InputInvalidError):
            combine_bilingual_cues(cues, [])
        with self.assertRaises(InputInvalidError):
            parse_subtitles("1\n00:00:00,100 --> 00:00:00,000\nBad time", subtitle_format="srt")

    def test_vtt_settings_ass_escapes_and_cue_scheduling(self):
        vtt = "WEBVTT\n\nNOTE ignored\n\ncue-id\n00:01.000 --> 00:02.000 line:50%\n<v Lee>Hi"
        self.assertEqual(parse_subtitles(vtt, subtitle_format="vtt")[0]["text"], "<v Lee>Hi")
        ass = ("[Events]\nFormat: Start, End, Style, Text\n"
               "Dialogue: 0:00:01.00,0:00:02.50,Default,{\\i1}Hello, world\\NHi")
        cue = parse_subtitles(ass, subtitle_format="ass")[0]
        self.assertEqual(cue, {"start_sec": 1, "end_sec": 2.5, "text": "Hello, world\nHi"})
        scheduled = schedule_subtitle_cues(["A", "B"], [0.5, 1.0], start_sec=1, gap_sec=0.25)
        self.assertEqual([(cue["start_sec"], cue["end_sec"]) for cue in scheduled],
                         [(1, 1.5), (1.75, 2.75)])
        with self.assertRaises(InputInvalidError):
            schedule_subtitle_cues(["A"], [float("nan")])

    @unittest.skipUnless(importlib.util.find_spec("markdown_it"), "markdown-it-py is optional")
    def test_markdown_outline_keeps_nested_lists_and_heading_order(self):
        outline = parse_markdown_outline("# One\n- First\n  - Nested\n- Next\n### Child\n# Two\n")
        self.assertEqual([node["text"] for node in outline], ["One", "Two"])
        children = outline[0]["children"]
        self.assertEqual([node["text"] for node in children], ["First", "Next", "Child"])
        self.assertEqual(children[0]["children"][0]["text"], "Nested")


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow is optional")
class ImageProductionTests(unittest.TestCase):
    def test_image_encoding_handles_alpha_and_impossible_budget(self):
        from PIL import Image

        source = io.BytesIO()
        Image.new("RGBA", (30, 20), (0, 0, 0, 0)).save(source, format="PNG")
        result = encode_image_to_limit(source.getvalue(), max_bytes=2, min_quality=50, max_quality=52)
        self.assertFalse(result["within_limit"])
        self.assertEqual(result["size_bytes"], len(result["data"]))
        with Image.open(io.BytesIO(result["data"])) as output:
            self.assertEqual(output.getpixel((12, 12)), (255, 255, 255))
        with self.assertRaises(BudgetExceededError):
            encode_image_to_limit(source.getvalue(), max_bytes=10_000, max_pixels=10)
        self.assertEqual(encode_image_to_limit(source.getvalue(), max_bytes=10_000)["quality"], 95)

    def test_text_fits_using_ink_bounds(self):
        from PIL import ImageFont

        try:
            font = ImageFont.truetype("DejaVuSans.ttf", 12)
        except OSError:
            fallback = Path("/System/Library/Fonts/Helvetica.ttc")
            if not fallback.is_file():
                self.skipTest("no example font installed")
            font = ImageFont.truetype(str(fallback), 12)
        fit = fit_text_in_box("Hello\nWorld", font.path, (96, 55), min_size=5, max_size=40)
        self.assertTrue(fit["fits"])
        self.assertLess(fit["font_size"], 40)
        self.assertFalse(fit_text_in_box("Hello", font.path, (1, 1), min_size=10, max_size=12)["fits"])


@unittest.skipUnless(importlib.util.find_spec("pymupdf"), "PyMuPDF is optional")
class PdfProductionTests(unittest.TestCase):
    def test_render_pdf_region_bounds_and_rotation(self):
        import pymupdf

        with tempfile.TemporaryDirectory() as tmp, pymupdf.open() as document:
            path = Path(tmp) / "fixture.pdf"
            page = document.new_page(width=100, height=150)
            page.draw_rect(pymupdf.Rect(0, 0, 50, 50), color=None, fill=(1, 0, 0))
            page.set_rotation(90)
            document.save(path)
            png = render_pdf_region(path, page_number=1, box=(110, 5, 140, 25), dpi=72)
            self.assertEqual(struct.unpack(">II", png[16:24]), (30, 20))
            if importlib.util.find_spec("PIL"):
                from PIL import Image
                with Image.open(io.BytesIO(png)) as image:
                    self.assertEqual(image.getpixel((10, 10)), (255, 0, 0))
            with self.assertRaises(InputInvalidError):
                render_pdf_region(path, page_number=1, box=(0, 0, 151, 100))
            with self.assertRaises(BudgetExceededError):
                render_pdf_region(path, page_number=1, max_pixels=20)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg is optional")
class AudioVideoProductionTests(unittest.TestCase):
    @staticmethod
    def generate(path: Path, *args: str) -> None:
        subprocess.run(["ffmpeg", "-v", "error", *args, str(path)], check=True, capture_output=True, timeout=20)

    def test_mix_duration_ducking_and_failed_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            music, voice, plain, ducked = (folder / f"{name}.wav" for name in ("music", "voice", "plain", "ducked"))
            self.generate(music, "-f", "lavfi", "-i", "sine=f=330:d=0.3:r=48000")
            self.generate(voice, "-f", "lavfi", "-i", "sine=f=660:d=0.3:r=48000")
            tracks = [AudioTrack(music, gain=0.3, loop=True), AudioTrack(voice, start_sec=0.3, gain=3)]
            mix_audio_tracks(tracks, plain, duration_sec=1.0, channels=1)
            mix_audio_tracks(tracks, ducked, duration_sec=1.0, channels=1,
                             ducking=AudioDucking(0, 1, threshold=0.01))
            with wave.open(str(ducked), "rb") as file:
                self.assertEqual((file.getnframes(), file.getframerate(), file.getnchannels()), (48000, 48000, 1))
            self.assertNotEqual(ducked.read_bytes(), plain.read_bytes())
            broken = folder / "broken.wav"
            broken.write_text("invalid media")
            previous = ducked.read_bytes()
            with self.assertRaises(ContractViolationError):
                mix_audio_tracks([AudioTrack(broken)], ducked, duration_sec=1)
            self.assertEqual(ducked.read_bytes(), previous)
            self.assertFalse(list(folder.glob(".ducked.*")))

    def test_audio_concat_resamples_and_tempo_changes_duration(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            first, second, joined, faster = (folder / f"{name}.wav" for name in ("a", "b", "join", "fast"))
            self.generate(first, "-f", "lavfi", "-i", "sine=d=0.5:r=44100")
            self.generate(second, "-f", "lavfi", "-i", "sine=d=0.5:r=22050")
            concatenate_audio([first, second], joined, sample_rate=48000, channels=2)
            with wave.open(str(joined), "rb") as file:
                self.assertEqual((file.getnframes(), file.getnchannels()), (48000, 2))
            change_audio_tempo(joined, faster, factor=2)
            with wave.open(str(faster), "rb") as file:
                self.assertAlmostEqual(file.getnframes() / file.getframerate(), 0.5, delta=0.03)

    def test_chroma_key_overlay_ends_with_foreground(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            fg, bg, out = folder / "fg.mp4", folder / "bg.mp4", folder / "result.mp4"
            self.generate(fg, "-f", "lavfi", "-i", "color=lime:s=96x64:d=0.6",
                          "-f", "lavfi", "-i", "sine=d=0.4", "-c:v", "libx264", "-c:a", "aac")
            self.generate(bg, "-f", "lavfi", "-i", "color=blue:s=64x96:d=0.2", "-c:v", "libx264")
            composite_chroma_key(fg, bg, out, width=96, height=64, timeout_seconds=15)
            info = probe_media(out)
            self.assertAlmostEqual(info["duration_sec"], 0.6, delta=0.16)
            pixel = subprocess.check_output(
                ["ffmpeg", "-v", "error", "-i", str(out), "-vf", "scale=1:1", "-frames:v", "1",
                 "-pix_fmt", "rgb24", "-f", "rawvideo", "-"], timeout=15)
            self.assertGreater(pixel[2], 200)

    def test_render_image_clip_and_concatenate_videos_audio_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            img = folder / "still.png"
            still_clip = folder / "still.mp4"
            av_clip = folder / "av.mp4"
            joined_drop = folder / "joined_drop.mp4"
            joined_keep = folder / "joined_keep.mp4"

            self.generate(img, "-f", "lavfi", "-i", "color=red:s=160x90:d=1", "-frames:v", "1")
            render_image_clip(img, still_clip, duration_sec=0.8, width=128, height=192, fps=24, fit_mode="cover")
            still_info = probe_media(still_clip)
            self.assertEqual((still_info["width"], still_info["height"]), (128, 192))
            self.assertEqual(still_info["pix_fmt"], "yuv420p")
            self.assertFalse(still_info["has_audio"])
            self.assertAlmostEqual(still_info["duration_sec"], 0.8, delta=0.15)

            self.generate(
                av_clip,
                "-f", "lavfi", "-i", "color=blue:s=240x180:r=30:d=0.8",
                "-f", "lavfi", "-i", "sine=f=440:d=0.8:r=44100",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            )

            # audio_mode='drop': normalizes mixed sizes/fps and strips audio
            concatenate_videos(
                [still_clip, av_clip], joined_drop, width=128, height=192, fps=24, fit_mode="contain", audio_mode="drop"
            )
            drop_info = probe_media(joined_drop)
            self.assertEqual((drop_info["width"], drop_info["height"]), (128, 192))
            self.assertFalse(drop_info["has_audio"])
            self.assertAlmostEqual(drop_info["duration_sec"], 1.6, delta=0.25)

            # audio_mode='keep': preserves audio on av_clip and pads matching silence for audio-less still_clip
            concatenate_videos(
                [still_clip, av_clip], joined_keep, width=128, height=192, fps=24, audio_mode="keep"
            )
            keep_info = probe_media(joined_keep)
            self.assertTrue(keep_info["has_audio"])
            self.assertAlmostEqual(keep_info["duration_sec"], 1.6, delta=0.25)

            with self.assertRaises(InputInvalidError):
                concatenate_videos([], joined_drop, width=128, height=192)
            with self.assertRaises(InputInvalidError):
                render_image_clip(img, still_clip, duration_sec=0.5, width=127, height=192)

    def test_mux_video_audio_mismatch_policies_and_silent_track(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            vid = folder / "v.mp4"
            short_aud = folder / "short.wav"
            long_aud = folder / "long.wav"
            out_pad = folder / "pad.mp4"
            out_short = folder / "shortest.mp4"
            out_silent = folder / "silent.mp4"

            self.generate(
                vid,
                "-f", "lavfi", "-i", "color=green:s=128x128:r=24:d=1.2",
                "-f", "lavfi", "-i", "sine=f=220:d=1.2:r=48000",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
            )
            self.generate(short_aud, "-f", "lavfi", "-i", "sine=f=440:d=0.4:r=48000")
            self.generate(long_aud, "-f", "lavfi", "-i", "sine=f=440:d=2.0:r=48000")

            # pad_audio: short audio padded to match 1.2s video
            mux_video_audio(vid, short_aud, out_pad, mismatch_policy="pad_audio")
            pad_info = probe_media(out_pad)
            self.assertTrue(pad_info["has_audio"])
            self.assertAlmostEqual(pad_info["duration_sec"], 1.2, delta=0.2)

            # shortest: ends at 0.4s audio
            mux_video_audio(vid, short_aud, out_short, mismatch_policy="shortest")
            short_info = probe_media(out_short)
            self.assertAlmostEqual(short_info["duration_sec"], 0.4, delta=0.2)

            # error: rejects mismatch exceeding tolerance
            with self.assertRaises(InputInvalidError):
                mux_video_audio(vid, long_aud, folder / "err.mp4", mismatch_policy="error", duration_tolerance_sec=0.2)

            # audio_path=None: synthesizes silent AAC track matching video duration
            mux_video_audio(vid, None, out_silent)
            silent_info = probe_media(out_silent)
            self.assertTrue(silent_info["has_audio"])
            self.assertAlmostEqual(silent_info["duration_sec"], 1.2, delta=0.2)
