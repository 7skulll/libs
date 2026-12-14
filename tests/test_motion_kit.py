"""Tests for libs.motion_kit."""
from __future__ import annotations

import math
import pathlib
import shutil

from PIL import Image
import pytest

from libs.core.errors import InputInvalidError, SourceUnavailableError
from libs.media_kit import probe_media, synthesize_pulse_wav
from libs.motion_kit import (
    EASING_PRESETS,
    MEDIA_SAFE_ZONES,
    animate_number,
    apply_color_grade,
    burn_subtitles,
    check_frame_revision,
    check_safe_zone_overlap,
    compile_timeline,
    concatenate_with_transitions,
    eval_easing,
    generate_styled_ass,
    get_safe_zone,
    interpolate,
    interpolate_color,
    latlon_to_xyz,
    measure_spring,
    overlay_visual_layer,
    paginate_word_captions,
    plan_sfx_cues,
    render_contact_sheet,
    render_html_frames,
    render_motion_image_clip,
    sample_sphere_arc,
    spring,
    write_styled_ass,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None


def test_check_frame_revision_flags_leaks_unchanged_edits_and_static_motion() -> None:
    spec = {
        "width": 320, "height": 180, "pixel_format": "rgb24",
        "frame_period": "1/30", "hash_algorithm": "sha256",
    }
    result = check_frame_revision(
        {"spec": spec, "hashes": ["a", "a", "b", "b", "c", "c", "d", "d"]},
        {"spec": {**spec, "frame_period": "2/60"}, "hashes": ["a", "x", "b", "b", "c", "x", "d", "d"]},
        locked_ranges=[(1, 2), (0, 2)], required_change_ranges=[(4, 6), (2, 4)],
        motion_ranges=[(6, 8), (4, 6)],
    )
    assert result == {
        "outside_changes": [1], "unchanged_edits": [(2, 4)], "static_motion_ranges": [(6, 8)],
        "missing": {"baseline": [], "current": []}, "incomparable": [],
    }


def test_check_frame_revision_distinguishes_missing_frames_and_incompatible_specs() -> None:
    spec = {
        "width": 320, "height": 180, "pixel_format": "rgb24",
        "frame_period": "1/30", "hash_algorithm": "sha256",
    }
    baseline = {"spec": spec, "hashes": ["a", "b", None, "c", "c", "d"]}
    current = {"spec": spec, "hashes": ["a", "a", None, "c"]}
    ranges = {"required_change_ranges": [(2, 4)], "motion_ranges": [(2, 4), (4, 6)]}
    result = check_frame_revision(baseline, current, **ranges)
    assert result["missing"] == {"baseline": [2], "current": [2, 4, 5]}
    assert result["unchanged_edits"] == result["static_motion_ranges"] == []

    result = check_frame_revision(
        baseline, {**current, "spec": {**spec, "width": 640, "pixel_format": "rgba"}},
        locked_ranges=[(0, 2)], motion_ranges=[(0, 2)],
    )
    assert result["incomparable"] == ["pixel_format", "width"]
    assert result["outside_changes"] == result["static_motion_ranges"] == []
    assert result["missing"]["current"] == [2, 4, 5]

    with pytest.raises(InputInvalidError, match="motion_ranges"):
        check_frame_revision(baseline, current, motion_ranges=[(0, 1)])
    with pytest.raises(InputInvalidError, match="locked_ranges"):
        check_frame_revision(baseline, current, locked_ranges=[(0, 7)])
    with pytest.raises(InputInvalidError, match="frame_period"):
        check_frame_revision(baseline, {**current, "spec": {**spec, "frame_period": "1/0"}})


# ---------------------------------------------------------------------------
# 1. Easing, interpolate, spring
# ---------------------------------------------------------------------------

def test_eval_easing_presets_and_bezier() -> None:
    for preset in EASING_PRESETS:
        assert math.isclose(eval_easing(0.0, preset), 0.0, abs_tol=1e-5)
        assert math.isclose(eval_easing(1.0, preset), 1.0, abs_tol=1e-5)
    # ease_out_back overshoots > 1 before settling
    assert eval_easing(0.7, "ease_out_back") > 1.0
    # Custom cubic bezier tuple
    mid = eval_easing(0.5, (0.25, 0.1, 0.25, 1.0))
    assert 0.7 < mid < 0.9
    # Custom callable
    assert math.isclose(eval_easing(0.5, lambda x: x * x), 0.25)

    with pytest.raises(InputInvalidError):
        eval_easing(0.5, "not_a_preset")
    with pytest.raises(InputInvalidError):
        eval_easing(0.5, (-0.1, 0.0, 1.0, 1.0))


def test_interpolate_segments_and_extrapolation() -> None:
    assert math.isclose(interpolate(15, [0, 30], [0, 100]), 50.0)
    assert math.isclose(interpolate(-10, [0, 30], [0, 100], extrapolate_left="clamp"), 0.0)
    assert math.isclose(interpolate(45, [0, 30], [0, 100], extrapolate_right="clamp"), 100.0)
    assert math.isclose(interpolate(45, [0, 30], [0, 100], extrapolate_right="extend"), 150.0)
    assert math.isclose(interpolate(45, [0, 30], [0, 100], extrapolate_right="identity"), 45.0)
    # Multi-segment
    assert math.isclose(interpolate(45, [0, 30, 60], [0, 100, 0]), 50.0)

    with pytest.raises(InputInvalidError):
        interpolate(5, [10, 10], [0, 1])


def test_spring_regimes_and_measure() -> None:
    assert spring(0) == 0.0
    assert spring(-5, from_value=10.0, to_value=20.0) == 10.0

    # Underdamped overshoots > 1.0
    under = [spring(f, fps=30, damping=8, stiffness=180, mass=1) for f in range(60)]
    assert max(under) > 1.02
    assert abs(under[-1] - 1.0) < 0.05

    # Clamped never exceeds 1.0
    clamped = [
        spring(f, fps=30, damping=8, stiffness=180, overshoot_clamping=True) for f in range(60)
    ]
    assert max(clamped) <= 1.0

    # Critically damped (zeta = 1 -> damping = 2*sqrt(k*m) = 20)
    crit = [spring(f, fps=30, damping=20.0, stiffness=100.0, mass=1.0) for f in range(90)]
    assert max(crit) <= 1.0001
    assert crit[-1] > 0.99

    # Overdamped (zeta > 1)
    over = [spring(f, fps=30, damping=30.0, stiffness=100.0, mass=1.0) for f in range(120)]
    assert max(over) <= 1.0001
    assert over[-1] > 0.98

    settled = measure_spring(fps=30, damping=12, stiffness=150)
    assert 10 < settled < 120


def test_data_viz_math_helpers() -> None:
    assert animate_number(0, 0, 30, 0, 1000) == 0
    assert animate_number(30, 0, 30, 0, 1000) == 1000
    mid = animate_number(15, 0, 30, 0, 100, easing="linear", decimals=1)
    assert math.isclose(mid, 50.0)

    assert interpolate_color(0, [0, 10], ["#FF0000", "#0000FF"]) == "#FF0000"
    assert interpolate_color(10, [0, 10], ["#FF0000", "#0000FF"]) == "#0000FF"
    assert interpolate_color(5, [0, 10], ["#000000", "#FFFFFF"]) == "#808080"

    x, y, z = latlon_to_xyz(0.0, 0.0, radius=10.0)
    assert math.isclose(math.sqrt(x * x + y * y + z * z), 10.0, rel_tol=1e-5)

    arc = sample_sphere_arc(52.5, 13.4, 48.7, 44.5, radius=10.0, peak_height=2.0, steps=16)
    assert len(arc) == 17
    mid_r = math.sqrt(arc[8][0] ** 2 + arc[8][1] ** 2 + arc[8][2] ** 2)
    assert math.isclose(mid_r, 12.0, rel_tol=1e-4)


# ---------------------------------------------------------------------------
# 2. Timeline compiler & SFX cue planner
# ---------------------------------------------------------------------------

def test_compile_timeline_and_sfx_cues() -> None:
    tl = compile_timeline(
        [
            {"id": "intro", "duration_sec": 3.0},
            {"id": "body", "duration_frames": 120},
            {"id": "outro", "duration_sec": 2.0},
        ],
        fps=30,
        transitions=[
            {"type": "dissolve", "duration_frames": 15},
            {"type": "slideleft", "duration_sec": 0.5},
        ],
    )
    # 90 + 120 + 60 - 15 - 15 = 240 frames = 8.0s
    assert tl["total_frames"] == 240
    assert math.isclose(tl["total_duration_sec"], 8.0)
    assert len(tl["transitions"]) == 2
    assert tl["transitions"][0]["start_frame"] == 75
    assert tl["clips"][1]["start_frame"] == 75
    assert tl["clips"][2]["start_frame"] == 180

    sfx = plan_sfx_cues(
        tl,
        {"transition:slideleft": "whoosh.wav", "transition": "soft_fade.wav"},
    )
    assert len(sfx) == 2
    assert sfx[0]["path"] == "soft_fade.wav"
    assert sfx[1]["path"] == "whoosh.wav"

    # Reject transition >= clip duration
    with pytest.raises(InputInvalidError):
        compile_timeline(
            [{"duration_frames": 10}, {"duration_frames": 30}],
            fps=30,
            transitions=[{"type": "fade", "duration_frames": 10}],
        )


# ---------------------------------------------------------------------------
# 3. Safe zones, word caption pagination, styled ASS
# ---------------------------------------------------------------------------

def test_safe_zone_and_overlap() -> None:
    for plat in MEDIA_SAFE_ZONES:
        sz = get_safe_zone(plat, width=1080, height=1920)
        assert sz["width"] > 0 and sz["height"] > 0
    sz = get_safe_zone("douyin_9x16", width=1080, height=1920)
    inside = check_safe_zone_overlap((100, 300, 800, 1400), sz)
    assert inside["within_safe_zone"] is True
    outside = check_safe_zone_overlap((100, 300, 1050, 1850), sz)
    assert outside["within_safe_zone"] is False
    assert set(outside["violations"]) == {"right", "bottom"}


def test_paginate_word_captions_and_styled_ass(tmp_path: pathlib.Path) -> None:
    words = [
        {"text": "大模型", "start_sec": 0.0, "end_sec": 0.4},
        {"text": "做视频", "start_sec": 0.4, "end_sec": 0.8},
        {"text": "，", "start_sec": 0.8, "end_sec": 0.85},
        {"text": "真的", "start_sec": 1.4, "end_sec": 1.7},
        {"text": "很", "start_sec": 1.7, "end_sec": 1.85},
        {"text": "丝滑", "start_sec": 1.85, "end_sec": 2.2},
    ]
    pages = paginate_word_captions(words, max_units_per_line=10.0, pause_split_sec=0.35)
    assert len(pages) == 2
    assert pages[0]["text"] == "大模型做视频，"
    assert pages[1]["text"] == "真的很丝滑"

    ass_text = generate_styled_ass(
        pages,
        width=1080,
        height=1920,
        preset="karaoke_pop",
        safe_zone_platform="douyin_9x16",
    )
    assert "[Script Info]" in ass_text
    assert "PlayResX: 1080" in ass_text
    assert r"\fscx112" in ass_text

    out_ass = write_styled_ass(pages, tmp_path / "captions.ass", preset="clean_box")
    assert out_ass.exists()
    assert r"\fad(" in out_ass.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# 4. FFmpeg & Pillow integration tests
# ---------------------------------------------------------------------------

def _make_sample_image(path: pathlib.Path, color: tuple[int, int, int], size: tuple[int, int] = (320, 180)) -> pathlib.Path:
    img = Image.new("RGB", size, color)
    img.save(path, format="PNG")
    return path


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_ffmpeg_motion_transitions_overlay_grade_subtitles_and_contact_sheet(tmp_path: pathlib.Path) -> None:
    img1 = _make_sample_image(tmp_path / "s1.png", (30, 80, 160))
    img2 = _make_sample_image(tmp_path / "s2.png", (180, 60, 40))

    clip1 = render_motion_image_clip(
        img1, tmp_path / "c1.mp4", duration_sec=1.5, width=320, height=180, fps=24, motion="zoom_in"
    )
    clip2 = render_motion_image_clip(
        img2, tmp_path / "c2.mp4", duration_sec=1.5, width=320, height=180, fps=24, motion="pan"
    )
    p1 = probe_media(clip1)
    assert p1["width"] == 320 and p1["height"] == 180

    # Transition concat: 1.5 + 1.5 - 0.5 = 2.5s
    joined = concatenate_with_transitions(
        [clip1, clip2],
        tmp_path / "joined.mp4",
        width=320,
        height=180,
        fps=24,
        transition="dissolve",
        transition_sec=0.5,
        audio_mode="keep",
    )
    pj = probe_media(joined)
    assert 2.2 <= pj["duration_sec"] <= 2.8
    assert pj["has_audio"] is True

    # Transparent PNG badge overlay
    badge = Image.new("RGBA", (80, 40), (255, 210, 0, 200))
    badge_path = tmp_path / "badge.png"
    badge.save(badge_path, format="PNG")
    overlaid = overlay_visual_layer(
        joined,
        badge_path,
        tmp_path / "overlaid.mp4",
        start_sec=0.2,
        end_sec=2.0,
        x=20,
        y=20,
        fade_in_sec=0.2,
        fade_out_sec=0.2,
        overlay_is_still=True,
    )
    assert probe_media(overlaid)["width"] == 320

    # Color grade
    graded = apply_color_grade(
        overlaid,
        tmp_path / "graded.mp4",
        contrast=1.08,
        saturation=1.1,
        vignette=0.3,
    )
    assert probe_media(graded)["width"] == 320

    # Burn styled ASS subtitles (requires libass in ffmpeg; otherwise raises SourceUnavailableError)
    ass_path = write_styled_ass(
        [{"start_sec": 0.1, "end_sec": 1.2, "text": "测试动态字幕"}],
        tmp_path / "sub.ass",
        width=320,
        height=180,
        preset="cinematic",
    )
    sheet_source = graded
    try:
        subbed = burn_subtitles(graded, ass_path, tmp_path / "subbed.mp4")
        assert probe_media(subbed)["width"] == 320
        sheet_source = subbed
    except SourceUnavailableError as exc:
        assert "libass" in str(exc)

    # Contact sheet for VLM review
    sheet = render_contact_sheet(sheet_source, tmp_path / "sheet.png", cols=2, rows=2, thumb_width=160)
    assert pathlib.Path(sheet["path"]).exists()
    assert sheet["count"] == 4


@pytest.mark.skipif(not HAS_FFMPEG, reason="ffmpeg/ffprobe not installed")
def test_render_html_frames_if_chromium_available(tmp_path: pathlib.Path) -> None:
    html = """<!doctype html>
    <html><body style="margin:0;background:transparent;">
      <div id="box" style="width:100px;height:60px;background:#ffd400;border-radius:12px;"></div>
      <script>
        window.seekFrame = (frame, fps, props) => {
          const el = document.getElementById('box');
          el.style.transform = `translateX(${frame * 10}px)`;
          el.textContent = `${props.label || ''}-${frame}`;
        };
      </script>
    </body></html>"""
    try:
        out = render_html_frames(
            html,
            tmp_path / "anim.mp4",
            width=320,
            height=180,
            fps=15,
            duration_frames=8,
            props={"label": "F"},
            transparent=False,
        )
    except Exception as exc:
        if "Executable doesn't exist" in str(exc) or "playwright" in str(exc).lower():
            pytest.skip(f"Playwright Chromium unavailable: {exc}")
        raise
    info = probe_media(out)
    assert info["width"] == 320 and info["height"] == 180
    assert info["duration_sec"] > 0.3
