"""API 集成测试：认证、RBAC、聊天 SSE、知识库、报表、监控告警全流程。"""
from __future__ import annotations

from app.llm.client import LLMError
from app.services import data_pipeline as dp
from conftest import parse_sse


# ------------------------------------------------------------------ 健康检查
def test_health_and_ready(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok" and body["service"] == "insight-workbench-api"
    r = client.get("/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["checks"]["database"]["ok"] is True
    assert body["checks"]["data_dir"]["ok"] is True
    assert body["status"] in ("ready", "degraded")  # 测试进程内没有常驻 worker


# ------------------------------------------------------------------ 认证
def test_login_refresh_logout_flow(client):
    r = client.post("/api/auth/login", json={"username": "analyst", "password": "wrong-password"})
    assert r.status_code == 401
    r = client.post("/api/auth/login", json={"username": "analyst", "password": "Analyst@12345"})
    assert r.status_code == 200
    tok = r.json()
    assert tok["user"]["role"] == "analyst" and tok["token_type"] == "bearer"
    assert tok["access_token"] and tok["refresh_token"]

    me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tok['access_token']}"})
    assert me.status_code == 200 and me.json()["username"] == "analyst"
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer not-a-token"}).status_code == 401

    # 刷新令牌轮换：旧的立即失效
    r2 = client.post("/api/auth/refresh", json={"refresh_token": tok["refresh_token"]})
    assert r2.status_code == 200
    tok2 = r2.json()
    assert tok2["refresh_token"] != tok["refresh_token"]
    assert client.post("/api/auth/refresh", json={"refresh_token": tok["refresh_token"]}).status_code == 401
    # access token 不能当 refresh 用
    assert client.post("/api/auth/refresh", json={"refresh_token": tok2["access_token"]}).status_code == 401
    # 登出吊销
    assert client.post("/api/auth/logout", json={"refresh_token": tok2["refresh_token"]}).status_code == 200
    assert client.post("/api/auth/refresh", json={"refresh_token": tok2["refresh_token"]}).status_code == 401


def test_change_password_validation(client, viewer_headers):
    r = client.post("/api/auth/change-password", json={"old_password": "bad", "new_password": "NewPass123"}, headers=viewer_headers)
    assert r.status_code == 400
    r = client.post("/api/auth/change-password", json={"old_password": "Viewer@12345", "new_password": "short1"}, headers=viewer_headers)
    assert r.status_code == 422
    r = client.post("/api/auth/change-password", json={"old_password": "Viewer@12345", "new_password": "abcdefghij"}, headers=viewer_headers)
    assert r.status_code == 422


# ------------------------------------------------------------------ RBAC
def test_rbac_matrix(client, viewer_headers, analyst_headers, admin_headers):
    assert client.get("/api/reports").status_code == 401
    assert client.get("/api/admin/users", headers=viewer_headers).status_code == 403
    assert client.get("/api/admin/users", headers=analyst_headers).status_code == 403
    r = client.get("/api/admin/users", headers=admin_headers)
    assert r.status_code == 200 and len(r.json()) >= 3

    assert client.post("/api/reports/generate", json={}, headers=viewer_headers).status_code == 403
    files = {"file": ("x.md", b"# T\n\nhello world", "text/markdown")}
    assert client.post("/api/knowledge/documents", files=files, headers=viewer_headers).status_code == 403
    assert client.post("/api/monitor/check", headers=viewer_headers).status_code == 403
    assert client.post("/api/monitor/fetch", headers=viewer_headers).status_code == 403
    assert client.put("/api/admin/settings", json={"demo_fault": "none"}, headers=analyst_headers).status_code == 403

    # viewer 可读
    assert client.get("/api/reports", headers=viewer_headers).status_code == 200
    assert client.get("/api/monitor/status", headers=viewer_headers).status_code == 200
    assert client.get("/api/chat/models", headers=viewer_headers).json()["default"] == "deepseek-flash"


# ------------------------------------------------------------------ 聊天（mock LLM）
def test_chat_stream_with_rag_citations(client, analyst_headers, viewer_headers, monkeypatch):
    import app.routers.chat as chat_mod

    captured = {}

    async def fake_stream(messages, model=None, temperature=0.6):
        captured["messages"] = messages
        yield {"type": "delta", "content": "根据《差旅与费用报销制度》[1]，"}
        yield {"type": "delta", "content": "一线城市普通员工住宿标准为 600 元/晚。"}
        yield {"type": "usage", "prompt_tokens": 321, "completion_tokens": 24, "model": model}

    monkeypatch.setattr(chat_mod, "stream_chat", fake_stream)

    r = client.post("/api/chat/conversations", json={"model": "deepseek-flash"}, headers=analyst_headers)
    assert r.status_code == 201
    conv_id = r.json()["id"]

    r = client.post(
        f"/api/chat/conversations/{conv_id}/messages/stream",
        json={"content": "出差住宿标准是多少？", "rag_enabled": True},
        headers=analyst_headers,
    )
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers.get("x-accel-buffering") == "no"
    events = parse_sse(r.text)
    types = [e["type"] for e in events]
    assert types[0] == "start"
    assert "citations" in types and "delta" in types
    assert types[-1] == "done"

    cites = next(e for e in events if e["type"] == "citations")["citations"]
    assert cites and cites[0]["title"] == "差旅与费用报销制度"
    assert cites[0]["section"] == "住宿标准"
    assert cites[0]["index"] == 1

    # RAG 上下文被注入到最后一条 user 消息，并带引用要求
    llm_msgs = captured["messages"]
    assert "【知识库检索结果】" in llm_msgs[-1]["content"]
    assert "住宿标准" in llm_msgs[-1]["content"]
    assert "[1]" in llm_msgs[0]["content"]

    text = "".join(e["content"] for e in events if e["type"] == "delta")
    assert text.startswith("根据《差旅与费用报销制度》[1]")
    done = events[-1]
    assert done["message_id"] is not None
    assert done["usage"] == {"prompt_tokens": 321, "completion_tokens": 24}
    assert done["title"].startswith("出差住宿标准")

    detail = client.get(f"/api/chat/conversations/{conv_id}", headers=analyst_headers).json()
    assert [m["role"] for m in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["content"] == text
    assert detail["messages"][1]["citations"][0]["document_id"] == cites[0]["document_id"]
    assert detail["messages"][1]["completion_tokens"] == 24

    # 会话隔离：其他用户不可见
    assert client.get(f"/api/chat/conversations/{conv_id}", headers=viewer_headers).status_code == 404
    assert client.delete(f"/api/chat/conversations/{conv_id}", headers=viewer_headers).status_code == 404
    # 不支持的模型
    r = client.post(f"/api/chat/conversations/{conv_id}/messages/stream", json={"content": "hi", "model": "gpt-unknown"}, headers=analyst_headers)
    assert r.status_code == 400
    assert client.delete(f"/api/chat/conversations/{conv_id}", headers=analyst_headers).status_code == 200
    assert client.get(f"/api/chat/conversations/{conv_id}", headers=analyst_headers).status_code == 404


def test_chat_stream_llm_error_emits_error_event(client, viewer_headers, monkeypatch):
    import app.routers.chat as chat_mod

    async def failing_stream(messages, model=None, temperature=0.6):
        if False:  # pragma: no cover - 使其成为异步生成器
            yield {}
        raise LLMError("LLM 请求超时（90s）")

    monkeypatch.setattr(chat_mod, "stream_chat", failing_stream)
    conv_id = client.post("/api/chat/conversations", json={}, headers=viewer_headers).json()["id"]
    r = client.post(f"/api/chat/conversations/{conv_id}/messages/stream", json={"content": "你好", "rag_enabled": False}, headers=viewer_headers)
    events = parse_sse(r.text)
    types = [e["type"] for e in events]
    assert types[0] == "start" and "error" in types and types[-1] == "done"
    err = next(e for e in events if e["type"] == "error")
    assert "超时" in err["message"]
    assert events[-1]["partial"] is True and events[-1]["message_id"] is None
    detail = client.get(f"/api/chat/conversations/{conv_id}", headers=viewer_headers).json()
    assert [m["role"] for m in detail["messages"]] == ["user"]  # 失败时不落空助手消息
    client.delete(f"/api/chat/conversations/{conv_id}", headers=viewer_headers)


# ------------------------------------------------------------------ 知识库
def test_knowledge_upload_search_delete_and_permissions(client, analyst_headers, viewer_headers, admin_headers):
    content = (
        "# 测试报销制度\n\n## 报销时限\n\n员工应在费用发生后 10 个工作日内提交报销申请，逾期需部门负责人签字说明。\n\n"
        "## 备用金\n\n备用金借款上限为 5000 元，借款后 15 日内必须核销。\n"
    ).encode("utf-8")
    r = client.post(
        "/api/knowledge/documents",
        files={"file": ("测试报销制度.md", content, "text/markdown")},
        data={"title": "测试报销制度", "min_role": "viewer"},
        headers=analyst_headers,
    )
    assert r.status_code == 201, r.text
    doc = r.json()
    assert doc["status"] == "ready" and doc["chunk_count"] == 2 and doc["min_role"] == "viewer"
    doc_id = doc["id"]

    # 相同内容去重
    r2 = client.post("/api/knowledge/documents", files={"file": ("copy.md", content, "text/markdown")}, headers=analyst_headers)
    assert r2.status_code == 409

    # 不支持的扩展名 / 空文件
    assert client.post("/api/knowledge/documents", files={"file": ("a.exe", b"MZ", "application/octet-stream")}, headers=analyst_headers).status_code == 400
    assert client.post("/api/knowledge/documents", files={"file": ("empty.txt", b"", "text/plain")}, headers=analyst_headers).status_code == 400

    # viewer 可见可检索
    docs = client.get("/api/knowledge/documents", headers=viewer_headers).json()["documents"]
    assert any(d["id"] == doc_id for d in docs)
    s2 = client.post("/api/knowledge/search", json={"query": "备用金借款上限", "top_k": 2}, headers=viewer_headers).json()
    assert s2["results"] and s2["results"][0]["document_id"] == doc_id and s2["results"][0]["section"] == "备用金"
    s = client.post("/api/knowledge/search", json={"query": "费用发生后几个工作日内提交报销申请", "top_k": 3}, headers=viewer_headers).json()
    assert s["results"] and s["results"][0]["document_id"] == doc_id and s["results"][0]["section"] == "报销时限"

    # 重建索引
    r = client.post(f"/api/knowledge/documents/{doc_id}/reindex", headers=analyst_headers)
    assert r.status_code == 200 and r.json()["chunk_count"] == 2

    # 密级控制：admin 级文档对 analyst / viewer 都不可见（检索与列表）
    secret = "# 机密\n\n## 授信审批\n\n单户授信超过 8000 万元须报董事会审批，未经批准不得对外披露。\n".encode("utf-8")
    r = client.post(
        "/api/knowledge/documents",
        files={"file": ("机密授信制度.md", secret, "text/markdown")},
        data={"title": "机密授信制度", "min_role": "admin"},
        headers=analyst_headers,
    )
    assert r.status_code == 201
    secret_id = r.json()["id"]
    for headers in (viewer_headers, analyst_headers):
        hits = client.post("/api/knowledge/search", json={"query": "授信审批董事会"}, headers=headers).json()["results"]
        assert all(h["document_id"] != secret_id for h in hits)
        assert all(d["id"] != secret_id for d in client.get("/api/knowledge/documents", headers=headers).json()["documents"])
    admin_hits = client.post("/api/knowledge/search", json={"query": "授信审批董事会"}, headers=admin_headers).json()["results"]
    assert admin_hits and admin_hits[0]["document_id"] == secret_id

    # 删除
    assert client.delete(f"/api/knowledge/documents/{doc_id}", headers=analyst_headers).status_code == 200
    assert client.delete(f"/api/knowledge/documents/{secret_id}", headers=analyst_headers).status_code == 200
    assert all(d["id"] not in (doc_id, secret_id) for d in client.get("/api/knowledge/documents", headers=admin_headers).json()["documents"])
    assert client.delete(f"/api/knowledge/documents/{doc_id}", headers=analyst_headers).status_code == 404


# ------------------------------------------------------------------ 报表
def test_report_generation_grounded_success(client, analyst_headers, monkeypatch):
    from app.services import report_service

    today = dp.app_today()
    metrics = dp.compute_metrics(today)
    h = metrics["headline"]
    top_line = metrics["lines"][0]
    good_md = (
        "## 核心结论\n"
        f"- 全业务线营业收入 {h['revenue_wan']} 万元，毛利率 {h['gross_margin_pct']}%。\n"
        "## 分业务表现\n"
        f"- {top_line['name']} 营收 {top_line['revenue_wan']} 万元。\n"
        "## 风险与关注\n- 未发现异常波动。\n"
        "## 建议\n- 持续跟踪不良率变化。"
    )

    def fake_completion(messages, **kwargs):
        assert "metrics JSON" in messages[-1]["content"]
        return {"content": good_md, "model": "deepseek-flash", "prompt_tokens": 520, "completion_tokens": 130, "latency_ms": 900}

    monkeypatch.setattr(report_service, "chat_completion", fake_completion)
    r = client.post("/api/reports/generate", json={}, headers=analyst_headers)
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["status"] == "success" and data["model"] == "deepseek-flash"
    assert data["grounding_detail"]["mode"] == "llm" and data["grounding_detail"]["ratio"] == 0.0
    assert data["grounding_detail"]["total"] >= 3
    assert data["metrics"]["headline"]["revenue_wan"] == h["revenue_wan"]
    assert data["summary_md"] == good_md
    rid = data["id"]

    lst = client.get("/api/reports", headers=analyst_headers).json()["reports"]
    assert any(x["id"] == rid and x["status"] == "success" for x in lst)

    r = client.post(f"/api/reports/{rid}/push", headers=analyst_headers)
    assert r.status_code == 200
    pj = r.json()
    assert pj["push"]["status"] == "sent" and pj["report"]["push_status"] == "sent" and pj["report"]["pushed_at"]
    detail = client.get(f"/api/reports/{rid}", headers=analyst_headers).json()
    assert detail["push_status"] == "sent" and detail["trigger"] == "manual"


def test_report_fallback_on_llm_error(client, analyst_headers, monkeypatch):
    from app.services import report_service

    def boom(*args, **kwargs):
        raise LLMError("LLM 账户余额不足（402）")

    monkeypatch.setattr(report_service, "chat_completion", boom)
    r = client.post("/api/reports/generate", json={}, headers=analyst_headers)
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "fallback" and data["model"] == "template"
    g = data["grounding_detail"]
    assert g["mode"] == "template_fallback" and "402" in g["reason"]
    assert g["ratio"] == 0.0 and g["total"] > 30
    assert "## 核心结论" in data["summary_md"] and "## 分业务表现" in data["summary_md"]


def test_report_rejects_hallucinated_numbers(client, analyst_headers, monkeypatch):
    from app.services import report_service

    hallucination = (
        "## 核心结论\n- 今日营收 88888.88 万元，同比大增 66.6%，预计下季度突破 100000 万元。\n"
        "## 分业务表现\n- 财富管理 12345.6 万元，客户数 7777 户。\n"
        "## 风险与关注\n- 不良率升至 9.9%。\n## 建议\n- 加大投放 50000 万元。"
    )
    monkeypatch.setattr(
        report_service,
        "chat_completion",
        lambda *a, **k: {"content": hallucination, "model": "deepseek-flash", "prompt_tokens": 10, "completion_tokens": 10, "latency_ms": 10},
    )
    r = client.post("/api/reports/generate", json={}, headers=analyst_headers)
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "fallback"
    g = data["grounding_detail"]
    assert g["mode"] == "template_fallback" and "数字校验未通过" in g["reason"]
    rejected = g["rejected_llm_output"]
    assert rejected["ratio"] > 0.2
    assert "88888.88" in rejected["unsupported"]
    assert "ratio == 0.0" and g["ratio"] == 0.0  # 回退后的模板本身完全 grounded


# ------------------------------------------------------------------ 管理员
def test_admin_settings_users_and_notify(client, admin_headers):
    r = client.get("/api/admin/settings", headers=admin_headers)
    assert r.status_code == 200
    j = r.json()
    assert j["demo_fault"] == "none"
    assert j["channels"] == ["console"]
    assert j["llm"]["default_model"] == "deepseek-flash"

    r = client.post("/api/admin/notify/test", json={"channel": "console"}, headers=admin_headers)
    assert r.status_code == 200 and r.json()["status"] == "sent"

    r = client.post(
        "/api/admin/users",
        json={"username": "temp_user1", "password": "Passw0rd!x", "role": "viewer", "display_name": "临时用户"},
        headers=admin_headers,
    )
    assert r.status_code == 201
    uid = r.json()["id"]
    assert client.post(
        "/api/admin/users",
        json={"username": "temp_user1", "password": "Passw0rd!x", "role": "viewer"},
        headers=admin_headers,
    ).status_code == 409
    assert client.patch(f"/api/admin/users/{uid}", json={"role": "analyst"}, headers=admin_headers).json()["role"] == "analyst"
    assert client.patch(f"/api/admin/users/{uid}", json={"is_active": False}, headers=admin_headers).json()["is_active"] is False
    assert client.post("/api/auth/login", json={"username": "temp_user1", "password": "Passw0rd!x"}).status_code == 403
    assert client.patch(f"/api/admin/users/{uid}", json={"password": "NewPassw0rd"}, headers=admin_headers).status_code == 200

    users = client.get("/api/admin/users", headers=admin_headers).json()
    self_id = next(u["id"] for u in users if u["username"] == "admin")
    assert client.patch(f"/api/admin/users/{self_id}", json={"is_active": False}, headers=admin_headers).status_code == 400
    assert client.patch(f"/api/admin/users/{self_id}", json={"role": "viewer"}, headers=admin_headers).status_code == 400

    logs = client.get("/api/admin/audit-logs?limit=100", headers=admin_headers).json()["logs"]
    actions = {l["action"] for l in logs}
    assert {"login", "user_create", "user_update", "notify_test", "settings_update"} & actions
    assert client.get("/api/admin/audit-logs?username=admin&limit=5", headers=admin_headers).status_code == 200


# ------------------------------------------------------------------ 监控告警闭环
def test_monitor_fault_alert_dedupe_and_recovery(client, admin_headers, analyst_headers):
    # ---- 场景 1：数据缺失 ----
    r = client.put("/api/admin/settings", json={"demo_fault": "missing_data"}, headers=admin_headers)
    assert r.json()["demo_fault"] == "missing_data"

    res = client.post("/api/monitor/check", headers=analyst_headers).json()
    assert res["passed"] is False
    assert "data_missing" in {i["key"] for i in res["issues"]}
    alert = next(a for a in res["alerts"] if a["key"] == "quality:data_missing")
    assert alert["notified"] is True and alert["level"] == "critical"

    # 冷却期内再次巡检：不重复推送，只累加 count
    res2 = client.post("/api/monitor/check", headers=analyst_headers).json()
    alert2 = next(a for a in res2["alerts"] if a["key"] == "quality:data_missing")
    assert alert2["notified"] is False and alert2["count"] == 2

    # 故障期间：拉取数据失败、生成报表 409（并继续累加告警，不重复推送）
    assert client.post("/api/monitor/fetch", headers=analyst_headers).status_code == 409
    rg = client.post("/api/reports/generate", json={}, headers=analyst_headers)
    assert rg.status_code == 409
    st = client.get("/api/monitor/status", headers=analyst_headers).json()
    assert any(a["key"] == "quality:data_missing" and a["status"] == "open" for a in st["alerts_open"])
    assert st["quality"]["passed"] is False

    # ---- 恢复 ----
    client.put("/api/admin/settings", json={"demo_fault": "none"}, headers=admin_headers)
    rf = client.post("/api/monitor/fetch", headers=analyst_headers)
    assert rf.status_code == 200 and rf.json()["rows"] == 6
    res = client.post("/api/monitor/check", headers=analyst_headers).json()
    assert res["passed"] is True
    assert "quality:data_missing" in res["resolved"]
    st = client.get("/api/monitor/status", headers=analyst_headers).json()
    assert not any(a["key"] == "quality:data_missing" for a in st["alerts_open"])

    # ---- 场景 2：脏数据（非法值 + 空值 + 异常波动）----
    client.put("/api/admin/settings", json={"demo_fault": "bad_values"}, headers=admin_headers)
    rf = client.post("/api/monitor/fetch", headers=analyst_headers)
    assert rf.status_code == 200 and rf.json()["rows"] == 6
    res = client.post("/api/monitor/check", headers=analyst_headers).json()
    keys = {i["key"] for i in res["issues"]}
    assert res["passed"] is False
    assert {"data_invalid_values", "data_nulls", "data_anomaly"} <= keys
    notified = [a for a in res["alerts"] if a["notified"]]
    assert {a["key"] for a in notified} >= {"quality:data_invalid_values", "quality:data_nulls", "quality:data_anomaly"}

    # 恢复
    client.put("/api/admin/settings", json={"demo_fault": "none"}, headers=admin_headers)
    assert client.post("/api/monitor/fetch", headers=analyst_headers).status_code == 200
    res = client.post("/api/monitor/check", headers=analyst_headers).json()
    assert res["passed"] is True
    assert {"quality:data_invalid_values", "quality:data_nulls", "quality:data_anomaly"} <= set(res["resolved"])
    st = client.get("/api/monitor/status", headers=analyst_headers).json()
    assert st["alerts_open"] == []
    assert st["data"]["today_raw_exists"] is True and st["data"]["demo_fault"] == "none"
    assert len(st["revenue_trend"]) >= 7
    assert st["task_runs"] and any(t["job_name"] == "data_quality" for t in st["task_runs"])
