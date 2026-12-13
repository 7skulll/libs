"""引擎无关的 3D 网格解析、拓扑体检、装配与可制造性门禁及零 GPU 视觉自检。"""
from __future__ import annotations

import io
import json
import math
import os
import pathlib
import struct
import tempfile
from collections import defaultdict, deque
from typing import Any, Literal, TypedDict

from libs.core.errors import (
    BudgetExceededError,
    InputInvalidError,
    SourceUnavailableError,
)
from libs.core.io import write_text

Vec3 = tuple[float, float, float]
Tri = tuple[int, int, int]
RgbFloat = tuple[float, float, float]
MeshFormat = Literal["auto", "stl", "obj", "glb"]
ViewName = Literal["quad", "front", "back", "right", "left", "top", "iso"]

_DEFAULT_PALETTE: tuple[RgbFloat, ...] = (
    (0.62, 0.68, 0.76),
    (0.84, 0.66, 0.28),
    (0.28, 0.56, 0.64),
    (0.76, 0.44, 0.36),
    (0.46, 0.66, 0.48),
    (0.60, 0.52, 0.74),
)

_GLB_MAGIC = 0x46546C67  # b"glTF"
_GLB_CHUNK_JSON = 0x4E4F534A  # b"JSON"
_GLB_CHUNK_BIN = 0x004E4942  # b"BIN\0"


class MeshPart(TypedDict):
    name: str
    vertices: list[Vec3]
    faces: list[Tri]
    color: RgbFloat | None


class MeshScene(TypedDict):
    parts: list[MeshPart]
    source_format: Literal["stl", "obj", "glb", "memory"]
    unit: str


class PartInspection(TypedDict):
    name: str
    verts: int
    edges: int
    faces: int
    euler: int
    genus: int | None
    watertight: bool
    consistent_winding: bool
    non_manifold_edges: int
    non_manifold_verts: int
    boundary_edges: int
    degenerate_faces: int
    nan_verts: int
    components: int
    signed_volume: float
    volume: float
    surface_area: float
    bbox_min: Vec3
    bbox_max: Vec3
    size: Vec3
    centroid: Vec3
    overhang_area_ratio: float


class MeshInspection(TypedDict):
    unit: str
    part_count: int
    total_verts: int
    total_faces: int
    watertight: bool
    consistent_winding: bool
    total_volume: float
    total_surface_area: float
    bbox_min: Vec3
    bbox_max: Vec3
    size: Vec3
    centroid: Vec3
    parts: dict[str, PartInspection]


class PartContact(TypedDict):
    a: str
    b: str
    kind: Literal["FlushContact", "Intersecting", "Gap"]
    min_distance: float
    aabb_gap: float


class MeshFinding(TypedDict):
    code: str
    severity: Literal["blocking", "warning"]
    part: str
    message: str
    suggestion: str


class MeshGateReport(TypedDict):
    passed: bool
    blocking: list[MeshFinding]
    warnings: list[MeshFinding]
    contacts: list[PartContact]
    inspection: MeshInspection


class PartDiff(TypedDict):
    name: str
    faces_delta: int
    volume_delta: float
    volume_pct: float | None
    size_delta: Vec3
    watertight_before: bool
    watertight_after: bool
    non_manifold_delta: int


class MeshDiff(TypedDict):
    added_parts: list[str]
    removed_parts: list[str]
    changed_parts: list[PartDiff]
    unchanged_parts: list[str]
    text: str


# ---------------------------------------------------------------------------
# Internal vector & geometry helpers
# ---------------------------------------------------------------------------

def _v_sub(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _v_add(a: Vec3, b: Vec3) -> Vec3:
    return (a[0] + b[0], a[1] + b[1], a[2] + b[2])


def _v_cross(a: Vec3, b: Vec3) -> Vec3:
    return (
        a[1] * b[2] - a[2] * b[1],
        a[2] * b[0] - a[0] * b[2],
        a[0] * b[1] - a[1] * b[0],
    )


def _v_dot(a: Vec3, b: Vec3) -> float:
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def _v_norm(a: Vec3) -> float:
    return math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])


def _v_normalize(a: Vec3) -> Vec3:
    n = _v_norm(a)
    if n <= 1e-15:
        return (0.0, 0.0, 0.0)
    return (a[0] / n, a[1] / n, a[2] / n)


def _is_finite_vec3(v: Vec3) -> bool:
    return math.isfinite(v[0]) and math.isfinite(v[1]) and math.isfinite(v[2])


def _weld_part_vertices(vertices: list[Vec3], faces: list[Tri], tol: float) -> tuple[list[Vec3], list[Tri]]:
    if tol <= 0:
        raise InputInvalidError("weld_tolerance must be positive")
    inv = 1.0 / tol
    key_to_idx: dict[tuple[int, int, int], int] = {}
    new_verts: list[Vec3] = []
    remap: list[int] = [0] * len(vertices)
    for i, v in enumerate(vertices):
        if not _is_finite_vec3(v):
            idx = len(new_verts)
            new_verts.append(v)
            remap[i] = idx
            continue
        key = (round(v[0] * inv), round(v[1] * inv), round(v[2] * inv))
        idx = key_to_idx.get(key)
        if idx is None:
            idx = len(new_verts)
            key_to_idx[key] = idx
            new_verts.append(v)
        remap[i] = idx
    new_faces: list[Tri] = []
    for a, b, c in faces:
        na, nb, nc = remap[a], remap[b], remap[c]
        if na != nb and nb != nc and nc != na:
            new_faces.append((na, nb, nc))
    return new_verts, new_faces


def _validate_scene(scene: MeshScene) -> None:
    if not isinstance(scene, dict) or "parts" not in scene or not isinstance(scene["parts"], list):
        raise InputInvalidError("scene must be a MeshScene dict with a 'parts' list")
    for idx, part in enumerate(scene["parts"]):
        if not isinstance(part, dict):
            raise InputInvalidError(f"parts[{idx}] must be a MeshPart dict")
        verts = part.get("vertices")
        faces = part.get("faces")
        if not isinstance(verts, list) or not isinstance(faces, list):
            raise InputInvalidError(f"parts[{idx}] must contain 'vertices' and 'faces' lists")
        n_verts = len(verts)
        for fi, tri in enumerate(faces):
            if len(tri) != 3:
                raise InputInvalidError(f"parts[{idx}].faces[{fi}] must be a 3-tuple of indices")
            if any(not isinstance(vi, int) or vi < 0 or vi >= n_verts for vi in tri):
                raise InputInvalidError(f"parts[{idx}].faces[{fi}] index out of bounds")


def _atomic_write_bytes(path: pathlib.Path, data: bytes) -> pathlib.Path:
    target = pathlib.Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        os.replace(tmp_name, target)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise
    return target


# ---------------------------------------------------------------------------
# STL / OBJ / GLB Parsers
# ---------------------------------------------------------------------------

def _is_binary_stl(data: bytes) -> bool:
    if len(data) < 84:
        return False
    tri_count = struct.unpack_from("<I", data, 80)[0]
    return 84 + 50 * tri_count == len(data)


def _parse_stl(data: bytes, *, max_faces: int, weld_tolerance: float | None) -> list[MeshPart]:
    verts: list[Vec3] = []
    faces: list[Tri] = []
    name = "stl_part"

    if _is_binary_stl(data):
        tri_count = struct.unpack_from("<I", data, 80)[0]
        if tri_count > max_faces:
            raise BudgetExceededError(f"STL face count {tri_count} exceeds max_faces={max_faces}")
        offset = 84
        unpack = struct.Struct("<12fH").unpack_from
        for _ in range(tri_count):
            vals = unpack(data, offset)
            offset += 50
            base = len(verts)
            verts.append((float(vals[3]), float(vals[4]), float(vals[5])))
            verts.append((float(vals[6]), float(vals[7]), float(vals[8])))
            verts.append((float(vals[9]), float(vals[10]), float(vals[11])))
            faces.append((base, base + 1, base + 2))
    else:
        try:
            text = data.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise InputInvalidError(f"invalid STL payload: {exc}") from exc
        tri_verts: list[Vec3] = []
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line:
                continue
            low = line.lower()
            if low.startswith("solid "):
                cand = line[6:].strip()
                if cand:
                    name = cand
            elif low.startswith("vertex "):
                toks = line.split()
                if len(toks) != 4:
                    raise InputInvalidError(f"malformed STL vertex line: {line!r}")
                tri_verts.append((float(toks[1]), float(toks[2]), float(toks[3])))
                if len(tri_verts) == 3:
                    if len(faces) + 1 > max_faces:
                        raise BudgetExceededError(f"STL face count exceeds max_faces={max_faces}")
                    base = len(verts)
                    verts.extend(tri_verts)
                    faces.append((base, base + 1, base + 2))
                    tri_verts = []
        if not faces:
            raise InputInvalidError("STL contains no valid facets")

    tol = 1e-6 if weld_tolerance is None else weld_tolerance
    if tol > 0:
        verts, faces = _weld_part_vertices(verts, faces, tol)
    return [MeshPart(name=name, vertices=verts, faces=faces, color=None)]


