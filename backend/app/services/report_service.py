"""日报生成与推送。

核心设计——防止大模型"数字幻觉"：
1. 所有指标由 pandas 预计算（compute_metrics），LLM 只做解读；
2. 生成后做"数字回填校验"：抽取正文中每个数字，核对是否来自指标 JSON（允许四舍五入误差）；
3. 未支持数字占比超阈值 / LLM 调用失败 → 自动回退到确定性模板报表，保证日报永不空缺。
"""
from __future__ import annotations

import json
import logging
import re
import time
from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy.orm import Session

from ..config import get_settings
from ..llm.client import LLMError, chat_completion
from ..models import Report, utcnow
from ..utils import iso_utc
from . import notifier
from .data_pipeline import NoDataError, app_today, compute_metrics

logger = logging.getLogger("app.report")

SYSTEM_PROMPT = (
    "你是一名严谨的企业经营分析师。必须遵守以下规则：\n"
    "1. 只能使用用户提供的 metrics JSON 中的数字，所有数字必须原样引用自 JSON（允许四舍五入），"
    "禁止自行计算、推算或编造任何新数字；\n"
    "2. 若某项数据为 null 或缺失，请直接写“数据未提供”，不要猜测；\n"
    "3. 输出简体中文 Markdown，结构固定为四个二级标题：\n"
    "## 核心结论（2-3 条短句）\n## 分业务表现（不超过 6 行的表格）\n## 风险与关注\n## 建议（2 条）\n"
    "4. 全文 450 字以内，不要客套话，不要输出与数据无关的数字。"
)

_LIST_MARKER_RE = re.compile(r"(?m)^\s*(?:#{1,6}\s*)?\d{1,2}[.、)]\s+")
_NUMBER_RE = re.compile(r"\d+(?:,\d{3})*(?:\.\d+)?")
_STRUCTURAL_NUMBERS = {"6", "7", "30"}  # 业务线条数 / 近7日 / 近30日 等结构性常量


# --------------------------------------------------------------------------- #
# 数字回填校验
# --------------------------------------------------------------------------- #
def extract_numbers(text: str) -> list[str]:
    """抽取 Markdown 正文中的数字 token（先剔除有序列表序号）。"""
    cleaned = _LIST_MARKER_RE.sub("", text or "")
    return _NUMBER_RE.findall(cleaned)


def normalize_number(token: str) -> Decimal | None:
    try:
        return Decimal(token.replace(",", ""))
    except (InvalidOperation, AttributeError):
        return None


