from __future__ import annotations

import math
import pytest

from libs.core.errors import InputInvalidError
from libs.media_kit import (
    align_storyboard_timing,
    build_pan_crop_expr,
    build_reframe_filter,
    find_audio_offset,
)


def test_align_storyboard_timing_dialogue_and_silent_shots():
    shots = [
        {"id": "S1", "lines": ["L1"]},
        {"id": "S2", "lines": []},
        {"id": "S3", "lines": ["L2", "L3"]},
    ]
    timings = {
        "L1": (0.0, 2.0),
        "L2": (4.5, 6.0),
        "L3": (6.2, 8.0),
    }
    aligned = align_storyboard_timing(shots, timings, line_gap=0.25)
    assert len(aligned) == 3
    assert aligned[0]["start_sec"] == 0.0
    assert aligned[0]["end_sec"] == 2.25
    assert aligned[1]["start_sec"] == 2.25
    assert aligned[1]["end_sec"] == 4.5
    assert aligned[2]["start_sec"] == 4.5
    assert aligned[2]["end_sec"] == 8.25
    # Input not mutated
    assert "duration_sec" not in shots[0]


def test_build_reframe_filter_blur_and_crop():
    blur_vf = build_reframe_filter((1920, 1080), (1080, 1920), mode="blur", blur_sigma=20)
    assert "gblur=sigma=20" in blur_vf
    assert "overlay=(W-w)/2:(H-h)/2" in blur_vf

    crop_vf = build_reframe_filter((1920, 1080), (1080, 1920), mode="crop", focus=(0.6, 0.5))
    assert crop_vf.startswith("crop=608:1080:")
    assert "scale=1080:1920" in crop_vf

    with pytest.raises(InputInvalidError):
        build_reframe_filter((1920, 1080), (1081, 1920), mode="blur")
    with pytest.raises(InputInvalidError):
        build_reframe_filter((1920, 1080), (1080, 1920), mode="invalid")


def test_build_pan_crop_expr():
    segs = [
        {"speaker": "left", "end": 3.5},
        {"speaker": "right", "end": 8.0},
        {"speaker": "left", "end": 12.0},
    ]
    expr = build_pan_crop_expr(segs, {"left": 100, "right": 700})
    assert expr == r"if(lt(t\,3.5000)\,100\,if(lt(t\,8.0000)\,700\,100))"

    with pytest.raises(InputInvalidError):
        build_pan_crop_expr([{"speaker": "unknown", "end": 1.0}], {"left": 0})
    with pytest.raises(InputInvalidError):
        build_pan_crop_expr([{"speaker": "left", "end": 5.0}, {"speaker": "right", "end": 3.0}], {"left": 0, "right": 10})


def test_find_audio_offset_with_synthetic_signal():
    np = pytest.importorskip("numpy")
    sr = 1000
    t = np.linspace(0, 4.0, 4 * sr, endpoint=False)
    # Broadband chirp-like signal for sharp correlation peak
    src = np.sin(2 * math.pi * (50 * t + 30 * t * t))
    true_offset_samples = 1350  # 1.35s
    clip = src[true_offset_samples : true_offset_samples + 400]

    res = find_audio_offset(clip, src, sr, window_offset_sec=10.0)
    assert abs(res["offset_in_window_sec"] - 1.35) < 0.005
    assert abs(res["offset_sec"] - 11.35) < 0.005
