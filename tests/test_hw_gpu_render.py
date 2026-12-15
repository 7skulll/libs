"""Tests for GPU/hardware encoder detection, lossless alpha codecs, and multi-process sharded HTML rendering."""

from __future__ import annotations

import pathlib
import pytest

from libs.core.errors import InputInvalidError, SourceUnavailableError
from libs.media_kit import build_video_encode_args, detect_hw_encoders, verify_video_output
from libs.motion_kit import (
    apply_color_grade,
    overlay_visual_layer,
    render_html_frames,
    render_motion_image_clip,
)

SIMPLE_HTML = """<!DOCTYPE html>
<html><body style="margin:0;background:transparent;">
<div id="box" style="width:160px;height:90px;display:flex;align-items:center;justify-content:center;font:bold 24px sans-serif;color:#F59E0B;">0</div>
<script>
window.seekFrame = function(frame, fps, props) {
  const el = document.getElementById('box');
  el.textContent = String(frame);
  el.style.transform = 'translateX(' + (frame * 2) + 'px)';
};
</script>
</body></html>"""


def test_detect_hw_encoders_and_build_args() -> None:
    info = detect_hw_encoders(refresh=True)
    assert "libx264" in info["available"]
    assert info["preferred_backend"] in {"nvenc", "videotoolbox", "qsv", "vaapi", "cpu"}
    assert info["backends"]["cpu"] is True

    # Cached call returns equal dict (defensive copy)
    info2 = detect_hw_encoders()
    assert info2 == info

    cpu_args = build_video_encode_args(encoder="cpu", crf=19, preset="fast", color_bt709=True)
    assert cpu_args[:2] == ["-c:v", "libx264"]
    assert "-colorspace" in cpu_args and "bt709" in cpu_args

    auto_args = build_video_encode_args(encoder="auto", crf=20, preset="medium")
    assert auto_args[0] == "-c:v"
    assert auto_args[1] == info["preferred_h264"]

    with pytest.raises(InputInvalidError):
        build_video_encode_args(encoder="nonexistent_codec")

    # Requesting an unavailable explicit backend raises SourceUnavailableError
    unavailable = [k for k, ok in info["backends"].items() if not ok and k != "cpu"]
    if unavailable:
        with pytest.raises(SourceUnavailableError):
            build_video_encode_args(encoder=unavailable[0])


def test_render_html_frames_qtrle_alpha_and_auto_gpu_overlay(tmp_path: pathlib.Path) -> None:
    from PIL import Image

    plate = tmp_path / "plate.png"
    Image.new("RGB", (320, 180), (16, 24, 38)).save(plate)

    base_mp4 = render_motion_image_clip(
        plate,
        tmp_path / "base.mp4",
        duration_sec=0.5,
        width=320,
        height=180,
        fps=12,
        motion="zoom_in",
        encoder="auto",
    )
    assert base_mp4.exists()

    # Fast lossless QuickTime RLE alpha intermediate
    alpha_mov = render_html_frames(
        SIMPLE_HTML,
        tmp_path / "overlay.mov",
        width=320,
        height=180,
        fps=12,
        duration_frames=6,
        transparent=True,
        alpha_codec="qtrle",
    )
    assert alpha_mov.exists() and alpha_mov.stat().st_size > 0

    comp_mp4 = overlay_visual_layer(
        base_mp4,
        alpha_mov,
        tmp_path / "comp.mp4",
        x=0,
        y=0,
        encoder="auto",
    )
    graded_mp4 = apply_color_grade(
        comp_mp4,
        tmp_path / "graded.mp4",
        contrast=1.03,
        vignette=0.15,
        grain=3.0,
        encoder="auto",
    )
    ver = verify_video_output(
        graded_mp4,
        expected_width=320,
        expected_height=180,
        expected_pix_fmt="yuv420p",
        require_audio=False,
    )
    assert ver["ok"] is True, ver["issues"]


def test_render_html_frames_multiprocess_sharding(tmp_path: pathlib.Path) -> None:
    out_mp4 = render_html_frames(
        SIMPLE_HTML,
        tmp_path / "sharded.mp4",
        width=320,
        height=180,
        fps=12,
        duration_frames=12,
        transparent=False,
        encoder="auto",
        workers=2,
    )
    ver = verify_video_output(
        out_mp4,
        expected_width=320,
        expected_height=180,
        expected_pix_fmt="yuv420p",
        require_audio=False,
        count_frames=True,
    )
    assert ver["ok"] is True, ver["issues"]
    assert ver["probe"]["actual_frames"] == 12
