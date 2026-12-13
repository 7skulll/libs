"""libs.mesh_kit 单元测试：格式读写、拓扑体检、装配接触、门禁、归一、差分与零 GPU 渲染。"""
from __future__ import annotations

import math
import pathlib
import pytest

from libs.core.errors import BudgetExceededError, InputInvalidError
from libs.mesh_kit import (
    MeshPart,
    MeshScene,
    check_assembly_contacts,
    diff_meshes,
    evaluate_mesh_gate,
    inspect_mesh,
    inspect_part,
    load_mesh,
    normalize_mesh,
    render_mesh_blueprint_svg,
    render_mesh_preview,
    save_mesh,
)


def _make_box_part(
    name: str = "box",
    origin: tuple[float, float, float] = (0.0, 0.0, 0.0),
    size: tuple[float, float, float] = (10.0, 20.0, 30.0),
    *,
    color: tuple[float, float, float] | None = (0.5, 0.6, 0.7),
    flip: bool = False,
) -> MeshPart:
    x0, y0, z0 = origin
    x1, y1, z1 = x0 + size[0], y0 + size[1], z0 + size[2]
    verts = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    # Outward-facing CCW triangles (Z-up)
    faces = [
        (0, 2, 1), (0, 3, 2),  # bottom (-Z)
        (4, 5, 6), (4, 6, 7),  # top (+Z)
        (0, 1, 5), (0, 5, 4),  # front (-Y)
        (2, 3, 7), (2, 7, 6),  # back (+Y)
        (1, 2, 6), (1, 6, 5),  # right (+X)
        (3, 0, 4), (3, 4, 7),  # left (-X)
    ]
    if flip:
        faces = [(a, c, b) for a, b, c in faces]
    return MeshPart(name=name, vertices=verts, faces=faces, color=color)


def _scene(*parts: MeshPart, unit: str = "mm") -> MeshScene:
    return MeshScene(parts=list(parts), source_format="memory", unit=unit)


def test_inspect_watertight_box_metrics() -> None:
    box = _make_box_part("cube", origin=(0.0, 0.0, 0.0), size=(10.0, 20.0, 30.0))
    insp = inspect_part(box)
    assert insp["verts"] == 8
    assert insp["edges"] == 18
    assert insp["faces"] == 12
    assert insp["euler"] == 2
    assert insp["genus"] == 0
    assert insp["watertight"] is True
    assert insp["consistent_winding"] is True
    assert insp["boundary_edges"] == 0
    assert insp["non_manifold_edges"] == 0
    assert insp["non_manifold_verts"] == 0
    assert insp["degenerate_faces"] == 0
    assert insp["nan_verts"] == 0
    assert insp["components"] == 1
    assert insp["signed_volume"] == pytest.approx(6000.0)
    assert insp["volume"] == pytest.approx(6000.0)
    assert insp["surface_area"] == pytest.approx(2 * (200 + 300 + 600))
    assert insp["bbox_min"] == (0.0, 0.0, 0.0)
    assert insp["bbox_max"] == (10.0, 20.0, 30.0)
    assert insp["size"] == (10.0, 20.0, 30.0)
    assert insp["centroid"] == pytest.approx((5.0, 10.0, 15.0))
    assert insp["overhang_area_ratio"] == pytest.approx(0.0)


def test_inspect_open_non_manifold_and_nan_defects() -> None:
    # Open box (missing top 2 faces)
    box = _make_box_part("open_box")
    open_part = MeshPart(name="open_box", vertices=box["vertices"], faces=box["faces"][:-2], color=None)
    insp = inspect_part(open_part)
    assert insp["watertight"] is False
    assert insp["boundary_edges"] > 0
    assert insp["genus"] is None

    # Non-manifold edge (3 triangles sharing edge (0, 1))
    nm_part = MeshPart(
        name="nm",
        vertices=[(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1)],
        faces=[(0, 1, 2), (0, 1, 3), (0, 1, 4)],
        color=None,
    )
    nm_insp = inspect_part(nm_part)
    assert nm_insp["non_manifold_edges"] == 1
    assert nm_insp["watertight"] is False
    assert nm_insp["consistent_winding"] is False

    # NaN vertex
    nan_part = MeshPart(
        name="nan_p",
        vertices=[(0, 0, 0), (1, 0, 0), (math.nan, 1, 0)],
        faces=[(0, 1, 2)],
        color=None,
    )
    nan_insp = inspect_part(nan_part)
    assert nan_insp["nan_verts"] == 1
    assert nan_insp["watertight"] is False


