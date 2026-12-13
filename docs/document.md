# 文档制作领域说明

公开入口位于 `libs.document_kit`。文档输入定位和生成产物的命名由调用项目负责。

## PDF 区域渲染

- `render_pdf_region(pdf_path, *, page_number, dpi=144, box=None, max_pixels=16_000_000) -> bytes` 返回 RGB PNG 字节。页码从 1 开始，`box` 为页面显示坐标中的 `(left, top, right, bottom)`，左上角为原点，单位为点（1/72 英寸）。页面旋转后的显示方向为准。省略区域时渲染整页。
- 函数读取本地 PDF 并在内存中渲染，无网络或输出文件。DPI 支持 1 至 1200。非法页码、越界或空区域、无法打开及需要密码的 PDF 抛 `InputInvalidError`。像素数超限抛 `BudgetExceededError`，渲染后端执行失败抛 `ContractViolationError`。
- 使用可选的 PyMuPDF，未安装时抛 `SourceUnavailableError`。PyMuPDF 有自己的 AGPL 或商业许可，安装和分发请遵循该依赖的许可条件。

```python
from pathlib import Path
from tempfile import TemporaryDirectory

import pymupdf
from libs.document_kit import render_pdf_region

with TemporaryDirectory() as temp, pymupdf.open() as document:
    source = Path(temp) / "example.pdf"
    page = document.new_page(width=100, height=80)
    page.insert_text((10, 20), "Figure 1")
    document.save(source)
    image = render_pdf_region(source, page_number=1, box=(0, 0, 70, 35))
    assert image.startswith(b"\x89PNG")
```

## Markdown 大纲

- `parse_markdown_outline(markdown) -> list[OutlineNode]` 生成按源文档顺序排列的树。节点包含 `kind`（`heading` 或 `item`）、`text` 和 `children`。标题按级别嵌套，标题下的顶层列表挂到当前标题，列表按自身嵌套。标题前的顶层列表进入根节点列表。
- 接受 CommonMark 的标题和项目列表，保留标题及列表项目段落的内联 Markdown。正文段落、引文、代码块及项目里非段落或列表的块不会投影到树。无标题或列表时返回空列表。
- 使用可选的 `markdown-it-py`，未安装抛 `SourceUnavailableError`。参数类型不合约定抛 `InputInvalidError`。纯计算，无文件或网络访问。

```python
from libs.document_kit import parse_markdown_outline

outline = parse_markdown_outline("# 主题\n- 证据\n  - 原始图\n")
assert outline[0]["children"][0]["children"][0]["text"] == "原始图"
```

## 多格式结构化文档解析

- `parse_document(extension_or_name, data, *, options=None) -> list[DocumentBlock]` 将 TXT、Markdown、PDF、DOCX、XLSX 字节解析为有序的 `DocumentBlock(text, heading, kind, page, heading_level, order)`。
- `kind` 取值 `text`、`table`、`list`、`code`；`heading` 为层级路径（如 `第三章 > 3.1 请假制度`）；表格统一按 `"表头: 值; 表头: 值"` 逐行展平，防止后续切片丢失列名。
- `ParseOptions` 控制 `pdf_layout_mode`、`remove_header_footer`、`remove_toc`、`table_context_chars` 与 `max_block_chars`（默认 40,000，超长单块截断并附省略标记）。
- TXT 与 Markdown 仅使用标准库（UTF-8-SIG / GB18030 回退）；PDF / DOCX / XLSX 分别按需延迟导入 `pypdf`、`python-docx`、`openpyxl`（可选依赖组 `documents`），缺依赖抛 `SourceUnavailableError`。旧版 `.doc/.xls/.ppt`、密码保护或扫描版无文本层 PDF、损坏文件与空文档抛 `InputInvalidError`。纯内存解析，无文件或网络副作用。

```python
from libs.document_kit import parse_document

md = "# 第一章\n## 1.1 费用\n| 项目 | 金额 |\n| --- | --- |\n| 差旅 | 500 |\n".encode("utf-8")
blocks = parse_document("policy.md", md)
assert blocks[0].kind == "table"
assert blocks[0].heading == "第一章 > 1.1 费用"
assert "项目: 差旅; 金额: 500" in blocks[0].text
```
