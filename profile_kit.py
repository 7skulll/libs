"""libs/profile_kit.py — 账号/创作者画像领域标准能力库（仅依赖 libs.core）。

提供：六维画像安全路径与名称校验、目录初始化与原子读写、完整度统计、
按工作流层级裁剪加载、双画像对比、经验记忆幂等追加、复盘画像增量回写，
以及人设一致性加权评分与严重偏离封顶判定。
"""
from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from libs.core.errors import InputInvalidError
from libs.core.io import write_text
from libs.core.text import clean_text

DEFAULT_PROFILE_FILES: tuple[str, ...] = (
    "identity.md",
    "style.md",
    "audience.md",
    "platforms.md",
    "preferences.md",
    "memory.md",
)

DEFAULT_LAYER_FILES: dict[str, tuple[str, ...]] = {
    "discover": ("identity.md", "preferences.md"),
    "plan": ("identity.md", "audience.md", "preferences.md"),
    "produce": ("style.md", "audience.md", "preferences.md", "memory.md"),
    "publish": ("platforms.md", "preferences.md"),
    "review": ("identity.md", "audience.md", "preferences.md", "memory.md"),
    "persona_check": DEFAULT_PROFILE_FILES,
}

DEFAULT_PROFILE_TEMPLATES: dict[str, str] = {
    "identity.md": (
        "# 身份定位\n\n"
        "## 我是谁\n\n"
        "<!-- 一句话描述这个画像的核心定位 -->\n\n"
        "## 差异化\n\n"
        "<!-- 跟同类型账号比，我的独特之处是什么 -->\n\n"
        "## 内容方向\n\n"
        "<!-- 主要做什么类型的内容 -->\n"
    ),
    "style.md": (
        "# 内容风格\n\n"
        "## 语气\n\n"
        "<!-- 轻松幽默 / 专业严谨 / 亲切日常 / 犀利吐槽 / ... -->\n\n"
        "## 开头结构\n\n"
        "<!-- 提问式 / 冲突式 / 故事式 / 直入主题 / 数据开场 / ... -->\n\n"
        "## 视觉风格\n\n"
        "<!-- 极简 / 色彩鲜艳 / 电影感 / vlog 风 / 科技感 / ... -->\n\n"
        "## 内容节奏\n\n"
        "<!-- 短平快 / 中等 / 深度长内容 / 图文为主 / ... -->\n\n"
        "## 标志性元素\n\n"
        "<!-- 口头禅、固定栏目、固定视觉或片头片尾等辨识度元素 -->\n"
    ),
    "audience.md": (
        "# 目标受众\n\n"
        "## 核心人群\n\n"
        "<!-- 年龄段、职业特征、消费或认知层级 -->\n\n"
        "## 兴趣标签\n\n"
        "<!-- 他们关注什么话题 -->\n\n"
        "## 痛点\n\n"
        "<!-- 他们在什么场景下会搜索或刷到内容 -->\n\n"
        "## 互动特征\n\n"
        "<!-- 什么内容容易引发评论、收藏或转发 -->\n"
    ),
    "platforms.md": (
        "# 平台运营\n\n"
        "<!-- 记录各运营平台的账号信息、内容形式与平台特有规则 -->\n"
    ),
    "preferences.md": (
        "# 偏好与红线\n\n"
        "## 要做的\n\n"
        "<!-- 明确想要坚持的方向和原则 -->\n\n"
        "## 不做的\n\n"
        "<!-- 明确拒绝的内容类型、话题、合作方式 -->\n\n"
        "## 合规底线\n\n"
        "<!-- 绝对不能碰的红线与底线 -->\n"
    ),
    "memory.md": (
        "# 经验沉淀\n\n"
        "<!-- 只记录可复用的内容洞察、踩坑教训与受众反馈规律 -->\n\n"
        "## 内容洞察\n\n"
        "<!-- 什么题材、结构或风格效果好，为什么 -->\n\n"
        "## 踩过的坑\n\n"
        "<!-- 什么不能做，做了效果差，为什么 -->\n\n"
        "## 受众反馈规律\n\n"
        "<!-- 评论区或私信里反复出现的需求与反馈 -->\n"
    ),
}

