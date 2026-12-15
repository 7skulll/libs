"""Regression tests for Windows rendering fixes and render pipeline capabilities."""

from __future__ import annotations

import pathlib
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

import libs.media_kit as media_kit
import libs.motion_kit._legacy as legacy
from libs.core.errors import ContractViolationError, InputInvalidError
from libs.media_kit import (
    _smoke_test_encoder,
    concatenate_videos,
    render_image_clip,
    verify_video_output,
)
from libs.motion_kit import render_contact_sheet
from libs.motion_kit.html_render import (
    _build_webgl_args,
    _file_url_to_path,
    render_html_frames,
)

SIMPLE_HTML = """<!DOCTYPE html>
<html><body style="margin:0;background:#080C14;color:#F8FAFC;font-family:sans-serif;overflow:hidden;">
<div id="box" style="position:absolute;left:10%;top:20%;width:80%;height:60%;display:flex;align-items:center;justify-content:center;font-size:40px;">0</div>
<script>
window.seekFrame = function(frame) {
  document.getElementById('box').textContent = 'F' + frame;
};
</script></body></html>"""


def test_smoke_probe_uses_nvenc_safe_frame_size(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        seen.append(list(cmd))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(media_kit.subprocess, "run", fake_run)
    assert _smoke_test_encoder("ffmpeg", "h264_nvenc") is True
    assert seen, "ffmpeg smoke command was not invoked"
    joined = " ".join(seen[0])
    assert "256x256" in joined
    assert "64x64" not in joined


def test_file_url_to_path_roundtrip(tmp_path: pathlib.Path) -> None:
    target = tmp_path / "scene 01.html"
    target.write_text("<html></html>", encoding="utf-8")
    assert _file_url_to_path(target.as_uri()) == target.resolve()


def test_file_url_to_path_windows_drive_letter() -> None:
    if sys.platform != "win32":
        pytest.skip("Windows-specific file:// drive path handling")
    path = _file_url_to_path("file:///C:/Temp/a%20b.html")
    assert str(path).lower().replace("/", "\\") == str(pathlib.Path("C:/Temp/a b.html").resolve()).lower()


def test_build_webgl_args_hardware_backend() -> None:
    args = _build_webgl_args(True, "hardware")
    assert "--enable-webgl" in args
    assert "--ignore-gpu-blocklist" in args
    if sys.platform == "win32":
        assert "--enable-gpu" in args
        assert "--use-angle=d3d11" in args
        assert "--enable-gpu-rasterization" in args
    assert _build_webgl_args(False, "hardware") == []


def test_render_html_frames_surfaces_ffmpeg_stderr(tmp_path: pathlib.Path) -> None:
    out = tmp_path / "broken.mp4"
    with pytest.raises(ContractViolationError) as excinfo:
        render_html_frames(
            SIMPLE_HTML,
            out,
            width=640,
            height=360,
            fps=10,
            duration_frames=12,
            encoder="cpu",
            preset="definitely-not-a-real-preset",
            timeout_seconds=60.0,
        )
    message = str(excinfo.value)
    assert "ffmpeg failed" in message.lower()
    assert "preset" in message.lower() or "error" in message.lower()


def _make_clips(tmp_path: pathlib.Path) -> list[pathlib.Path]:
    clips: list[pathlib.Path] = []
    for idx, color in enumerate(((200, 30, 30), (30, 120, 220))):
        img = tmp_path / f"src_{idx}.png"
        Image.new("RGB", (160, 90), color).save(img)
        clips.append(
            render_image_clip(
                img,
                tmp_path / f"clip_{idx}.mp4",
                duration_sec=0.5,
                width=160,
                height=90,
                fps=10,
                crf=20,
                preset="veryfast",
            )
        )
    return clips


def test_concatenate_videos_copy_compatible_uses_stream_copy(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clips = _make_clips(tmp_path)
    calls: list[list[str]] = []
    real_export = media_kit._export_media

    def spy_export(args, output_path, **kwargs):
        calls.append(list(args))
        return real_export(args, output_path, **kwargs)

    monkeypatch.setattr(media_kit, "_export_media", spy_export)
    out = tmp_path / "joined_copy.mp4"
    result = concatenate_videos(
        clips,
        out,
        width=160,
        height=90,
        fps=10,
        encoder="cpu",
        copy_compatible=True,
    )
    assert result.exists()
    assert len(calls) == 1
    assert "-c" in calls[0] and "copy" in calls[0]
    ver = verify_video_output(out, expected_width=160, expected_height=90, expected_pix_fmt="yuv420p")
    assert ver["ok"] is True, ver["issues"]
    assert ver["probe"]["actual_frames"] == 10


def test_concatenate_videos_copy_compatible_falls_back_to_reencode(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clips = _make_clips(tmp_path)
    calls: list[list[str]] = []
    real_export = media_kit._export_media

    def spy_export(args, output_path, **kwargs):
        calls.append(list(args))
        return real_export(args, output_path, **kwargs)

    monkeypatch.setattr(media_kit, "_export_media", spy_export)
    out = tmp_path / "joined_scaled.mp4"
    concatenate_videos(
        clips,
        out,
        width=320,
        height=180,
        fps=10,
        encoder="cpu",
        copy_compatible=True,
    )
    assert len(calls) == 1
    assert "-filter_complex" in calls[0]
    assert not ("-c" in calls[0] and "copy" in calls[0])
    ver = verify_video_output(out, expected_width=320, expected_height=180, expected_pix_fmt="yuv420p")
    assert ver["ok"] is True, ver["issues"]


def test_concatenate_videos_encoder_validation_and_keep_audio(tmp_path: pathlib.Path) -> None:
    clips = _make_clips(tmp_path)
    with pytest.raises(InputInvalidError):
        concatenate_videos(clips, tmp_path / "bad.mp4", width=160, height=90, fps=10, encoder="bogus")
    out = tmp_path / "joined_audio.mp4"
    concatenate_videos(
        clips,
        out,
        width=160,
        height=90,
        fps=10,
        audio_mode="keep",
        encoder="cpu",
        copy_compatible=True,
    )
    ver = verify_video_output(out, expected_width=160, expected_height=90, expected_pix_fmt="yuv420p", require_audio=True)
    assert ver["ok"] is True, ver["issues"]


def test_render_contact_sheet_extracts_frames_concurrently(
    tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    img = tmp_path / "sheet_src.png"
    Image.new("RGB", (160, 90), (40, 80, 140)).save(img)
    video = render_image_clip(img, tmp_path / "sheet_src.mp4", duration_sec=1.0, width=160, height=90, fps=10)
    real_run = legacy._run_subprocess
    state = {"active": 0, "max": 0}
    lock = threading.Lock()

    def tracked(*args, **kwargs):
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        time.sleep(0.05)
        try:
            return real_run(*args, **kwargs)
        finally:
            with lock:
                state["active"] -= 1

    monkeypatch.setattr(legacy, "_run_subprocess", tracked)
    sheet = render_contact_sheet(video, tmp_path / "sheet.png", cols=2, rows=2, thumb_width=80)
    assert sheet["count"] == 4
    assert (tmp_path / "sheet.png").is_file()
    assert state["max"] >= 2
