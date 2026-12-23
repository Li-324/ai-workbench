"""模拟金融/经营数据流水线：上游生成 → 清洗 → 指标计算 → 数据质量巡检。

设计要点：
- 上游(fetch_upstream) 用日期作随机种子生成数据，结果可复现；
- 支持演示故障注入（missing_data / row_drop / bad_values），用于演练监控告警；
- 清洗只做"规范化 + 派生列"，不静默丢弃脏数据；非法/异常数据由质量巡检显式报出；
- 报表指标 (compute_metrics) 全部由 pandas 预计算，LLM 只负责"解读"，从根上避免数字幻觉。
"""
from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from ..config import get_settings

EPOCH = date(2025, 1, 1)
WEEKDAY_CN = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
WEEKDAY_FACTORS = [1.03, 1.06, 1.04, 1.05, 1.08, 0.84, 0.80]

COLUMNS = [
    "date",
    "business_line",
    "revenue_wan",
    "cost_wan",
    "new_customers",
    "active_users",
    "transactions",
    "npl_rate_pct",
    "source_updated_at",
]
NUMERIC_COLUMNS = [
    "revenue_wan",
    "cost_wan",
    "new_customers",
    "active_users",
    "transactions",
    "npl_rate_pct",
]

BUSINESS_LINES: list[dict] = [
    {"name": "零售信贷", "revenue": 820.0, "growth": 0.00040, "margin": 0.42, "customers": 420, "users": 18500, "npl": 1.35, "vol": 0.040},
    {"name": "企业金融", "revenue": 1260.0, "growth": 0.00030, "margin": 0.38, "customers": 85, "users": 3200, "npl": 1.12, "vol": 0.035},
    {"name": "支付结算", "revenue": 460.0, "growth": 0.00060, "margin": 0.30, "customers": 1600, "users": 42000, "npl": 0.08, "vol": 0.050},
    {"name": "财富管理", "revenue": 650.0, "growth": 0.00050, "margin": 0.52, "customers": 380, "users": 12600, "npl": 0.02, "vol": 0.060},
    {"name": "供应链金融", "revenue": 540.0, "growth": 0.00020, "margin": 0.35, "customers": 140, "users": 2100, "npl": 0.95, "vol": 0.045},
    {"name": "跨境业务", "revenue": 380.0, "growth": 0.00070, "margin": 0.44, "customers": 95, "users": 2700, "npl": 0.30, "vol": 0.065},
]
LINE_BY_NAME = {line["name"]: line for line in BUSINESS_LINES}
LINE_NAMES = [line["name"] for line in BUSINESS_LINES]


class DataSourceError(Exception):
    """上游数据源不可用 / 未返回数据。"""


class NoDataError(Exception):
    """目标日期的数据不存在，无法处理。"""


# --------------------------------------------------------------------------- #
# 时间与路径
# --------------------------------------------------------------------------- #
def app_now() -> datetime:
    return datetime.now(ZoneInfo(get_settings().timezone))


def app_today() -> date:
    return app_now().date()


def data_deadline(target_date: date) -> datetime:
    s = get_settings()
    tz = ZoneInfo(s.timezone)
    return datetime(target_date.year, target_date.month, target_date.day, s.data_deadline_hour, s.data_deadline_minute, tzinfo=tz)


def expected_data_date(now: datetime | None = None) -> date:
    """定时巡检的期望数据日期：过了截止时间看今天，否则看昨天。"""
    now = now or app_now()
    today = now.date()
    if now >= data_deadline(today):
        return today
    return today - timedelta(days=1)


def raw_dir() -> Path:
    return get_settings().subdir("raw")


def processed_dir() -> Path:
    return get_settings().subdir("processed")


def raw_path(d: date) -> Path:
    return raw_dir() / f"raw_{d.isoformat()}.csv"


def processed_path(d: date) -> Path:
    return processed_dir() / f"processed_{d.isoformat()}.csv"


