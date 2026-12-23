"""端到端冒烟脚本（真实 HTTP 调用，不依赖前端）：

用法：
    python backend/scripts/e2e_smoke.py --base-url http://127.0.0.1:8000
    python backend/scripts/e2e_smoke.py --with-report   # 额外触发一次真实 LLM 报表生成（会产生少量 token 费用）

覆盖：健康检查 → 登录 → 模型列表 → RAG 检索 → 流式聊天 → 知识库列表 → 监控状态。
"""
from __future__ import annotations

import argparse
import json
import sys
import time

import httpx


def sse_events(resp: httpx.Response):
    for line in resp.iter_lines():
        if line.startswith("data:"):
            yield json.loads(line[5:].strip())


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--username", default="analyst")
    parser.add_argument("--password", default="Analyst@12345")
    parser.add_argument("--question", default="出差住宿标准是多少？请按职级说明。")
    parser.add_argument("--with-report", action="store_true")
    args = parser.parse_args()
    base = args.base_url.rstrip("/")

    with httpx.Client(timeout=httpx.Timeout(120.0, connect=10.0)) as c:
        health = c.get(f"{base}/health").json()
        print("health:", health["status"], health["version"])

        tok = c.post(f"{base}/api/auth/login", json={"username": args.username, "password": args.password}).json()
        headers = {"Authorization": f"Bearer {tok['access_token']}"}
        print("login:", tok["user"]["username"], tok["user"]["role"])

        models = c.get(f"{base}/api/chat/models", headers=headers).json()
        print("models:", [m["id"] for m in models["models"]], "default:", models["default"])

        conv = c.post(f"{base}/api/chat/conversations", json={"model": models["default"], "rag_enabled": True}, headers=headers).json()
        print("conversation:", conv["id"])

        started = time.perf_counter()
        first_token_at = None
        text_parts: list[str] = []
        citations: list[dict] = []
        usage = {}
        with c.stream(
            "POST",
            f"{base}/api/chat/conversations/{conv['id']}/messages/stream",
            json={"content": args.question, "rag_enabled": True},
            headers=headers,
        ) as resp:
            resp.raise_for_status()
            for ev in sse_events(resp):
                if ev["type"] == "delta":
                    if first_token_at is None:
                        first_token_at = time.perf_counter() - started
                    text_parts.append(ev["content"])
                elif ev["type"] == "citations":
                    citations = ev["citations"]
                elif ev["type"] == "usage":
                    usage = ev
                elif ev["type"] == "error":
                    print("stream error:", ev["message"])
                elif ev["type"] == "done":
                    total = time.perf_counter() - started
                    usage = ev.get("usage") or {}
        print(f"first_token={first_token_at:.2f}s total={total:.2f}s tokens={usage.get('completion_tokens')}")
        print("citations:", [(x["index"], x["title"], x["section"], x["score"]) for x in citations])
        print("--- answer ---")
        print("".join(text_parts))

        docs = c.get(f"{base}/api/knowledge/documents", headers=headers).json()["documents"]
        print("documents:", [(d["title"], d["chunk_count"], d["min_role"]) for d in docs])

        status = c.get(f"{base}/api/monitor/status", headers=headers).json()
        print("monitor: alerts_open=%d demo_fault=%s latest_report=%s" % (len(status["alerts_open"]), status["data"]["demo_fault"], (status["latest_report"] or {}).get("report_date")))

        if args.with_report:
            r = c.post(f"{base}/api/reports/generate", json={}, headers=headers)
            print("report generate:", r.status_code)
            if r.status_code == 200:
                data = r.json()
                g = data["grounding_detail"]
                print(f"report status={data['status']} model={data['model']} latency={data['latency_ms']}ms grounding={g.get('supported')}/{g.get('total')} mode={g.get('mode')}")
                print(data["summary_md"])

        c.delete(f"{base}/api/chat/conversations/{conv['id']}", headers=headers)
    return 0


if __name__ == "__main__":
    sys.exit(main())
