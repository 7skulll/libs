# 资讯简报领域说明

环境准备见 [引入与运行](../README.md#引入与运行)，其他能力见 [任务索引](../README.md#按任务查找)。

## 公开接口

`build_news_brief(leads, editorial_config, *, generate)` 接收标准线索卡。调用方传入标题、读者（`audience`）、关注方向（`focus`）及可选的截止时点、来源覆盖说明和篇幅上限（默认 6 条要闻、5 个选题）。生成回调接收线索、编辑要求和 JSON Schema，返回 `headlines` 与 `topics`。库校验引用，并用线索里的文章链接生成 Markdown。返回值同时包含两种结构化编辑条目、可引用来源、缺少链接的条目数和 `markdown`。

无可引用线索或配置错误抛 `InputInvalidError`。回调返回格式错误或虚构来源 ID 抛 `ContractViolationError`。回调的异常传回调用方。库不访问网络、读写文件或读取时钟。编辑审核负责判断文字是否得到来源支持。

回调收到的 `request` 包含 `instruction`、`editorial_config`、`leads` 和 `response_schema`。库把标准线索卡的 `card["source"]["name"]` 映射为 `request["leads"][i]["source"]`，回调中可直接读取这个来源名称字符串。缺省的 `published_at` 和 `summary` 会以空字符串传入。单条线索的完整形状如下。

```json
{
  "id": "lead_0123456789ab",
  "title": "剪辑工具发布导出预设",
  "url": "https://example.com/news/export",
  "source": "产品动态",
  "published_at": "",
  "summary": ""
}
```

## 调用示例

```python
from libs.core import write_text
from libs.news_brief import build_news_brief
from libs.recon_kit import build_lead_card

lead = build_lead_card(
    title="剪辑工具发布导出预设",
    url="https://example.com/news/export",
    source_name="产品动态",
    source_key="product",
    source_ref="https://example.com/news",
    fetched_at="2026-12-11T03:00:00Z",
)

def generate(request):
    # 回放示例。实际项目可在这个回调里调用模型并按 response_schema 解码。
    first_lead = request["leads"][0]
    lead_ids = [first_lead["id"]]
    return {
        "headlines": [{
            "title": "剪辑工具更新",
            "summary": f"{first_lead['source']}发布了新增导出预设的消息。",
            "lead_ids": lead_ids,
        }],
        "topics": [{
            "title": "导出预设实测",
            "angle": "用同一段素材比较默认导出与新预设。",
            "why_now": "导出预设刚公布，适合安排一次上手测试。",
            "format": "图文教程",
            "next_step": "核对版本、适用平台和实际输出参数。",
            "lead_ids": lead_ids,
        }],
    }

brief = build_news_brief(
    [lead], {"title": "创作者工具简报", "audience": "视频创作者", "focus": "剪辑效率"},
    generate=generate,
)
write_text("out/brief.md", brief["markdown"])
```