def test_stl_obj_glb_roundtrip(tmp_path: pathlib.Path) -> None:
    s = _scene(
        _make_box_part("base", origin=(0.0, 0.0, 0.0), size=(20.0, 20.0, 10.0), color=(0.7, 0.75, 0.8)),
        _make_box_part("cap", origin=(5.0, 5.0, 10.0), size=(10.0, 10.0, 5.0), color=(0.85, 0.65, 0.2)),
    )

    # Binary STL roundtrip
    stl_bin = save_mesh(s, tmp_path / "model.stl", binary_stl=True)
    loaded_stl = load_mesh(stl_bin)
    insp_stl = inspect_mesh(loaded_stl)
    assert insp_stl["watertight"] is True
    assert insp_stl["total_volume"] == pytest.approx(4500.0, rel=1e-4)

    # ASCII STL roundtrip
    stl_txt = save_mesh(s, tmp_path / "model_ascii.stl", binary_stl=False)
    loaded_ascii = load_mesh(stl_txt)
    assert inspect_mesh(loaded_ascii)["total_volume"] == pytest.approx(4500.0, rel=1e-4)

    # Multi-part OBJ roundtrip
    obj_path = save_mesh(s, tmp_path / "model.obj")
    loaded_obj = load_mesh(obj_path)
    assert [p["name"] for p in loaded_obj["parts"]] == ["base", "cap"]
    assert inspect_mesh(loaded_obj)["watertight"] is True
    assert inspect_mesh(loaded_obj)["total_volume"] == pytest.approx(4500.0, rel=1e-4)

    # Multi-part GLB roundtrip (Z-up -> glTF Y-up -> Z-up + PBR color preserved)
    glb_path = save_mesh(s, tmp_path / "model.glb")
    loaded_glb = load_mesh(glb_path)
    assert [p["name"] for p in loaded_glb["parts"]] == ["base", "cap"]
    insp_glb = inspect_mesh(loaded_glb)
    assert insp_glb["watertight"] is True
    assert insp_glb["total_volume"] == pytest.approx(4500.0, rel=1e-4)
    assert insp_glb["parts"]["cap"]["bbox_min"][2] == pytest.approx(10.0, abs=1e-4)
    assert loaded_glb["parts"][1]["color"] == pytest.approx((0.85, 0.65, 0.2), abs=1e-2)


def test_load_mesh_budget_and_invalid_inputs(tmp_path: pathlib.Path) -> None:
    s = _scene(_make_box_part("b"))
    p = save_mesh(s, tmp_path / "b.stl")
    with pytest.raises(BudgetExceededError):
        load_mesh(p, max_bytes=10)
    with pytest.raises(BudgetExceededError):
        load_mesh(p, max_faces=4)
    with pytest.raises(InputInvalidError):
        load_mesh(tmp_path / "does_not_exist.stl")


def test_assembly_contacts_flush_gap_and_intersecting() -> None:
    base = _make_box_part("base", origin=(0.0, 0.0, 0.0), size=(20.0, 20.0, 10.0))
    flush = _make_box_part("flush_top", origin=(5.0, 5.0, 10.0), size=(10.0, 10.0, 10.0))
    floating = _make_box_part("floating", origin=(5.0, 5.0, 25.0), size=(10.0, 10.0, 5.0))
    piercing = _make_box_part("piercing", origin=(15.0, 5.0, 2.0), size=(10.0, 10.0, 6.0))

    contacts = check_assembly_contacts(_scene(base, flush, floating, piercing))
    by_pair = {(c["a"], c["b"]): c for c in contacts}
    assert by_pair[("base", "flush_top")]["kind"] == "FlushContact"
    assert by_pair[("base", "floating")]["kind"] == "Gap"
    assert by_pair[("base", "floating")]["min_distance"] == pytest.approx(15.0, abs=1e-3)
    assert by_pair[("base", "piercing")]["kind"] == "Intersecting"