DEFAULT_PERSONA_WEIGHTS: dict[str, float] = {
    "positioning": 0.30,
    "format": 0.15,
    "audience": 0.15,
    "tone_narrative": 0.15,
    "persona_voice": 0.10,
    "platform_fit": 0.10,
    "preferences_memory": 0.05,
}

_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_HEADING_RE = re.compile(r"^\s*#{1,6}\s*.*$")
_HR_RE = re.compile(r"^\s*(?:[-*_]\s*){3,}$")
_MEMORY_KEY_RE = re.compile(r"<!--\s*memory_key:\s*(mem_[0-9a-f]{12})\s*-->")
_ISO_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def valid_profile_name(name: Any) -> bool:
    """校验画像名是否为安全的单级目录名。

    输入：任意对象 ``name``。
    输出：合法返回 ``True``；拒绝空串、纯空白、以 ``.`` 或 ``_`` 开头、包含路径分隔符/冒号/控制字符的值。
    副作用：无（纯计算）。
    """
    return (
        isinstance(name, str)
        and bool(name.strip())
        and not name.startswith((".", "_"))
        and not any(ch in name for ch in ("/", "\\", ":"))
        and not any(ord(ch) < 32 or ord(ch) == 127 for ch in name)
    )


def valid_profile_filename(filename: Any) -> bool:
    """校验画像维度文件名是否为安全的单级 Markdown 文件名。

    输入：任意对象 ``filename``。
    输出：合法返回 ``True``；要求以 ``.md`` 结尾且长度大于 3，不能以 ``.`` 开头或包含路径分隔符/冒号/控制字符。
    副作用：无（纯计算）。
    """
    return (
        isinstance(filename, str)
        and len(filename) > 3
        and filename.endswith(".md")
        and not filename.startswith(".")
        and not any(ch in filename for ch in ("/", "\\", ":"))
        and not any(ord(ch) < 32 or ord(ch) == 127 for ch in filename)
    )


def resolve_profile_dir(profiles_dir: Path | str, name: str) -> Path:
    """将画像名解析为 ``profiles_dir`` 下的安全目录路径。

    输入：画像根目录 ``profiles_dir`` 与画像名 ``name``。
    输出：已解析的目录 ``Path``（不要求目录已存在）。
    副作用：调用 ``Path.resolve()`` 解析符号链接。
    失败：名称非法或解析结果越出 ``profiles_dir`` 时抛出 ``InputInvalidError``。
    """
    if not valid_profile_name(name):
        raise InputInvalidError(f"invalid profile name: {name!r}")
    root = Path(profiles_dir).resolve()
    target = (root / name).resolve()
    if target.parent != root:
        raise InputInvalidError(f"profile path escapes profiles_dir: {name!r}")
    return target


def resolve_profile_file(profiles_dir: Path | str, name: str, filename: str) -> Path:
    """将画像维度文件名解析为画像目录下的安全文件路径。

    输入：画像根目录 ``profiles_dir``、画像名 ``name`` 与文件名 ``filename``。
    输出：已解析的文件 ``Path``（不要求文件已存在）。
    副作用：调用 ``Path.resolve()`` 解析符号链接。
    失败：画像名/文件名非法或路径越界时抛出 ``InputInvalidError``。
    """
    if not valid_profile_filename(filename):
        raise InputInvalidError(f"invalid profile filename: {filename!r}")
    profile_dir = resolve_profile_dir(profiles_dir, name)
    target = (profile_dir / filename).resolve()
    if target.parent != profile_dir:
        raise InputInvalidError(f"profile file escapes profile directory: {filename!r}")
    return target


def profile_exists(profiles_dir: Path | str, name: str) -> bool:
    """检查合法画像目录是否存在，名称非法或越界时返回 ``False``。"""
    try:
        target = resolve_profile_dir(profiles_dir, name)
    except InputInvalidError:
        return False
    return target.is_dir()


