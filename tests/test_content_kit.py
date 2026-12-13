from __future__ import annotations

import pytest

from libs.content_kit import (
    DEFAULT_AI_STYLE_THRESHOLD,
    check_text_length,
    count_text,
    lint_rich_html,
    score_ai_style,
)
from libs.core.errors import InputInvalidError


def test_score_ai_style_detects_heavy_ai_prose():
    ai_text = (
        "随着人工智能的发展，在当今社会，一方面我们要赋能生态闭环，另一方面要打造核心竞争力。"
        "值得一提的是，综上所述，这具有重要的意义。不难发现，数字化转型正在深度融合全链路。"
        "第一、构建底层逻辑；第二、沉淀方法论；第三、形成护城河。"
    )
    report = score_ai_style(ai_text, mode="long")
    assert report["total_score"] >= DEFAULT_AI_STYLE_THRESHOLD
    assert report["passed"] is False
    assert report["verdict"] in ("warn", "fail")
    assert report["hit_phrases"]
    assert report["hit_vocab"]


def test_score_ai_style_human_prose_passes():
    human_text = (
        "昨晚改脚本改到两点，真崩溃！为什么偏偏上线前报错？\n"
        "查了半天——原来是个隐蔽的空字符串。\n"
        "行吧，删掉三行废代码，跑通了。有时候最笨的办法反而最快（别笑，真是这样）……\n"
        "今天早点睡。"
    )
    report = score_ai_style(human_text, mode="long")
    assert report["passed"] is True
    assert report["verdict"] == "pass"
    assert report["hit_phrases"] == []
    assert report["hit_vocab"] == []


def test_score_ai_style_short_mode_and_validation():
    short_report = score_ai_style("综上所述，这波赋能太强了。", mode="short")
    assert short_report["mode"] == "short"
    assert short_report["weights"]["burstiness"] == 0.0
    assert short_report["passed"] is False

    with pytest.raises(InputInvalidError):
        score_ai_style(123)  # type: ignore[arg-type]
    with pytest.raises(InputInvalidError):
        score_ai_style("hello", mode="invalid")  # type: ignore[arg-type]
    with pytest.raises(InputInvalidError):
        score_ai_style("hello", threshold=120)
    with pytest.raises(InputInvalidError):
        score_ai_style("hello", weights={"unknown": 1.0})


def test_lint_rich_html_wechat_pass_and_errors():
    good_html = '<section style="font-size:15px;"><span leaf="">这是合规的公众号正文。</span></section>'
    res = lint_rich_html(good_html, profile="wechat_mp")
    assert res["ok"] is True
    assert res["errors"] == []
    assert res["span_leaf_count"] == 1

    bad_html = '<style>.a{}</style><div class="box">没有包裹的中文,半角标点</div>'
    bad = lint_rich_html(bad_html, profile="wechat_mp")
    assert bad["ok"] is False
    rules = {e["rule"] for e in bad["errors"]}
    assert {"style_tag", "div_tag", "class_attr", "missing_span_leaf"} <= rules
    assert any(w["rule"] == "cjk_half_punctuation" for w in bad["warnings"])


def test_lint_rich_html_inline_email_allows_div_and_code_punctuation():
    email_html = (
        '<div style="color:#222">邮件正文：'
        '<span style="font-family:monospace">中文,不报半角</span></div>'
    )
    res = lint_rich_html(email_html, profile="inline_email")
    assert res["ok"] is True
    assert res["half_punct_count"] == 0

    with pytest.raises(InputInvalidError):
        lint_rich_html(None)  # type: ignore[arg-type]
    with pytest.raises(InputInvalidError):
        lint_rich_html("<p>a</p>", profile="unknown")  # type: ignore[arg-type]


def test_existing_count_and_length_unchanged():
    assert count_text("你好 OpenAI 2026!")["social_count"] == 5
    assert check_text_length("你好 OpenAI 2026!", maximum=4)["difference"] == 1