def _collect_numeric_values(obj, out: list[float]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float)):
        out.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_numeric_values(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_numeric_values(v, out)


def _collect_strings(obj, out: list[str]) -> None:
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_strings(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_strings(v, out)


_DATE_IN_TEXT_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")


def build_allowed_values(metrics: dict, target_date: date) -> list[float]:
    """允许出现的数值集合：指标 JSON 中所有数字（含四舍五入变体）+ 日期数字 + 结构性常量。"""
    raw: list[float] = []
    _collect_numeric_values(metrics, raw)
    allowed: set[float] = set()
    for v in raw:
        a = abs(v)
        allowed.add(round(a, 2))
        allowed.add(round(a, 1))
        allowed.add(float(round(a)))
        allowed.add(a)
    for token in (str(target_date.year), str(target_date.month), str(target_date.day),
                  f"{target_date.month:02d}", f"{target_date.day:02d}"):
        allowed.add(float(int(token)))
    # 指标中出现的日期字符串（如 trend_7d 的 "2026-12-19"）：年/月/日 均可被正文引用
    strings: list[str] = []
    _collect_strings(metrics, strings)
    for s in strings:
        for m in _DATE_IN_TEXT_RE.finditer(s):
            for part in m.groups():
                allowed.add(float(int(part)))
    for s in _STRUCTURAL_NUMBERS:
        allowed.add(float(s))
    return sorted(allowed)


def _is_supported(value: float, allowed: list[float]) -> bool:
    import bisect

    # allowed 已排序：只在附近窗口内做比较。绝对容差 0.55 覆盖“四舍五入到整数/一位小数”的误差；
    # 不使用百分比容差，否则大数（如 99952 名活跃用户）会放过近似编造的 99999。
    pos = bisect.bisect_left(allowed, value)
    for idx in range(max(0, pos - 3), min(len(allowed), pos + 4)):
        a = allowed[idx]
        if abs(value - a) <= 0.55:
            return True
    return False


def verify_numbers(text: str, metrics: dict, target_date: date) -> dict:
    tokens = extract_numbers(text)
    allowed = build_allowed_values(metrics, target_date)
    unsupported: list[str] = []
    supported = 0
    for token in tokens:
        dec = normalize_number(token)
        if dec is None:
            continue
        if _is_supported(float(dec), allowed):
            supported += 1
        else:
            unsupported.append(token)
    total = len(tokens)
    return {
        "total": total,
        "supported": supported,
        "unsupported": unsupported[:20],
        "unsupported_count": len(unsupported),
        "ratio": round(len(unsupported) / total, 4) if total else 0.0,
        "tolerance": "绝对容差 ±0.55（覆盖四舍五入到整数/一位小数的误差）",
    }


# --------------------------------------------------------------------------- #
# 确定性模板（LLM 不可用 / 校验不通过时的兜底）
# --------------------------------------------------------------------------- #
def _fmt_num(v, nd: int = 2, dash: str = "数据未提供") -> str:
    if v is None:
        return dash
    return f"{float(v):.{nd}f}"


def _fmt_pct(v, nd: int = 1, signed: bool = True) -> str:
    if v is None:
        return "数据未提供"
    return f"{float(v):+.{nd}f}%" if signed else f"{float(v):.{nd}f}%"


def render_template_report(metrics: dict, title: str = "") -> str:
    h = metrics["headline"]
    dod = metrics["dod_pct"]
    wow = metrics["wow_pct"]
    lines = metrics["lines"]
    dq = metrics["data_quality"]

    out: list[str] = []
    out.append("## 核心结论")
    out.append(
        f"- {metrics['date']}（{metrics['weekday']}）全业务线实现营业收入 **{_fmt_num(h['revenue_wan'])} 万元**，"
        f"环比 {_fmt_pct(dod.get('revenue_wan'))}，较近30日均值 {_fmt_pct(metrics.get('revenue_vs_30d_avg_pct'))}，"
        f"周同比 {_fmt_pct(wow.get('revenue_wan'))}。"
    )
    out.append(
        f"- 毛利 **{_fmt_num(h['gross_profit_wan'])} 万元**，毛利率 {_fmt_num(h['gross_margin_pct'], 1)}%；"
        f"新增客户 {h['new_customers']} 户（环比 {_fmt_pct(dod.get('new_customers'))}），加权不良率 {_fmt_num(h['weighted_npl_pct'])}%。"
    )
    if dq["passed"]:
        out.append(f"- 数据质量：{dq['actual_rows']} 条业务线数据完整，校验通过。")
    else:
        out.append(f"- 数据质量：**校验未通过**（{'；'.join(dq['issues'])}），以下指标仅供参考。")
    out.append("")
    out.append("## 分业务表现")
    out.append("| 业务线 | 营收(万元) | 占比 | 环比 | 毛利率 | 新增客户 | 不良率 |")
    out.append("| --- | --- | --- | --- | --- | --- | --- |")
    for line in lines:
        out.append(
            f"| {line['name']} | {_fmt_num(line['revenue_wan'])} | {_fmt_pct(line['share_pct'], 1, signed=False)} | "
            f"{_fmt_pct(line['dod_pct'])} | {_fmt_pct(line['gross_margin_pct'], 1, signed=False)} | "
            f"{line['new_customers'] if line['new_customers'] is not None else '数据未提供'} | "
            f"{_fmt_pct(line['npl_rate_pct'], 2, signed=False)} |"
        )
    out.append("")
    out.append("## 风险与关注")
    risks: list[str] = []
    for anomaly in metrics.get("anomalies", []):
        risks.append(f"- 异常波动：{anomaly}")
    for line in lines:
        if line["npl_rate_pct"] is not None and line["npl_rate_pct"] > 1.2:
            risks.append(f"- {line['name']} 不良率 {_fmt_num(line['npl_rate_pct'])}%，高于 1.2% 关注线，需持续跟踪资产质量。")
        if line["dod_pct"] is not None and line["dod_pct"] <= -8:
            risks.append(f"- {line['name']} 营收环比 {_fmt_pct(line['dod_pct'])}，降幅较大，建议排查原因。")
    if not dq["passed"]:
        risks.append(f"- 数据质量问题：{'；'.join(dq['issues'])}。")
    if not risks:
        risks.append("- 各业务线营收均处于近30日正常波动区间，未发现异常；整体不良率保持稳定。")
    out.extend(risks)
    out.append("")
    out.append("## 建议")
    suggestions: list[str] = []
    if not dq["passed"]:
        suggestions.append("- 优先联系数据源方修复数据质量问题，在数据校验通过前谨慎对外引用本期指标。")
    gainer = metrics.get("top_gainer")
    loser = metrics.get("top_loser")
    if gainer and gainer["dod_pct"] is not None and gainer["dod_pct"] > 0:
        suggestions.append(f"- 复盘 {gainer['name']} 的增长动因（营收环比 {_fmt_pct(gainer['dod_pct'])}），评估可复制经验。")
    if loser and loser["dod_pct"] is not None and loser["dod_pct"] < 0:
        suggestions.append(f"- 关注 {loser['name']} 营收环比 {_fmt_pct(loser['dod_pct'])} 的拖累因素，制定针对性改善措施。")
    if len(suggestions) < 2:
        suggestions.append(
            f"- 围绕毛利率 {_fmt_num(h['gross_margin_pct'], 1)}% 与加权不良率 {_fmt_num(h['weighted_npl_pct'])}% 持续做结构优化，平衡规模与质量。"
        )
    out.extend(suggestions[:3])
    return "\n".join(out).strip()


# --------------------------------------------------------------------------- #
# LLM 生成
# --------------------------------------------------------------------------- #
def build_report_messages(metrics: dict) -> list[dict]:
    user = (
        f"数据日期：{metrics['date']}（{metrics['weekday']}）\n"
        "metrics JSON：\n"
        + json.dumps(metrics, ensure_ascii=False, separators=(",", ":"))
    )
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user},
    ]


