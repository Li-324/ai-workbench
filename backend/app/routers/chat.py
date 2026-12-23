"""多模型聊天：会话管理 + SSE 流式对话（可选 RAG 知识库增强）。"""
from __future__ import annotations

import asyncio
import json
import logging
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import SessionLocal, get_db
from ..llm.client import LLMError, list_models, stream_chat
from ..models import Conversation, Message, User, as_utc, utcnow
from ..rag.service import search_chunks
from ..ratelimit import CHAT_LIMIT, CHAT_WINDOW_SECONDS, limiter
from ..schemas import ChatRequest, ConversationCreate, ConversationUpdate
from ..security import client_ip, get_current_user

logger = logging.getLogger("app.chat")

router = APIRouter(prefix="/api/chat", tags=["chat"])

BASE_SYSTEM_PROMPT = (
    "你是 Insight Workbench 企业智能助手，回答专业、简洁、条理清晰，使用简体中文。"
    "涉及计算时请逐步核对，不确定的信息要明确说明。"
)
RAG_REQUIREMENT = (
    "\n\n回答要求：优先依据提供的【知识库检索结果】回答；引用资料时在相应句子末尾标注来源编号，"
    "例如 [1]；若资料不足以回答，请明确说明“知识库中未找到相关信息”，再视情况给出谨慎的通用建议。"
)


def _sse(obj: dict) -> str:
    return "data: " + json.dumps(obj, ensure_ascii=False) + "\n\n"


def _iso(dt) -> str | None:
    if dt is None:
        return None
    return as_utc(dt).isoformat().replace("+00:00", "Z")


def _make_title(content: str) -> str:
    text = " ".join(content.strip().split())
    return text[:24] + ("…" if len(text) > 24 else "") if text else "新对话"


def _own_conversation(db: Session, user: User, conv_id: int) -> Conversation:
    conv = db.get(Conversation, conv_id)
    if conv is None or conv.user_id != user.id:
        raise HTTPException(404, "对话不存在")
    return conv


def _message_dict(m: Message) -> dict:
    return {
        "id": m.id,
        "role": m.role,
        "content": m.content,
        "citations": m.citations or [],
        "model": m.model,
        "prompt_tokens": m.prompt_tokens,
        "completion_tokens": m.completion_tokens,
        "latency_ms": m.latency_ms,
        "created_at": _iso(m.created_at),
    }


def _conv_summary(conv: Conversation) -> dict:
    return {
        "id": conv.id,
        "title": conv.title,
        "model": conv.model,
        "rag_enabled": conv.rag_enabled,
        "created_at": _iso(conv.created_at),
        "updated_at": _iso(conv.updated_at),
    }


def _resolve_model(model: str | None) -> str:
    settings = get_settings()
    chosen = model or settings.llm_default_model
    if chosen not in settings.model_ids:
        raise HTTPException(400, f"不支持的模型：{chosen}")
    return chosen


@router.get("/models")
def get_models(_user: User = Depends(get_current_user)):
    return list_models()


