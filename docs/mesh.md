# 3D 网格与资产质检领域说明

公开入口位于 `libs.mesh_kit`。多格式读写（STL/OBJ/GLB）、拓扑流形体检、装配接触检测、3D 打印与交付门禁、几何归一化、版本差分及工程三视图 SVG 蓝图均仅使用标准库；零 GPU 四视图着色预览图（`render_mesh_preview`）使用可选依赖 `Pillow`（与 `image` 依赖组共用），安装方法见 [引入与运行](../README.md#引入与运行)。

## 多格式读写

- `load_mesh(source, *, format="auto", unit="mm", max_bytes=100_000_000, max_faces=2_000_000, weld_tolerance=None, glb_y_up_to_z_up=True) -> MeshScene` 接收文件路径或原始字节，解析 Binary/ASCII `.stl`、多分组 `.obj` 与 glTF 2.0 `.glb`（支持节点矩阵/TRS 变换与 PBR `baseColorFactor` 颜色提取）。
  - 统一使用 Z-up 右手坐标系；GLB 默认将 glTF Y-up 旋转至 Z-up（保持右手绕序），设 `glb_y_up_to_z_up=False` 可保留原始坐标。
  - STL 与 GLB 默认按 `1e-6` 容差焊接重合顶点以恢复跨法线/UV 接缝的拓扑连通性；传 `weld_tolerance=0` 关闭焊接。
  - 超出 `max_bytes` 或 `max_faces` 抛 `BudgetExceededError`，文件缺失或格式损坏抛 `InputInvalidError`。
- `save_mesh(scene, path, *, format="auto", binary_stl=True, glb_z_up_to_y_up=True) -> pathlib.Path` 原子写出 `.stl`、`.obj` 或 `.glb` 文件。写出 `.glb` 时默认将 Z-up 转换回 glTF 2.0 标准 Y-up 并将 sRGB 颜色转为线性空间。

## 拓扑与流形体检

- `inspect_part(part, *, degenerate_area_eps=1e-12, overhang_angle_deg=45.0) -> PartInspection` 与 `inspect_mesh(scene, *, degenerate_area_eps=1e-12, overhang_angle_deg=45.0) -> MeshInspection` 为纯计算函数，无 I/O。
- 返回顶点数、边数、三角面数、欧拉示性数 `euler`、亏格 `genus`、水密状态 `watertight`、绕序一致性 `consistent_winding`、边界边 `boundary_edges`、非流形边/点 `non_manifold_edges`/`non_manifold_verts`、退化面 `degenerate_faces`、非有限顶点 `nan_verts`、连通孤岛数 `components`、有符号体积 `signed_volume`、表面积 `surface_area`、精确包围盒 `bbox_min`/`bbox_max`/`size`、重心 `centroid` 以及超过指定角度的悬垂面积占比 `overhang_area_ratio`。

## 装配接触与交付门禁

- `check_assembly_contacts(scene, *, contact_tol=1e-3, max_pair_checks=200_000) -> list[PartContact]` 对多部件场景执行 AABB 快速剔除与重叠区三角形严格穿透检测，将每对部件归类为 `FlushContact`（贴合）、`Intersecting`（穿模）或 `Gap`（悬空间隙及最小距离）。纯计算，无 I/O。
- `evaluate_mesh_gate(scene, *, require_watertight=True, require_consistent_winding=True, max_faces=None, max_size=None, min_size=None, max_overhang_ratio=0.25, require_grounded=False, ground_z=0.0, ground_tol=1e-2, check_stability=False, check_contacts=True, allow_intersections=False, max_components_per_part=1) -> MeshGateReport` 分层返回 `passed`、`blocking`（硬不变量违规）、`warnings`（工艺/穿模/悬垂/重心稳定性提醒）与 `contacts`，每条发现附带 `code`、`part`、`message` 与可执行 `suggestion`。

## 几何归一与版本差分

- `normalize_mesh(scene, *, scale=1.0, center_xy=False, align_z0=None, fix_negative_volume=False, weld_tolerance=None, unit=None) -> MeshScene` 返回归一化后的新场景（不修改输入），支持等比缩放、XY 居中、`align_z0` 落底、负体积翻面与顶点焊接。
- `diff_meshes(before, after, *, tol=1e-4) -> MeshDiff` 按部件名对比迭代前后的增删改，返回面数差、体积差及变化率、尺寸差、水密与非流形变化以及紧凑摘要 `text`。

## 零 GPU 蓝图与四视图预览

- `render_mesh_blueprint_svg(scene, *, width=1200, height=900, show_dimensions=True, title=None, crease_deg=28.0, output_path=None) -> str` 纯标准库提取边界与折痕特征边，生成带长宽高尺寸标注的四视图（`FRONT`/`RIGHT`/`TOP`/`ISOMETRIC`）矢量工程蓝图 SVG；传入 `output_path` 时原子落盘。
- `render_mesh_preview(scene, *, view="quad", size=512, background=(244, 246, 250), output_path=None, max_size=2048) -> bytes` 使用 `Pillow` 做零 GPU 正交/等轴测软渲染（支持 `quad` 四宫格与单视图），返回 PNG 字节流并在指定 `output_path` 时原子落盘。缺 Pillow 抛 `SourceUnavailableError`，超 `max_size` 抛 `BudgetExceededError`。

```python
from libs.mesh_kit import (
    evaluate_mesh_gate,
    inspect_mesh,
    load_mesh,
    normalize_mesh,
    render_mesh_blueprint_svg,
    render_mesh_preview,
)

scene = load_mesh("part.glb", unit="mm")
fixed = normalize_mesh(scene, center_xy=True, align_z0=0.0, fix_negative_volume=True)
report = evaluate_mesh_gate(fixed, require_watertight=True, require_grounded=True, max_size=(200, 200, 200))
assert report["passed"]
svg = render_mesh_blueprint_svg(fixed, title="Part Blueprint")
png = render_mesh_preview(fixed, view="quad", size=512)
```
