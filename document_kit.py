"""可复用的文档结构提取、多格式文本块解析与 PDF 区域渲染。"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
from io import BytesIO
import logging
import math
from pathlib import Path
import re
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


# ---------------------------------------------------------------------------
# Multi-format structured document parsing (TXT / MD / PDF / DOCX / XLSX)
# ---------------------------------------------------------------------------

DOCUMENT_BLOCK_KINDS: frozenset[str] = frozenset({"text", "title", "table", "list", "code"})
BINARY_DOCUMENT_SUFFIXES: frozenset[str] = frozenset({".pdf", ".docx", ".xlsx"})
LEGACY_OFFICE_SUFFIXES: frozenset[str] = frozenset({".doc", ".xls", ".ppt"})
_TEXT_DECODINGS: tuple[str, ...] = ("utf-8-sig", "gb18030")

_MARKDOWN_HEADING = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_MARKDOWN_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_MARKDOWN_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
_MARKDOWN_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)*\|?\s*$")
_MARKDOWN_RULE = re.compile(r"^\s*([-*_])\1{2,}\s*$")

_RUNNING_MAX_EDGE_LINES = 2
_PAGE_NUMBER = re.compile(
    r"^(?:第\s*\d+\s*页(?:\s*[/／]\s*共?\s*\d+\s*页)?|page\s*\d+(?:\s*(?:/|of)\s*\d+)?|\d{1,4})$",
    re.IGNORECASE,
)
_TOC_LEADER = re.compile(r"[.·…]{3,}\s*\d+\s*$")
_TOC_HEADING = re.compile(r"^(?:目\s*录|contents|table\s+of\s+contents)\s*$", re.IGNORECASE)

_PDF_SEP = r"[\s、.．:：]*"
_PDF_NUMBERED = re.compile(rf"^(\d+(?:\.\d+)+)\s*{_PDF_SEP}(.*)$")
_PDF_CHAPTER = re.compile(
    rf"^第\s*([一二三四五六七八九十百千零〇\d]+)\s*([章节篇部]){_PDF_SEP}(.*)$"
)
_PDF_APPENDIX = re.compile(rf"^(附\s*录\s*[A-Za-z\d]*|appendix\s+[A-Za-z\d]+){_PDF_SEP}(.*)$")
_PDF_CAPS = re.compile(r"^[A-Z][A-Z0-9 _\-]{2,60}$")
_PDF_HEADING_MAX_CHARS = 40
_PDF_SENTENCE_END = "。！？!?；;，,、"


@dataclass(frozen=True)
class DocumentBlock:
    """文档解析产出的一段结构化文本块及其来源定位。"""

    text: str
    heading: str | None = None
    kind: str = "text"  # text | title | table | list | code
    page: int | None = None
    heading_level: int | None = None
    order: int = 0


@dataclass(frozen=True)
class ParseOptions:
    """文档解析选项；默认值偏保守，只清理高置信度噪声。"""

    pdf_layout_mode: bool = True
    remove_header_footer: bool = True
    remove_toc: bool = True
    table_context_chars: int = 0
    max_block_chars: int = 40_000


def _normalize_extension(extension_or_name: str) -> str:
    if not isinstance(extension_or_name, str) or not extension_or_name.strip():
        raise InputInvalidError("extension_or_name must be a non-empty string")
    raw = extension_or_name.strip()
    if "." in raw:
        return raw[raw.rfind("."):].lower()
    return "." + raw.lower()


def _decode_text_bytes(data: bytes) -> str:
    for encoding in _TEXT_DECODINGS:
        try:
            return data.decode(encoding).replace("\r\n", "\n").replace("\r", "\n")
        except UnicodeDecodeError:
            continue
    raise InputInvalidError("File is neither UTF-8 nor GB18030 text")


def _split_paragraphs(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"\n\s*\n", text) if part.strip()]


class _HeadingPath:
    def __init__(self) -> None:
        self._stack: list[tuple[int, str]] = []

    def push(self, level: int, title: str) -> None:
        lvl = max(level, 1)
        self._stack = [item for item in self._stack if item[0] < lvl]
        self._stack.append((lvl, title))

    @property
    def path(self) -> str | None:
        return " > ".join(title for _, title in self._stack) or None

    @property
    def level(self) -> int | None:
        return self._stack[-1][0] if self._stack else None


def _clip_and_number(blocks: list[DocumentBlock], max_block_chars: int, empty_msg: str) -> list[DocumentBlock]:
    if not any(block.text.strip() for block in blocks):
        raise InputInvalidError(empty_msg)
    result: list[DocumentBlock] = []
    for index, block in enumerate(blocks):
        text = block.text
        if max_block_chars > 0 and len(text) > max_block_chars:
            dropped = len(text) - max_block_chars
            text = text[:max_block_chars] + f"\n[… {dropped} characters omitted from this block]"
        result.append(replace(block, text=text, order=index))
    return result


def _table_text_from_cells(cells: list[list[str]]) -> str:
    if not cells:
        return ""
    header = cells[0]
    lines: list[str] = []
    for row in cells[1:]:
        pairs = [
            f"{header[i] if i < len(header) and header[i].strip() else f'第{i + 1}列'}: {value}"
            for i, value in enumerate(row)
            if value
        ]
        if pairs:
            lines.append("; ".join(pairs))
    if not lines and any(header):
        lines = [" | ".join(value for value in header if value)]
    return "\n".join(lines)


def _is_markdown_table_start(lines: list[str], index: int) -> bool:
    if "|" not in lines[index]:
        return False
    return index + 1 < len(lines) and bool(_MARKDOWN_TABLE_SEP.match(lines[index + 1]))


def _markdown_table_text(lines: list[str]) -> str:
    rows: list[list[str]] = []
    for line in lines:
        if _MARKDOWN_TABLE_SEP.match(line):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        rows.append(cells)
    return _table_text_from_cells(rows)


def _parse_text_bytes(data: bytes) -> list[DocumentBlock]:
    text = _decode_text_bytes(data)
    return [DocumentBlock(text=paragraph) for paragraph in _split_paragraphs(text)]


def _parse_markdown_bytes(data: bytes) -> list[DocumentBlock]:
    text = _decode_text_bytes(data)
    lines = text.split("\n")
    blocks: list[DocumentBlock] = []
    heading = _HeadingPath()
    buffer: list[str] = []
    index = 0

    def flush() -> None:
        content = "\n".join(buffer).strip()
        buffer.clear()
        if content:
            blocks.append(DocumentBlock(text=content, heading=heading.path, heading_level=heading.level))

    while index < len(lines):
        line = lines[index]
        title = _MARKDOWN_HEADING.match(line)
        if title:
            flush()
            heading.push(len(title.group(1)), title.group(2))
            index += 1
            continue

        fence = _MARKDOWN_FENCE.match(line)
        if fence:
            flush()
            marker = fence.group(1)[0]
            body = [line.strip()]
            index += 1
            while index < len(lines):
                body.append(lines[index].rstrip())
                closed = bool(
                    re.fullmatch(
                        rf"\s*{re.escape(marker)}{{{len(fence.group(1))},}}\s*",
                        lines[index],
                    )
                )
                index += 1
                if closed:
                    break
            blocks.append(
                DocumentBlock(
                    text="\n".join(body).strip(),
                    heading=heading.path,
                    kind="code",
                    heading_level=heading.level,
                )
            )
            continue

        if _is_markdown_table_start(lines, index):
            flush()
            table_lines: list[str] = []
            while index < len(lines) and "|" in lines[index]:
                table_lines.append(lines[index])
                index += 1
            content = _markdown_table_text(table_lines)
            if content:
                blocks.append(
                    DocumentBlock(
                        text=content,
                        heading=heading.path,
                        kind="table",
                        heading_level=heading.level,
                    )
                )
            continue

        if _MARKDOWN_LIST.match(line):
            flush()
            items: list[str] = []
            while index < len(lines):
                current = lines[index]
                if _MARKDOWN_LIST.match(current):
                    items.append(current.strip())
                    index += 1
                elif current.strip() and current.startswith(("  ", "\t")):
                    items.append(current.strip())
                    index += 1
                else:
                    break
            blocks.append(
                DocumentBlock(
                    text="\n".join(items),
                    heading=heading.path,
                    kind="list",
                    heading_level=heading.level,
                )
            )
            continue

        stripped = line.strip()
        if stripped and not _MARKDOWN_RULE.match(stripped):
            if stripped.startswith(">"):
                stripped = stripped[1:].strip()
            if stripped:
                buffer.append(stripped)
            index += 1
            continue

        flush()
        index += 1

    flush()
    return blocks


def _clean_pdf_line(line: str) -> str:
    return re.sub(r"[ \t\u3000]+", " ", line).strip()


def _strip_running_lines(pages: list[list[str]]) -> list[list[str]]:
    if len(pages) < 3:
        return [[line for line in page if line] for page in pages]

    top: Counter[str] = Counter()
    bottom: Counter[str] = Counter()
    for page in pages:
        nonempty = [line for line in page if line]
        for line in nonempty[:_RUNNING_MAX_EDGE_LINES]:
            top[line] += 1
        for line in nonempty[-_RUNNING_MAX_EDGE_LINES:]:
            bottom[line] += 1

    threshold = max(2, int(len(pages) * 0.6))
    drop_top = {line for line, count in top.items() if count >= threshold}
    drop_bottom = {line for line, count in bottom.items() if count >= threshold}

    result: list[list[str]] = []
    for page in pages:
        nonempty = [line for line in page if line]
        original = list(nonempty)
        while nonempty and (nonempty[0] in drop_top or _PAGE_NUMBER.match(nonempty[0])):
            nonempty.pop(0)
        while nonempty and (nonempty[-1] in drop_bottom or _PAGE_NUMBER.match(nonempty[-1])):
            nonempty.pop()
        result.append(nonempty or original)
    return result


def _looks_like_toc(lines: list[str]) -> bool:
    nonempty = [line for line in lines if line]
    if not nonempty:
        return False
    leaders = sum(1 for line in nonempty if _TOC_LEADER.search(line))
    if _TOC_HEADING.match(nonempty[0]) and leaders >= 2:
        return True
    return leaders >= max(4, len(nonempty) * 0.5)


def _pdf_heading(line: str) -> tuple[int, str]:
    if not line or len(line) > _PDF_HEADING_MAX_CHARS:
        return 0, ""
    if line.endswith(tuple(_PDF_SENTENCE_END)):
        return 0, ""
    chapter = _PDF_CHAPTER.match(line)
    if chapter:
        return (1 if chapter.group(2) in ("章", "篇", "部") else 2), line
    if _PDF_APPENDIX.match(line):
        return 1, line
    numbered = _PDF_NUMBERED.match(line)
    if numbered:
        return numbered.group(1).count(".") + 1, line
    if _PDF_CAPS.match(line):
        return 2, line
    return 0, ""


def _parse_pdf_bytes(data: bytes, options: ParseOptions) -> list[DocumentBlock]:
    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise SourceUnavailableError("PDF text parsing requires pypdf (optional group 'documents')") from exc
    logging.getLogger("pypdf").setLevel(logging.ERROR)

    try:
        reader = PdfReader(BytesIO(data))
        if reader.is_encrypted:
            try:
                decrypted = reader.decrypt("")
            except Exception as exc:
                raise InputInvalidError("PDF is password protected and cannot be read") from exc
            if not decrypted:
                raise InputInvalidError("PDF is password protected and cannot be read")
        pages: list[str] = []
        for page in reader.pages:
            text = ""
            if options.pdf_layout_mode:
                try:
                    text = page.extract_text(extraction_mode="layout") or ""
                except Exception:
                    text = ""
            if not text:
                text = page.extract_text() or ""
            pages.append(text)
    except InputInvalidError:
        raise
    except Exception as exc:
        raise InputInvalidError(f"PDF cannot be parsed ({type(exc).__name__})") from exc

    if not any(page.strip() for page in pages):
        raise InputInvalidError("PDF has no extractable text layer (likely a scan)")

    lines = [[_clean_pdf_line(line) for line in page.split("\n")] for page in pages]
    if options.remove_header_footer:
        lines = _strip_running_lines(lines)

    heading = _HeadingPath()
    blocks: list[DocumentBlock] = []
    for page_number, page_lines in enumerate(lines, start=1):
        if options.remove_toc and _looks_like_toc(page_lines):
            continue
        buffer: list[str] = []

        def flush(pno: int = page_number) -> None:
            content = " ".join(buffer).strip()
            buffer.clear()
            if content:
                blocks.append(
                    DocumentBlock(
                        text=content,
                        heading=heading.path,
                        page=pno,
                        heading_level=heading.level,
                    )
                )

        for line in page_lines:
            if not line:
                flush()
                continue
            level, _title = _pdf_heading(line)
            if level:
                flush()
                heading.push(level, line)
                continue
            buffer.append(line)
        flush()
    return blocks


def _docx_heading_level(style_name: str) -> int:
    match = re.search(r"(\d+)\s*$", style_name)
    if style_name.lower().startswith("heading") and match:
        return int(match.group(1))
    if ("标题" in style_name or "標題" in style_name) and match:
        return int(match.group(1))
    return 0


def _docx_is_list(paragraph: object) -> bool:
    style_obj = getattr(paragraph, "style", None)
    style = getattr(style_obj, "name", "") if style_obj is not None else ""
    if "list" in style.lower() or "列表" in style:
        return True
    p = getattr(paragraph, "_p", None)
    ppr = getattr(p, "pPr", None) if p is not None else None
    return ppr is not None and getattr(ppr, "numPr", None) is not None


def _parse_docx_bytes(data: bytes, options: ParseOptions) -> list[DocumentBlock]:
    try:
        from docx import Document
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except ImportError as exc:
        raise SourceUnavailableError("DOCX parsing requires python-docx (optional group 'documents')") from exc

    try:
        document = Document(BytesIO(data))
    except Exception as exc:
        raise InputInvalidError(f"DOCX cannot be parsed ({type(exc).__name__})") from exc

    blocks: list[DocumentBlock] = []
    heading = _HeadingPath()
    list_buffer: list[str] = []
    last_text = ""

    def flush_list() -> None:
        if list_buffer:
            blocks.append(
                DocumentBlock(
                    text="\n".join(list_buffer),
                    heading=heading.path,
                    kind="list",
                    heading_level=heading.level,
                )
            )
            list_buffer.clear()

    for item in document.iter_inner_content():
        if isinstance(item, Paragraph):
            text = item.text.strip()
            if not text:
                continue
            level = _docx_heading_level(item.style.name if item.style else "")
            if level:
                flush_list()
                heading.push(level, text)
                last_text = ""
                continue
            if _docx_is_list(item):
                list_buffer.append(text)
                last_text = ""
                continue
            flush_list()
            blocks.append(DocumentBlock(text=text, heading=heading.path, heading_level=heading.level))
            last_text = text
        elif isinstance(item, Table):
            flush_list()
            cells: list[list[str]] = []
            for row in item.rows:
                seen = set()
                values: list[str] = []
                for cell in row.cells:
                    values.append("" if cell._tc in seen else cell.text.strip())
                    seen.add(cell._tc)
                cells.append(values)
            content = _table_text_from_cells(cells)
            if not content:
                continue
            if options.table_context_chars > 0 and last_text:
                context = last_text[: options.table_context_chars].strip()
                if context:
                    content = f"{context}\n{content}"
            blocks.append(
                DocumentBlock(
                    text=content,
                    heading=heading.path,
                    kind="table",
                    heading_level=heading.level,
                )
            )
            last_text = ""

    flush_list()
    return blocks


def _parse_xlsx_bytes(data: bytes) -> list[DocumentBlock]:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise SourceUnavailableError("XLSX parsing requires openpyxl (optional group 'documents')") from exc

    try:
        workbook = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception as exc:
        raise InputInvalidError(f"XLSX cannot be parsed ({type(exc).__name__})") from exc

    blocks: list[DocumentBlock] = []
    for sheet in workbook.worksheets:
        rows = [
            ["" if value is None else str(value).strip() for value in row]
            for row in sheet.iter_rows(values_only=True)
        ]
        rows = [row for row in rows if any(row)]
        if not rows:
            continue
        text = _table_text_from_cells(rows)
        if text:
            blocks.append(DocumentBlock(text=text, heading=sheet.title, kind="table", heading_level=1))
    return blocks


def parse_document(
    extension_or_name: str,
    data: bytes,
    *,
    options: ParseOptions | None = None,
) -> list[DocumentBlock]:
    """将 TXT / Markdown / PDF / DOCX / XLSX 字节解析为带结构定位的文本块列表。

    输入：
        - ``extension_or_name``：文件扩展名（如 ``.md``、``pdf``）或文件名（如 ``report.pdf``）。
        - ``data``：文档原始字节。
        - ``options``：可选 ``ParseOptions``（控制 PDF 布局、页眉页脚、目录清理与单块字符上限）。
    输出：按源文档顺序排列的 ``list[DocumentBlock]``，``order`` 从 0 递增；表格按 ``表头: 值`` 展平。
    副作用：无文件或网络访问（纯内存解析）。
    失败：
        - 非法参数、旧版 ``.doc/.xls/.ppt``、不支持格式、损坏文件或无文本层扫描件抛 ``InputInvalidError``；
        - 缺少对应格式的可选依赖（``pypdf`` / ``python-docx`` / ``openpyxl``）抛 ``SourceUnavailableError``。
    """
    if not isinstance(data, (bytes, bytearray)):
        raise InputInvalidError("data must be bytes")
    raw = bytes(data)
    opts = options or ParseOptions()
    if type(opts.max_block_chars) is not int or opts.max_block_chars < 0:
        raise InputInvalidError("options.max_block_chars must be a non-negative integer")

    ext = _normalize_extension(extension_or_name)
    if ext in LEGACY_OFFICE_SUFFIXES:
        raise InputInvalidError(
            f"{ext} is a legacy binary Office format; convert to {ext}x before parsing"
        )
    if ext == ".txt":
        return _clip_and_number(_parse_text_bytes(raw), opts.max_block_chars, "Text file has no extractable content")
    if ext in (".md", ".markdown"):
        return _clip_and_number(_parse_markdown_bytes(raw), opts.max_block_chars, "Markdown file has no extractable content")
    if ext == ".pdf":
        return _clip_and_number(_parse_pdf_bytes(raw, opts), opts.max_block_chars, "PDF has no extractable text")
    if ext == ".docx":
        return _clip_and_number(_parse_docx_bytes(raw, opts), opts.max_block_chars, "DOCX has no extractable content")
    if ext == ".xlsx":
        return _clip_and_number(_parse_xlsx_bytes(raw), opts.max_block_chars, "XLSX has no extractable content")
    raise InputInvalidError(f"Unsupported document extension: {ext!r}")
