"""可复用的文档结构提取与 PDF 区域渲染。"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Literal, TypedDict

from libs.core.errors import (
    BudgetExceededError, ContractViolationError, InputInvalidError, SourceUnavailableError,
)


class OutlineNode(TypedDict):
    kind: Literal["heading", "item"]
    text: str
    children: list[OutlineNode]


def parse_markdown_outline(markdown: str) -> list[OutlineNode]:
    """按文档顺序提取顶层标题、列表和嵌套列表，保留内联 Markdown 源文本。"""
    if not isinstance(markdown, str):
        raise InputInvalidError("markdown must be a string")
    try:
        from markdown_it import MarkdownIt
        from markdown_it.tree import SyntaxTreeNode
    except ImportError as exc:
        raise SourceUnavailableError("Markdown outline parsing requires markdown-it-py") from exc
    root = SyntaxTreeNode(MarkdownIt("commonmark").parse(markdown))
    outline: list[OutlineNode] = []
    headings: list[tuple[int, OutlineNode]] = []

    def list_items(block: SyntaxTreeNode) -> list[OutlineNode]:
        items = []
        for item in block.children:
            paragraphs = [child.children[0].content for child in item.children
                          if child.type == "paragraph" and child.children]
            nested = [node for child in item.children if child.type in ("bullet_list", "ordered_list")
                      for node in list_items(child)]
            items.append(OutlineNode(kind="item", text="\n".join(paragraphs), children=nested))
        return items

    for block in root.children:
        if block.type == "heading":
            level = int(block.tag[1:])
            while headings and headings[-1][0] >= level:
                headings.pop()
            node = OutlineNode(kind="heading", text=block.children[0].content, children=[])
            parent = headings[-1][1]["children"] if headings else outline
            parent.append(node)
            headings.append((level, node))
        elif block.type in ("bullet_list", "ordered_list"):
            parent = headings[-1][1]["children"] if headings else outline
            parent.extend(list_items(block))
    return outline


def render_pdf_region(
    pdf_path: str | Path, *, page_number: int, dpi: int = 144,
    box: tuple[float, float, float, float] | None = None,
    max_pixels: int = 16_000_000,
) -> bytes:
    """以从 1 开始的页码和页面显示坐标渲染 PNG。坐标单位为点，原点为左上角。"""
    if type(page_number) is not int or page_number < 1:
        raise InputInvalidError("page_number must be a positive integer")
    if type(dpi) is not int or not 1 <= dpi <= 1200:
        raise InputInvalidError("dpi must be an integer in [1, 1200]")
    if type(max_pixels) is not int or max_pixels < 1:
        raise InputInvalidError("max_pixels must be a positive integer")
    if box is not None and (
        len(box) != 4 or any(type(value) not in (int, float) or not math.isfinite(value) for value in box)
    ):
        raise InputInvalidError("box must contain four finite coordinates")
    try:
        import pymupdf
    except ImportError as exc:
        raise SourceUnavailableError("PDF rendering requires PyMuPDF") from exc

    path = Path(pdf_path).expanduser()
    if not path.is_file():
        raise InputInvalidError(f"PDF must be a local file: {path}")
    try:
        document = pymupdf.open(path)
    except (RuntimeError, OSError, ValueError) as exc:
        raise InputInvalidError(f"cannot open PDF {path}: {exc}") from exc
    with document:
        if not document.is_pdf or document.needs_pass:
            raise InputInvalidError(f"expected an unencrypted PDF: {path}")
        if page_number > len(document):
            raise InputInvalidError(f"page {page_number} is outside PDF {path}")
        page = document[page_number - 1]
        region = page.rect if box is None else pymupdf.Rect(box)
        if region.is_empty or not page.rect.contains(region):
            raise InputInvalidError(f"box must be a non-empty region inside PDF page {page_number}")

        scale = dpi / 72
        width = math.ceil(region.x1 * scale) - math.floor(region.x0 * scale)
        height = math.ceil(region.y1 * scale) - math.floor(region.y0 * scale)
        if width * height > max_pixels:
            raise BudgetExceededError(f"PDF page {page_number} render exceeds max_pixels")
        try:
            pixmap = page.get_pixmap(dpi=dpi, clip=region, alpha=False, colorspace=pymupdf.csRGB)
            if pixmap.width <= 0 or pixmap.height <= 0:
                raise InputInvalidError("PDF crop is empty at the requested DPI")
            if pixmap.width * pixmap.height > max_pixels:
                raise BudgetExceededError(f"PDF page {page_number} render exceeds max_pixels")
            return pixmap.tobytes("png")
        except (RuntimeError, ValueError) as exc:
            raise ContractViolationError(f"could not render PDF page {page_number}: {exc}") from exc