# --------------------------------------------------------------------------- #
# 模拟上游
# --------------------------------------------------------------------------- #
def _gen_row(d: date, line: dict) -> dict:
    rng = random.Random(f"{d.isoformat()}|{line['name']}")
    days = (d - EPOCH).days
    trend = (1.0 + line["growth"]) ** days
    weekday = WEEKDAY_FACTORS[d.weekday()]

    revenue = line["revenue"] * trend * weekday * (1.0 + rng.gauss(0.0, line["vol"]))
    margin = line["margin"] + rng.gauss(0.0, 0.008)
    cost = revenue * (1.0 - margin)
    new_customers = max(0, int(round(line["customers"] * weekday * (1.0 + rng.gauss(0.0, 0.09)) * (trend**0.4))))
    active_users = max(0, int(round(line["users"] * weekday * (1.0 + rng.gauss(0.0, 0.025)) * (trend**0.5))))
    transactions = max(0, int(round(active_users * (1.8 + 0.4 * rng.random()) * weekday)))
    npl = max(0.0, line["npl"] + rng.gauss(0.0, 0.025) + days * 0.00001)
    return {
        "date": d.isoformat(),
        "business_line": line["name"],
        "revenue_wan": round(revenue, 2),
        "cost_wan": round(cost, 2),
        "new_customers": new_customers,
        "active_users": active_users,
        "transactions": transactions,
        "npl_rate_pct": round(npl, 2),
        "source_updated_at": app_now().replace(microsecond=0).isoformat(),
    }


def _apply_fault(df: pd.DataFrame, fault: str) -> pd.DataFrame:
    """演示用故障注入：只影响数据内容，不改变正常生成逻辑。"""
    if fault == "row_drop":
        return df.iloc[:3].copy()
    if fault == "bad_values":
        df = df.copy()
        if len(df) >= 5:
            df.loc[df.index[0], "revenue_wan"] = round(float(df.loc[df.index[0], "revenue_wan"]) * 45, 2)  # 营收暴涨 45 倍
            df.loc[df.index[1], "revenue_wan"] = -120.5  # 负营收
            df.loc[df.index[2], "npl_rate_pct"] = 99.0  # 不良率越界
            df.loc[df.index[3], "cost_wan"] = np.nan  # 成本缺失
            df.loc[df.index[4], "revenue_wan"] = round(float(df.loc[df.index[4], "revenue_wan"]) * 0.2, 2)  # 营收骤降 80%
        return df
    return df


def generate_raw(d: date, fault: str = "none") -> pd.DataFrame:
    rows = [_gen_row(d, line) for line in BUSINESS_LINES]
    df = pd.DataFrame(rows, columns=COLUMNS)
    return _apply_fault(df, fault if fault in ("row_drop", "bad_values") else "none")


def fetch_upstream(target_date: date, fault: str = "none") -> Path:
    """模拟从上游数据源拉取目标日期数据并落地为原始 CSV。"""
    raw = raw_path(target_date)
    processed = processed_path(target_date)
    if fault == "missing_data":
        raw.unlink(missing_ok=True)
        processed.unlink(missing_ok=True)
        raise DataSourceError(f"上游数据源无响应：未获取到 {target_date.isoformat()} 的数据")
    df = generate_raw(target_date, fault=fault)
    df.to_csv(raw, index=False, encoding="utf-8")
    return raw


def process_raw(target_date: date) -> pd.DataFrame:
    """清洗：类型规范化、去重、排序、派生毛利字段。不静默删除脏数据。"""
    raw = raw_path(target_date)
    if not raw.exists():
        raise NoDataError(f"{target_date.isoformat()} 的原始数据不存在")
    df = pd.read_csv(raw, dtype={"date": str, "business_line": str})
    missing_cols = [c for c in COLUMNS if c not in df.columns]
    if missing_cols:
        raise NoDataError(f"原始数据缺少字段：{', '.join(missing_cols)}")
    for col in NUMERIC_COLUMNS:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.drop_duplicates(subset=["date", "business_line"], keep="first")
    df["business_line"] = df["business_line"].astype(str).str.strip()
    order = {name: i for i, name in enumerate(LINE_NAMES)}
    df = df.sort_values(by="business_line", key=lambda s: s.map(lambda x: order.get(x, 99)))
    revenue = df["revenue_wan"].astype(float)
    cost = df["cost_wan"].astype(float)
    df["gross_profit_wan"] = (revenue - cost).round(2)
    df["gross_margin_pct"] = np.where(revenue.abs() > 1e-9, ((revenue - cost) / revenue * 100.0).round(2), np.nan)
    out = processed_path(target_date)
    df.to_csv(out, index=False, encoding="utf-8")
    return df


def ensure_history(end_date: date, days: int) -> dict:
    """补齐 [end_date-days+1, end_date] 的原始与清洗数据（幂等，只补缺失文件）。"""
    raw_created = processed_created = 0
    for i in range(days - 1, -1, -1):
        d = end_date - timedelta(days=i)
        if not raw_path(d).exists():
            generate_raw(d).to_csv(raw_path(d), index=False, encoding="utf-8")
            raw_created += 1
        if not processed_path(d).exists():
            try:
                process_raw(d)
                processed_created += 1
            except NoDataError:
                pass
    return {"raw_created": raw_created, "processed_created": processed_created}