def _strip_code_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.split("\n")
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        return "\n".join(lines).strip()
    return stripped


def generate_report(
    db: Session,
    target_date: date | None = None,
    *,
    trigger: str = "manual",
    model: str | None = None,
    report_date: date | None = None,  # 兼容别名
) -> Report:
    """生成（或覆盖）某日日报并落库 + 落盘。数据缺失时抛 NoDataError。"""
    settings = get_settings()
    target = target_date or report_date or app_today()
    if model and model not in settings.model_ids:
        model = None
    model = model or settings.llm_default_model

    metrics = compute_metrics(target)  # NoDataError → 调用方处理
    title = f"每日经营简报 · {target.isoformat()} {metrics['weekday']}"

    started = time.perf_counter()
    status = "success"
    content = ""
    grounding: dict = {}
    llm_meta = {"model": None, "prompt_tokens": 0, "completion_tokens": 0}

    try:
        res = chat_completion(
            build_report_messages(metrics),
            model=model,
            temperature=settings.report_temperature,
            max_tokens=3000,
        )
        content = _strip_code_fence(res["content"])
        llm_meta = {"model": res["model"], "prompt_tokens": res["prompt_tokens"], "completion_tokens": res["completion_tokens"]}
        grounding = verify_numbers(content, metrics, target)
        grounding["mode"] = "llm"
        if grounding["total"] >= 5 and grounding["ratio"] > settings.grounding_max_unsupported_ratio:
            rejected = dict(grounding)
            raise LLMError(
                f"LLM 输出数字校验未通过：{grounding['supported']}/{grounding['total']} 命中，"
                f"未支持数字 {grounding['unsupported'][:6]}"
            )
    except LLMError as exc:
        status = "fallback"
        rejected_info = {k: grounding.get(k) for k in ("total", "supported", "ratio", "unsupported")} if grounding else None
        content = render_template_report(metrics, title)
        grounding = verify_numbers(content, metrics, target)
        grounding["mode"] = "template_fallback"
        grounding["reason"] = str(exc)[:300]
        if rejected_info:
            grounding["rejected_llm_output"] = rejected_info
        logger.warning("报表 LLM 生成失败，已回退模板：%s", str(exc)[:200])

    latency_ms = int((time.perf_counter() - started) * 1000)
    grounding["latency_ms"] = latency_ms

    report = db.query(Report).filter(Report.report_date == target).one_or_none()
    if report is None:
        report = Report(report_date=target)
        db.add(report)
    report.title = title
    report.status = status
    report.summary_md = content
    report.metrics_json = metrics
    report.grounding_json = grounding
    report.model = llm_meta["model"] if status == "success" else "template"
    report.latency_ms = latency_ms
    report.prompt_tokens = llm_meta["prompt_tokens"]
    report.completion_tokens = llm_meta["completion_tokens"]
    report.trigger = trigger
    report.updated_at = utcnow()

    reports_dir = settings.subdir("reports")
    (reports_dir / f"report_{target.isoformat()}.md").write_text(f"# {title}\n\n{content}\n", encoding="utf-8")
    db.flush()
    return report