def _parse_obj(data: bytes, *, max_faces: int, weld_tolerance: float | None) -> list[MeshPart]:
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise InputInvalidError(f"OBJ is not valid UTF-8: {exc}") from exc

    all_verts: list[Vec3] = []
    part_faces: dict[str, list[Tri]] = defaultdict(list)
    part_order: list[str] = []
    current_name = "default"
    total_faces = 0

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        toks = line.split()
        tag = toks[0]
        if tag == "v" and len(toks) >= 4:
            all_verts.append((float(toks[1]), float(toks[2]), float(toks[3])))
        elif tag in ("o", "g") and len(toks) >= 2:
            current_name = " ".join(toks[1:]).strip() or "default"
        elif tag == "f" and len(toks) >= 4:
            if current_name not in part_faces:
                part_order.append(current_name)
            indices: list[int] = []
            for tok in toks[1:]:
                v_str = tok.split("/")[0]
                if not v_str:
                    raise InputInvalidError(f"malformed OBJ face token: {tok!r}")
                raw_idx = int(v_str)
                idx = raw_idx - 1 if raw_idx > 0 else len(all_verts) + raw_idx
                if idx < 0 or idx >= len(all_verts):
                    raise InputInvalidError(f"OBJ vertex index out of range: {raw_idx}")
                indices.append(idx)
            for k in range(1, len(indices) - 1):
                total_faces += 1
                if total_faces > max_faces:
                    raise BudgetExceededError(f"OBJ face count exceeds max_faces={max_faces}")
                part_faces[current_name].append((indices[0], indices[k], indices[k + 1]))

    if not part_order:
        raise InputInvalidError("OBJ contains no faces")

    parts: list[MeshPart] = []
    for pname in part_order:
        global_tris = part_faces[pname]
        if not global_tris:
            continue
        local_map: dict[int, int] = {}
        local_verts: list[Vec3] = []
        local_tris: list[Tri] = []
        for a, b, c in global_tris:
            tri_idx = []
            for gi in (a, b, c):
                li = local_map.get(gi)
                if li is None:
                    li = len(local_verts)
                    local_map[gi] = li
                    local_verts.append(all_verts[gi])
                tri_idx.append(li)
            local_tris.append((tri_idx[0], tri_idx[1], tri_idx[2]))
        if weld_tolerance is not None and weld_tolerance > 0:
            local_verts, local_tris = _weld_part_vertices(local_verts, local_tris, weld_tolerance)
        parts.append(MeshPart(name=pname, vertices=local_verts, faces=local_tris, color=None))
    return parts


def _mat4_identity() -> list[float]:
    return [
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    ]


def _mat4_mul(a: list[float], b: list[float]) -> list[float]:
    """Multiply two column-major 4x4 matrices (glTF convention)."""
    out = [0.0] * 16
    for col in range(4):
        for row in range(4):
            out[col * 4 + row] = sum(a[k * 4 + row] * b[col * 4 + k] for k in range(4))
    return out


def _mat4_from_trs(
    t: list[float] | None,
    r: list[float] | None,
    s: list[float] | None,
) -> list[float]:
    tx, ty, tz = (t[0], t[1], t[2]) if t else (0.0, 0.0, 0.0)
    qx, qy, qz, qw = (r[0], r[1], r[2], r[3]) if r else (0.0, 0.0, 0.0, 1.0)
    sx, sy, sz = (s[0], s[1], s[2]) if s else (1.0, 1.0, 1.0)
    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz
    return [
        (1.0 - 2.0 * (yy + zz)) * sx, (2.0 * (xy + wz)) * sx, (2.0 * (xz - wy)) * sx, 0.0,
        (2.0 * (xy - wz)) * sy, (1.0 - 2.0 * (xx + zz)) * sy, (2.0 * (yz + wx)) * sy, 0.0,
        (2.0 * (xz + wy)) * sz, (2.0 * (yz - wx)) * sz, (1.0 - 2.0 * (xx + yy)) * sz, 0.0,
        tx, ty, tz, 1.0,
    ]


def _mat4_apply(m: list[float], v: Vec3) -> Vec3:
    x, y, z = v
    return (
        m[0] * x + m[4] * y + m[8] * z + m[12],
        m[1] * x + m[5] * y + m[9] * z + m[13],
        m[2] * x + m[6] * y + m[10] * z + m[14],
    )


def _read_glb_accessor(
    gltf: dict[str, Any],
    bin_chunk: bytes,
    acc_index: int,
) -> list[Any]:
    accessors = gltf.get("accessors", [])
    buffer_views = gltf.get("bufferViews", [])
    if acc_index < 0 or acc_index >= len(accessors):
        raise InputInvalidError(f"GLB accessor index out of range: {acc_index}")
    acc = accessors[acc_index]
    bv_index = acc.get("bufferView")
    if bv_index is None or bv_index >= len(buffer_views):
        raise InputInvalidError(f"GLB accessor {acc_index} missing valid bufferView")
    bv = buffer_views[bv_index]
    comp_type = acc["componentType"]
    acc_type = acc["type"]
    count = int(acc["count"])
    base_offset = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))

    fmt_map = {5120: ("b", 1), 5121: ("B", 1), 5122: ("h", 2), 5123: ("H", 2), 5125: ("I", 4), 5126: ("f", 4)}
    num_map = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4}
    if comp_type not in fmt_map or acc_type not in num_map:
        raise InputInvalidError(f"unsupported GLB accessor format: {acc_type}/{comp_type}")

    ch, comp_size = fmt_map[comp_type]
    n_comp = num_map[acc_type]
    elem_size = comp_size * n_comp
    stride = int(bv.get("byteStride") or elem_size)
    if base_offset + max(0, count - 1) * stride + elem_size > len(bin_chunk):
        raise InputInvalidError("GLB accessor exceeds BIN chunk size")

    unpack = struct.Struct(f"<{n_comp}{ch}").unpack_from
    out: list[Any] = []
    pos = base_offset
    if n_comp == 1:
        for _ in range(count):
            out.append(unpack(bin_chunk, pos)[0])
            pos += stride
    else:
        for _ in range(count):
            out.append(unpack(bin_chunk, pos))
            pos += stride
    return out


def _parse_glb(
    data: bytes,
    *,
    max_faces: int,
    weld_tolerance: float | None,
    glb_y_up_to_z_up: bool,
) -> list[MeshPart]:
    if len(data) < 20:
        raise InputInvalidError("GLB payload too short")
    magic, version, total_len = struct.unpack_from("<3I", data, 0)
    if magic != _GLB_MAGIC or version != 2:
        raise InputInvalidError("unsupported GLB header (expected glTF 2.0)")
    if total_len > len(data):
        raise InputInvalidError("truncated GLB payload")

    offset = 12
    gltf_json: dict[str, Any] | None = None
    bin_chunk = b""
    while offset + 8 <= total_len:
        chunk_len, chunk_type = struct.unpack_from("<2I", data, offset)
        offset += 8
        if offset + chunk_len > total_len:
            raise InputInvalidError("truncated GLB chunk")
        chunk_bytes = data[offset : offset + chunk_len]
        offset += chunk_len
        if chunk_type == _GLB_CHUNK_JSON:
            gltf_json = json.loads(chunk_bytes.decode("utf-8"))
        elif chunk_type == _GLB_CHUNK_BIN:
            bin_chunk = chunk_bytes

    if gltf_json is None:
        raise InputInvalidError("GLB missing JSON chunk")

    meshes = gltf_json.get("meshes", [])
    nodes = gltf_json.get("nodes", [])
    materials = gltf_json.get("materials", [])
    scenes = gltf_json.get("scenes", [])
    scene_idx = int(gltf_json.get("scene", 0))

    root_nodes: list[int]
    if scenes and 0 <= scene_idx < len(scenes) and scenes[scene_idx].get("nodes"):
        root_nodes = list(scenes[scene_idx]["nodes"])
    elif nodes:
        child_set = {c for n in nodes for c in n.get("children", [])}
        root_nodes = [i for i in range(len(nodes)) if i not in child_set]
    else:
        root_nodes = []

    parts: list[MeshPart] = []
    used_names: dict[str, int] = defaultdict(int)
    total_faces = 0

    def _unique_name(raw: str) -> str:
        base = raw.strip() or "mesh"
        count = used_names[base]
        used_names[base] += 1
        return base if count == 0 else f"{base}_{count}"

    def _extract_mesh(mesh_idx: int, world_mat: list[float], node_name: str | None) -> None:
        nonlocal total_faces
        if mesh_idx < 0 or mesh_idx >= len(meshes):
            return
        mesh_obj = meshes[mesh_idx]
        base_name = node_name or mesh_obj.get("name") or f"mesh_{mesh_idx}"
        verts: list[Vec3] = []
        faces: list[Tri] = []
        color: RgbFloat | None = None

        for prim in mesh_obj.get("primitives", []):
            mode = prim.get("mode", 4)
            if mode != 4:
                continue  # Only TRIANGLES supported
            pos_acc = prim.get("attributes", {}).get("POSITION")
            if pos_acc is None:
                continue
            raw_positions = _read_glb_accessor(gltf_json, bin_chunk, pos_acc)
            v_offset = len(verts)
            for px, py, pz in raw_positions:
                wx, wy, wz = _mat4_apply(world_mat, (float(px), float(py), float(pz)))
                if glb_y_up_to_z_up:
                    verts.append((wx, -wz, wy))
                else:
                    verts.append((wx, wy, wz))

            if "indices" in prim:
                idxs = _read_glb_accessor(gltf_json, bin_chunk, prim["indices"])
            else:
                idxs = list(range(len(raw_positions)))

            n_tris = len(idxs) // 3
            total_faces += n_tris
            if total_faces > max_faces:
                raise BudgetExceededError(f"GLB face count exceeds max_faces={max_faces}")
            for i in range(0, n_tris * 3, 3):
                faces.append((v_offset + int(idxs[i]), v_offset + int(idxs[i + 1]), v_offset + int(idxs[i + 2])))

            if color is None and "material" in prim:
                mat_idx = prim["material"]
                if 0 <= mat_idx < len(materials):
                    pbr = materials[mat_idx].get("pbrMetallicRoughness", {})
                    bcf = pbr.get("baseColorFactor")
                    if isinstance(bcf, list) and len(bcf) >= 3:
                        # glTF baseColorFactor is linear RGB; convert to sRGB [0, 1]
                        color = (
                            max(0.0, min(1.0, float(bcf[0]))) ** (1.0 / 2.2),
                            max(0.0, min(1.0, float(bcf[1]))) ** (1.0 / 2.2),
                            max(0.0, min(1.0, float(bcf[2]))) ** (1.0 / 2.2),
                        )

        if faces:
            tol = 1e-6 if weld_tolerance is None else weld_tolerance
            if tol > 0:
                verts, faces = _weld_part_vertices(verts, faces, tol)
            parts.append(MeshPart(name=_unique_name(base_name), vertices=verts, faces=faces, color=color))

    def _visit(node_idx: int, parent_mat: list[float]) -> None:
        if node_idx < 0 or node_idx >= len(nodes):
            return
        node = nodes[node_idx]
        if "matrix" in node:
            local = [float(x) for x in node["matrix"]]
        else:
            local = _mat4_from_trs(node.get("translation"), node.get("rotation"), node.get("scale"))
        world = _mat4_mul(parent_mat, local)
        if "mesh" in node:
            _extract_mesh(int(node["mesh"]), world, node.get("name"))
        for child_idx in node.get("children", []):
            _visit(int(child_idx), world)

    if root_nodes:
        for rn in root_nodes:
            _visit(int(rn), _mat4_identity())
    else:
        for mi in range(len(meshes)):
            _extract_mesh(mi, _mat4_identity(), None)

    if not parts:
        raise InputInvalidError("GLB contains no triangle meshes")
    return parts