# --------------------------------------------------------------------------- #
# 数据质量
# --------------------------------------------------------------------------- #
def _read_raw(d: date) -> pd.DataFrame | None:
    p = raw_path(d)
    if not p.exists():
        return None
    try:
        df = pd.read_csv(p, dtype={"date": str, "business_line": str})
    except Exception:
        return None
    for col in NUMERIC_COLUMNS:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _trailing_revenue_medians(target_date: date, lookback: int = 30) -> dict[str, float]:
    """目标日期之前 lookback 天各业务线营收中位数（用于异常波动检测）。"""
    history: dict[str, list[float]] = {name: [] for name in LINE_NAMES}
    days_seen = 0
    for i in range(1, lookback + 1):
        d = target_date - timedelta(days=i)
        p = processed_path(d)
        if not p.exists():
            continue
        try:
            df = pd.read_csv(p, dtype={"business_line": str})
        except Exception:
            continue
        days_seen += 1
        for _, row in df.iterrows():
            name = row.get("business_line")
            val = pd.to_numeric(row.get("revenue_wan"), errors="coerce")
            if name in history and pd.notna(val):
                history[name].append(float(val))
    if days_seen < 5:
        return {}
    return {name: float(np.median(vals)) for name, vals in history.items() if len(vals) >= 5}


def _detect_revenue_anomalies(df: pd.DataFrame, target_date: date, threshold: float = 0.45) -> list[str]:
    medians = _trailing_revenue_medians(target_date)
    out: list[str] = []
    for _, row in df.iterrows():
        name = row.get("business_line")
        rev = pd.to_numeric(row.get("revenue_wan"), errors="coerce")
        median = medians.get(name)
        if median and pd.notna(rev) and median > 0:
            dev = (float(rev) - median) / median
            if abs(dev) > threshold:
                out.append(f"{name} 营收 {float(rev):.2f} 万元，较近30日中位数偏离 {dev * 100:+.1f}%")
    return out


def evaluate_quality(target_date: date) -> dict:
    """对目标日期执行数据质量巡检，返回 {date, checked_at, passed, issues[], stats}。"""
    issues: list[dict] = []
    stats: dict = {
        "date": target_date.isoformat(),
        "raw_exists": raw_path(target_date).exists(),
        "processed_exists": processed_path(target_date).exists(),
        "rows": 0,
        "expected_rows": len(BUSINESS_LINES),
        "null_cells": 0,
        "invalid_values": 0,
        "anomalies": 0,
        "missing_lines": [],
    }
    checked_at = app_now().replace(microsecond=0).isoformat()

    df = _read_raw(target_date)
    if df is None or df.empty:
        issues.append(
            {
                "key": "data_missing",
                "level": "critical",
                "title": f"数据缺失：{target_date.isoformat()} 的数据未到达",
                "detail": f"截至 {checked_at}，未在数据湖发现 {target_date.isoformat()} 的原始数据文件，可能上游任务失败或延迟。",
            }
        )
        return {"date": target_date.isoformat(), "checked_at": checked_at, "passed": False, "issues": issues, "stats": stats}

    stats["rows"] = int(len(df))
    present = set(df["business_line"].astype(str).str.strip().tolist())
    missing_lines = [name for name in LINE_NAMES if name not in present]
    stats["missing_lines"] = missing_lines
    if missing_lines or len(df) != len(BUSINESS_LINES):
        issues.append(
            {
                "key": "data_incomplete",
                "level": "critical",
                "title": f"数据不完整：应有 {len(BUSINESS_LINES)} 条业务线，实际 {len(df)} 条",
                "detail": "缺少业务线：" + ("、".join(missing_lines) if missing_lines else "（存在重复或多余记录）"),
            }
        )

    null_details: list[str] = []
    for _, row in df.iterrows():
        name = str(row.get("business_line", "?"))
        for col in NUMERIC_COLUMNS:
            if pd.isna(row.get(col)):
                null_details.append(f"{name}.{col}")
    stats["null_cells"] = len(null_details)
    if null_details:
        level = "critical" if len(null_details) >= 3 else "warning"
        issues.append(
            {
                "key": "data_nulls",
                "level": level,
                "title": f"数据空值：{len(null_details)} 个字段为空或无法解析",
                "detail": "涉及字段：" + "、".join(null_details[:12]),
            }
        )

    invalid_details: list[str] = []
    for _, row in df.iterrows():
        name = str(row.get("business_line", "?"))
        rev = row.get("revenue_wan")
        cost = row.get("cost_wan")
        npl = row.get("npl_rate_pct")
        if pd.notna(rev) and float(rev) <= 0:
            invalid_details.append(f"{name} 营收={float(rev):.2f}（应为正数）")
        if pd.notna(cost) and float(cost) < 0:
            invalid_details.append(f"{name} 成本={float(cost):.2f}（不应为负）")
        if pd.notna(npl) and (float(npl) < 0 or float(npl) > 30):
            invalid_details.append(f"{name} 不良率={float(npl):.2f}%（超出 0~30% 合理区间）")
        for col in ("new_customers", "active_users", "transactions"):
            val = row.get(col)
            if pd.notna(val) and float(val) < 0:
                invalid_details.append(f"{name} {col}={float(val)}（不应为负）")
    stats["invalid_values"] = len(invalid_details)
    if invalid_details:
        issues.append(
            {
                "key": "data_invalid_values",
                "level": "critical",
                "title": f"数据非法值：{len(invalid_details)} 处",
                "detail": "；".join(invalid_details[:10]),
            }
        )

    anomalies = _detect_revenue_anomalies(df, target_date)
    stats["anomalies"] = len(anomalies)
    if anomalies:
        issues.append(
            {
                "key": "data_anomaly",
                "level": "warning",
                "title": f"指标异常波动：{len(anomalies)} 项",
                "detail": "；".join(anomalies[:10]),
            }
        )

    return {
        "date": target_date.isoformat(),
        "checked_at": checked_at,
        "passed": not issues,
        "issues": issues,
        "stats": stats,
    }


