"""Tests for structured multi-format document parsing in libs.document_kit."""
from __future__ import annotations

import pytest

from libs.core.errors import InputInvalidError, SourceUnavailableError
from libs.document_kit import DocumentBlock, ParseOptions, parse_document


def test_parse_txt_utf8_and_gb18030():
    blocks = parse_document("note.txt", "第一段\n\n第二段".encode("utf-8-sig"))
    assert [b.text for b in blocks] == ["第一段", "第二段"]
    assert [b.order for b in blocks] == [0, 1]
    assert all(b.kind == "text" for b in blocks)

    gb_blocks = parse_document(".txt", "中文段落一\r\n\r\n中文段落二".encode("gb18030"))
    assert [b.text for b in gb_blocks] == ["中文段落一", "中文段落二"]


def test_parse_markdown_headings_code_table_list():
    md = (
        "# 第一章 制度\n"
        "总则说明。\n\n"
        "## 1.1 报销标准\n"
        "| 城市 | 上限 |\n"
        "| --- | --- |\n"
        "| 北京 | 600 |\n"
        "| 上海 | 600 |\n\n"
        "- 需提供发票\n"
        "- 七日内提交\n\n"
        "```python\n"
        "def fee(x):\n"
        "    return x\n"
        "```\n"
    ).encode("utf-8")

    blocks = parse_document("handbook.md", md)
    assert [(b.kind, b.heading, b.heading_level) for b in blocks] == [
        ("text", "第一章 制度", 1),
        ("table", "第一章 制度 > 1.1 报销标准", 2),
        ("list", "第一章 制度 > 1.1 报销标准", 2),
        ("code", "第一章 制度 > 1.1 报销标准", 2),
    ]
    assert "城市: 北京; 上限: 600" in blocks[1].text
    assert "城市: 上海; 上限: 600" in blocks[1].text
    assert "def fee(x):" in blocks[3].text
    assert [b.order for b in blocks] == [0, 1, 2, 3]


def test_parse_document_block_clipping():
    long_text = ("A" * 500).encode("utf-8")
    blocks = parse_document(".txt", long_text, options=ParseOptions(max_block_chars=100))
    assert len(blocks) == 1
    assert blocks[0].text.startswith("A" * 100)
    assert "400 characters omitted" in blocks[0].text


def test_parse_document_error_paths():
    with pytest.raises(InputInvalidError, match="legacy"):
        parse_document("old.doc", b"dummy")
    with pytest.raises(InputInvalidError, match="legacy"):
        parse_document(".xls", b"dummy")
    with pytest.raises(InputInvalidError, match="Unsupported"):
        parse_document("file.bin", b"dummy")
    with pytest.raises(InputInvalidError, match="no extractable"):
        parse_document("empty.md", b"   \n\n  ")
    with pytest.raises(InputInvalidError, match="bytes"):
        parse_document("a.txt", "not-bytes")  # type: ignore[arg-type]


def test_parse_pdf_or_missing_dep():
    # If pypdf is installed, verify invalid PDF raises InputInvalidError; otherwise SourceUnavailableError
    try:
        import pypdf  # noqa: F401
        expected = InputInvalidError
    except ImportError:
        expected = SourceUnavailableError
    with pytest.raises(expected):
        parse_document("broken.pdf", b"not-a-valid-pdf")
