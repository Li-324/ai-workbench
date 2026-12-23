"""RAG 核心：切块、入库、带权限过滤的向量检索。"""
from __future__ import annotations

import re
from typing import Iterable

from sqlalchemy import delete
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import ROLE_RANK, Document, DocumentChunk, utcnow
from .embeddings import cosine_similarity, embed_texts

_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*\S)\s*$")
_BLANK_LINE_RE = re.compile(r"\n\s*\n+")
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？!?；;…])|(?<=\n)")


def _split_long(text: str, max_chars: int) -> list[str]:
    """把超长文本按句子边界切成 <= max_chars 的片段；单句超长则硬切。"""
    if len(text) <= max_chars:
        return [text]
    sentences = [s for s in _SENTENCE_SPLIT_RE.split(text) if s]
    pieces: list[str] = []
    buf = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if buf:
                pieces.append(buf)
                buf = ""
            for i in range(0, len(sentence), max_chars):
                pieces.append(sentence[i : i + max_chars])
            continue
        if len(buf) + len(sentence) > max_chars:
            if buf:
                pieces.append(buf)
            buf = sentence
        else:
            buf += sentence
    if buf:
        pieces.append(buf)
    return pieces


def chunk_text(text: str, max_chars: int | None = None, overlap: int | None = None) -> list[dict]:
    """按标题/段落/句子切块，块间保留少量重叠。返回 [{"section", "content"}]。"""
    settings = get_settings()
    max_chars = max_chars or settings.rag_chunk_chars
    overlap = overlap if overlap is not None else settings.rag_chunk_overlap
    overlap = max(0, min(overlap, max_chars // 2))

    cleaned = (text or "").replace("\r\n", "\n").replace("\r", "\n").replace("　", " ")
    cleaned = "\n".join(line.rstrip() for line in cleaned.split("\n")).strip()
    if not cleaned:
        return []

    # 1) 解析标题，按段落归组
    blocks: list[tuple[str, str]] = []
    section = ""
    for block in _BLANK_LINE_RE.split(cleaned):
        body_lines: list[str] = []
        for line in block.split("\n"):
            m = _HEADING_RE.match(line.strip())
            if m:
                section = m.group(2).strip()[:80]
                continue
            body_lines.append(line)
        body = "\n".join(body_lines).strip()
        if body:
            blocks.append((section, body))

    # 2) 相同章节的连续段落归为一组；不跨章节合并，保证块内语义完整、section 准确
    grouped: list[tuple[str, list[str]]] = []
    for sec, body in blocks:
        if grouped and grouped[-1][0] == sec:
            grouped[-1][1].append(body)
        else:
            grouped.append((sec, [body]))

    # 3) 组内切分/合并：每个片段不超过 (max_chars - overlap - 1)，
    #    保证新块 = 上一块尾部 overlap 字 + 片段 时长度仍不超过 max_chars。
    piece_limit = max(1, max_chars - overlap - 1)
    chunks: list[dict] = []
    for sec, bodies in grouped:
        pieces: list[str] = []
        for body in bodies:
            pieces.extend(_split_long(body, piece_limit))
        buf = ""
        for piece in pieces:
            piece = piece.strip()
            if not piece:
                continue
            if not buf:
                buf = piece
                continue
            if len(buf) + 1 + len(piece) <= max_chars:
                buf += "\n" + piece
            else:
                chunks.append({"section": sec, "content": buf})
                tail = buf[-overlap:].lstrip() if overlap else ""
                buf = (tail + "\n" + piece) if tail else piece
        if buf:
            chunks.append({"section": sec, "content": buf})
    return chunks


def ingest_document(db: Session, doc: Document, text: str) -> int:
    """切块 + 向量化 + 写入。会先清空该文档旧的分块。"""
    settings = get_settings()
    chunks = chunk_text(text, settings.rag_chunk_chars, settings.rag_chunk_overlap)
    db.execute(delete(DocumentChunk).where(DocumentChunk.document_id == doc.id))
    db.flush()
    if not chunks:
        doc.chunk_count = 0
        doc.status = "ready"
        doc.error = None
        doc.updated_at = utcnow()
        db.flush()
        return 0
    # 向量化时带上章节标题：短查询命中标题词也能获得较高相似度
    embed_inputs = [(f"{c['section']}\n{c['content']}" if c["section"] else c["content"]) for c in chunks]
    vectors = embed_texts(embed_inputs)
    for idx, (chunk, vector) in enumerate(zip(chunks, vectors)):
        db.add(
            DocumentChunk(
                document_id=doc.id,
                chunk_index=idx,
                section=chunk["section"][:200],
                content=chunk["content"],
                embedding=vector,
            )
        )
    doc.chunk_count = len(chunks)
    doc.status = "ready"
    doc.error = None
    doc.updated_at = utcnow()
    db.flush()
    return len(chunks)


def allowed_min_roles(user_role: str) -> list[str]:
    """返回该角色可见的文档密级列表（viewer/analyst/admin）。"""
    rank = ROLE_RANK.get(user_role, 0)
    return [r for r, v in ROLE_RANK.items() if v <= rank]


def _row_to_result(chunk: DocumentChunk, doc: Document, score: float) -> dict:
    snippet = chunk.content.replace("\n", " ")
    return {
        "document_id": doc.id,
        "title": doc.title,
        "chunk_index": chunk.chunk_index,
        "section": chunk.section,
        "content": chunk.content,
        "snippet": snippet[:180],
        "score": round(float(score), 4),
    }


def search_chunks(
    db: Session,
    query: str,
    user_role: str,
    top_k: int | None = None,
    min_score: float | None = None,
    allowed_roles: Iterable[str] | None = None,
) -> list[dict]:
    """向量检索 + 文档密级过滤。PostgreSQL 走 pgvector，SQLite 在 Python 侧计算余弦。"""
    settings = get_settings()
    top_k = top_k or settings.rag_top_k
    min_score = settings.rag_min_score if min_score is None else min_score
    roles = list(allowed_roles) if allowed_roles is not None else allowed_min_roles(user_role)
    if not query.strip() or not roles:
        return []

    query_vec = embed_texts([query])[0]
    base = (
        db.query(DocumentChunk, Document)
        .join(Document, Document.id == DocumentChunk.document_id)
        .filter(Document.status == "ready", Document.min_role.in_(roles), DocumentChunk.embedding.isnot(None))
    )

    if db.bind is not None and db.bind.dialect.name == "postgresql":
        distance = DocumentChunk.embedding.cosine_distance(query_vec)
        rows = (
            db.query(DocumentChunk, Document)
            .join(Document, Document.id == DocumentChunk.document_id)
            .filter(
                Document.status == "ready",
                Document.min_role.in_(roles),
                DocumentChunk.embedding.isnot(None),
                distance <= 1.0 - min_score,
            )
            .order_by(distance)
            .limit(top_k)
            .all()
        )
        results = []
        for chunk, doc in rows:
            # SQL 已完成过滤与排序；相似度分数在 Python 侧复算，保证与 SQLite 路径口径一致
            score = cosine_similarity(query_vec, chunk.embedding)
            results.append(_row_to_result(chunk, doc, score))
        return results

    scored: list[tuple[float, DocumentChunk, Document]] = []
    for chunk, doc in base.all():
        score = cosine_similarity(query_vec, chunk.embedding)
        if score >= min_score:
            scored.append((score, chunk, doc))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [_row_to_result(c, d, s) for s, c, d in scored[:top_k]]