def _detect_format(source: str | pathlib.Path | bytes, fmt: MeshFormat, data: bytes) -> Literal["stl", "obj", "glb"]:
    if fmt != "auto":
        if fmt not in ("stl", "obj", "glb"):
            raise InputInvalidError(f"unsupported mesh format: {fmt!r}")
        return fmt
    if isinstance(source, (str, pathlib.Path)):
        ext = pathlib.Path(source).suffix.lower()
        if ext == ".stl":
            return "stl"
        if ext == ".obj":
            return "obj"
        if ext == ".glb":
            return "glb"
    if len(data) >= 4 and struct.unpack_from("<I", data, 0)[0] == _GLB_MAGIC:
        return "glb"
    if _is_binary_stl(data):
        return "stl"
    head = data[:256].lstrip()
    if head.lower().startswith(b"solid"):
        return "stl"
    return "obj"


def load_mesh(
    source: str | pathlib.Path | bytes,
    *,
    format: MeshFormat = "auto",
    unit: str = "mm",
    max_bytes: int = 100_000_000,
    max_faces: int = 2_000_000,
    weld_tolerance: float | None = None,
    glb_y_up_to_z_up: bool = True,
) -> MeshScene:
    """从文件路径或字节流解析 STL / OBJ / GLB 网格为统一 Z-up 场景结构。

    - STL 与 GLB 默认按 ``1e-6`` 容差焊接重合顶点以恢复跨法线/UV 接缝的拓扑连通性；传入 ``weld_tolerance=0`` 可关闭焊接。
    - GLB 遵循 glTF 2.0 的 Y-up 约定，默认自动旋转至 Z-up（保持右手绕序）；设 ``glb_y_up_to_z_up=False`` 可保留原始坐标。
    - 超出 ``max_bytes`` 或 ``max_faces`` 抛 ``BudgetExceededError``。
    """
    if max_bytes <= 0 or max_faces <= 0:
        raise InputInvalidError("max_bytes and max_faces must be positive integers")
    if isinstance(source, (bytes, bytearray)):
        data = bytes(source)
        if len(data) > max_bytes:
            raise BudgetExceededError(f"mesh bytes {len(data)} exceeds max_bytes={max_bytes}")
    elif isinstance(source, (str, pathlib.Path)):
        path = pathlib.Path(source)
        if not path.is_file():
            raise InputInvalidError(f"mesh file not found: {path}")
        size = path.stat().st_size
        if size > max_bytes:
            raise BudgetExceededError(f"mesh file size {size} exceeds max_bytes={max_bytes}")
        data = path.read_bytes()
    else:
        raise InputInvalidError("source must be a file path or bytes")

    detected = _detect_format(source, format, data)
    if detected == "stl":
        parts = _parse_stl(data, max_faces=max_faces, weld_tolerance=weld_tolerance)
    elif detected == "obj":
        parts = _parse_obj(data, max_faces=max_faces, weld_tolerance=weld_tolerance)
    else:
        parts = _parse_glb(
            data,
            max_faces=max_faces,
            weld_tolerance=weld_tolerance,
            glb_y_up_to_z_up=glb_y_up_to_z_up,
        )
    return MeshScene(parts=parts, source_format=detected, unit=unit)


# ---------------------------------------------------------------------------
# STL / OBJ / GLB Exporters
# ---------------------------------------------------------------------------

def _encode_stl_bytes(scene: MeshScene, *, binary: bool = True) -> bytes:
    all_tris: list[tuple[Vec3, Vec3, Vec3]] = []
    for part in scene["parts"]:
        verts = part["vertices"]
        for a, b, c in part["faces"]:
            all_tris.append((verts[a], verts[b], verts[c]))

    if binary:
        buf = bytearray(84 + 50 * len(all_tris))
        header = b"libs.mesh_kit binary STL"
        buf[: len(header)] = header
        struct.pack_into("<I", buf, 80, len(all_tris))
        pack = struct.Struct("<12fH").pack_into
        offset = 84
        for v0, v1, v2 in all_tris:
            n = _v_normalize(_v_cross(_v_sub(v1, v0), _v_sub(v2, v0)))
            pack(buf, offset, n[0], n[1], n[2], v0[0], v0[1], v0[2], v1[0], v1[1], v1[2], v2[0], v2[1], v2[2], 0)
            offset += 50
        return bytes(buf)

    lines = ["solid mesh_kit"]
    for v0, v1, v2 in all_tris:
        n = _v_normalize(_v_cross(_v_sub(v1, v0), _v_sub(v2, v0)))
        lines.append(f"  facet normal {n[0]:.6g} {n[1]:.6g} {n[2]:.6g}")
        lines.append("    outer loop")
        lines.append(f"      vertex {v0[0]:.6g} {v0[1]:.6g} {v0[2]:.6g}")
        lines.append(f"      vertex {v1[0]:.6g} {v1[1]:.6g} {v1[2]:.6g}")
        lines.append(f"      vertex {v2[0]:.6g} {v2[1]:.6g} {v2[2]:.6g}")
        lines.append("    endloop")
        lines.append("  endfacet")
    lines.append("endsolid mesh_kit\n")
    return "\n".join(lines).encode("utf-8")


def _encode_obj_bytes(scene: MeshScene) -> bytes:
    lines = ["# Exported by libs.mesh_kit"]
    v_offset = 1
    for part in scene["parts"]:
        lines.append(f"o {part['name']}")
        for x, y, z in part["vertices"]:
            lines.append(f"v {x:.6g} {y:.6g} {z:.6g}")
        for a, b, c in part["faces"]:
            lines.append(f"f {a + v_offset} {b + v_offset} {c + v_offset}")
        v_offset += len(part["vertices"])
    lines.append("")
    return "\n".join(lines).encode("utf-8")


def _encode_glb_bytes(scene: MeshScene, *, glb_z_up_to_y_up: bool = True) -> bytes:
    bin_buf = bytearray()
    buffer_views: list[dict[str, Any]] = []
    accessors: list[dict[str, Any]] = []
    meshes: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    materials: list[dict[str, Any]] = []

    def _pad4(buf: bytearray) -> None:
        rem = len(buf) % 4
        if rem:
            buf.extend(b"\x00" * (4 - rem))

    for pi, part in enumerate(scene["parts"]):
        verts = part["vertices"]
        faces = part["faces"]
        if not verts or not faces:
            continue

        # Positions
        _pad4(bin_buf)
        pos_offset = len(bin_buf)
        xs: list[float] = []
        ys: list[float] = []
        zs: list[float] = []
        for vx, vy, vz in verts:
            gx, gy, gz = (vx, vz, -vy) if glb_z_up_to_y_up else (vx, vy, vz)
            xs.append(gx)
            ys.append(gy)
            zs.append(gz)
            bin_buf.extend(struct.pack("<3f", gx, gy, gz))
        pos_len = len(bin_buf) - pos_offset
        pos_bv = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": pos_offset, "byteLength": pos_len, "target": 34962})
        pos_acc = len(accessors)
        accessors.append({
            "bufferView": pos_bv,
            "componentType": 5126,
            "count": len(verts),
            "type": "VEC3",
            "min": [min(xs), min(ys), min(zs)],
            "max": [max(xs), max(ys), max(zs)],
        })

        # Indices
        _pad4(bin_buf)
        idx_offset = len(bin_buf)
        for a, b, c in faces:
            bin_buf.extend(struct.pack("<3I", a, b, c))
        idx_len = len(bin_buf) - idx_offset
        idx_bv = len(buffer_views)
        buffer_views.append({"buffer": 0, "byteOffset": idx_offset, "byteLength": idx_len, "target": 34963})
        idx_acc = len(accessors)
        accessors.append({
            "bufferView": idx_bv,
            "componentType": 5125,
            "count": len(faces) * 3,
            "type": "SCALAR",
        })

        prim: dict[str, Any] = {"attributes": {"POSITION": pos_acc}, "indices": idx_acc, "mode": 4}
        color = part.get("color")
        if color is not None:
            mat_idx = len(materials)
            materials.append({
                "name": f"mat_{pi}",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [
                        max(0.0, min(1.0, float(color[0]))) ** 2.2,
                        max(0.0, min(1.0, float(color[1]))) ** 2.2,
                        max(0.0, min(1.0, float(color[2]))) ** 2.2,
                        1.0,
                    ],
                    "metallicFactor": 0.1,
                    "roughnessFactor": 0.6,
                },
            })
            prim["material"] = mat_idx

        mesh_idx = len(meshes)
        meshes.append({"name": part["name"], "primitives": [prim]})
        nodes.append({"name": part["name"], "mesh": mesh_idx})

    _pad4(bin_buf)
    gltf: dict[str, Any] = {
        "asset": {"version": "2.0", "generator": "libs.mesh_kit"},
        "scene": 0,
        "scenes": [{"nodes": list(range(len(nodes)))}],
        "nodes": nodes,
        "meshes": meshes,
        "accessors": accessors,
        "bufferViews": buffer_views,
        "buffers": [{"byteLength": len(bin_buf)}],
    }
    if materials:
        gltf["materials"] = materials

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    if len(json_bytes) % 4:
        json_bytes += b" " * (4 - (len(json_bytes) % 4))

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_buf)
    header = struct.pack("<3I", _GLB_MAGIC, 2, total_len)
    json_hdr = struct.pack("<2I", len(json_bytes), _GLB_CHUNK_JSON)
    bin_hdr = struct.pack("<2I", len(bin_buf), _GLB_CHUNK_BIN)
    return header + json_hdr + json_bytes + bin_hdr + bytes(bin_buf)