def extract_substantive_text(markdown_text: str) -> str:
    """剥离 HTML 注释、Markdown 标题与分隔线，返回实质正文。

    输入：Markdown 文本字符串。
    输出：去除纯模板占位后的实质正文（按行连接，无实质内容时返回空串）。
    副作用：无（纯计算）。
    """
    if not isinstance(markdown_text, str) or not markdown_text.strip():
        return ""
    without_comments = _HTML_COMMENT_RE.sub("", markdown_text)
    kept: list[str] = []
    for raw_line in without_comments.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if _HEADING_RE.match(line) or _HR_RE.match(line):
            continue
        kept.append(line)
    return "\n".join(kept)


def _first_description(identity_path: Path, max_len: int = 80) -> str:
    if not identity_path.is_file():
        return ""
    body = extract_substantive_text(identity_path.read_text(encoding="utf-8"))
    if not body:
        return ""
    first_line = body.splitlines()[0].strip()
    return first_line[:max_len]


def _normalize_file_order(file_order: Sequence[str]) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()
    for fn in file_order:
        if not valid_profile_filename(fn):
            raise InputInvalidError(f"invalid filename in file_order: {fn!r}")
        if fn not in seen:
            seen.add(fn)
            ordered.append(fn)
    return ordered


def list_profiles(
    profiles_dir: Path | str,
    *,
    file_order: Sequence[str] = DEFAULT_PROFILE_FILES,
) -> list[dict[str, Any]]:
    """列出 ``profiles_dir`` 下全部有效画像及其摘要与六维完整度。

    输入：画像根目录 ``profiles_dir`` 与期望维度文件顺序 ``file_order``。
    输出：按画像名升序排列的字典列表，每项包含 ``name``、``description``、
    ``filled_files``、``missing_files``、``completeness``（0.0~1.0）与 ``extra_files``。
    根目录不存在时返回空列表。
    副作用：只读文件系统。
    失败：``file_order`` 包含非法文件名时抛出 ``InputInvalidError``。
    """
    ordered = _normalize_file_order(file_order)
    root = Path(profiles_dir)
    if not root.is_dir():
        return []
    resolved_root = root.resolve()

    rows: list[dict[str, Any]] = []
    for entry in sorted(root.iterdir(), key=lambda p: p.name):
        if not entry.is_dir() or not valid_profile_name(entry.name):
            continue
        resolved_entry = entry.resolve()
        if resolved_entry.parent != resolved_root:
            continue

        filled: list[str] = []
        missing: list[str] = []
        for fn in ordered:
            fp = resolved_entry / fn
            if fp.is_file() and fp.resolve().parent == resolved_entry:
                text = fp.read_text(encoding="utf-8")
                if extract_substantive_text(text):
                    filled.append(fn)
                else:
                    missing.append(fn)
            else:
                missing.append(fn)

        extra = sorted(
            f.name
            for f in resolved_entry.glob("*.md")
            if f.is_file()
            and valid_profile_filename(f.name)
            and f.name not in ordered
            and f.resolve().parent == resolved_entry
        )
        completeness = round(len(filled) / len(ordered), 4) if ordered else 0.0
        rows.append(
            {
                "name": entry.name,
                "description": _first_description(resolved_entry / "identity.md"),
                "filled_files": filled,
                "missing_files": missing,
                "completeness": completeness,
                "extra_files": extra,
            }
        )
    return rows


def init_profile(
    profiles_dir: Path | str,
    name: str,
    *,
    template_dir: Path | str | None = None,
    overwrite: bool = False,
) -> Path:
    """初始化新画像目录，从 ``template_dir`` 或内置六维模板原子写入文件。

    输入：``profiles_dir``、画像名 ``name``；可选 ``template_dir``（复制其中除 ``README.md`` 外的合法 ``.md`` 文件）；
    ``overwrite=False`` 时拒绝覆盖已存在的画像目录。
    输出：创建完成后的画像目录 ``Path``。
    副作用：创建目录并原子写入 Markdown 文件。
    失败：名称非法、目标已存在且未允许覆盖、或 ``template_dir`` 不存在/无可用模板时抛出 ``InputInvalidError``。
    """
    target_dir = resolve_profile_dir(profiles_dir, name)
    if target_dir.exists() and not overwrite:
        raise InputInvalidError(f"profile already exists: {name!r}")

    files_to_write: dict[str, str] = {}
    if template_dir is not None:
        tpl_root = Path(template_dir)
        if not tpl_root.is_dir():
            raise InputInvalidError(f"template_dir not found: {template_dir}")
        for fp in sorted(tpl_root.glob("*.md"), key=lambda p: p.name):
            if fp.name.lower() == "readme.md":
                continue
            if not fp.is_file() or not valid_profile_filename(fp.name):
                continue
            files_to_write[fp.name] = fp.read_text(encoding="utf-8")
        if not files_to_write:
            raise InputInvalidError(f"no valid .md template files in {template_dir}")
    else:
        files_to_write = dict(DEFAULT_PROFILE_TEMPLATES)

    target_dir.mkdir(parents=True, exist_ok=True)
    for fn, content in files_to_write.items():
        fp = resolve_profile_file(profiles_dir, name, fn)
        write_text(fp, content)
    return target_dir


