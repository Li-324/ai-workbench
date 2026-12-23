"""通知模块：卡片构建、签名、重试、企微字节截断、脱敏。"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json

import httpx

from app.services import notifier

FEISHU_URL = "https://open.feishu.cn/open-apis/bot/v2/hook/11111111-2222-3333-4444-555555555555"
WECOM_URL = "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_markdown_for_im():
    md = "## 核心结论\n\n- 营收 **5967.08 万元**\n\n| 业务线 | 营收 |\n| --- | --- |\n| 企业金融 | 1641.80 |\n\n---\n![x](http://a/b.png)"
    out = notifier.markdown_for_im(md)
    assert "**核心结论**" in out
    assert "**业务线 ｜ 营收**" in out
    assert "· 企业金融 ｜ 1641.80" in out
    assert "| --- |" not in out
    assert "![x]" not in out


def test_build_feishu_card_levels():
    card = notifier.build_feishu_card("标题", "## 小标题\n内容", level="critical", footer="footer")
    assert card["header"]["template"] == "red"
    assert card["header"]["title"]["content"] == "标题"
    assert "**小标题**" in card["elements"][0]["text"]["content"]
    assert card["elements"][-1]["tag"] == "note"
    assert notifier.build_feishu_card("t", "m", level="report")["header"]["template"] == "blue"
    assert notifier.build_feishu_card("t", "m", level="resolved")["header"]["template"] == "green"


def test_feishu_sign_matches_doc_algorithm():
    ts, secret = "1700000000", "my-secret"
    expected = base64.b64encode(
        hmac.new(f"{ts}\n{secret}".encode("utf-8"), b"", hashlib.sha256).digest()
    ).decode("utf-8")
    assert notifier.feishu_sign(ts, secret) == expected


def test_send_feishu_success_with_sign():
    captured = {}

    def handler(request: httpx.Request):
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    with _client(handler) as c:
        res = notifier.send_feishu("日报", "## 核心\n内容", level="report", webhook=FEISHU_URL, secret="s3cret", client=c, timestamp=1700000000, sleep=lambda s: None)
    assert res["ok"] is True
    payload = captured["payload"]
    assert payload["msg_type"] == "interactive"
    assert payload["timestamp"] == "1700000000"
    assert payload["sign"] == notifier.feishu_sign("1700000000", "s3cret")
    assert payload["card"]["header"]["template"] == "blue"


def test_send_feishu_business_error_not_retried():
    calls = {"n": 0}

    def handler(request: httpx.Request):
        calls["n"] += 1
        return httpx.Response(200, json={"code": 19021, "msg": "sign match fail"})

    with _client(handler) as c:
        res = notifier.send_feishu("t", "m", webhook=FEISHU_URL, client=c, sleep=lambda s: None)
    assert res["ok"] is False
    assert "19021" in res["detail"]
    assert calls["n"] == 1


def test_send_feishu_retries_on_5xx_then_succeeds():
    calls = {"n": 0}

    def handler(request: httpx.Request):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(502, json={"msg": "bad gateway"})
        return httpx.Response(200, json={"StatusCode": 0, "StatusMessage": "success"})

    with _client(handler) as c:
        res = notifier.send_feishu("t", "m", webhook=FEISHU_URL, client=c, sleep=lambda s: None)
    assert res["ok"] is True
    assert calls["n"] == 2


def test_send_feishu_network_error_exhausts_retries():
    calls = {"n": 0}

    def handler(request: httpx.Request):
        calls["n"] += 1
        raise httpx.ConnectError("boom", request=request)

    with _client(handler) as c:
        res = notifier.send_feishu("t", "m", webhook=FEISHU_URL, client=c, sleep=lambda s: None)
    assert res["ok"] is False
    assert "网络错误" in res["detail"]
    assert calls["n"] == 3


def test_wecom_truncates_to_4096_bytes():
    captured = {}

    def handler(request: httpx.Request):
        captured["payload"] = json.loads(request.content)
        return httpx.Response(200, json={"errcode": 0, "errmsg": "ok"})

    long_md = "## 很长很长\n\n" + ("经营指标持续向好，" * 500)
    with _client(handler) as c:
        res = notifier.send_wecom("日报", long_md, webhook=WECOM_URL, client=c, sleep=lambda s: None)
    assert res["ok"] is True
    content = captured["payload"]["markdown"]["content"]
    assert captured["payload"]["msgtype"] == "markdown"
    assert len(content.encode("utf-8")) <= notifier.WECOM_MD_LIMIT_BYTES
    assert "内容过长已截断" in content


def test_wecom_error_code():
    with _client(lambda req: httpx.Response(200, json={"errcode": 93000, "errmsg": "invalid webhook url"})) as c:
        res = notifier.send_wecom("t", "m", webhook=WECOM_URL, client=c, sleep=lambda s: None)
    assert res["ok"] is False and "93000" in res["detail"]


def test_notify_partial_when_one_channel_unconfigured():
    res = notifier.notify("标题", "正文", channels=["console", "feishu"], sleep=lambda s: None)
    assert res["ok"] is True
    assert res["status"] == "partial"
    assert [r["channel"] for r in res["results"]] == ["console", "feishu"]
    assert res["results"][1]["ok"] is False


def test_truncate_utf8_never_splits_chinese():
    text = "汉" * 100  # 每个汉字 3 字节
    out = notifier.truncate_utf8(text, 100, "…")
    assert len(out.encode("utf-8")) <= 100
    out.encode("utf-8").decode("utf-8")  # 不会抛异常


def test_mask_url_hides_token():
    masked = notifier.mask_url(FEISHU_URL)
    assert "11111111-2222" not in masked
    assert masked.endswith("***")
    assert notifier.mask_url("") == ""
