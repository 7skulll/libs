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
