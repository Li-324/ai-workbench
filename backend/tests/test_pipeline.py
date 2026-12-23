"""数据流水线：生成、清洗、故障注入、指标、质量巡检。"""
from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.services import data_pipeline as dp


def test_expected_data_date_respects_deadline():
    tz = ZoneInfo("Asia/Shanghai")
    before = datetime(2026, 12, 23, 8, 59, tzinfo=tz)
    after = datetime(2026, 12, 23, 9, 0, tzinfo=tz)
    assert dp.expected_data_date(before).isoformat() == "2026-12-22"
    assert dp.expected_data_date(after).isoformat() == "2026-12-23"


def test_generate_is_deterministic_and_complete():
    d = dp.app_today() - timedelta(days=3)
    a = dp.generate_raw(d)
    b = dp.generate_raw(d)
    assert a["business_line"].tolist() == dp.LINE_NAMES
    assert len(a) == 6
    for col in ("revenue_wan", "cost_wan", "new_customers", "active_users", "transactions", "npl_rate_pct"):
        assert a[col].tolist() == pytest.approx(b[col].tolist())
    assert (a["revenue_wan"] > 0).all()
    assert (a["cost_wan"] > 0).all()


def test_metrics_are_consistent(seeded):
    today = dp.app_today()
    m = dp.compute_metrics(today)
    h = m["headline"]
    assert h["revenue_wan"] > 0
    assert h["revenue_wan"] == pytest.approx(h["cost_wan"] + h["gross_profit_wan"], abs=0.02)
    assert len(m["lines"]) == 6
    assert m["data_quality"]["passed"] is True
    shares = [l["share_pct"] for l in m["lines"]]
    assert sum(shares) == pytest.approx(100.0, abs=0.6)
    revenues = [l["revenue_wan"] for l in m["lines"]]
    assert revenues == sorted(revenues, reverse=True)
    assert len(m["trend_7d"]) == 7
    assert m["top_gainer"] is not None and m["top_loser"] is not None


def test_missing_data_detected_on_unknown_date():
    d = dp.app_today() + timedelta(days=20)
    result = dp.evaluate_quality(d)
    assert result["passed"] is False
    assert result["issues"][0]["key"] == "data_missing"
    assert result["issues"][0]["level"] == "critical"


def test_row_drop_fault():
    d = dp.app_today() + timedelta(days=21)
    dp.fetch_upstream(d, fault="row_drop")
    dp.process_raw(d)
    result = dp.evaluate_quality(d)
    keys = {i["key"] for i in result["issues"]}
    assert result["passed"] is False
    assert "data_incomplete" in keys
    assert result["stats"]["rows"] == 3
    assert len(result["stats"]["missing_lines"]) == 3


def test_bad_values_fault():
    d = dp.app_today() + timedelta(days=22)
    dp.fetch_upstream(d, fault="bad_values")
    dp.process_raw(d)
    result = dp.evaluate_quality(d)
    keys = {i["key"] for i in result["issues"]}
    assert result["passed"] is False
    assert {"data_nulls", "data_invalid_values", "data_anomaly"} <= keys
    assert result["stats"]["null_cells"] == 1
    assert result["stats"]["invalid_values"] >= 2
    assert result["stats"]["anomalies"] >= 2


def test_missing_data_fault_raises_and_clears_files():
    d = dp.app_today() + timedelta(days=23)
    dp.fetch_upstream(d, fault="none")
    dp.process_raw(d)
    assert dp.raw_path(d).exists() and dp.processed_path(d).exists()
    with pytest.raises(dp.DataSourceError):
        dp.fetch_upstream(d, fault="missing_data")
    assert not dp.raw_path(d).exists()
    assert not dp.processed_path(d).exists()
    with pytest.raises(dp.NoDataError):
        dp.compute_metrics(d)


def test_compute_metrics_raises_without_data():
    with pytest.raises(dp.NoDataError):
        dp.compute_metrics(dp.app_today() + timedelta(days=30))