def _resolve_requested_files(
    profile_dir: Path,
    *,
    files: Sequence[str] | None,
    layer: str | None,
    file_order: Sequence[str],
    include_extra: bool,
    layer_files: Mapping[str, Sequence[str]] | None,
) -> list[str]:
    if files is not None and layer is not None:
        raise InputInvalidError("cannot specify both 'files' and 'layer'")
    if files is not None:
        return _normalize_file_order(files)
    if layer is not None:
        mapping = layer_files if layer_files is not None else DEFAULT_LAYER_FILES
        if layer not in mapping:
            raise InputInvalidError(f"unknown profile layer: {layer!r}")
        return _normalize_file_order(mapping[layer])

    ordered = _normalize_file_order(file_order)
    if include_extra:
        extras = sorted(
            f.name
            for f in profile_dir.glob("*.md")
            if f.is_file()
            and valid_profile_filename(f.name)
            and f.name not in ordered
            and f.resolve().parent == profile_dir
        )
        ordered.extend(extras)
    return ordered


def read_profile_files(
    profiles_dir: Path | str,
    name: str,
    *,
    files: Sequence[str] | None = None,
    layer: str | None = None,
    file_order: Sequence[str] = DEFAULT_PROFILE_FILES,
    include_extra: bool = True,
    layer_files: Mapping[str, Sequence[str]] | None = None,
) -> list[dict[str, Any]]:
    """按固定顺序、显式列表或工作流层级读取画像维度文件。

    输入：``profiles_dir``、画像名 ``name``；可选 ``files`` 或 ``layer``（二选一）。
    输出：字典列表，每项包含 ``filename``、``exists``、``content`` 与 ``has_content``（是否含实质正文）。
    副作用：只读文件系统。
    失败：画像不存在、名称/文件名非法、同时指定 ``files`` 与 ``layer``、或未知层级时抛出 ``InputInvalidError``。
    """
    profile_dir = resolve_profile_dir(profiles_dir, name)
    if not profile_dir.is_dir():
        raise InputInvalidError(f"profile not found: {name!r}")

    requested = _resolve_requested_files(
        profile_dir,
        files=files,
        layer=layer,
        file_order=file_order,
        include_extra=include_extra,
        layer_files=layer_files,
    )
    results: list[dict[str, Any]] = []
    for fn in requested:
        fp = resolve_profile_file(profiles_dir, name, fn)
        if fp.is_file():
            content = fp.read_text(encoding="utf-8")
            results.append(
                {
                    "filename": fn,
                    "exists": True,
                    "content": content,
                    "has_content": bool(extract_substantive_text(content)),
                }
            )
        else:
            results.append(
                {
                    "filename": fn,
                    "exists": False,
                    "content": "",
                    "has_content": False,
                }
            )
    return results


