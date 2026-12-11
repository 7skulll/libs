"""Unit and FFmpeg integration tests for libs.media_kit."""
from __future__ import annotations

import pathlib
import shutil
import subprocess
import tempfile
import unittest

from libs.core.errors import InputInvalidError, SourceUnavailableError
from libs.media_kit import (
    build_export_ffmpeg_args,
    check_shot_variation,
    compute_beat_alignment,
    detect_beats,
    detect_black_frames,
    detect_silences,
    duration_frames_from_ts,
    extract_frame,
    file_fingerprint,
    find_high_energy_offset,
    format_srt_timestamp,
    frames_to_tc,
    frames_to_ts,
    generate_srt,
    get_media_profile,
    measure_loudness,
    merge_subtitle_cues,
    normalize_audio_loudness,
    parse_srt_timestamp,
    parse_time_range,
    parse_time_to_seconds,
    plan_sample_timestamps,
    probe_audio,
    probe_media,
    score_slideshow_risk,
    seconds_to_ts,
    synthesize_pulse_wav,
    trim_media,
    ts_to_frames,
    ts_to_seconds,
    validate_timeline_cuts,
    verify_video_output,
    write_srt,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


class MediaKitPureTests(unittest.TestCase):
    def test_timebase_and_timecode_math(self) -> None:
        self.assertEqual(seconds_to_ts(1.5, "1/24000"), 36000)
        self.assertAlmostEqual(ts_to_seconds(36000, "1/24000"), 1.5, places=6)
        self.assertEqual(frames_to_ts(12, "1/24000", fps=24), 12000)
        self.assertEqual(ts_to_frames(12000, "1/24000", fps=24), 12)
        self.assertEqual(duration_frames_from_ts(0, 24000, "1/24000", fps=24, speed=2.0), 12)
        self.assertEqual(frames_to_tc(24 * 65 + 12, fps=24), "01:05:12")
        self.assertEqual(frames_to_tc(24 * 3661 + 5, fps=24), "01:01:01:05")
        self.assertAlmostEqual(parse_time_to_seconds("00:04:12", fps=24), 4.5)
        self.assertAlmostEqual(parse_time_to_seconds("48帧", fps=24), 2.0)
        self.assertEqual(parse_time_range("1s~5s"), (1.0, 5.0))

        with self.assertRaises(InputInvalidError):
            parse_time_range("5s-1s")

    def test_media_profiles_and_export_args(self) -> None:
        prof = get_media_profile("vertical_1080p")
        self.assertEqual((prof["width"], prof["height"]), (1080, 1920))
        args = build_export_ffmpeg_args("vertical_1080p", target_lufs=-14.0)
        self.assertIn("yuv420p", args)
        self.assertIn("-af", args)
        self.assertTrue(any("loudnorm=I=-14.0" in a for a in args))

        with self.assertRaises(InputInvalidError):
            get_media_profile("nonexistent")

    def test_beat_alignment(self) -> None:
        res = compute_beat_alignment(4.0, target_cut_frames=48, fps=24)
        self.assertEqual(res["timeline_start_frames"], 0)
        self.assertAlmostEqual(res["source_in_sec"], 2.0, places=4)
        self.assertAlmostEqual(res["frame_error"], 0.0, places=4)

        delayed = compute_beat_alignment(1.0, target_cut_frames=48, fps=24)
        self.assertEqual(delayed["source_in_sec"], 0.0)
        self.assertEqual(delayed["timeline_start_frames"], 24)
        self.assertAlmostEqual(delayed["frame_error"], 0.0, places=4)

    def test_subtitles_and_srt(self) -> None:
        self.assertEqual(format_srt_timestamp(3661.25), "01:01:01,250")
        self.assertAlmostEqual(parse_srt_timestamp("01:01:01,250"), 3661.25)

        merged = merge_subtitle_cues(
            [
                {"start_sec": 2.0, "end_sec": 4.0, "text": "第二句"},
                {"start_sec": 0.5, "end_sec": 2.5, "text": "第一句"},
            ],
            total_duration_sec=3.5,
        )
        self.assertEqual(len(merged), 2)
        self.assertEqual(merged[0]["text"], "第一句")
        self.assertEqual(merged[0]["end_sec"], 2.0)
        self.assertEqual(merged[1]["end_sec"], 3.5)

        srt_text = generate_srt(merged)
        self.assertIn("00:00:00,500 --> 00:00:02,000", srt_text)

        with tempfile.TemporaryDirectory() as td:
            out = write_srt(merged, pathlib.Path(td) / "sub.srt")
            self.assertEqual(out.read_text(encoding="utf-8"), srt_text)

    def test_pre_render_validators_and_sampling(self) -> None:
        ts = plan_sample_timestamps(10.0, step_sec=2.0, max_frames=4)
        self.assertLessEqual(len(ts), 4)
        self.assertEqual(ts, sorted(ts))

        ok = validate_timeline_cuts([{"source": "a.mp4", "in_sec": 0.0, "out_sec": 3.0}])
        self.assertTrue(ok["ok"])
        self.assertEqual(ok["total_duration_sec"], 3.0)

        bad = validate_timeline_cuts([{"source": "", "in_sec": 3.0, "out_sec": 1.0}])
        self.assertFalse(bad["ok"])

        risk = score_slideshow_risk(
            [
                {"media_type": "image", "duration_sec": 8.0},
                {"media_type": "video", "duration_sec": 2.0},
            ]
        )
        self.assertEqual(risk["risk_level"], "high")
        self.assertEqual(risk["long_stills"], [0])

        var = check_shot_variation(
            [
                {"shot_type": "closeup", "source": "a.mp4"},
                {"shot_type": "closeup", "source": "a.mp4"},
                {"shot_type": "closeup", "source": "a.mp4"},
            ],
            max_consecutive_same_shot=2,
        )
        self.assertFalse(var["ok"])

    def test_missing_and_empty_file_diagnostics(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            empty = pathlib.Path(td) / "empty.mp4"
            empty.write_bytes(b"")
            with self.assertRaisesRegex(InputInvalidError, "empty_file"):
                probe_media(empty)
            with self.assertRaisesRegex(InputInvalidError, "missing_file"):
                probe_media(pathlib.Path(td) / "nope.mp4")
            with self.assertRaises(SourceUnavailableError):
                probe_media(
                    self._make_dummy_file(pathlib.Path(td) / "x.bin"),
                    ffprobe_bin="nonexistent_ffprobe_binary_xyz",
                )

    @staticmethod
    def _make_dummy_file(path: pathlib.Path) -> pathlib.Path:
        path.write_bytes(b"dummy")
        return path


@unittest.skipUnless(HAS_FFMPEG, "ffmpeg/ffprobe required")
class MediaKitFFmpegTests(unittest.TestCase):
    def test_pulse_wav_beats_energy_probe_and_loudness(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_path = pathlib.Path(td) / "pulse.wav"
            synth = synthesize_pulse_wav(wav_path, bpm=120.0, duration_sec=4.0, first_beat_sec=0.5)
            self.assertTrue(file_fingerprint(wav_path).startswith("fp_"))

            ap = probe_audio(wav_path)
            self.assertAlmostEqual(ap["duration_sec"], 4.0, delta=0.05)
            self.assertEqual(ap["channels"], 2)

            beats = detect_beats(wav_path)
            self.assertGreaterEqual(len(beats["beat_times_sec"]), 4)
            self.assertAlmostEqual(beats["bpm"], 120.0, delta=4.0)
            self.assertAlmostEqual(beats["beat_times_sec"][0], synth["expected_beat_times_sec"][0], delta=0.03)

            energy = find_high_energy_offset(wav_path, window_sec=1.5)
            self.assertGreaterEqual(energy["offset_sec"], 0.0)
            self.assertGreater(energy["rms_energy"], 0.0)

            loud = measure_loudness(wav_path)
            self.assertIsNotNone(loud["integrated_lufs"])

            norm_path = normalize_audio_loudness(wav_path, pathlib.Path(td) / "norm.wav", target_lufs=-16.0)
            self.assertTrue(norm_path.is_file())
            norm_loud = measure_loudness(norm_path)
            self.assertIsNotNone(norm_loud["integrated_lufs"])

    def test_video_probe_extract_trim_verify_black_and_silence(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            vid = pathlib.Path(td) / "sample.mp4"
            # Generate 2s black video + 440Hz sine tone (1s) + 1s silence
            cmd = [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                "color=c=black:s=320x180:r=24:d=2",
                "-f",
                "lavfi",
                "-i",
                "aevalsrc='if(lt(t,1),0.3*sin(2*PI*440*t),0)':s=48000:d=2",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(vid),
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            self.assertEqual(proc.returncode, 0, proc.stderr)

            info = probe_media(vid, count_frames=True)
            self.assertEqual((info["width"], info["height"]), (320, 180))
            self.assertEqual(info["pix_fmt"], "yuv420p")
            self.assertTrue(info["has_audio"])
            self.assertGreaterEqual(info["actual_frames"], 45)

            frame = extract_frame(vid, 0.5, pathlib.Path(td) / "frame.jpg", width=160)
            self.assertTrue(frame.is_file() and frame.stat().st_size > 0)

            blacks = detect_black_frames(vid, min_duration_sec=1.0)
            self.assertGreaterEqual(len(blacks), 1)

            sil = detect_silences(vid, min_duration_sec=0.5, total_duration_sec=info["duration_sec"])
            self.assertGreaterEqual(len(sil["silences"]), 1)
            self.assertIsNotNone(sil["max_volume_db"])

            trimmed = trim_media(
                vid,
                pathlib.Path(td) / "trimmed.mp4",
                start_sec=0.25,
                end_sec=1.25,
                reencode=True,
                fps=24,
            )
            verified = verify_video_output(
                trimmed,
                expected_width=320,
                expected_height=180,
                expected_pix_fmt="yuv420p",
                min_duration_sec=0.9,
                require_audio=True,
            )
            self.assertTrue(verified["ok"], verified["issues"])


if __name__ == "__main__":
    unittest.main()