@router.get("/conversations")
def list_conversations(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    rows = (
        db.query(Conversation)
        .filter(Conversation.user_id == user.id)
        .order_by(Conversation.updated_at.desc(), Conversation.id.desc())
        .limit(100)
        .all()
    )
    return {"conversations": [_conv_summary(c) for c in rows]}


@router.post("/conversations", status_code=201)
def create_conversation(payload: ConversationCreate, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    settings = get_settings()
    model = _resolve_model(payload.model)
    conv = Conversation(
        user_id=user.id,
        title=(payload.title or "新对话").strip()[:200] or "新对话",
        model=model,
        rag_enabled=settings.rag_top_k > 0 if payload.rag_enabled is None else payload.rag_enabled,
    )
    db.add(conv)
    db.commit()
    db.refresh(conv)
    return _conv_summary(conv)


@router.get("/conversations/{conv_id}")
def get_conversation(conv_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    conv = _own_conversation(db, user, conv_id)
    data = _conv_summary(conv)
    data["messages"] = [_message_dict(m) for m in conv.messages]
    return data


@router.patch("/conversations/{conv_id}")
def update_conversation(
    conv_id: int, payload: ConversationUpdate, user: User = Depends(get_current_user), db: Session = Depends(get_db)
):
    conv = _own_conversation(db, user, conv_id)
    if payload.title is not None:
        conv.title = payload.title.strip()[:200] or conv.title
    if payload.model is not None:
        conv.model = _resolve_model(payload.model)
    if payload.rag_enabled is not None:
        conv.rag_enabled = payload.rag_enabled
    conv.updated_at = utcnow()
    db.commit()
    return _conv_summary(conv)


@router.delete("/conversations/{conv_id}")
def delete_conversation(conv_id: int, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    conv = _own_conversation(db, user, conv_id)
    db.delete(conv)
    db.commit()
    return {"ok": True}


def _rag_search(user_role: str, query: str) -> list[dict]:
    settings = get_settings()
    db = SessionLocal()
    try:
        return search_chunks(db, query, user_role, top_k=settings.rag_top_k)
    finally:
        db.close()


def _build_rag_block(hits: list[dict]) -> str:
    parts = ["【知识库检索结果】"]
    for idx, hit in enumerate(hits, 1):
        head = f"[{idx}] 来源：《{hit['title']}》" + (f" · {hit['section']}" if hit.get("section") else "")
        parts.append(head)
        parts.append(hit["content"])
        parts.append("")
    return "\n".join(parts).strip()


async def _event_stream(
    *,
    conv_id: int,
    user_id: int,
    user_role: str,
    username: str,
    content: str,
    model: str,
    rag_enabled: bool,
    ip: str,
):
    settings = get_settings()
    started = time.perf_counter()
    db = SessionLocal()
    conv: Conversation | None = None
    title = ""
    assistant_msg_id: int | None = None
    full_parts: list[str] = []
    citations: list[dict] = []
    usage = {"prompt_tokens": 0, "completion_tokens": 0}
    actual_model = model
    error_msg: str | None = None
    latency_ms = 0
    cancelled = False
    try:
        conv = db.get(Conversation, conv_id)
        if conv is None or conv.user_id != user_id:
            yield _sse({"type": "error", "message": "对话不存在"})
            return

        conv.model = model
        conv.rag_enabled = rag_enabled
        if not conv.title or conv.title == "新对话":
            conv.title = _make_title(content)
        title = conv.title

        user_msg = Message(conversation_id=conv.id, role="user", content=content)
        db.add(user_msg)
        conv.updated_at = utcnow()
        db.commit()
        user_msg_id = user_msg.id

        yield _sse(
            {
                "type": "start",
                "conversation_id": conv.id,
                "user_message_id": user_msg_id,
                "model": model,
                "title": title,
                "rag_enabled": rag_enabled,
            }
        )

        # 1) RAG 检索（线程池中执行，避免阻塞事件循环）
        hits: list[dict] = []
        if rag_enabled:
            try:
                hits = await asyncio.to_thread(_rag_search, user_role, content)
            except Exception as exc:  # 检索失败不阻断对话
                logger.warning("RAG 检索失败，降级为普通对话：%s", exc)
                hits = []
        if hits:
            citations = [
                {
                    "index": idx,
                    "document_id": h["document_id"],
                    "title": h["title"],
                    "section": h["section"],
                    "snippet": h["snippet"],
                    "score": h["score"],
                }
                for idx, h in enumerate(hits, 1)
            ]
            yield _sse({"type": "citations", "citations": citations})

        # 2) 组装上下文
        history_rows = (
            db.query(Message)
            .filter(Message.conversation_id == conv.id, Message.id != user_msg_id)
            .order_by(Message.id.desc())
            .limit(10)
            .all()
        )
        history_rows.reverse()
        llm_messages: list[dict] = [{"role": "system", "content": BASE_SYSTEM_PROMPT + (RAG_REQUIREMENT if hits else "")}]
        for row in history_rows:
            if row.content:
                llm_messages.append({"role": row.role if row.role in ("user", "assistant") else "assistant", "content": row.content})
        if hits:
            llm_messages.append({"role": "user", "content": _build_rag_block(hits) + "\n\n用户问题：" + content})
        else:
            llm_messages.append({"role": "user", "content": content})

        # 3) 流式生成
        try:
            async for ev in stream_chat(llm_messages, model=model, temperature=settings.chat_temperature):
                if ev["type"] == "delta":
                    full_parts.append(ev["content"])
                    yield _sse({"type": "delta", "content": ev["content"]})
                elif ev["type"] == "reasoning":
                    yield _sse({"type": "reasoning", "content": ev["content"]})
                elif ev["type"] == "usage":
                    usage["prompt_tokens"] = ev.get("prompt_tokens", 0)
                    usage["completion_tokens"] = ev.get("completion_tokens", 0)
                    actual_model = ev.get("model") or actual_model
        except LLMError as exc:
            error_msg = str(exc)
        except (asyncio.CancelledError, GeneratorExit):
            cancelled = True
            raise
        except Exception as exc:  # pragma: no cover - 兜底
            logger.exception("聊天流式输出异常：%s", exc)
            error_msg = "服务内部错误，请稍后重试"
    finally:
        latency_ms = int((time.perf_counter() - started) * 1000)
        try:
            if conv is not None and full_parts:
                full_text = "".join(full_parts)
                asst = Message(
                    conversation_id=conv.id,
                    role="assistant",
                    content=full_text,
                    citations=citations or None,
                    model=actual_model,
                    prompt_tokens=usage["prompt_tokens"],
                    completion_tokens=usage["completion_tokens"],
                    latency_ms=latency_ms,
                )
                db.add(asst)
                conv.updated_at = utcnow()
                db.flush()
                assistant_msg_id = asst.id
                audit(
                    db,
                    "chat",
                    username=username,
                    resource=f"conversation:{conv.id}",
                    detail={
                        "model": actual_model,
                        "rag_enabled": rag_enabled,
                        "citations": len(citations),
                        "prompt_tokens": usage["prompt_tokens"],
                        "completion_tokens": usage["completion_tokens"],
                        "latency_ms": latency_ms,
                        "partial": bool(error_msg or cancelled),
                        "error": error_msg,
                    },
                    ip=ip,
                )
                db.commit()
        except Exception:  # pragma: no cover
            db.rollback()
            logger.exception("保存助手消息失败")
        finally:
            db.close()

    if error_msg:
        yield _sse({"type": "error", "message": error_msg})
    yield _sse(
        {
            "type": "done",
            "conversation_id": conv_id,
            "message_id": assistant_msg_id,
            "usage": usage,
            "latency_ms": latency_ms,
            "model": actual_model,
            "title": title,
            "partial": bool(error_msg),
        }
    )


@router.post("/conversations/{conv_id}/messages/stream")
async def stream_message(
    conv_id: int,
    payload: ChatRequest,
    request: Request,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    allowed, retry_after = limiter.allow(f"chat:{user.id}", CHAT_LIMIT, CHAT_WINDOW_SECONDS)
    if not allowed:
        raise HTTPException(429, f"发送过于频繁，请 {retry_after} 秒后再试", headers={"Retry-After": str(retry_after)})
    conv = _own_conversation(db, user, conv_id)
    content = payload.content.strip()
    if not content:
        raise HTTPException(400, "消息内容不能为空")
    model = _resolve_model(payload.model or conv.model)
    rag_enabled = conv.rag_enabled if payload.rag_enabled is None else payload.rag_enabled

    stream = _event_stream(
        conv_id=conv.id,
        user_id=user.id,
        user_role=user.role,
        username=user.username,
        content=content,
        model=model,
        rag_enabled=rag_enabled,
        ip=client_ip(request),
    )
    return StreamingResponse(
        stream,
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
