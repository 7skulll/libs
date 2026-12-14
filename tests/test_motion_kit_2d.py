"""Unit & integration tests for libs.motion_kit 2D camera, motion/token primitives, HTML render/audit, and contact sheet time_range."""

from __future__ import annotations

import math
from pathlib import Path
import shutil

import pytest

from libs.core.errors import InputInvalidError
from libs.motion_kit import (
    audit_html_frames,
    check_contrast_ratio,
    eval_camera,
    eval_mask_reveal,
    eval_parallax,
    eval_stroke_reveal,
    export_theme_css_vars,
    frame_to_fit_box,
    plan_stagger,
    render_contact_sheet,
    render_html_frames,
    render_html_still,
    resolve_type_scale,
    sample_camera_track,
)


def test_eval_camera_van_wijk_nuij_d3_regression() -> None:
    """Verify Van Wijk & Nuij / D3 interpolateZoom boundary exactness and zoom-out midpoint arc."""
    vp = (1280, 720)
    kfs = [
        {"frame": 0, "x": 200.0, "y": 360.0, "zoom": 2.0, "easing": "linear"},
        {"frame": 60, "x": 1000.0, "y": 360.0, "zoom": 2.0, "easing": "linear"},
    ]
    start = eval_camera(0, kfs, viewport=vp, mode="smooth_zoom", rho=math.sqrt(2))
    mid = eval_camera(30, kfs, viewport=vp, mode="smooth_zoom", rho=math.sqrt(2))
    end = eval_camera(60, kfs, viewport=vp, mode="smooth_zoom", rho=math.sqrt(2))

    assert start["transform_origin"] == "0 0"
    assert math.isclose(start["x"], 200.0, rel_tol=1e-6)
    assert math.isclose(start["zoom"], 2.0, rel_tol=1e-6)
    assert math.isclose(end["x"], 1000.0, rel_tol=1e-6)
    assert math.isclose(end["zoom"], 2.0, rel_tol=1e-6)

    # Symmetric equal-zoom pan: midpoint x must be exact center, and smooth_zoom must zoom OUT (zoom < 2.0)
    assert math.isclose(mid["x"], 600.0, rel_tol=1e-5)
    assert math.isclose(mid["y"], 360.0, rel_tol=1e-5)
    assert mid["zoom"] < 1.5

    # Pure in-place zoom (no pan): midpoint zoom is geometric mean sqrt(1 * 4) = 2.0
    zoom_only = [
        {"frame": 0, "x": 640.0, "y": 360.0, "zoom": 1.0, "easing": "linear"},
        {"frame": 20, "x": 640.0, "y": 360.0, "zoom": 4.0, "easing": "linear"},
    ]
    mid_z = eval_camera(10, zoom_only, viewport=vp, mode="smooth_zoom")
    assert math.isclose(mid_z["zoom"], 2.0, rel_tol=1e-6)

    # Direct mode uses logarithmic zoom without zooming out on equal-zoom pan
    mid_direct = eval_camera(30, kfs, viewport=vp, mode="direct")
    assert math.isclose(mid_direct["zoom"], 2.0, rel_tol=1e-6)
    assert math.isclose(mid_direct["x"], 600.0, rel_tol=1e-6)

    # Overlapping or unsorted keyframes must raise InputInvalidError
    with pytest.raises(InputInvalidError):
        eval_camera(
            10,
            [{"frame": 20, "x": 0, "y": 0, "zoom": 1.0}, {"frame": 10, "x": 100, "y": 0, "zoom": 1.0}],
            viewport=vp,
        )


def test_camera_fit_box_parallax_shake_and_track() -> None:
    vp = (1280, 720)
    fitted = frame_to_fit_box((100, 100, 500, 300), viewport=vp, padding=0.1)
    assert math.isclose(fitted["x"], 300.0)
    assert math.isclose(fitted["y"], 200.0)
    # usable_w = 1024 / 400 = 2.56, usable_h = 576 / 200 = 2.88 -> min = 2.56
    assert math.isclose(fitted["zoom"], 2.56, rel_tol=1e-6)

    kfs = [
        {"frame": 0, "x": 640, "y": 360, "zoom": 1.0},
        {"frame": 10, "x": 800, "y": 400, "zoom": 1.5, "rotation_deg": 4.0},
    ]
    cam_a = eval_camera(5, kfs, viewport=vp, shake={"amp_x": 5.0, "amp_y": 3.0, "amp_rot": 0.5, "seed": 42})
    cam_b = eval_camera(5, kfs, viewport=vp, shake={"amp_x": 5.0, "amp_y": 3.0, "amp_rot": 0.5, "seed": 42})
    assert cam_a == cam_b  # deterministic shake

    hud = eval_parallax(cam_a, depth=0.0, viewport=vp)
    assert hud["zoom"] == 1.0 and hud["rotation_deg"] == 0.0
    bg = eval_parallax(cam_a, depth=0.25, viewport=vp)
    fg = eval_parallax(cam_a, depth=1.2, viewport=vp)
    assert bg["zoom"] < cam_a["zoom"] < fg["zoom"]

    track = sample_camera_track(12, kfs, viewport=vp, start_frame=2, end_frame=6)
    assert len(track["frames"]) == 4
    assert [f["frame"] for f in track["frames"]] == [2, 3, 4, 5]
    assert set(track["frames"][0]["layers"].keys()) == {"bg", "world", "fg"}