def render_profile_text(
    profiles_dir: Path | str,
    name: str,
    *,
    files: Sequence[str] | None = None,
    layer: str | None = None,
    file_order: Sequence[str] = DEFAULT_PROFILE_FILES,
    include_extra: bool = True,
    layer_files: Mapping[str, Sequence[str]] | None = None,
    separator: str = "\n\n---\n\n",
    missing_ok: bool = False,
) -> str:
    """按固定顺序或指定层级读取并拼接非空画像文本。

    输入：与 ``read_profile_files`` 相同，外加 ``separator`` 与 ``missing_ok``。
    ``missing_ok=True`` 且画像目录不存在时返回空串；名称非法或参数冲突仍抛 ``InputInvalidError``。
    输出：拼接后的 Markdown 文本。
    副作用：只读文件系统。
    """
    profile_dir = resolve_profile_dir(profiles_dir, name)
    if not profile_dir.is_dir():
        if missing_ok:
            return ""
        raise InputInvalidError(f"profile not found: {name!r}")

    rows = read_profile_files(
        profiles_dir,
        name,
        files=files,
        layer=layer,
        file_order=file_order,
        include_extra=include_extra,
        layer_files=layer_files,
    )
    parts = [row["content"].strip() for row in rows if row["content"].strip()]
    return separator.join(parts)


def write_profile_file(
    profiles_dir: Path | str,
    name: str,
    filename: str,
    content: str,
    *,
    create_profile: bool = False,
) -> Path:
    """原子写入单个画像维度文件。

    输入：``profiles_dir``、画像名 ``name``、维度文件名 ``filename`` 与文本内容 ``content``。
    ``create_profile=False`` 时要求画像目录已存在。
    输出：写入后的文件 ``Path``。
    副作用：通过 ``libs.core.write_text`` 原子写文件。
    失败：路径非法、``content`` 非字符串或画像目录不存在且未开启 ``create_profile`` 时抛出 ``InputInvalidError``。
    """
    if not isinstance(content, str):
        raise InputInvalidError("profile file content must be a string")
    profile_dir = resolve_profile_dir(profiles_dir, name)
    if not profile_dir.is_dir():
        if not create_profile:
            raise InputInvalidError(f"profile not found: {name!r}")
        profile_dir.mkdir(parents=True, exist_ok=True)
    fp = resolve_profile_file(profiles_dir, name, filename)
    return write_text(fp, content)


def diff_profiles(
    profiles_dir: Path | str,
    name_a: str,
    name_b: str,
    *,
    file_order: Sequence[str] = DEFAULT_PROFILE_FILES,
    include_extra: bool = True,
) -> list[dict[str, Any]]:
    """逐维度对比两个画像的实质内容差异。

    输入：``profiles_dir`` 与两个画像名 ``name_a``、``name_b``。
    输出：按维度顺序排列的对比列表，每项包含 ``filename``、``status``
    （``same`` / ``changed`` / ``only_a`` / ``only_b`` / ``both_empty``）、
    ``substantive_a`` 与 ``substantive_b``。
    副作用：只读文件系统。
    失败：任一画像不存在或名称非法时抛出 ``InputInvalidError``。
    """
    rows_a = read_profile_files(
        profiles_dir, name_a, file_order=file_order, include_extra=include_extra
    )
    rows_b = read_profile_files(
        profiles_dir, name_b, file_order=file_order, include_extra=include_extra
    )
    map_a = {r["filename"]: r for r in rows_a}
    map_b = {r["filename"]: r for r in rows_b}

    all_names = list(dict.fromkeys([r["filename"] for r in rows_a] + [r["filename"] for r in rows_b]))
    diffs: list[dict[str, Any]] = []
    for fn in all_names:
        sub_a = extract_substantive_text(map_a[fn]["content"]) if fn in map_a else ""
        sub_b = extract_substantive_text(map_b[fn]["content"]) if fn in map_b else ""
        if not sub_a and not sub_b:
            status = "both_empty"
        elif sub_a == sub_b:
            status = "same"
        elif sub_a and not sub_b:
            status = "only_a"
        elif sub_b and not sub_a:
            status = "only_b"
        else:
            status = "changed"
        diffs.append(
            {
                "filename": fn,
                "status": status,
                "substantive_a": sub_a,
                "substantive_b": sub_b,
            }
        )
    return diffs


def _memory_fingerprint(finding: str, action_hint: str) -> str:
    norm_finding = re.sub(r"\s+", " ", clean_text(finding)).lower()
    norm_action = re.sub(r"\s+", " ", clean_text(action_hint)).lower()
    digest = hashlib.sha256(f"{norm_finding}|{norm_action}".encode("utf-8")).hexdigest()[:12]
    return f"mem_{digest}"