# --------------------------------------------------------------------------- #
# 指标计算（全部确定性预计算）
# --------------------------------------------------------------------------- #
def _r(value, nd: int = 2):
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


def _pct_change(cur, prev):
    if cur is None or prev is None or prev == 0:
        return None
    return _r((float(cur) - float(prev)) / abs(float(prev)) * 100.0, 1)


def _read_processed(d: date) -> pd.DataFrame | None:
    p = processed_path(d)
    if not p.exists():
        return None
    try:
        df = pd.read_csv(p, dtype={"date": str, "business_line": str})
    except Exception:
        return None
    for col in NUMERIC_COLUMNS + ["gross_profit_wan", "gross_margin_pct"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _totals(df: pd.DataFrame | None) -> dict | None:
    if df is None or df.empty:
        return None
    revenue = float(df["revenue_wan"].sum(skipna=True))
    cost = float(df["cost_wan"].sum(skipna=True))
    profit = revenue - cost
    npl_num = (df["npl_rate_pct"] * df["revenue_wan"]).sum(skipna=True)
    npl_den = df.loc[df["npl_rate_pct"].notna() & df["revenue_wan"].notna(), "revenue_wan"].sum()
    return {
        "revenue": revenue,
        "cost": cost,
        "profit": profit,
        "margin": (profit / revenue * 100.0) if abs(revenue) > 1e-9 else None,
        "new_customers": int(df["new_customers"].sum(skipna=True)),
        "active_users": int(df["active_users"].sum(skipna=True)),
        "transactions": int(df["transactions"].sum(skipna=True)),
        "npl": (float(npl_num) / float(npl_den)) if npl_den and abs(float(npl_den)) > 1e-9 else None,
    }


def _latest_processed_before(target_date: date, max_back: int = 14) -> date | None:
    for i in range(1, max_back + 1):
        d = target_date - timedelta(days=i)
        if processed_path(d).exists():
            return d
    return None


def trend_totals(days: int = 14, end_date: date | None = None) -> list[dict]:
    """最近 days 个有数据的日期的营收/毛利趋势（升序）。"""
    end = end_date or app_today()
    items: list[dict] = []
    for i in range(days * 2 + 7, -1, -1):
        d = end - timedelta(days=i)
        df = _read_processed(d)
        totals = _totals(df)
        if totals is not None:
            items.append(
                {
                    "date": d.isoformat(),
                    "revenue_wan": _r(totals["revenue"]),
                    "gross_profit_wan": _r(totals["profit"]),
                }
            )
    return items[-days:]


def compute_metrics(target_date: date) -> dict:
    """为报表预计算全部指标。无清洗后数据时抛 NoDataError。"""
    df = _read_processed(target_date)
    if df is None or df.empty or not raw_path(target_date).exists():
        raise NoDataError(f"{target_date.isoformat()} 的数据尚未到达，无法计算经营指标")
    cur = _totals(df)
    if cur is None:
        raise NoDataError(f"{target_date.isoformat()} 的数据为空，无法计算经营指标")

    prev_date = _latest_processed_before(target_date)
    prev = _totals(_read_processed(prev_date)) if prev_date else None
    wow_date = target_date - timedelta(days=7)
    wow = _totals(_read_processed(wow_date)) if processed_path(wow_date).exists() else None

    trailing_totals: list[float] = []
    for i in range(1, 31):
        d = target_date - timedelta(days=i)
        t = _totals(_read_processed(d))
        if t is not None:
            trailing_totals.append(t["revenue"])
    avg_30d = float(np.mean(trailing_totals)) if trailing_totals else None

    medians = _trailing_revenue_medians(target_date)
    lines: list[dict] = []
    for _, row in df.iterrows():
        name = str(row.get("business_line"))
        rev = row.get("revenue_wan")
        rev_f = float(rev) if pd.notna(rev) else None
        prev_line_rev = None
        if prev_date is not None:
            prev_df = _read_processed(prev_date)
            if prev_df is not None:
                match = prev_df.loc[prev_df["business_line"] == name, "revenue_wan"]
                if len(match) and pd.notna(match.iloc[0]):
                    prev_line_rev = float(match.iloc[0])
        median = medians.get(name)
        lines.append(
            {
                "name": name,
                "revenue_wan": _r(rev_f),
                "share_pct": _r(rev_f / cur["revenue"] * 100.0, 1) if rev_f is not None and abs(cur["revenue"]) > 1e-9 else None,
                "dod_pct": _pct_change(rev_f, prev_line_rev),
                "gross_profit_wan": _r(row.get("gross_profit_wan")),
                "gross_margin_pct": _r(row.get("gross_margin_pct")),
                "new_customers": int(row["new_customers"]) if pd.notna(row.get("new_customers")) else None,
                "npl_rate_pct": _r(row.get("npl_rate_pct")),
                "vs_30d_median_pct": _r((rev_f - median) / median * 100.0, 1) if rev_f is not None and median else None,
            }
        )
    lines.sort(key=lambda x: (x["revenue_wan"] is not None, x["revenue_wan"] or 0), reverse=True)

    with_dod = [line for line in lines if line["dod_pct"] is not None]
    top_gainer = max(with_dod, key=lambda x: x["dod_pct"]) if with_dod else None
    top_loser = min(with_dod, key=lambda x: x["dod_pct"]) if with_dod else None

    trend_7d: list[dict] = []
    for i in range(6, -1, -1):
        d = target_date - timedelta(days=i)
        t = _totals(_read_processed(d))
        if t is not None:
            trend_7d.append({"date": d.isoformat(), "revenue_wan": _r(t["revenue"])})

    quality = evaluate_quality(target_date)
    anomalies = [i["detail"] for i in quality["issues"] if i["key"] == "data_anomaly"]

    return {
        "date": target_date.isoformat(),
        "weekday": WEEKDAY_CN[target_date.weekday()],
        "unit": {"amount": "万元", "customers": "户", "npl": "%"},
        "headline": {
            "revenue_wan": _r(cur["revenue"]),
            "cost_wan": _r(cur["cost"]),
            "gross_profit_wan": _r(cur["profit"]),
            "gross_margin_pct": _r(cur["margin"], 1),
            "new_customers": cur["new_customers"],
            "active_users": cur["active_users"],
            "transactions": cur["transactions"],
            "weighted_npl_pct": _r(cur["npl"], 2),
        },
        "dod_pct": {
            "vs_date": prev_date.isoformat() if prev_date else None,
            "revenue_wan": _pct_change(cur["revenue"], prev["revenue"]) if prev else None,
            "gross_profit_wan": _pct_change(cur["profit"], prev["profit"]) if prev else None,
            "new_customers": _pct_change(cur["new_customers"], prev["new_customers"]) if prev else None,
        },
        "wow_pct": {
            "vs_date": wow_date.isoformat() if wow else None,
            "revenue_wan": _pct_change(cur["revenue"], wow["revenue"]) if wow else None,
        },
        "revenue_vs_30d_avg_pct": _pct_change(cur["revenue"], avg_30d) if avg_30d else None,
        "lines": lines,
        "top_gainer": {"name": top_gainer["name"], "dod_pct": top_gainer["dod_pct"]} if top_gainer else None,
        "top_loser": {"name": top_loser["name"], "dod_pct": top_loser["dod_pct"]} if top_loser else None,
        "anomalies": anomalies,
        "trend_7d": trend_7d,
        "data_quality": {
            "expected_rows": quality["stats"]["expected_rows"],
            "actual_rows": quality["stats"]["rows"],
            "null_cells": quality["stats"]["null_cells"],
            "invalid_values": quality["stats"]["invalid_values"],
            "anomalies": quality["stats"]["anomalies"],
            "passed": quality["passed"],
            "issues": [i["title"] for i in quality["issues"]],
        },
    }