def test_evaluate_mesh_gate_and_normalization() -> None:
    # Inverted, floating, oversized box
    bad_box = _make_box_part("bad", origin=(10.0, 20.0, 5.0), size=(100.0, 100.0, 100.0), flip=True)
    report = evaluate_mesh_gate(
        _scene(bad_box),
        require_watertight=True,
        require_grounded=True,
        max_size=(50.0, 50.0, 50.0),
    )
    assert report["passed"] is False
    codes = {f["code"] for f in report["blocking"]}
    assert "INVERTED_NORMALS" in codes
    assert "NOT_GROUNDED" in codes
    assert "EXCEEDS_BUILD_VOLUME" in codes

    # Normalize fixes all 3 blocking issues without mutating input
    fixed = normalize_mesh(
        _scene(bad_box),
        scale=0.4,
        center_xy=True,
        align_z0=0.0,
        fix_negative_volume=True,
    )
    fixed_report = evaluate_mesh_gate(
        fixed,
        require_watertight=True,
        require_grounded=True,
        max_size=(50.0, 50.0, 50.0),
        check_stability=True,
    )
    assert fixed_report["passed"] is True
    assert fixed_report["inspection"]["bbox_min"][2] == pytest.approx(0.0)
    assert fixed_report["inspection"]["centroid"][:2] == pytest.approx((0.0, 0.0))


def test_diff_meshes() -> None:
    s1 = _scene(
        _make_box_part("base", size=(10.0, 10.0, 10.0)),
        _make_box_part("old_part", origin=(20.0, 0.0, 0.0), size=(5.0, 5.0, 5.0)),
    )
    s2 = _scene(
        _make_box_part("base", size=(10.0, 10.0, 20.0)),
        _make_box_part("new_part", origin=(20.0, 0.0, 0.0), size=(4.0, 4.0, 4.0)),
    )
    d = diff_meshes(s1, s2)
    assert d["added_parts"] == ["new_part"]
    assert d["removed_parts"] == ["old_part"]
    assert len(d["changed_parts"]) == 1
    assert d["changed_parts"][0]["name"] == "base"
    assert d["changed_parts"][0]["volume_delta"] == pytest.approx(1000.0)
    assert "+new_part" in d["text"] and "-old_part" in d["text"] and "~base" in d["text"]


def test_render_svg_blueprint_and_png_preview(tmp_path: pathlib.Path) -> None:
    s = _scene(
        _make_box_part("base", origin=(0.0, 0.0, 0.0), size=(20.0, 20.0, 10.0), color=(0.6, 0.7, 0.8)),
        _make_box_part("top", origin=(5.0, 5.0, 10.0), size=(10.0, 10.0, 8.0), color=(0.85, 0.65, 0.2)),
    )
    svg_path = tmp_path / "bp.svg"
    svg = render_mesh_blueprint_svg(s, title="Test Assembly", output_path=svg_path)
    assert svg.startswith("<svg ")
    assert "FRONT (X-Z)" in svg and "ISOMETRIC" in svg and "Test Assembly" in svg
    assert svg_path.is_file()

    png_path = tmp_path / "quad.png"
    png_bytes = render_mesh_preview(s, view="quad", size=256, output_path=png_path)
    assert png_bytes[:8] == b"\x89PNG\r\n\x1a\n"
    assert png_path.is_file()

    iso_bytes = render_mesh_preview(s, view="iso", size=128)
    assert iso_bytes[:8] == b"\x89PNG\r\n\x1a\n"

    with pytest.raises(BudgetExceededError):
        render_mesh_preview(s, size=4096, max_size=2048)
