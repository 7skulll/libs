from __future__ import annotations

import io
import pytest
from PIL import Image, ImageDraw

from libs.core.errors import InputInvalidError
from libs.image_kit import audit_card_density, plan_grid_layout, plan_margin_crop


def _make_striped_card(regions: list[tuple[int, int]], *, size=(240, 320), bg=245, fg=20) -> bytes:
    img = Image.new("RGB", size, (bg, bg, bg))
    draw = ImageDraw.Draw(img)
    w, _ = size
    for y0, y1 in regions:
        for x in range(0, w, 6):
            draw.line([(x, y0), (x, y1)], fill=(fg, fg, fg), width=1)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_plan_margin_crop():
    assert plan_margin_crop((1080, 1440), bottom=40) == (0, 0, 1080, 1400)
    assert plan_margin_crop((100, 100), top=10, left=5, right=15, bottom=20) == (5, 10, 85, 80)
    with pytest.raises(InputInvalidError):
        plan_margin_crop((100, 100), bottom=100)
    with pytest.raises(InputInvalidError):
        plan_margin_crop((100, 100), top=-1)


def test_plan_grid_layout():
    boxes = plan_grid_layout((1080, 1440), 4, cols=2, padding=20, gap=20)
    assert len(boxes) == 4
    assert boxes[0] == (20, 20, 530, 710)
    assert boxes[3] == (550, 730, 1060, 1420)
    with pytest.raises(InputInvalidError):
        plan_grid_layout((100, 100), 0)
    with pytest.raises(InputInvalidError):
        plan_grid_layout((20, 20), 4, padding=15)


def test_audit_card_density_full_pass_and_defects(tmp_path):
    full_bytes = _make_striped_card([(16, 304)])
    res_full = audit_card_density(full_bytes)
    assert res_full["passed"] is True
    assert res_full["span"] >= 0.80
    assert res_full["bottom_dead"] <= 0.15

    # Bottom dead whitespace -> fail
    top_only = _make_striped_card([(16, 120)])
    res_top = audit_card_density(top_only)
    assert res_top["passed"] is False
    assert res_top["bottom_dead"] > 0.15
    assert any(p.startswith("bottom_dead_band:") for p in res_top["problems"])

    # Middle gap -> fail
    mid_gap = _make_striped_card([(16, 60), (260, 304)])
    res_gap = audit_card_density(mid_gap)
    assert res_gap["passed"] is False
    assert res_gap["max_gap"] > 0.15
    assert any(p.startswith("middle_dead_gap:") for p in res_gap["problems"])

    # Smooth vertical gradient (no horizontal edges) -> fail
    grad = Image.new("RGB", (240, 320))
    for y in range(320):
        c = (10 + y // 3, 20 + y // 4, 60 + y // 2)
        for x in range(240):
            grad.putpixel((x, y), c)
    grad_path = tmp_path / "grad.png"
    grad.save(grad_path)
    res_grad = audit_card_density(grad_path)
    assert res_grad["passed"] is False
    assert res_grad["span"] == 0.0