def _is_duplicate_memory(existing_text: str, memory_key: str, finding: str) -> bool:
    if memory_key in set(_MEMORY_KEY_RE.findall(existing_text)):
        return True
    norm_target = re.sub(r"\s+", " ", clean_text(finding)).lower()
    for line in existing_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("- 发现："):
            existing_finding = re.sub(r"\s+", " ", clean_text(stripped[len("- 发现：") :])).lower()
            if existing_finding == norm_target:
                return True
    return False


def _format_memory_block(date_str: str, source: str, finding: str, action_hint: str, memory_key: str) -> str:
    return (
        f"### {date_str} — {source}\n"
        f"<!-- memory_key: {memory_key} -->\n"
        f"- 发现：{finding}\n"
        f"- 行动建议：{action_hint}\n"
    )


def append_profile_memory(
    profiles_dir: Path | str,
    name: str,
    *,
    date_str: str,
    source: str,
    finding: str,
    action_hint: str,
    filename: str = "memory.md",
    dedupe: bool = True,
) -> dict[str, Any]:
    """按固定格式向画像记忆文件幂等追加经验条目。

    输入：``profiles_dir``、画像名 ``name``、日期 ``date_str``、来源 ``source``、
    发现 ``finding`` 与行动建议 ``action_hint``；默认写入 ``memory.md`` 并开启去重。
    输出：字典，含 ``written``、``duplicate``、``memory_key``、``path`` 与 ``entry``。
    副作用：未命中重复时原子更新目标 Markdown 文件。
    失败：画像不存在、路径非法或必填文本为空时抛出 ``InputInvalidError``。
    """
    profile_dir = resolve_profile_dir(profiles_dir, name)
    if not profile_dir.is_dir():
        raise InputInvalidError(f"profile not found: {name!r}")
    fp = resolve_profile_file(profiles_dir, name, filename)

    clean_date = clean_text(date_str)
    clean_source = clean_text(source)
    clean_finding = clean_text(finding)
    clean_action = clean_text(action_hint)
    if not clean_date or not clean_source or not clean_finding or not clean_action:
        raise InputInvalidError("date_str, source, finding, and action_hint must be non-empty")

    key = _memory_fingerprint(clean_finding, clean_action)
    block = _format_memory_block(clean_date, clean_source, clean_finding, clean_action, key)

    existing = fp.read_text(encoding="utf-8") if fp.is_file() else ""
    if dedupe and _is_duplicate_memory(existing, key, clean_finding):
        return {
            "written": False,
            "duplicate": True,
            "memory_key": key,
            "path": str(fp),
            "entry": block,
        }

    if existing.strip():
        updated = existing.rstrip() + "\n\n" + block
    else:
        updated = block
    write_text(fp, updated)
    return {
        "written": True,
        "duplicate": False,
        "memory_key": key,
        "path": str(fp),
        "entry": block,
    }


