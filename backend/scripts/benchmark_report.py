"""效果对比实验：朴素 LLM 直出 vs 预计算+LLM+数字回填校验 vs 确定性模板。

产物：docs/benchmark_results.json，并在控制台打印 Markdown 表格（供博客/README 引用）。

用法：python backend/scripts/benchmark_report.py --trials 3
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from datetime import timedelta
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.config import get_settings  # noqa: E402
from app.llm.client import LLMError, chat_completion  # noqa: E402
from app.services import data_pipeline as dp  # noqa: E402
from app.services.report_service import (  # noqa: E402
    build_report_messages,
    extract_numbers,
    normalize_number,
    render_template_report,
    verify_numbers,
)

NAIVE_SYSTEM = (
    "你是一名企业经营分析师。请根据用户提供的最近 7 天原始业务数据 CSV，自行计算并撰写今日经营简报。"
    "输出简体中文 Markdown，包含：## 核心结论、## 分业务表现（表格）、## 风险与关注、## 建议。全文 450 字以内。"
)


def naive_user_prompt(target_date) -> str:
    frames = []
    for i in range(6, -1, -1):
        d = target_date - timedelta(days=i)
        p = dp.processed_path(d)
        if p.exists():
            frames.append(p.read_text(encoding="utf-8").strip())
    if not frames:
        raise SystemExit("没有可用的最近 7 天数据文件，请先执行 python -m app.seed")
    csv_text = frames[0].splitlines()[0] + "\n" + "\n".join("\n".join(f.splitlines()[1:]) for f in frames)
    return (
        f"今天日期是 {target_date.isoformat()}。字段说明：revenue_wan=营收(万元)，cost_wan=成本(万元)，"
        "gross_profit_wan=毛利(万元)，gross_margin_pct=毛利率(%)，new_customers=新增客户(户)，active_users=活跃用户(户)，"
        "transactions=交易笔数，npl_rate_pct=不良率(%)。\n\n最近 7 天原始数据 CSV：\n"
        + csv_text
    )


def key_metric_hit_rate(text: str, metrics: dict) -> tuple[int, int]:
    """4 个关键口径数字是否出现在正文中（允许四舍五入容差）。"""
    h = metrics["headline"]
    targets = [
        float(h["revenue_wan"]),
        float(h["gross_margin_pct"]),
        float(h["new_customers"]),
        float(h["weighted_npl_pct"]),
    ]
    tokens = []
    for t in extract_numbers(text):
        dec = normalize_number(t)
        if dec is not None:
            tokens.append(float(dec))
    hits = 0
    for target in targets:
        if any(abs(v - target) <= 0.55 for v in tokens):
            hits += 1
    return hits, len(targets)


def is_naive_self_consistent(text: str, metrics: dict, target_date) -> dict:
    g = verify_numbers(text, metrics, target_date)
    hits, total = key_metric_hit_rate(text, metrics)
    g["key_hits"] = hits
    g["key_total"] = total
    return g


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--model", default=None)
    parser.add_argument("--out", default=str(BACKEND_DIR.parent / "docs" / "benchmark_results.json"))
    args = parser.parse_args()

    settings = get_settings()
    model = args.model or settings.llm_default_model
    target_date = dp.app_today()
    metrics = dp.compute_metrics(target_date)

    results: dict = {"date": target_date.isoformat(), "model": model, "trials": args.trials, "methods": {}}

    # ---------------- A. 朴素 LLM 直出 ----------------
    naive_runs = []
    naive_prompt = naive_user_prompt(target_date)
    for i in range(args.trials):
        try:
            res = chat_completion(
                [{"role": "system", "content": NAIVE_SYSTEM}, {"role": "user", "content": naive_prompt}],
                model=model,
                temperature=0.2,
                max_tokens=8000,  # 推理型模型会先消耗大量 reasoning tokens，预算不足会只出推理不出正文
            )
            g = is_naive_self_consistent(res["content"], metrics, target_date)
            naive_runs.append(
                {
                    "latency_ms": res["latency_ms"],
                    "prompt_tokens": res["prompt_tokens"],
                    "completion_tokens": res["completion_tokens"],
                    "reasoning_tokens": res.get("reasoning_tokens", 0),
                    "grounding_total": g["total"],
                    "unsupported_count": g["unsupported_count"],
                    "unsupported_ratio": g["ratio"],
                    "unsupported_examples": g["unsupported"][:8],
                    "key_hits": g["key_hits"],
                    "key_total": g["key_total"],
                    "output": res["content"],
                }
            )
            print(f"[naive] trial {i + 1}: latency={res['latency_ms']}ms unsupported={g['unsupported_count']}/{g['total']} ({g['ratio']:.1%}) key_hits={g['key_hits']}/{g['key_total']}")
        except LLMError as exc:
            print(f"[naive] trial {i + 1} failed: {exc}")

    # ---------------- B. 预计算 + LLM + 回填校验 ----------------
    grounded_runs = []
    messages = build_report_messages(metrics)
    for i in range(args.trials):
        try:
            res = chat_completion(messages, model=model, temperature=settings.report_temperature, max_tokens=3000)
            g = verify_numbers(res["content"], metrics, target_date)
            hits, total = key_metric_hit_rate(res["content"], metrics)
            rejected = g["total"] >= 5 and g["ratio"] > settings.grounding_max_unsupported_ratio
            grounded_runs.append(
                {
                    "latency_ms": res["latency_ms"],
                    "prompt_tokens": res["prompt_tokens"],
                    "completion_tokens": res["completion_tokens"],
                    "reasoning_tokens": res.get("reasoning_tokens", 0),
                    "grounding_total": g["total"],
                    "unsupported_count": g["unsupported_count"],
                    "unsupported_ratio": g["ratio"],
                    "unsupported_examples": g["unsupported"][:8],
                    "key_hits": hits,
                    "key_total": total,
                    "rejected_by_grounding_gate": rejected,
                    "output": res["content"],
                }
            )
            print(f"[grounded] trial {i + 1}: latency={res['latency_ms']}ms unsupported={g['unsupported_count']}/{g['total']} ({g['ratio']:.1%}) key_hits={hits}/{total} rejected={rejected}")
        except LLMError as exc:
            print(f"[grounded] trial {i + 1} failed: {exc}")

    # ---------------- C. 确定性模板 ----------------
    t0 = time.perf_counter()
    template_md = render_template_report(metrics)
    template_ms = int((time.perf_counter() - t0) * 1000)
    tg = verify_numbers(template_md, metrics, target_date)
    th, tt = key_metric_hit_rate(template_md, metrics)
    template_run = {
        "latency_ms": template_ms,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "grounding_total": tg["total"],
        "unsupported_count": tg["unsupported_count"],
        "unsupported_ratio": tg["ratio"],
        "unsupported_examples": [],
        "key_hits": th,
        "key_total": tt,
        "output": template_md,
    }
    print(f"[template] latency={template_ms}ms unsupported={tg['unsupported_count']}/{tg['total']} key_hits={th}/{tt}")

    def summarize(runs: list[dict]) -> dict:
        if not runs:
            return {}
        return {
            "runs": len(runs),
            "latency_ms_avg": round(statistics.mean(r["latency_ms"] for r in runs), 1),
            "latency_ms_min": min(r["latency_ms"] for r in runs),
            "latency_ms_max": max(r["latency_ms"] for r in runs),
            "prompt_tokens_avg": round(statistics.mean(r["prompt_tokens"] for r in runs), 1),
            "completion_tokens_avg": round(statistics.mean(r["completion_tokens"] for r in runs), 1),
            "reasoning_tokens_avg": round(statistics.mean(r.get("reasoning_tokens", 0) for r in runs), 1),
            "grounding_total_avg": round(statistics.mean(r["grounding_total"] for r in runs), 1),
            "unsupported_count_avg": round(statistics.mean(r["unsupported_count"] for r in runs), 2),
            "unsupported_ratio_avg": round(statistics.mean(r["unsupported_ratio"] for r in runs), 4),
            "unsupported_ratio_max": round(max(r["unsupported_ratio"] for r in runs), 4),
            "key_hits_avg": round(statistics.mean(r["key_hits"] for r in runs), 2),
            "key_total": runs[0]["key_total"],
            "rejected_runs": sum(1 for r in runs if r.get("rejected_by_grounding_gate")),
        }

    results["methods"] = {
        "naive_llm": {"label": "朴素 LLM 直出（原始 CSV→自行计算→总结）", "summary": summarize(naive_runs), "runs": naive_runs},
        "grounded_llm": {"label": "预计算 + LLM 解读 + 数字回填校验", "summary": summarize(grounded_runs), "runs": grounded_runs},
        "template": {"label": "确定性模板（兜底）", "summary": summarize([template_run]), "runs": [template_run]},
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n结果已写入 {out_path}")

    print("\n| 方案 | 平均耗时 | 平均 tokens(入/出, 其中推理) | 无法核验数字占比(均值/最大) | 关键指标命中 | 被校验门拦截 |")
    print("| --- | --- | --- | --- | --- | --- |")
    for key, label in (("naive_llm", "朴素 LLM 直出"), ("grounded_llm", "预计算+LLM+回填校验"), ("template", "确定性模板")):
        s = results["methods"][key]["summary"]
        if not s:
            continue
        print(
            f"| {label} | {s['latency_ms_avg']} ms | {s['prompt_tokens_avg']:.0f} / {s['completion_tokens_avg']:.0f}（推理 {s['reasoning_tokens_avg']:.0f}） | "
            f"{s['unsupported_ratio_avg']:.1%} / {s['unsupported_ratio_max']:.1%} | {s['key_hits_avg']:.1f}/{s['key_total']} | "
            f"{s['rejected_runs']}/{s['runs']} |"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