def save_mesh(
    scene: MeshScene,
    path: str | pathlib.Path,
    *,
    format: MeshFormat = "auto",
    binary_stl: bool = True,
    glb_z_up_to_y_up: bool = True,
) -> pathlib.Path:
    """原子写出 MeshScene 为 STL / OBJ / GLB 文件。"""
    _validate_scene(scene)
    target = pathlib.Path(path)
    if format == "auto":
        ext = target.suffix.lower()
        if ext == ".stl":
            fmt: Literal["stl", "obj", "glb"] = "stl"
        elif ext == ".obj":
            fmt = "obj"
        elif ext == ".glb":
            fmt = "glb"
        else:
            raise InputInvalidError(f"cannot infer mesh format from extension: {ext!r}")
    elif format in ("stl", "obj", "glb"):
        fmt = format
    else:
        raise InputInvalidError(f"unsupported mesh format: {format!r}")

    if fmt == "stl":
        payload = _encode_stl_bytes(scene, binary=binary_stl)
    elif fmt == "obj":
        payload = _encode_obj_bytes(scene)
    else:
        payload = _encode_glb_bytes(scene, glb_z_up_to_y_up=glb_z_up_to_y_up)
    return _atomic_write_bytes(target, payload)


# ---------------------------------------------------------------------------
# Topological & Physical Inspection
# ---------------------------------------------------------------------------

def inspect_part(
    part: MeshPart,
    *,
    degenerate_area_eps: float = 1e-12,
    overhang_angle_deg: float = 45.0,
) -> PartInspection:
    """对单个 MeshPart 执行拓扑流形与物理量体检（纯计算，无 I/O）。"""
    verts = part["vertices"]
    faces = part["faces"]
    n_verts = len(verts)
    n_faces = len(faces)

    nan_verts = sum(1 for v in verts if not _is_finite_vec3(v))

    # Bounding box over finite vertices
    finite_verts = [v for v in verts if _is_finite_vec3(v)]
    if finite_verts:
        min_x = min(v[0] for v in finite_verts)
        min_y = min(v[1] for v in finite_verts)
        min_z = min(v[2] for v in finite_verts)
        max_x = max(v[0] for v in finite_verts)
        max_y = max(v[1] for v in finite_verts)
        max_z = max(v[2] for v in finite_verts)
        bbox_min: Vec3 = (min_x, min_y, min_z)
        bbox_max: Vec3 = (max_x, max_y, max_z)
        size: Vec3 = (max_x - min_x, max_y - min_y, max_z - min_z)
    else:
        bbox_min = (0.0, 0.0, 0.0)
        bbox_max = (0.0, 0.0, 0.0)
        size = (0.0, 0.0, 0.0)

    undirected_counts: dict[tuple[int, int], int] = defaultdict(int)
    directed_counts: dict[tuple[int, int], int] = defaultdict(int)
    vert_to_faces: dict[int, list[int]] = defaultdict(list)

    degenerate_faces = 0
    signed_vol_6 = 0.0
    surface_area = 0.0
    vol_cx = vol_cy = vol_cz = 0.0
    area_cx = area_cy = area_cz = 0.0

    # Overhang threshold: downward normal nz < -cos(90 - angle) = -sin(angle)?
    # Actually angle from vertical down: a horizontal overhang face has nz = -1.
    # A 45-deg overhang from vertical has normal pointing downward with nz < -sin(45 deg) = -cos(45 deg).
    overhang_nz_limit = -math.cos(math.radians(overhang_angle_deg))
    overhang_area = 0.0
    non_bottom_area = 0.0
    z_floor_tol = max(1e-5, size[2] * 1e-4)

    for fi, (a, b, c) in enumerate(faces):
        vert_to_faces[a].append(fi)
        vert_to_faces[b].append(fi)
        vert_to_faces[c].append(fi)
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            undirected_counts[key] += 1
            directed_counts[(u, v)] += 1

        va, vb, vc = verts[a], verts[b], verts[c]
        if not (_is_finite_vec3(va) and _is_finite_vec3(vb) and _is_finite_vec3(vc)):
            degenerate_faces += 1
            continue

        ab = _v_sub(vb, va)
        ac = _v_sub(vc, va)
        cr = _v_cross(ab, ac)
        twice_area = _v_norm(cr)
        area = 0.5 * twice_area
        if area <= degenerate_area_eps or a == b or b == c or c == a:
            degenerate_faces += 1
            continue

        surface_area += area
        fcx = (va[0] + vb[0] + vc[0]) / 3.0
        fcy = (va[1] + vb[1] + vc[1]) / 3.0
        fcz = (va[2] + vb[2] + vc[2]) / 3.0
        area_cx += area * fcx
        area_cy += area * fcy
        area_cz += area * fcz

        # Signed tetrahedron volume * 6 = dot(va, cross(vb, vc))
        v6 = _v_dot(va, _v_cross(vb, vc))
        signed_vol_6 += v6
        vol_cx += v6 * (va[0] + vb[0] + vc[0]) * 0.25
        vol_cy += v6 * (va[1] + vb[1] + vc[1]) * 0.25
        vol_cz += v6 * (va[2] + vb[2] + vc[2]) * 0.25

        # Overhang check (ignore triangles resting on the bottom plane bbox_min.z)
        nz = cr[2] / twice_area
        on_bottom = (
            abs(va[2] - bbox_min[2]) <= z_floor_tol
            and abs(vb[2] - bbox_min[2]) <= z_floor_tol
            and abs(vc[2] - bbox_min[2]) <= z_floor_tol
        )
        if not on_bottom:
            non_bottom_area += area
            if nz < overhang_nz_limit:
                overhang_area += area

    boundary_edges = sum(1 for cnt in undirected_counts.values() if cnt == 1)
    non_manifold_edges = sum(1 for cnt in undirected_counts.values() if cnt > 2)
    consistent_winding = all(cnt == 1 for cnt in directed_counts.values()) and non_manifold_edges == 0

    # Non-manifold vertices: count vertices whose incident faces form > 1 edge-connected fan
    non_manifold_verts = 0
    for vi, inc_faces in vert_to_faces.items():
        if len(inc_faces) <= 1:
            continue
        inc_set = set(inc_faces)
        # Build adjacency among incident faces sharing an edge incident to vi
        edge_to_f: dict[int, list[int]] = defaultdict(list)
        for fi in inc_faces:
            a, b, c = faces[fi]
            for other in (a, b, c):
                if other != vi:
                    edge_to_f[other].append(fi)
        visited: set[int] = set()
        fans = 0
        for start in inc_faces:
            if start in visited:
                continue
            fans += 1
            q = deque([start])
            visited.add(start)
            while q:
                cur = q.popleft()
                a, b, c = faces[cur]
                for other in (a, b, c):
                    if other == vi:
                        continue
                    for nb in edge_to_f[other]:
                        if nb in inc_set and nb not in visited:
                            visited.add(nb)
                            q.append(nb)
        if fans > 1:
            non_manifold_verts += 1

    # Connected components (face-level via shared vertices)
    visited_faces = [False] * n_faces
    components = 0
    for fi in range(n_faces):
        if visited_faces[fi]:
            continue
        components += 1
        q = deque([fi])
        visited_faces[fi] = True
        while q:
            cur = q.popleft()
            for vi in faces[cur]:
                for nb in vert_to_faces[vi]:
                    if not visited_faces[nb]:
                        visited_faces[nb] = True
                        q.append(nb)

    n_edges = len(undirected_counts)
    used_verts = len(vert_to_faces)
    euler = used_verts - n_edges + n_faces
    watertight = (
        n_faces > 0
        and boundary_edges == 0
        and non_manifold_edges == 0
        and non_manifold_verts == 0
        and nan_verts == 0
    )
    genus: int | None = None
    if watertight and consistent_winding and (2 * components - euler) % 2 == 0:
        genus = (2 * components - euler) // 2

    signed_volume = signed_vol_6 / 6.0
    volume = abs(signed_volume)

    if watertight and abs(signed_vol_6) > 1e-12:
        centroid: Vec3 = (vol_cx / signed_vol_6, vol_cy / signed_vol_6, vol_cz / signed_vol_6)
    elif surface_area > 1e-12:
        centroid = (area_cx / surface_area, area_cy / surface_area, area_cz / surface_area)
    else:
        centroid = (
            0.5 * (bbox_min[0] + bbox_max[0]),
            0.5 * (bbox_min[1] + bbox_max[1]),
            0.5 * (bbox_min[2] + bbox_max[2]),
        )

    overhang_ratio = (overhang_area / non_bottom_area) if non_bottom_area > 1e-12 else 0.0

    return PartInspection(
        name=part["name"],
        verts=n_verts,
        edges=n_edges,
        faces=n_faces,
        euler=euler,
        genus=genus,
        watertight=watertight,
        consistent_winding=consistent_winding,
        non_manifold_edges=non_manifold_edges,
        non_manifold_verts=non_manifold_verts,
        boundary_edges=boundary_edges,
        degenerate_faces=degenerate_faces,
        nan_verts=nan_verts,
        components=components,
        signed_volume=signed_volume,
        volume=volume,
        surface_area=surface_area,
        bbox_min=bbox_min,
        bbox_max=bbox_max,
        size=size,
        centroid=centroid,
        overhang_area_ratio=overhang_ratio,
    )