def apply_profile_deltas(
    profiles_dir: Path | str,
    name: str,
    deltas: Sequence[Mapping[str, Any]],
    *,
    date_str: str | None = None,
    dry_run: bool = True,
    dedupe: bool = True,
) -> list[dict[str, Any]]:
    """将 ``review_kit.extract_profile_deltas()`` 产出的画像增量预览或回写到对应维度文件。

    输入：``profiles_dir``、画像名 ``name`` 与增量记录列表 ``deltas``。
    每条增量支持 ``action``、``target_file``、``dimension``、``value``、``rationale``、``source``；
    ``date_str`` 省略时从 ``source.fetched_at`` 前 10 位提取 ``YYYY-MM-DD``。
    默认 ``dry_run=True`` 仅做去重检测与条目预览，不修改磁盘。
    输出：逐条处理结果列表，含 ``target_file``、``written``、``dry_run``、``duplicate``、``memory_key`` 与 ``entry``。
    副作用：仅在 ``dry_run=False`` 且非重复时原子更新目标文件。
    失败：画像不存在、目标文件名非法或无法解析日期/发现内容时抛出 ``InputInvalidError``。
    """
    profile_dir = resolve_profile_dir(profiles_dir, name)
    if not profile_dir.is_dir():
        raise InputInvalidError(f"profile not found: {name!r}")

    results: list[dict[str, Any]] = []
    seen_in_batch: dict[str, set[str]] = {}
    cached_text: dict[str, str] = {}

    for delta in deltas:
        action = clean_text(delta.get("action") or "reinforce").lower()
        target_file = clean_text(
            delta.get("target_file") or ("memory.md" if action == "reinforce" else "preferences.md")
        )
        fp = resolve_profile_file(profiles_dir, name, target_file)

        source_obj = delta.get("source") if isinstance(delta.get("source"), Mapping) else {}
        source_ref = clean_text(source_obj.get("ref") or "review")
        fetched_at = clean_text(source_obj.get("fetched_at") or "")

        resolved_date = clean_text(date_str) if date_str is not None else ""
        if not resolved_date and fetched_at:
            m = _ISO_DATE_RE.match(fetched_at)
            if m:
                resolved_date = m.group(1)
        if not resolved_date:
            raise InputInvalidError("date_str is required when delta.source.fetched_at has no YYYY-MM-DD prefix")

        dim = clean_text(delta.get("dimension") or "")
        val = clean_text(delta.get("value") or "")
        finding = clean_text(delta.get("rationale") or "")
        if not finding:
            finding = f"{dim}={val}" if dim or val else ""
        if not finding:
            raise InputInvalidError("delta must include rationale or dimension/value")

        if action == "avoid":
            action_hint = f"规避 {dim}={val}" if dim and val else f"规避：{finding}"
        elif action == "reinforce":
            action_hint = f"强化 {dim}={val}" if dim and val else f"强化：{finding}"
        else:
            action_hint = f"{action} {dim}={val}".strip() if dim or val else finding

        source_label = f"复盘归因({source_ref})"
        key = _memory_fingerprint(finding, action_hint)
        block = _format_memory_block(resolved_date, source_label, finding, action_hint, key)

        if target_file not in cached_text:
            cached_text[target_file] = fp.read_text(encoding="utf-8") if fp.is_file() else ""
        batch_keys = seen_in_batch.setdefault(target_file, set())

        if dry_run:
            dup = dedupe and (
                key in batch_keys or _is_duplicate_memory(cached_text[target_file], key, finding)
            )
            if not dup:
                batch_keys.add(key)
            results.append(
                {
                    "target_file": target_file,
                    "written": False,
                    "dry_run": True,
                    "duplicate": dup,
                    "memory_key": key,
                    "path": str(fp),
                    "entry": block,
                }
            )
        else:
            res = append_profile_memory(
                profiles_dir,
                name,
                date_str=resolved_date,
                source=source_label,
                finding=finding,
                action_hint=action_hint,
                filename=target_file,
                dedupe=dedupe,
            )
            res["target_file"] = target_file
            res["dry_run"] = False
            results.append(res)

    return results


