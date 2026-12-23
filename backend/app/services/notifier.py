"""消息推送：飞书群机器人（互动卡片）/ 企业微信群机器人（Markdown）/ 控制台。

- 统一入口 notify(title, markdown, level=..., kind=...)
- 渠道差异在此消化：飞书卡片(lark_md)、企微 markdown 4096 字节上限
- 网络错误 / 429 / 5xx 指数退避重试；4xx 与业务错误码不重试
- 日志与返回值里对 Webhook 地址脱敏
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import time
from typing import Callable

import httpx

from ..config import get_settings

logger = logging.getLogger("app.notifier")

FEISHU_MSG_LIMIT_BYTES = 28000
WECOM_MD_LIMIT_BYTES = 4096
WECOM_SAFE_LIMIT_BYTES = 3900

_LEVEL_TEMPLATE = {
    "info": "blue",
    "report": "blue",
    "test": "turquoise",
    "warning": "orange",
    "critical": "red",
    "resolved": "green",
}


def mask_url(url: str | None) -> str:
    if not url:
        return ""
    return re.sub(r"(hook/|key=)([A-Za-z0-9_-]{6})[A-Za-z0-9_-]+", r"\1\2***", url)


def truncate_utf8(text: str, max_bytes: int, suffix: str = "") -> str:
    """按 UTF-8 字节数安全截断（不会截断半个汉字）。"""
    raw = text.encode("utf-8")
    if len(raw) <= max_bytes:
        return text
    budget = max(0, max_bytes - len(suffix.encode("utf-8")))
    used = 0
    out_chars: list[str] = []
    for ch in text:
        size = len(ch.encode("utf-8"))
        if used + size > budget:
            break
        out_chars.append(ch)
        used += size
    return "".join(out_chars).rstrip() + suffix


def _is_table_separator(line: str) -> bool:
    stripped = line.strip().strip("|").strip()
    return bool(stripped) and "-" in stripped and all(ch in "-: |" for ch in stripped)


def markdown_for_im(md: str) -> str:
    """把通用 Markdown 转成 IM 卡片可渲染的简化格式：标题→加粗，表格→逐行文本。"""
    lines = (md or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if _is_table_separator(stripped):
            i += 1
            continue
        if stripped.startswith("|") and stripped.endswith("|"):
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            next_is_sep = i + 1 < len(lines) and _is_table_separator(lines[i + 1].strip())
            text = " ｜ ".join(c for c in cells if c != "")
            if next_is_sep:
                out.append(f"**{text}**")
            else:
                out.append(f"· {text}")
            i += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", stripped)
        if m:
            out.append(f"**{m.group(2).strip()}**")
            i += 1
            continue
        if re.match(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$", line):
            i += 1
            continue
        line = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", line)  # 去掉图片
        out.append(line.rstrip())
        i += 1
    text = "\n".join(out)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def feishu_sign(timestamp: str, secret: str) -> str:
    string_to_sign = f"{timestamp}\n{secret}"
    digest = hmac.new(string_to_sign.encode("utf-8"), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def build_feishu_card(title: str, markdown: str, *, level: str = "info", footer: str = "") -> dict:
    body = truncate_utf8(markdown_for_im(markdown), FEISHU_MSG_LIMIT_BYTES, "\n\n…（内容过长已截断）")
    elements: list[dict] = [{"tag": "div", "text": {"tag": "lark_md", "content": body}}]
    if footer:
        elements.append({"tag": "hr"})
        elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": footer[:500]}]})
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": title[:100]},
            "template": _LEVEL_TEMPLATE.get(level, "blue"),
        },
        "elements": elements,
    }


def _post_json(
    url: str,
    payload: dict,
    *,
    client: httpx.Client | None = None,
    attempts: int = 3,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[bool, int, dict | str]:
    """带重试的 JSON POST。返回 (网络/HTTP 层是否成功, 状态码, 响应 JSON 或错误文本)。"""
    owns = client is None
    http = client or httpx.Client(timeout=httpx.Timeout(10.0, connect=5.0))
    last_detail: dict | str = "未知错误"
    last_status = 0
    try:
        for attempt in range(attempts):
            try:
                resp = http.post(url, json=payload)
                last_status = resp.status_code
                try:
                    data = resp.json()
                except ValueError:
                    data = resp.text[:300]
                if resp.status_code == 429 or resp.status_code >= 500:
                    last_detail = data
                    if attempt < attempts - 1:
                        sleep(min(0.6 * (2**attempt), 3.0))
                        continue
                    return False, last_status, last_detail
                return resp.status_code < 400, last_status, data
            except httpx.HTTPError as exc:
                last_detail = f"网络错误：{exc.__class__.__name__}"
                last_status = 0
                if attempt < attempts - 1:
                    sleep(min(0.6 * (2**attempt), 3.0))
                    continue
                return False, 0, last_detail
    finally:
        if owns:
            http.close()
    return False, last_status, last_detail


def send_feishu(
    title: str,
    markdown: str,
    *,
    level: str = "info",
    footer: str = "",
    webhook: str | None = None,
    secret: str | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
    timestamp: int | None = None,
) -> dict:
    settings = get_settings()
    webhook = webhook if webhook is not None else settings.feishu_webhook_url
    if not webhook:
        return {"channel": "feishu", "ok": False, "detail": "未配置 FEISHU_WEBHOOK_URL"}
    secret = settings.feishu_secret if secret is None else secret
    payload: dict = {"msg_type": "interactive", "card": build_feishu_card(title, markdown, level=level, footer=footer)}
    if secret:
        ts = str(timestamp if timestamp is not None else int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = feishu_sign(ts, secret)
    ok_http, status, data = _post_json(webhook, payload, client=client, sleep=sleep)
    if not ok_http:
        detail = data.get("msg") if isinstance(data, dict) else str(data)
        return {"channel": "feishu", "ok": False, "detail": f"HTTP {status}: {detail}"[:300]}
    if isinstance(data, dict):
        code = data.get("code", data.get("StatusCode", 0))
        if code not in (0, None):
            msg = data.get("msg") or data.get("StatusMessage") or "未知业务错误"
            return {"channel": "feishu", "ok": False, "detail": f"飞书返回 code={code}: {msg}"[:300]}
    return {"channel": "feishu", "ok": True, "detail": "ok"}


def build_wecom_markdown(title: str, markdown: str) -> str:
    content = f"**{title}**\n{markdown_for_im(markdown)}"
    return truncate_utf8(content, WECOM_SAFE_LIMIT_BYTES, "\n\n…（内容过长已截断，完整版请登录 AI 工作台查看）")


def send_wecom(
    title: str,
    markdown: str,
    *,
    webhook: str | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    settings = get_settings()
    webhook = webhook if webhook is not None else settings.wecom_webhook_url
    if not webhook:
        return {"channel": "wecom", "ok": False, "detail": "未配置 WECOM_WEBHOOK_URL"}
    payload = {"msgtype": "markdown", "markdown": {"content": build_wecom_markdown(title, markdown)}}
    ok_http, status, data = _post_json(webhook, payload, client=client, sleep=sleep)
    if not ok_http:
        detail = data.get("errmsg") if isinstance(data, dict) else str(data)
        return {"channel": "wecom", "ok": False, "detail": f"HTTP {status}: {detail}"[:300]}
    if isinstance(data, dict) and data.get("errcode", 0) not in (0, None):
        return {"channel": "wecom", "ok": False, "detail": f"企微返回 errcode={data.get('errcode')}: {data.get('errmsg', '')}"[:300]}
    return {"channel": "wecom", "ok": True, "detail": "ok"}


def send_console(title: str, markdown: str, *, level: str = "info") -> dict:
    logger.info("[notify:console][%s] %s\n%s", level, title, markdown[:2000])
    return {"channel": "console", "ok": True, "detail": "ok"}


def notify(
    title: str,
    markdown: str,
    *,
    level: str = "info",
    footer: str = "",
    channels: list[str] | None = None,
    client: httpx.Client | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> dict:
    """向所有已配置渠道推送，返回 {ok, status, results}。

    status: sent（全部成功）| partial（部分成功）| failed（全部失败）
    """
    channel_list = channels if channels is not None else get_settings().channels
    results: list[dict] = []
    for ch in channel_list:
        ch = ch.strip().lower()
        if ch == "feishu":
            results.append(send_feishu(title, markdown, level=level, footer=footer, client=client, sleep=sleep))
        elif ch == "wecom":
            results.append(send_wecom(title, markdown, client=client, sleep=sleep))
        elif ch == "console":
            results.append(send_console(title, markdown, level=level))
        else:
            results.append({"channel": ch, "ok": False, "detail": f"未知通知渠道：{ch}"})
    if not results:
        return {"ok": False, "status": "failed", "results": [], "summary": "未配置任何通知渠道"}
    ok_count = sum(1 for r in results if r["ok"])
    if ok_count == len(results):
        status = "sent"
    elif ok_count > 0:
        status = "partial"
    else:
        status = "failed"
    failed = [f"{r['channel']}: {r['detail']}" for r in results if not r["ok"]]
    return {
        "ok": ok_count > 0,
        "status": status,
        "results": results,
        "summary": "; ".join(failed)[:500] if failed else "ok",
    }


def send_test(channel: str = "all") -> dict:
    settings = get_settings()
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    if channel == "all":
        channels = settings.channels
    else:
        channels = [channel]
    title = "通知通道测试 · Insight Workbench"
    md = (
        "这是一条来自 **Insight Workbench** 的测试消息。\n\n"
        f"- 发送时间：{now}\n"
        "- 如果你看到这条消息，说明机器人 Webhook 配置正确 ✅"
    )
    return notify(title, md, level="test", footer="Insight Workbench · 通知测试", channels=channels)