def inspect_mesh(
    scene: MeshScene,
    *,
    degenerate_area_eps: float = 1e-12,
    overhang_angle_deg: float = 45.0,
) -> MeshInspection:
    """对整个 MeshScene 执行逐部件与全局拓扑、物理量体检（纯计算，无 I/O）。"""
    _validate_scene(scene)
    part_reports: dict[str, PartInspection] = {}
    for part in scene["parts"]:
        part_reports[part["name"]] = inspect_part(
            part,
            degenerate_area_eps=degenerate_area_eps,
            overhang_angle_deg=overhang_angle_deg,
        )

    if not part_reports:
        zero: Vec3 = (0.0, 0.0, 0.0)
        return MeshInspection(
            unit=scene["unit"],
            part_count=0,
            total_verts=0,
            total_faces=0,
            watertight=False,
            consistent_winding=False,
            total_volume=0.0,
            total_surface_area=0.0,
            bbox_min=zero,
            bbox_max=zero,
            size=zero,
            centroid=zero,
            parts={},
        )

    vals = list(part_reports.values())
    bmin: Vec3 = (
        min(p["bbox_min"][0] for p in vals),
        min(p["bbox_min"][1] for p in vals),
        min(p["bbox_min"][2] for p in vals),
    )
    bmax: Vec3 = (
        max(p["bbox_max"][0] for p in vals),
        max(p["bbox_max"][1] for p in vals),
        max(p["bbox_max"][2] for p in vals),
    )
    total_vol = sum(p["volume"] for p in vals)
    total_area = sum(p["surface_area"] for p in vals)
    if total_vol > 1e-12:
        cx = sum(p["centroid"][0] * p["volume"] for p in vals) / total_vol
        cy = sum(p["centroid"][1] * p["volume"] for p in vals) / total_vol
        cz = sum(p["centroid"][2] * p["volume"] for p in vals) / total_vol
        centroid: Vec3 = (cx, cy, cz)
    elif total_area > 1e-12:
        cx = sum(p["centroid"][0] * p["surface_area"] for p in vals) / total_area
        cy = sum(p["centroid"][1] * p["surface_area"] for p in vals) / total_area
        cz = sum(p["centroid"][2] * p["surface_area"] for p in vals) / total_area
        centroid = (cx, cy, cz)
    else:
        centroid = (0.5 * (bmin[0] + bmax[0]), 0.5 * (bmin[1] + bmax[1]), 0.5 * (bmin[2] + bmax[2]))

    return MeshInspection(
        unit=scene["unit"],
        part_count=len(vals),
        total_verts=sum(p["verts"] for p in vals),
        total_faces=sum(p["faces"] for p in vals),
        watertight=all(p["watertight"] for p in vals),
        consistent_winding=all(p["consistent_winding"] for p in vals),
        total_volume=total_vol,
        total_surface_area=total_area,
        bbox_min=bmin,
        bbox_max=bmax,
        size=(bmax[0] - bmin[0], bmax[1] - bmin[1], bmax[2] - bmin[2]),
        centroid=centroid,
        parts=part_reports,
    )


# ---------------------------------------------------------------------------
# Multi-Part Assembly Contact & Clearance
# ---------------------------------------------------------------------------

def _aabb_distance(min_a: Vec3, max_a: Vec3, min_b: Vec3, max_b: Vec3) -> tuple[float, float]:
    """Return (euclidean_gap, signed_max_axis_gap). Negative signed gap means AABBs overlap."""
    dx = max(min_b[0] - max_a[0], min_a[0] - max_b[0])
    dy = max(min_b[1] - max_a[1], min_a[1] - max_b[1])
    dz = max(min_b[2] - max_a[2], min_a[2] - max_b[2])
    signed_gap = max(dx, dy, dz)
    gap = math.sqrt(max(0.0, dx) ** 2 + max(0.0, dy) ** 2 + max(0.0, dz) ** 2)
    return gap, signed_gap


def _segment_intersects_triangle(
    p0: Vec3, p1: Vec3, v0: Vec3, v1: Vec3, v2: Vec3, eps: float = 1e-7
) -> bool:
    """Strictly interior segment-triangle piercing check (Möller-Trumbore)."""
    d = _v_sub(p1, p0)
    e1 = _v_sub(v1, v0)
    e2 = _v_sub(v2, v0)
    h = _v_cross(d, e2)
    a = _v_dot(e1, h)
    if -eps < a < eps:
        return False
    f = 1.0 / a
    s = _v_sub(p0, v0)
    u = f * _v_dot(s, h)
    if u <= eps or u >= 1.0 - eps:
        return False
    q = _v_cross(s, e1)
    v = f * _v_dot(d, q)
    if v <= eps or u + v >= 1.0 - eps:
        return False
    t = f * _v_dot(e2, q)
    return eps < t < 1.0 - eps


def _tri_aabb(v0: Vec3, v1: Vec3, v2: Vec3) -> tuple[float, float, float, float, float, float]:
    return (
        min(v0[0], v1[0], v2[0]),
        min(v0[1], v1[1], v2[1]),
        min(v0[2], v1[2], v2[2]),
        max(v0[0], v1[0], v2[0]),
        max(v0[1], v1[1], v2[1]),
        max(v0[2], v1[2], v2[2]),
    )


def _point_in_aabb(p: Vec3, bmin: Vec3, bmax: Vec3, pad: float) -> bool:
    return (
        bmin[0] - pad <= p[0] <= bmax[0] + pad
        and bmin[1] - pad <= p[1] <= bmax[1] + pad
        and bmin[2] - pad <= p[2] <= bmax[2] + pad
    )