# --------------------------------------------------------------------------- #
# 推送
# --------------------------------------------------------------------------- #
def push_report(db: Session, report: Report, *, trigger: str = "manual", channels: list[str] | None = None) -> dict:
    g = report.grounding_json or {}
    check = f"数字校验 {g.get('supported', '-')}/{g.get('total', '-')}"
    if report.status == "fallback":
        check += "（模板回退）"
    footer = f"数据日期 {report.report_date.isoformat()} · 模型 {report.model or '-'} · {check} · Insight Workbench"
    res = notifier.notify(report.title, report.summary_md, level="report", footer=footer, channels=channels)
    report.pushed_at = utcnow()
    report.push_status = res["status"]
    report.push_error = None if res["status"] == "sent" else res["summary"]
    db.flush()
    logger.info("报表推送 report_id=%s trigger=%s status=%s summary=%s", report.id, trigger, res["status"], res["summary"])
    return res


def report_to_summary(report: Report) -> dict:
    g = report.grounding_json or {}
    return {
        "id": report.id,
        "report_date": report.report_date.isoformat(),
        "title": report.title,
        "status": report.status,
        "model": report.model,
        "latency_ms": report.latency_ms,
        "grounding": {
            "mode": g.get("mode"),
            "supported": g.get("supported"),
            "total": g.get("total"),
            "ratio": g.get("ratio"),
            "reason": g.get("reason"),
        },
        "pushed_at": iso_utc(report.pushed_at),
        "push_status": report.push_status,
        "created_at": iso_utc(report.created_at),
        "updated_at": iso_utc(report.updated_at),
    }


def report_to_detail(report: Report) -> dict:
    data = report_to_summary(report)
    data.update(
        {
            "summary_md": report.summary_md,
            "metrics": report.metrics_json,
            "grounding_detail": report.grounding_json,
            "prompt_tokens": report.prompt_tokens,
            "completion_tokens": report.completion_tokens,
            "trigger": report.trigger,
            "push_error": report.push_error,
        }
    )
    return data