def test_motion_and_token_primitives() -> None:
    sched = plan_stagger(3, start_frame=10, stagger_frames=5, duration_frames=20)
    assert [(s["start_frame"], s["end_frame"]) for s in sched] == [(10, 30), (15, 35), (20, 40)]

    st0 = eval_stroke_reveal(0, 0, 20, 200.0, easing="linear")
    st1 = eval_stroke_reveal(10, 0, 20, 200.0, easing="linear")
    st2 = eval_stroke_reveal(20, 0, 20, 200.0, easing="linear")
    assert math.isclose(st0["stroke_dashoffset"], 200.0)
    assert math.isclose(st1["stroke_dashoffset"], 100.0)
    assert math.isclose(st2["stroke_dashoffset"], 0.0)

    mk = eval_mask_reveal(10, 0, 20, direction="up", easing="linear")
    assert mk["clip_path"] == "inset(50.00% 0.00% 0.00% 0.00%)"

    bw = check_contrast_ratio("#FFFFFF", "#000000")
    assert bw["ratio"] == 21.0 and bw["aaa_normal"] is True
    low = check_contrast_ratio("#777777", "#888888")
    assert low["aa_normal"] is False

    scale_h = resolve_type_scale(1920, 1080)
    scale_v = resolve_type_scale(1080, 1920)
    assert scale_h == scale_v
    assert scale_h["stat"] > scale_h["hero"] > scale_h["body"] > scale_h["caption"]

    css = export_theme_css_vars({"color": {"bg": "#0B0F17", "text_primary": "#F1F5F9"}, "radius": "14px"})
    assert ":root {" in css
    assert "--theme-color-bg: #0B0F17;" in css
    assert "--theme-color-text-primary: #F1F5F9;" in css
    assert "--theme-radius: 14px;" in css

    with pytest.raises(InputInvalidError):
        export_theme_css_vars({"bad": "red; background: url(evil)"})


def test_html_still_audit_range_render_and_contact_sheet_time_range(tmp_path: Path) -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("ffmpeg/ffprobe not available")
    pytest.importorskip("playwright")

    html = """<!DOCTYPE html><html><head><style>
    html,body{margin:0;padding:0;width:100%;height:100%;overflow:hidden;background:#0B0F17;color:#F1F5F9;font-family:sans-serif;}
    .box{position:absolute;left:10%;top:15%;width:80%;height:70%;display:flex;align-items:center;justify-content:center;font-size:32px;}
    </style></head><body>
    <div class="box" id="box" data-safe-zone="true" data-overflow-check="true">Frame 0</div>
    <script>
    window.seekFrame = async (f, fps, props) => {
      document.getElementById('box').textContent = (props.prefix || 'F') + ':' + f;
    };
    </script></body></html>"""

    # 1. Layer 1 still
    still_path = tmp_path / "still.png"
    out_still = render_html_still(html, still_path, frame=7, width=320, height=180, fps=12, props={"prefix": "S"})
    assert out_still == still_path and still_path.exists() and still_path.stat().st_size > 100

    # 2. DOM audit (clean)
    audit_ok = audit_html_frames(html, frames=[0, 7, 11], width=320, height=180, fps=12, props={"prefix": "A"})
    assert audit_ok["ok"] is True
    assert audit_ok["dom_overflow"] is False
    assert audit_ok["safe_zone_violation"] is False

    # 3. DOM audit (overflowing)
    bad_html = """<!DOCTYPE html><html><body style="margin:0;">
    <div id="ov" data-overflow-check="true" style="width:80px;height:30px;overflow:hidden;font-size:28px;">
      Overflow<br>Overflow<br>Overflow
    </div></body></html>"""
    audit_bad = audit_html_frames(bad_html, frames=[0], width=320, height=180, fps=12)
    assert audit_bad["dom_overflow"] is True and audit_bad["ok"] is False

    # 4. Range render [6, 18) with preset="ultrafast" & sandbox enabled
    vid_path = tmp_path / "range.mp4"
    out_vid = render_html_frames(
        html,
        vid_path,
        width=320,
        height=180,
        fps=12,
        duration_frames=24,
        start_frame=6,
        end_frame=18,
        props={"prefix": "R"},
        preset="ultrafast",
        block_external_requests=True,
    )
    assert out_vid == vid_path and vid_path.exists() and vid_path.stat().st_size > 500

    # 5. Contact sheet with localized time_range
    cs_path = tmp_path / "strip.png"
    cs = render_contact_sheet(vid_path, cs_path, cols=3, rows=1, thumb_width=160, time_range=(0.2, 0.8))
    assert cs_path.exists()
    assert cs["count"] == 3
    assert all(0.2 <= ts <= 0.8 for ts in cs["timestamps"])
