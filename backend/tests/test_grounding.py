"""数字回填校验与模板报表。"""
from __future__ import annotations

from app.services import data_pipeline as dp
from app.services.report_service import (
    build_allowed_values,
    extract_numbers,
    render_template_report,
    verify_numbers,
)


def test_extract_numbers_skips_list_markers():
    text = "### 1. 核心结论\n1. 营收 5,967.08 万元\n2. 环比 -3.1%，共 6 条业务线\n- 近 30 日均值 +9.0%"
    assert extract_numbers(text) == ["5,967.08", "3.1", "6", "30", "9.0"]


def test_verify_numbers_supported():
    today = dp.app_today()
    m = dp.compute_metrics(today)
    h = m["headline"]
    text = f"营业收入 {h['revenue_wan']} 万元，毛利率 {h['gross_margin_pct']}%，新增客户 {h['new_customers']} 户。"
    result = verify_numbers(text, m, today)
    assert result["total"] == 3
    assert result["supported"] == 3
    assert result["unsupported"] == []
    assert result["ratio"] == 0.0


def test_verify_numbers_detects_hallucination():
    today = dp.app_today()
    m = dp.compute_metrics(today)
    result = verify_numbers("预计营业收入 99999 万元，同比增长 88.8%，明年将突破 123456 万元。", m, today)
    assert result["total"] == 3
    assert set(result["unsupported"]) == {"99999", "88.8", "123456"}
    assert result["ratio"] == 1.0


def test_verify_numbers_tolerance_for_rounding():
    today = dp.app_today()
    m = dp.compute_metrics(today)
    rev = m["headline"]["revenue_wan"]
    rounded_int = str(round(rev))
    rounded_1 = str(round(rev, 1))
    result = verify_numbers(f"营收 {rounded_int} 万元，更精确为 {rounded_1} 万元。", m, today)
    assert result["ratio"] == 0.0


def test_structural_and_date_numbers_allowed():
    today = dp.app_today()
    m = dp.compute_metrics(today)
    text = f"{today.year}年{today.month}月{today.day}日，共 6 条业务线、近 7 日与近 30 日趋势。"
    result = verify_numbers(text, m, today)
    assert result["ratio"] == 0.0, result


def test_template_report_is_fully_grounded():
    today = dp.app_today()
    m = dp.compute_metrics(today)
    md = render_template_report(m)
    result = verify_numbers(md, m, today)
    assert result["total"] > 30
    assert result["ratio"] == 0.0, result["unsupported"]
    for heading in ("## 核心结论", "## 分业务表现", "## 风险与关注", "## 建议"):
        assert heading in md


def test_allowed_values_cover_headline():
    today = dp.app_today()
    m = dp.compute_metrics(today)
    allowed = build_allowed_values(m, today)
    assert m["headline"]["revenue_wan"] in allowed


def test_allowed_values_include_dates_from_trend():
    today = dp.app_today()
    m = dp.compute_metrics(today)
    first = m["trend_7d"][0]["date"]  # YYYY-MM-DD
    _y, month, day = first.split("-")
    result = verify_numbers(f"近 7 日走势中，{int(month)} 月 {int(day)} 日营收处于低位。", m, today)
    assert str(int(day)) not in result["unsupported"]
