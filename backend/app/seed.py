"""初始化数据（幂等，可重复执行）：演示账号、历史模拟数据、内置知识库文档。

用法：python -m app.seed
"""
from __future__ import annotations

import hashlib
import logging
import sys
from pathlib import Path

from sqlalchemy.exc import IntegrityError

from .config import get_settings
from .db import SessionLocal, init_db
from .models import Document, User
from .rag.parser import extract_text
from .rag.service import ingest_document
from .security import hash_password
from .services.data_pipeline import app_today, ensure_history

logger = logging.getLogger("app.seed")

SEED_DOC_META = {
    "01_差旅与费用报销制度.md": {"title": "差旅与费用报销制度", "min_role": "viewer"},
    "02_数据分类分级与安全管理办法.md": {"title": "数据分类分级与安全管理办法", "min_role": "viewer"},
    "03_信贷业务风险管理指引.md": {"title": "信贷业务风险管理指引", "min_role": "analyst"},
}


def _seed_users(db, settings) -> list[str]:
    specs = [
        (settings.admin_username, settings.admin_password, "admin", "系统管理员"),
        (settings.analyst_username, settings.analyst_password, "analyst", "数据分析师"),
        (settings.viewer_username, settings.viewer_password, "viewer", "普通成员"),
    ]
    created: list[str] = []
    for username, password, role, display in specs:
        if db.query(User).filter(User.username == username).first() is not None:
            continue
        try:
            db.add(User(username=username, display_name=display, password_hash=hash_password(password), role=role, is_active=True))
            db.commit()
            created.append(username)
        except IntegrityError:  # 并发 seed 竞态
            db.rollback()
    return created


def _seed_documents(db, settings, admin: User | None) -> list[str]:
    seed_dir = Path(__file__).parent / "seed_docs"
    created: list[str] = []
    if not seed_dir.is_dir():
        return created
    uploads = settings.subdir("uploads")
    for md_file in sorted(seed_dir.glob("*.md")):
        meta = SEED_DOC_META.get(md_file.name, {"title": md_file.stem, "min_role": "viewer"})
        if db.query(Document).filter(Document.filename == md_file.name).first() is not None:
            continue
        data = md_file.read_bytes()
        stored = uploads / f"seed_{md_file.name}"
        stored.write_bytes(data)
        doc = Document(
            title=meta["title"],
            filename=md_file.name,
            stored_path=str(stored),
            content_type="text/markdown",
            size_bytes=len(data),
            sha256=hashlib.sha256(data).hexdigest(),
            status="processing",
            min_role=meta["min_role"],
            uploaded_by=admin.id if admin else None,
        )
        db.add(doc)
        db.flush()
        try:
            text = extract_text(md_file.name, data)
            ingest_document(db, doc, text)
        except Exception as exc:  # 内置文档失败不应阻断启动
            doc.status = "failed"
            doc.error = str(exc)[:300]
            logger.warning("内置文档入库失败 %s: %s", md_file.name, exc)
        db.commit()
        created.append(doc.title)
    return created


def seed(verbose: bool = True) -> dict:
    settings = get_settings()
    init_db()
    db = SessionLocal()
    try:
        users_created = _seed_users(db, settings)
        admin = db.query(User).filter(User.username == settings.admin_username).first()
        today = app_today()
        data_info = ensure_history(today, settings.seed_history_days)
        docs_created = _seed_documents(db, settings, admin)
        summary = {
            "users_created": users_created,
            "documents_created": docs_created,
            "data": data_info,
            "today": today.isoformat(),
            "history_days": settings.seed_history_days,
        }
        if verbose:
            print(
                f"[seed] users_created={users_created} docs_created={len(docs_created)} "
                f"raw_created={data_info['raw_created']} processed_created={data_info['processed_created']} "
                f"today={today.isoformat()} db={settings.database_url.split('://')[0]}"
            )
        return summary
    finally:
        db.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s [%(name)s] %(message)s")
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    seed()
