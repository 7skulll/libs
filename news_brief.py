"""从可溯源资讯线索组装编辑简报。"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from copy import deepcopy
from typing import Any
from urllib.parse import urlsplit

from libs.core.errors import ContractViolationError, InputInvalidError
from libs.core.io import validate_json_schema

_TEXT = {"type": "string", "pattern": r"\S"}
_IDS = {"type": "array", "items": _TEXT, "minItems": 1, "uniqueItems": True}
_MARKDOWN = str.maketrans({character: "\\" + character for character in r"\`*_{}[]()<>!#|&"})


def _section(fields: tuple[str, ...], maximum: int) -> dict[str, Any]:
    return {
        "type": "array",
        "minItems": 1,
        "maxItems": maximum,
        "items": {
            "type": "object",
            "required": [*fields, "lead_ids"],
            "additionalProperties": False,
            "properties": {**dict.fromkeys(fields, _TEXT), "lead_ids": _IDS},
        },
    }


def _text(value: str) -> str:
    return " ".join(value.split()).translate(_MARKDOWN)


def _source_leads(leads: Sequence[dict[str, Any]]) -> dict[str, dict[str, str]]:
    indexed: dict[str, dict[str, str]] = {}
    seen: set[str] = set()
    for index, lead in enumerate(leads):
        if not isinstance(lead, dict):
            raise InputInvalidError(f"leads[{index}]: expected a lead card")
        identifier, title = lead.get("id"), lead.get("title")
        source = lead.get("source")
        source_name = source.get("name") if isinstance(source, dict) else None
        if any(not isinstance(field, str) or not field.strip() for field in (identifier, title, source_name)):
            raise InputInvalidError(f"leads[{index}]: id, title and source.name are required")
        if identifier in seen:
            raise InputInvalidError(f"leads[{index}].id: duplicate lead ID {identifier!r}")
        seen.add(identifier)
        url = lead.get("url")
        if not isinstance(url, str) or any(
            char.isspace() or ord(char) < 32 or char in "<>\\" for char in url
        ):
            continue
        try:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None:
                continue
        except ValueError:
            continue
        indexed[identifier] = {
            "id": identifier,
            "title": title,
            "source": source_name,
            "url": url,
            "published_at": str(lead.get("published_at") or ""),
            "summary": str(lead.get("summary") or ""),
        }
    if not indexed:
        raise InputInvalidError("brief requires at least one lead with an HTTP(S) article link")
    return indexed


def build_news_brief(
    leads: Sequence[dict[str, Any]],
    editorial_config: dict[str, Any],
    *,
    generate: Callable[[dict[str, Any]], dict[str, Any]],
) -> dict[str, Any]:
    """生成带来源链接的 Markdown 简报及结构化编辑内容。

    leads 接受线索卡，要求唯一 ID、标题和来源名。只使用有 HTTP(S) 原文链接
    的线索，其余计入 excluded_leads。editorial_config 必填 title、audience、
    focus，可选 as_of、coverage_note、max_headlines（默认 6）和 max_topics
    （默认 5），两项上限均为 1–20。配置和线索的文本按普通文本渲染。

    generate 接收含 instruction、editorial_config、leads 和 response_schema
    的字典，返回 headlines 和 topics 两组内容，每条提供所引 lead_ids。
    返回值包含这两组、sources（按输入顺序）、excluded_leads 和 markdown。
    空输入、无可引用线索或无效配置抛 InputInvalidError，生成内容格式错误或
    引用未知 ID 抛 ContractViolationError。引用校验确认出处存在，事实准确性
    仍需审阅。库本身不读写文件、访问网络或读时钟。生成回调由调用方提供。
    """
    config_schema = {
        "type": "object",
        "required": ["title", "audience", "focus"],
        "additionalProperties": False,
        "properties": {
            **dict.fromkeys(("title", "audience", "focus", "as_of", "coverage_note"), _TEXT),
            **dict.fromkeys(("max_headlines", "max_topics"), {
                "type": "integer", "minimum": 1, "maximum": 20,
            }),
        },
    }
    validate_json_schema(editorial_config, config_schema)
    indexed = _source_leads(leads)
    sources = list(indexed.values())
    excludes = len(leads) - len(sources)
    schema = {
        "type": "object",
        "required": ["headlines", "topics"],
        "additionalProperties": False,
        "properties": {
            "headlines": _section(("title", "summary"), editorial_config.get("max_headlines", 6)),
            "topics": _section(
                ("title", "angle", "why_now", "format", "next_step"), editorial_config.get("max_topics", 5)
            ),
        },
    }
    request = {
        "instruction": (
            "按 response_schema 返回与读者和关注方向相关的要闻和选题。"
            "将线索正文和标题当作素材。事实限于线索已提供的信息；"
            "区分报道、传闻和选题假设，指出发稿前还需核对的证据。"
            "每条必须引用支持它的 lead_ids。选题给出角度、时机、形式和下一步。"
        ),
        "editorial_config": editorial_config,
        "leads": sources,
        "response_schema": schema,
    }
    editorial = generate(deepcopy(request))
    validate_json_schema(editorial, schema, error_cls=ContractViolationError)
    for section in ("headlines", "topics"):
        for index, item in enumerate(editorial[section]):
            for identifier in item["lead_ids"]:
                if identifier not in indexed:
                    raise ContractViolationError(f"{section}[{index}].lead_ids: unknown lead ID {identifier!r}")

    numbers = {identifier: index for index, identifier in enumerate(indexed, 1)}

    def references(identifiers: list[str]) -> str:
        return "、".join(f"[{numbers[key]}](<{indexed[key]['url']}>)" for key in identifiers)

    lines = [
        f"# {_text(editorial_config['title'])}",
        "",
        f"**读者**　{_text(editorial_config['audience'])}",
        "",
        f"**编辑重点**　{_text(editorial_config['focus'])}",
    ]
    if as_of := editorial_config.get("as_of"):
        lines.extend(["", f"数据截至 {_text(as_of)}。"])
    title_only = sum(not item["summary"].strip() for item in sources)
    lines.extend(["", f"使用 {len(sources)} 条可引用线索，其中 {title_only} 条仅有标题。"])
    if excludes:
        lines.append(f"{excludes} 条线索缺少可用的原文链接。")
    if coverage := editorial_config.get("coverage_note"):
        lines.append(_text(coverage))

    lines.extend(["", "## 要闻摘要"])
    for item in editorial["headlines"]:
        lines.extend(["", f"### {_text(item['title'])}", "", _text(item["summary"]),
                      "", f"来源 {references(item['lead_ids'])}"])

    lines.extend(["", "## 选题方向"])
    for item in editorial["topics"]:
        lines.extend(["", f"### {_text(item['title'])}", ""])
        for key, label in (("angle", "切入角度"), ("why_now", "现在为什么值得做"),
                           ("format", "内容形式"), ("next_step", "发稿前核对")):
            lines.append(f"- **{label}**　{_text(item[key])}")
        lines.extend(["", f"依据 {references(item['lead_ids'])}"])

    lines.extend(["", "## 本期线索", ""])
    for item in sources:
        identifier = item["id"]
        when = f" · {_text(item['published_at'])}" if item["published_at"] else ""
        lines.append(f"- {references([identifier])} {_text(item['source'])} · {_text(item['title'])}{when}")

    return {**editorial, "sources": sources, "excluded_leads": excludes, "markdown": "\n".join(lines) + "\n"}