def _parts_pierce(
    part_a: MeshPart,
    part_b: MeshPart,
    overlap_min: Vec3,
    overlap_max: Vec3,
    *,
    tol: float,
    max_checks: int,
) -> bool:
    """Check if triangles of part_a strictly pierce triangles of part_b in their AABB overlap."""
    def _filter_tris(part: MeshPart) -> list[tuple[Vec3, Vec3, Vec3, tuple[float, ...]]]:
        verts = part["vertices"]
        out = []
        for a, b, c in part["faces"]:
            v0, v1, v2 = verts[a], verts[b], verts[c]
            tb = _tri_aabb(v0, v1, v2)
            if (
                tb[3] < overlap_min[0] - tol or tb[0] > overlap_max[0] + tol
                or tb[4] < overlap_min[1] - tol or tb[1] > overlap_max[1] + tol
                or tb[5] < overlap_min[2] - tol or tb[2] > overlap_max[2] + tol
            ):
                continue
            out.append((v0, v1, v2, tb))
        return out

    tris_a = _filter_tris(part_a)
    tris_b = _filter_tris(part_b)
    if not tris_a or not tris_b:
        return False

    # Uniform stride subsampling if overlap has huge triangle counts
    if len(tris_a) * len(tris_b) > max_checks:
        lim = max(1, int(math.sqrt(max_checks)))
        if len(tris_a) > lim:
            step = max(1, len(tris_a) // lim)
            tris_a = tris_a[::step][:lim]
        if len(tris_b) > lim:
            step = max(1, len(tris_b) // lim)
            tris_b = tris_b[::step][:lim]

    for a0, a1, a2, ba in tris_a:
        for b0, b1, b2, bb in tris_b:
            if (
                ba[3] < bb[0] or ba[0] > bb[3]
                or ba[4] < bb[1] or ba[1] > bb[4]
                or ba[5] < bb[2] or ba[2] > bb[5]
            ):
                continue
            if (
                _segment_intersects_triangle(a0, a1, b0, b1, b2)
                or _segment_intersects_triangle(a1, a2, b0, b1, b2)
                or _segment_intersects_triangle(a2, a0, b0, b1, b2)
                or _segment_intersects_triangle(b0, b1, a0, a1, a2)
                or _segment_intersects_triangle(b1, b2, a0, a1, a2)
                or _segment_intersects_triangle(b2, b0, a0, a1, a2)
            ):
                return True
    return False


def check_assembly_contacts(
    scene: MeshScene,
    *,
    contact_tol: float = 1e-3,
    max_pair_checks: int = 200_000,
) -> list[PartContact]:
    """检测多部件装配体中两两部件的空间接触关系：FlushContact / Intersecting / Gap。

    使用 AABB 快速剔除 + 重叠区三角形严格穿透检测，纯标准库实现，受 ``max_pair_checks`` 有界约束。
    """
    _validate_scene(scene)
    if contact_tol < 0:
        raise InputInvalidError("contact_tol must be non-negative")
    parts = scene["parts"]
    if len(parts) < 2:
        return []

    bboxes: list[tuple[Vec3, Vec3]] = []
    for p in parts:
        insp = inspect_part(p)
        bboxes.append((insp["bbox_min"], insp["bbox_max"]))

    results: list[PartContact] = []
    for i in range(len(parts)):
        min_a, max_a = bboxes[i]
        for j in range(i + 1, len(parts)):
            min_b, max_b = bboxes[j]
            euclid_gap, signed_gap = _aabb_distance(min_a, max_a, min_b, max_b)
            if signed_gap > contact_tol:
                results.append(PartContact(
                    a=parts[i]["name"],
                    b=parts[j]["name"],
                    kind="Gap",
                    min_distance=round(euclid_gap, 6),
                    aabb_gap=round(signed_gap, 6),
                ))
                continue

            # AABBs touch or overlap
            if signed_gap >= -contact_tol:
                # Touching along a plane within contact_tol
                results.append(PartContact(
                    a=parts[i]["name"],
                    b=parts[j]["name"],
                    kind="FlushContact",
                    min_distance=round(max(0.0, euclid_gap), 6),
                    aabb_gap=round(signed_gap, 6),
                ))
                continue

            # AABBs genuinely overlap: check triangle piercing in overlap region
            ov_min = (max(min_a[0], min_b[0]), max(min_a[1], min_b[1]), max(min_a[2], min_b[2]))
            ov_max = (min(max_a[0], max_b[0]), min(max_a[1], max_b[1]), min(max_a[2], max_b[2]))
            piercing = _parts_pierce(
                parts[i], parts[j], ov_min, ov_max, tol=contact_tol, max_checks=max_pair_checks
            )
            if piercing:
                results.append(PartContact(
                    a=parts[i]["name"],
                    b=parts[j]["name"],
                    kind="Intersecting",
                    min_distance=0.0,
                    aabb_gap=round(signed_gap, 6),
                ))
            else:
                # Check if any vertex of A lies near/inside B's overlap region
                near_a = [v for v in parts[i]["vertices"] if _point_in_aabb(v, ov_min, ov_max, contact_tol)]
                near_b = [v for v in parts[j]["vertices"] if _point_in_aabb(v, ov_min, ov_max, contact_tol)]
                if near_a and near_b:
                    step_a = max(1, len(near_a) // 200)
                    step_b = max(1, len(near_b) // 200)
                    min_d = min(
                        _v_norm(_v_sub(va, vb))
                        for va in near_a[::step_a]
                        for vb in near_b[::step_b]
                    )
                else:
                    min_d = max(0.0, euclid_gap)
                kind: Literal["FlushContact", "Gap"] = "FlushContact" if min_d <= contact_tol * 5 else "Gap"
                results.append(PartContact(
                    a=parts[i]["name"],
                    b=parts[j]["name"],
                    kind=kind,
                    min_distance=round(min_d, 6),
                    aabb_gap=round(signed_gap, 6),
                ))
    return results


# ---------------------------------------------------------------------------
# 3D Print & Asset Delivery Gate
# ---------------------------------------------------------------------------

def evaluate_mesh_gate(
    scene: MeshScene,
    *,
    require_watertight: bool = True,
    require_consistent_winding: bool = True,
    max_faces: int | None = None,
    max_size: Vec3 | None = None,
    min_size: Vec3 | None = None,
    max_overhang_ratio: float | None = 0.25,
    require_grounded: bool = False,
    ground_z: float = 0.0,
    ground_tol: float = 1e-2,
    check_stability: bool = False,
    check_contacts: bool = True,
    allow_intersections: bool = False,
    max_components_per_part: int | None = 1,
) -> MeshGateReport:
    """按 3D 打印 / 资产交付门禁规则评估场景，分层返回 blocking、warnings 与修复建议。"""
    insp = inspect_mesh(scene)
    blocking: list[MeshFinding] = []
    warnings: list[MeshFinding] = []

    if insp["part_count"] == 0 or insp["total_faces"] == 0:
        blocking.append(MeshFinding(
            code="EMPTY_SCENE",
            severity="blocking",
            part="*",
            message="scene contains no triangle geometry",
            suggestion="ensure at least one non-empty part is exported",
        ))
        return MeshGateReport(passed=False, blocking=blocking, warnings=warnings, contacts=[], inspection=insp)

    for pname, pinsp in insp["parts"].items():
        if pinsp["nan_verts"] > 0:
            blocking.append(MeshFinding(
                code="NAN_VERTICES",
                severity="blocking",
                part=pname,
                message=f"{pinsp['nan_verts']} non-finite (NaN/Inf) vertices detected",
                suggestion="inspect upstream math/transform for division by zero or invalid inputs",
            ))
        if require_watertight and not pinsp["watertight"]:
            blocking.append(MeshFinding(
                code="NON_WATERTIGHT",
                severity="blocking",
                part=pname,
                message=(
                    f"mesh is not watertight (boundary_edges={pinsp['boundary_edges']}, "
                    f"non_manifold_edges={pinsp['non_manifold_edges']}, "
                    f"non_manifold_verts={pinsp['non_manifold_verts']})"
                ),
                suggestion="close open boundary loops, weld coincident vertices, or fix boolean seams",
            ))
        if require_consistent_winding and not pinsp["consistent_winding"]:
            blocking.append(MeshFinding(
                code="INCONSISTENT_WINDING",
                severity="blocking",
                part=pname,
                message="triangle winding is inconsistent across shared edges",
                suggestion="recompute consistent outward normals before export",
            ))
        if pinsp["watertight"] and pinsp["signed_volume"] < 0:
            blocking.append(MeshFinding(
                code="INVERTED_NORMALS",
                severity="blocking",
                part=pname,
                message=f"closed mesh has negative signed_volume ({pinsp['signed_volume']:.4f})",
                suggestion="call normalize_mesh(scene, fix_negative_volume=True) to flip triangle winding",
            ))
        if pinsp["degenerate_faces"] > 0:
            warnings.append(MeshFinding(
                code="DEGENERATE_FACES",
                severity="warning",
                part=pname,
                message=f"{pinsp['degenerate_faces']} zero-area or degenerate triangles detected",
                suggestion="weld vertices or remove zero-area sliver triangles",
            ))
        if max_components_per_part is not None and pinsp["components"] > max_components_per_part:
            warnings.append(MeshFinding(
                code="FLOATING_SHELL",
                severity="warning",
                part=pname,
                message=f"part contains {pinsp['components']} disconnected shells (limit={max_components_per_part})",
                suggestion="split disconnected shells into named parts or union overlapping geometry",
            ))
        if max_overhang_ratio is not None and pinsp["overhang_area_ratio"] > max_overhang_ratio:
            warnings.append(MeshFinding(
                code="HIGH_OVERHANG",
                severity="warning",
                part=pname,
                message=(
                    f"overhang surface ratio {pinsp['overhang_area_ratio']:.1%} exceeds "
                    f"threshold {max_overhang_ratio:.1%}"
                ),
                suggestion="reorient part, add chamfers/45-deg transitions, or enable 3D print supports",
            ))

    if max_faces is not None and insp["total_faces"] > max_faces:
        blocking.append(MeshFinding(
            code="EXCEEDS_MAX_FACES",
            severity="blocking",
            part="*",
            message=f"total faces {insp['total_faces']} exceeds budget {max_faces}",
            suggestion="decimate mesh or reduce curve/cylinder tessellation segments",
        ))

    if max_size is not None:
        if any(insp["size"][k] > max_size[k] for k in range(3)):
            blocking.append(MeshFinding(
                code="EXCEEDS_BUILD_VOLUME",
                severity="blocking",
                part="*",
                message=f"scene size {tuple(round(x, 3) for x in insp['size'])} exceeds max_size {max_size}",
                suggestion="scale down with normalize_mesh(scene, scale=...) or split into sub-parts",
            ))

    if min_size is not None:
        if any(insp["size"][k] < min_size[k] for k in range(3)):
            blocking.append(MeshFinding(
                code="BELOW_MIN_SIZE",
                severity="blocking",
                part="*",
                message=f"scene size {tuple(round(x, 3) for x in insp['size'])} is below min_size {min_size}",
                suggestion="check unit scaling (e.g. meters vs millimeters) and rescale via normalize_mesh",
            ))

    if require_grounded and abs(insp["bbox_min"][2] - ground_z) > ground_tol:
        blocking.append(MeshFinding(
            code="NOT_GROUNDED",
            severity="blocking",
            part="*",
            message=f"scene min Z is {insp['bbox_min'][2]:.4f}, expected {ground_z:.4f} (±{ground_tol})",
            suggestion=f"call normalize_mesh(scene, align_z0={ground_z})",
        ))

    if check_stability:
        # Check whether XY centroid projects inside the bottom-footprint AABB
        z_floor = insp["bbox_min"][2] + max(ground_tol, insp["size"][2] * 0.01)
        foot_xs: list[float] = []
        foot_ys: list[float] = []
        for part in scene["parts"]:
            for vx, vy, vz in part["vertices"]:
                if math.isfinite(vz) and vz <= z_floor:
                    foot_xs.append(vx)
                    foot_ys.append(vy)
        if foot_xs:
            cx, cy, _ = insp["centroid"]
            if not (min(foot_xs) <= cx <= max(foot_xs) and min(foot_ys) <= cy <= max(foot_ys)):
                warnings.append(MeshFinding(
                    code="UNSTABLE_CENTROID",
                    severity="warning",
                    part="*",
                    message=(
                        f"centroid XY ({cx:.2f}, {cy:.2f}) falls outside ground footprint "
                        f"[{min(foot_xs):.2f}..{max(foot_xs):.2f}, {min(foot_ys):.2f}..{max(foot_ys):.2f}]"
                    ),
                    suggestion="widen base/stand or shift upper mass over the ground footprint",
                ))

    contacts: list[PartContact] = []
    if check_contacts and len(scene["parts"]) >= 2:
        contacts = check_assembly_contacts(scene)
        for c in contacts:
            if c["kind"] == "Intersecting" and not allow_intersections:
                warnings.append(MeshFinding(
                    code="PART_INTERSECTION",
                    severity="warning",
                    part=f"{c['a']}<->{c['b']}",
                    message=f"parts '{c['a']}' and '{c['b']}' volumetrically interpenetrate",
                    suggestion="add clearance between parts or boolean-union them into a single solid",
                ))

    return MeshGateReport(
        passed=len(blocking) == 0,
        blocking=blocking,
        warnings=warnings,
        contacts=contacts,
        inspection=insp,
    )


# ---------------------------------------------------------------------------
# Normalization & Version Diff
# ---------------------------------------------------------------------------

def normalize_mesh(
    scene: MeshScene,
    *,
    scale: float = 1.0,
    center_xy: bool = False,
    align_z0: float | None = None,
    fix_negative_volume: bool = False,
    weld_tolerance: float | None = None,
    unit: str | None = None,
) -> MeshScene:
    """返回归一化后的新 MeshScene（不修改输入）：支持缩放、XY 居中、Z 落底、负体积翻面与顶点焊接。"""
    _validate_scene(scene)
    if not math.isfinite(scale) or scale <= 0:
        raise InputInvalidError("scale must be a positive finite number")

    # Compute pre-transform global bounds if centering or aligning Z
    all_v = [v for p in scene["parts"] for v in p["vertices"] if _is_finite_vec3(v)]
    if all_v:
        dx = -0.5 * (min(v[0] for v in all_v) + max(v[0] for v in all_v)) * scale if center_xy else 0.0
        dy = -0.5 * (min(v[1] for v in all_v) + max(v[1] for v in all_v)) * scale if center_xy else 0.0
        dz = (align_z0 - min(v[2] for v in all_v) * scale) if align_z0 is not None else 0.0
    else:
        dx = dy = dz = 0.0

    new_parts: list[MeshPart] = []
    for part in scene["parts"]:
        verts = [(v[0] * scale + dx, v[1] * scale + dy, v[2] * scale + dz) for v in part["vertices"]]
        faces = list(part["faces"])
        if weld_tolerance is not None and weld_tolerance > 0:
            verts, faces = _weld_part_vertices(verts, faces, weld_tolerance)
        candidate = MeshPart(name=part["name"], vertices=verts, faces=faces, color=part.get("color"))
        if fix_negative_volume:
            pinsp = inspect_part(candidate)
            if pinsp["watertight"] and pinsp["signed_volume"] < 0:
                candidate = MeshPart(
                    name=part["name"],
                    vertices=verts,
                    faces=[(a, c, b) for (a, b, c) in faces],
                    color=part.get("color"),
                )
        new_parts.append(candidate)

    return MeshScene(
        parts=new_parts,
        source_format=scene["source_format"],
        unit=scene["unit"] if unit is None else unit,
    )


def diff_meshes(before: MeshScene, after: MeshScene, *, tol: float = 1e-4) -> MeshDiff:
    """比较两版 3D 场景的部件增删、面数、体积、尺寸与流形状态变化，返回结构化结果与紧凑文本摘要。"""
    insp_b = inspect_mesh(before)
    insp_a = inspect_mesh(after)
    names_b = set(insp_b["parts"].keys())
    names_a = set(insp_a["parts"].keys())

    added = sorted(names_a - names_b)
    removed = sorted(names_b - names_a)
    changed: list[PartDiff] = []
    unchanged: list[str] = []

    for name in sorted(names_a & names_b):
        pb = insp_b["parts"][name]
        pa = insp_a["parts"][name]
        f_delta = pa["faces"] - pb["faces"]
        v_delta = pa["volume"] - pb["volume"]
        v_pct = (v_delta / pb["volume"] * 100.0) if pb["volume"] > 1e-12 else None
        s_delta: Vec3 = (
            pa["size"][0] - pb["size"][0],
            pa["size"][1] - pb["size"][1],
            pa["size"][2] - pb["size"][2],
        )
        nm_delta = (pa["non_manifold_edges"] + pa["non_manifold_verts"]) - (
            pb["non_manifold_edges"] + pb["non_manifold_verts"]
        )
        is_changed = (
            f_delta != 0
            or abs(v_delta) > tol
            or any(abs(x) > tol for x in s_delta)
            or pb["watertight"] != pa["watertight"]
            or nm_delta != 0
        )
        if is_changed:
            changed.append(PartDiff(
                name=name,
                faces_delta=f_delta,
                volume_delta=round(v_delta, 6),
                volume_pct=round(v_pct, 3) if v_pct is not None else None,
                size_delta=(round(s_delta[0], 6), round(s_delta[1], 6), round(s_delta[2], 6)),
                watertight_before=pb["watertight"],
                watertight_after=pa["watertight"],
                non_manifold_delta=nm_delta,
            ))
        else:
            unchanged.append(name)

    tokens: list[str] = []
    for n in added:
        tokens.append(f"+{n} (vol={insp_a['parts'][n]['volume']:.2f})")
    for n in removed:
        tokens.append(f"-{n}")
    for c in changed:
        sign = "+" if c["volume_delta"] >= 0 else ""
        tokens.append(f"~{c['name']} (faces={c['faces_delta']:+d}, vol={sign}{c['volume_delta']:.2f})")
    summary = "; ".join(tokens) if tokens else "no geometry changes"

    return MeshDiff(
        added_parts=added,
        removed_parts=removed,
        changed_parts=changed,
        unchanged_parts=unchanged,
        text=summary,
    )


# ---------------------------------------------------------------------------
# Zero-GPU Visual Inspection: SVG Blueprint & Pillow Quad-View Renderer
# ---------------------------------------------------------------------------

def _view_basis(view: Literal["front", "back", "right", "left", "top", "iso"]) -> tuple[Vec3, Vec3, Vec3]:
    """Return orthonormal camera basis (right, up, forward_to_camera) in Z-up world coordinates."""
    if view == "front":
        return ((1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, -1.0, 0.0))
    if view == "back":
        return ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0), (0.0, 1.0, 0.0))
    if view == "right":
        return ((0.0, 1.0, 0.0), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0))
    if view == "left":
        return ((0.0, -1.0, 0.0), (0.0, 0.0, 1.0), (-1.0, 0.0, 0.0))
    if view == "top":
        return ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
    if view == "iso":
        # Looking from (+X, -Y, +Z) toward origin
        fwd = _v_normalize((1.0, -1.0, 0.85))
        world_up = (0.0, 0.0, 1.0)
        right = _v_normalize(_v_cross(world_up, fwd))
        up = _v_cross(fwd, right)
        return (right, up, fwd)
    raise InputInvalidError(f"unsupported view: {view!r}")


def _extract_feature_edges(part: MeshPart, crease_deg: float = 28.0) -> list[tuple[Vec3, Vec3]]:
    """Extract silhouette/boundary/sharp-crease edges for crisp vector blueprint rendering."""
    verts = part["vertices"]
    faces = part["faces"]
    cos_thresh = math.cos(math.radians(crease_deg))
    edge_normals: dict[tuple[int, int], list[Vec3]] = defaultdict(list)

    for a, b, c in faces:
        va, vb, vc = verts[a], verts[b], verts[c]
        if not (_is_finite_vec3(va) and _is_finite_vec3(vb) and _is_finite_vec3(vc)):
            continue
        n = _v_normalize(_v_cross(_v_sub(vb, va), _v_sub(vc, va)))
        if _v_norm(n) <= 1e-12:
            continue
        for u, v in ((a, b), (b, c), (c, a)):
            key = (u, v) if u < v else (v, u)
            edge_normals[key].append(n)

    segments: list[tuple[Vec3, Vec3]] = []
    for (u, v), normals in edge_normals.items():
        keep = len(normals) != 2 or _v_dot(normals[0], normals[1]) < cos_thresh
        if keep:
            segments.append((verts[u], verts[v]))
    return segments


def render_mesh_blueprint_svg(
    scene: MeshScene,
    *,
    width: int = 1200,
    height: int = 900,
    show_dimensions: bool = True,
    title: str | None = None,
    crease_deg: float = 28.0,
    output_path: str | pathlib.Path | None = None,
) -> str:
    """纯标准库生成带尺寸标注的四视图（F/R/T/ISO）矢量工程蓝图 SVG。"""
    _validate_scene(scene)
    if width < 200 or height < 200:
        raise InputInvalidError("SVG width and height must be >= 200")
    insp = inspect_mesh(scene)
    if insp["total_faces"] == 0:
        raise InputInvalidError("cannot render empty scene")

    all_edges: list[tuple[Vec3, Vec3]] = []
    for part in scene["parts"]:
        all_edges.extend(_extract_feature_edges(part, crease_deg=crease_deg))
    if not all_edges:
        # Fallback: include all triangle edges if smooth sphere had no sharp creases
        for part in scene["parts"]:
            vs = part["vertices"]
            for a, b, c in part["faces"][::max(1, len(part["faces"]) // 1500)]:
                all_edges.append((vs[a], vs[b]))
                all_edges.append((vs[b], vs[c]))
                all_edges.append((vs[c], vs[a]))

    # Compute uniform orthographic scale across all 4 panels using 3D bounding sphere
    cx = 0.5 * (insp["bbox_min"][0] + insp["bbox_max"][0])
    cy = 0.5 * (insp["bbox_min"][1] + insp["bbox_max"][1])
    cz = 0.5 * (insp["bbox_min"][2] + insp["bbox_max"][2])
    center = (cx, cy, cz)
    sx, sy, sz = insp["size"]
    diag = max(1e-6, math.sqrt(sx * sx + sy * sy + sz * sz))

    pad = 24
    header_h = 34 if title else 0
    cell_w = (width - pad * 3) / 2.0
    cell_h = (height - header_h - pad * 3) / 2.0
    scale = min(cell_w, cell_h) * 0.72 / diag

    panels: list[tuple[Literal["front", "right", "top", "iso"], str, float, float]] = [
        ("front", "FRONT (X-Z)", pad, header_h + pad),
        ("right", "RIGHT (Y-Z)", pad * 2 + cell_w, header_h + pad),
        ("top", "TOP (X-Y)", pad, header_h + pad * 2 + cell_h),
        ("iso", "ISOMETRIC", pad * 2 + cell_w, header_h + pad * 2 + cell_h),
    ]

    lines = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        f'<rect width="100%" height="100%" fill="#f8fafc"/>',
        '<style>'
        'text{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;fill:#1e293b;}'
        '.lbl{font-size:13px;font-weight:600;}'
        '.dim{font-size:12px;fill:#2563eb;}'
        '.frame{fill:#ffffff;stroke:#cbd5e1;stroke-width:1;}'
        '.edge{stroke:#0f172a;stroke-width:1.1;stroke-linecap:round;fill:none;}'
        '</style>',
    ]
    if title:
        safe_title = title.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        lines.append(
            f'<text x="{pad}" y="24" font-size="15" font-weight="700">{safe_title}</text>'
        )

    for vname, label, ox, oy in panels:
        right, up, _ = _view_basis(vname)
        mid_x = ox + cell_w * 0.5
        mid_y = oy + cell_h * 0.5
        lines.append(f'<rect class="frame" x="{ox:.1f}" y="{oy:.1f}" width="{cell_w:.1f}" height="{cell_h:.1f}" rx="4"/>')
        lines.append(f'<text class="lbl" x="{ox + 10:.1f}" y="{oy + 20:.1f}">{label}</text>')

        path_cmds: list[str] = []
        for p0, p1 in all_edges:
            d0 = _v_sub(p0, center)
            d1 = _v_sub(p1, center)
            x0 = mid_x + _v_dot(d0, right) * scale
            y0 = mid_y - _v_dot(d0, up) * scale
            x1 = mid_x + _v_dot(d1, right) * scale
            y1 = mid_y - _v_dot(d1, up) * scale
            path_cmds.append(f"M{x0:.1f} {y0:.1f}L{x1:.1f} {y1:.1f}")
        lines.append(f'<path class="edge" d="{"".join(path_cmds)}"/>')

        if show_dimensions:
            u = scene["unit"]
            if vname == "front":
                dim_txt = f"W={sx:.2f} {u}  H={sz:.2f} {u}"
            elif vname == "right":
                dim_txt = f"D={sy:.2f} {u}  H={sz:.2f} {u}"
            elif vname == "top":
                dim_txt = f"W={sx:.2f} {u}  D={sy:.2f} {u}"
            else:
                dim_txt = f"Parts={insp['part_count']}  Faces={insp['total_faces']}  Vol={insp['total_volume']:.1f} {u}³"
            lines.append(f'<text class="dim" x="{ox + 10:.1f}" y="{oy + cell_h - 10:.1f}">{dim_txt}</text>')

    lines.append("</svg>\n")
    svg = "\n".join(lines)
    if output_path is not None:
        write_text(output_path, svg)
    return svg


def _shade_color(base_rgb: RgbFloat, normal_cam: Vec3) -> tuple[int, int, int]:
    """Two-light studio shading in camera space (key light top-right-front + fill light)."""
    key = _v_normalize((0.45, 0.55, 0.70))
    fill = _v_normalize((-0.60, -0.25, 0.55))
    ndotl_key = max(0.0, _v_dot(normal_cam, key))
    ndotl_fill = max(0.0, _v_dot(normal_cam, fill))
    # Subtle hemisphere ambient + key + fill
    hemi = 0.28 + 0.10 * (0.5 * (normal_cam[1] + 1.0))
    intensity = min(1.05, hemi + 0.58 * ndotl_key + 0.18 * ndotl_fill)
    r = max(0, min(255, int(round(base_rgb[0] * intensity * 255))))
    g = max(0, min(255, int(round(base_rgb[1] * intensity * 255))))
    b = max(0, min(255, int(round(base_rgb[2] * intensity * 255))))
    return (r, g, b)


def _render_single_view(
    scene: MeshScene,
    insp: MeshInspection,
    view: Literal["front", "back", "right", "left", "top", "iso"],
    panel_size: int,
    background: tuple[int, int, int],
    label: str | None,
) -> Any:
    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise SourceUnavailableError("Pillow is required for render_mesh_preview") from exc

    img = Image.new("RGB", (panel_size, panel_size), background)
    draw = ImageDraw.Draw(img)

    right, up, fwd = _view_basis(view)
    cx = 0.5 * (insp["bbox_min"][0] + insp["bbox_max"][0])
    cy = 0.5 * (insp["bbox_min"][1] + insp["bbox_max"][1])
    cz = 0.5 * (insp["bbox_min"][2] + insp["bbox_max"][2])
    center = (cx, cy, cz)

    # Project all vertices once per view to find tight 2D extent
    proj_parts: list[tuple[list[Vec3], list[Tri], RgbFloat]] = []
    min_u = min_v = float("inf")
    max_u = max_v = float("-inf")

    for pi, part in enumerate(scene["parts"]):
        base_color = part.get("color") or _DEFAULT_PALETTE[pi % len(_DEFAULT_PALETTE)]
        p_verts: list[Vec3] = []
        for v in part["vertices"]:
            if not _is_finite_vec3(v):
                p_verts.append((0.0, 0.0, 0.0))
                continue
            d = _v_sub(v, center)
            pu = _v_dot(d, right)
            pv = _v_dot(d, up)
            pz = _v_dot(d, fwd)
            p_verts.append((pu, pv, pz))
            if pu < min_u:
                min_u = pu
            if pu > max_u:
                max_u = pu
            if pv < min_v:
                min_v = pv
            if pv > max_v:
                max_v = pv
        proj_parts.append((p_verts, part["faces"], base_color))

    span = max(1e-6, max_u - min_u, max_v - min_v)
    mid_u = 0.5 * (min_u + max_u)
    mid_v = 0.5 * (min_v + max_v)
    scale = (panel_size * 0.80) / span
    half = panel_size * 0.5

    # Gather visible triangles sorted back-to-front by camera-space Z
    draw_list: list[tuple[float, tuple[float, float, float, float, float, float], tuple[int, int, int]]] = []
    for p_verts, faces, base_color in proj_parts:
        for a, b, c in faces:
            va, vb, vc = p_verts[a], p_verts[b], p_verts[c]
            # Normal in camera space
            n = _v_cross(_v_sub(vb, va), _v_sub(vc, va))
            n_len = _v_norm(n)
            if n_len <= 1e-12:
                continue
            nz = n[2] / n_len
            if nz < -1e-6:
                continue  # Backface cull
            n_cam = (n[0] / n_len, n[1] / n_len, nz)
            depth = (va[2] + vb[2] + vc[2]) / 3.0
            sx0 = half + (va[0] - mid_u) * scale
            sy0 = half - (va[1] - mid_v) * scale
            sx1 = half + (vb[0] - mid_u) * scale
            sy1 = half - (vb[1] - mid_v) * scale
            sx2 = half + (vc[0] - mid_u) * scale
            sy2 = half - (vc[1] - mid_v) * scale
            rgb = _shade_color(base_color, n_cam)
            draw_list.append((depth, (sx0, sy0, sx1, sy1, sx2, sy2), rgb))

    draw_list.sort(key=lambda item: item[0])
    for _, pts, rgb in draw_list:
        draw.polygon([(pts[0], pts[1]), (pts[2], pts[3]), (pts[4], pts[5])], fill=rgb)

    if label:
        draw.text((8, 6), label, fill=(45, 55, 72))
    return img


def render_mesh_preview(
    scene: MeshScene,
    *,
    view: ViewName = "quad",
    size: int = 512,
    background: tuple[int, int, int] = (244, 246, 250),
    output_path: str | pathlib.Path | None = None,
    max_size: int = 2048,
) -> bytes:
    """零 GPU 软渲染正交/等轴测预览 PNG（支持 quad 四视图），供多模态 Agent 视觉自检。

    - 依赖可选包 ``Pillow``；缺失时抛 ``SourceUnavailableError``。
    - ``size > max_size`` 抛 ``BudgetExceededError``。
    - 传入 ``output_path`` 时原子落盘并返回 PNG 字节流。
    """
    _validate_scene(scene)
    if type(size) is not int or size < 64:
        raise InputInvalidError("size must be an integer >= 64")
    if size > max_size:
        raise BudgetExceededError(f"render size {size} exceeds max_size={max_size}")
    if view not in ("quad", "front", "back", "right", "left", "top", "iso"):
        raise InputInvalidError(f"unsupported view: {view!r}")

    insp = inspect_mesh(scene)
    if insp["total_faces"] == 0:
        raise InputInvalidError("cannot render empty scene")

    try:
        from PIL import Image, ImageDraw
    except ImportError as exc:
        raise SourceUnavailableError("Pillow is required for render_mesh_preview") from exc

    if view == "quad":
        half = size // 2
        canvas = Image.new("RGB", (size, size), background)
        quads: list[tuple[Literal["front", "right", "top", "iso"], str, tuple[int, int]]] = [
            ("front", "F", (0, 0)),
            ("right", "R", (half, 0)),
            ("top", "T", (0, half)),
            ("iso", "ISO", (half, half)),
        ]
        for vname, lbl, offset in quads:
            sub = _render_single_view(scene, insp, vname, half, background, lbl)
            canvas.paste(sub, offset)
        draw = ImageDraw.Draw(canvas)
        draw.line([(half, 0), (half, size)], fill=(203, 213, 225), width=1)
        draw.line([(0, half), (size, half)], fill=(203, 213, 225), width=1)
        final_img = canvas
    else:
        final_img = _render_single_view(scene, insp, view, size, background, view.upper())

    buf = io.BytesIO()
    final_img.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()
    if output_path is not None:
        _atomic_write_bytes(pathlib.Path(output_path), png_bytes)
    return png_bytes


__all__ = [
    "MeshPart",
    "MeshScene",
    "PartInspection",
    "MeshInspection",
    "PartContact",
    "MeshFinding",
    "MeshGateReport",
    "PartDiff",
    "MeshDiff",
    "load_mesh",
    "save_mesh",
    "inspect_part",
    "inspect_mesh",
    "check_assembly_contacts",
    "evaluate_mesh_gate",
    "normalize_mesh",
    "diff_meshes",
    "render_mesh_blueprint_svg",
    "render_mesh_preview",
]