def _validate_score(name: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise InputInvalidError(f"dimension score for {name!r} must be a number")
    score = float(value)
    if not math.isfinite(score) or score < 0.0 or score > 100.0:
        raise InputInvalidError(f"dimension score for {name!r} must be within [0, 100], got {value!r}")
    return score


def evaluate_persona_consistency(
    dimension_scores: Mapping[str, int | float],
    *,
    weights: Mapping[str, float] | None = None,
    redline_triggered: bool = False,
    consistent_threshold: float = 80.0,
    minor_threshold: float = 60.0,
    blocking: bool = False,
    positioning_key: str = "positioning",
    format_key: str = "format",
) -> dict[str, Any]:
    """按多维权重与严重偏离封顶规则计算人设一致性结论。

    输入：各维度 0~100 评分映射 ``dimension_scores``；可选自定义权重 ``weights``
    （默认 ``DEFAULT_PERSONA_WEIGHTS``）；``redline_triggered`` 表示是否触碰画像明确红线或不做项；
    ``blocking=False`` 保持默认「人设提醒不阻断发布」语义，设为 ``True`` 时仅在 ``consistent`` 下允许发布。
    封顶规则：
    - 账号定位/赛道分 ``< 40`` → 总分封顶 ``59.0``；
    - 内容形式分 ``< 40`` → 总分封顶 ``69.0``；
    - ``redline_triggered=True`` → 总分封顶 ``39.0``。
    输出：字典，含 ``raw_score``、``overall_score``、``verdict``
    （``consistent`` / ``minor_drift`` / ``major_drift``）、``gate_verdict``（``pass`` / ``warn``）、
    ``warning``、``publish_allowed``、``caps_applied``、``drifted_dimensions`` 与 ``weights_used``。
    副作用：无（纯计算）。
    失败：评分越界/非有限数、权重非正或阈值非法时抛出 ``InputInvalidError``。
    """
    if not isinstance(dimension_scores, Mapping) or not dimension_scores:
        raise InputInvalidError("dimension_scores must be a non-empty mapping")
    if not (0.0 <= minor_threshold < consistent_threshold <= 100.0):
        raise InputInvalidError(
            f"thresholds must satisfy 0 <= minor_threshold < consistent_threshold <= 100, "
            f"got minor={minor_threshold}, consistent={consistent_threshold}"
        )

    validated_scores: dict[str, float] = {
        str(k): _validate_score(str(k), v) for k, v in dimension_scores.items()
    }
    weight_map = weights if weights is not None else DEFAULT_PERSONA_WEIGHTS

    matched_weights: dict[str, float] = {}
    for dim, score in validated_scores.items():
        if dim in weight_map:
            w = weight_map[dim]
            if isinstance(w, bool) or not isinstance(w, (int, float)) or not math.isfinite(w) or w < 0:
                raise InputInvalidError(f"invalid weight for dimension {dim!r}: {w!r}")
            if w > 0:
                matched_weights[dim] = float(w)

    total_weight = sum(matched_weights.values())
    if total_weight <= 0:
        raise InputInvalidError("no positive-weight dimensions matched between dimension_scores and weights")

    raw_score = round(
        sum(validated_scores[dim] * w for dim, w in matched_weights.items()) / total_weight,
        2,
    )

    caps_applied: list[str] = []
    cap_values: list[float] = [raw_score]
    if positioning_key in validated_scores and validated_scores[positioning_key] < 40.0:
        caps_applied.append("positioning_below_40")
        cap_values.append(59.0)
    if format_key in validated_scores and validated_scores[format_key] < 40.0:
        caps_applied.append("format_below_40")
        cap_values.append(69.0)
    if redline_triggered:
        caps_applied.append("redline_triggered")
        cap_values.append(39.0)

    overall_score = round(min(cap_values), 2)

    if overall_score >= consistent_threshold:
        verdict = "consistent"
    elif overall_score >= minor_threshold:
        verdict = "minor_drift"
    else:
        verdict = "major_drift"

    warning = verdict != "consistent"
    gate_verdict = "pass" if not warning else "warn"
    publish_allowed = True if not blocking else (not warning)
    drifted_dimensions = sorted(
        dim for dim, score in validated_scores.items() if score < consistent_threshold
    )

    return {
        "raw_score": raw_score,
        "overall_score": overall_score,
        "verdict": verdict,
        "gate_verdict": gate_verdict,
        "warning": warning,
        "publish_allowed": publish_allowed,
        "caps_applied": caps_applied,
        "drifted_dimensions": drifted_dimensions,
        "weights_used": matched_weights,
    }


__all__ = [
    "DEFAULT_PROFILE_FILES",
    "DEFAULT_LAYER_FILES",
    "DEFAULT_PROFILE_TEMPLATES",
    "DEFAULT_PERSONA_WEIGHTS",
    "valid_profile_name",
    "valid_profile_filename",
    "resolve_profile_dir",
    "resolve_profile_file",
    "profile_exists",
    "extract_substantive_text",
    "list_profiles",
    "init_profile",
    "read_profile_files",
    "render_profile_text",
    "write_profile_file",
    "diff_profiles",
    "append_profile_memory",
    "apply_profile_deltas",
    "evaluate_persona_consistency",
]
