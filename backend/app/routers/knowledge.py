"""知识库：文档上传/解析/切块/向量化，删除、重建索引、检索测试。"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from sqlalchemy.orm import Session

from ..audit import audit
from ..config import get_settings
from ..db import get_db
from ..models import ROLES, Document, User, utcnow
from ..rag.embeddings import EmbeddingError
from ..rag.parser import ALLOWED_EXTENSIONS, ParseError, extract_text
from ..rag.service import allowed_min_roles, ingest_document, search_chunks
from ..schemas import DocSearchRequest
from ..security import client_ip, get_current_user, require_min_role
from ..utils import iso_utc

logger = logging.getLogger("app.knowledge")

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])

analyst_only = require_min_role("analyst")


def _doc_dict(doc: Document, uploader: str | None = None) -> dict:
    return {
        "id": doc.id,
        "title": doc.title,
        "filename": doc.filename,
        "content_type": doc.content_type,
        "size_bytes": doc.size_bytes,
        "status": doc.status,
        "error": doc.error,
        "chunk_count": doc.chunk_count,
        "min_role": doc.min_role,
        "uploaded_by": uploader,
        "created_at": iso_utc(doc.created_at),
        "updated_at": iso_utc(doc.updated_at),
    }


def _uploader_names(db: Session, docs: list[Document]) -> dict[int, str]:
    ids = {d.uploaded_by for d in docs if d.uploaded_by}
    if not ids:
        return {}
    return {u.id: (u.display_name or u.username) for u in db.query(User).filter(User.id.in_(ids)).all()}


@router.get("/documents")
def list_documents(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    allowed = allowed_min_roles(user.role)
    docs = (
        db.query(Document)
        .filter(Document.min_role.in_(allowed))
        .order_by(Document.id.desc())
        .limit(200)
        .all()
    )
    names = _uploader_names(db, docs)
    return {
        "documents": [_doc_dict(d, names.get(d.uploaded_by)) for d in docs],
        "visible_roles": allowed,
        "upload_extensions": sorted(ALLOWED_EXTENSIONS),
    }


@router.post("/documents", status_code=201)
def upload_document(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(default=""),
    min_role: str = Form(default="viewer"),
    user: User = Depends(analyst_only),
    db: Session = Depends(get_db),
):
    settings = get_settings()
    if min_role not in ROLES:
        raise HTTPException(400, f"min_role 必须是 {', '.join(ROLES)} 之一")
    filename = (file.filename or "document.txt").strip()
    ext = Path(filename).suffix.lower()
    if ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"不支持的文件类型：{ext or '未知'}（支持 {', '.join(sorted(ALLOWED_EXTENSIONS))}）")
    max_bytes = settings.max_upload_mb * 1024 * 1024
    data = file.file.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise HTTPException(413, f"文件过大，最大支持 {settings.max_upload_mb} MB")
    if not data:
        raise HTTPException(400, "文件内容为空")

    sha = hashlib.sha256(data).hexdigest()
    existing = db.query(Document).filter(Document.sha256 == sha, Document.status == "ready").first()
    if existing is not None:
        raise HTTPException(409, f"相同内容的文档已存在：《{existing.title}》（#{existing.id}）")

    stored_name = f"{uuid4().hex}{ext}"
    stored_path = settings.subdir("uploads") / stored_name
    stored_path.write_bytes(data)

    doc = Document(
        title=(title.strip() or Path(filename).stem)[:200],
        filename=filename[:255],
        stored_path=str(stored_path),
        content_type=file.content_type or "",
        size_bytes=len(data),
        sha256=sha,
        status="processing",
        min_role=min_role,
        uploaded_by=user.id,
    )
    db.add(doc)
    db.flush()

    try:
        text = extract_text(filename, data)
        if not text.strip():
            raise ParseError("未提取到有效文本")
        ingest_document(db, doc, text)
        audit(db, "doc_upload", user=user, resource=f"document:{doc.id}", detail={"title": doc.title, "chunks": doc.chunk_count, "min_role": min_role, "size": len(data)}, ip=client_ip(request))
    except (ParseError, EmbeddingError) as exc:
        doc.status = "failed"
        doc.error = str(exc)[:300]
        audit(db, "doc_upload_failed", user=user, resource=f"document:{doc.id}", detail={"title": doc.title, "error": doc.error}, ip=client_ip(request))
    db.commit()
    db.refresh(doc)
    return _doc_dict(doc, user.display_name or user.username)


@router.delete("/documents/{doc_id}")
def delete_document(
    doc_id: int,
    request: Request,
    user: User = Depends(analyst_only),
    db: Session = Depends(get_db),
):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404, "文档不存在")
    stored = Path(doc.stored_path) if doc.stored_path else None
    title = doc.title
    db.delete(doc)
    audit(db, "doc_delete", user=user, resource=f"document:{doc_id}", detail={"title": title}, ip=client_ip(request))
    db.commit()
    if stored is not None and stored.is_file():
        try:
            stored.unlink()
        except OSError:  # pragma: no cover
            logger.warning("删除源文件失败：%s", stored)
    return {"ok": True}


@router.post("/documents/{doc_id}/reindex")
def reindex_document(
    doc_id: int,
    request: Request,
    user: User = Depends(analyst_only),
    db: Session = Depends(get_db),
):
    doc = db.get(Document, doc_id)
    if doc is None:
        raise HTTPException(404, "文档不存在")
    stored = Path(doc.stored_path) if doc.stored_path else None
    if stored is None or not stored.is_file():
        raise HTTPException(409, "源文件已丢失，无法重建索引，请删除后重新上传")
    try:
        data = stored.read_bytes()
        text = extract_text(doc.filename, data)
        if not text.strip():
            raise ParseError("未提取到有效文本")
        ingest_document(db, doc, text)
        audit(db, "doc_reindex", user=user, resource=f"document:{doc.id}", detail={"title": doc.title, "chunks": doc.chunk_count}, ip=client_ip(request))
        db.commit()
        db.refresh(doc)
        return _doc_dict(doc, user.display_name or user.username)
    except (ParseError, EmbeddingError) as exc:
        db.rollback()
        doc = db.get(Document, doc_id)
        if doc is not None:
            doc.status = "failed"
            doc.error = str(exc)[:300]
            db.commit()
        raise HTTPException(400, f"重建索引失败：{exc}")


@router.post("/search")
def search(payload: DocSearchRequest, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    results = search_chunks(db, payload.query, user.role, top_k=payload.top_k)
    return {"query": payload.query, "results": results, "visible_roles": allowed_min_roles(user.role)}
