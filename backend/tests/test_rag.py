"""RAG：切块、哈希向量、权限过滤检索。"""
from __future__ import annotations

import numpy as np

from app.config import get_settings
from app.db import SessionLocal
from app.rag.embeddings import cosine_similarity, embed_texts, hash_embed_one
from app.rag.service import chunk_text, search_chunks

SAMPLE = """# 员工手册

## 考勤管理

员工应于每个工作日 9:00 前完成打卡。迟到 30 分钟以内记迟到一次，当月累计迟到 3 次按旷工半天处理。请假须提前在 OA 系统提交申请，病假需附二级以上医院证明。

## 年假制度

入职满 1 年的员工享有 5 天带薪年假，满 3 年享有 8 天，满 5 年及以上享有 10 天。年假原则上应在当年内休完，因工作原因未休完的，经部门负责人批准可结转至次年第一季度。

## 加班与调休

工作日加班按 1.5 倍计算调休时长，休息日加班按 2 倍计算，法定节假日加班按 3 倍支付加班工资。
"""


def test_chunk_text_respects_sections():
    chunks = chunk_text(SAMPLE, max_chars=120, overlap=20)
    assert len(chunks) >= 3
    sections = [c["section"] for c in chunks]
    assert "考勤管理" in sections and "年假制度" in sections and "加班与调休" in sections
    for c in chunks:
        assert len(c["content"]) <= 120
    # 不允许一个块里混入两个章节的内容
    for c in chunks:
        if c["section"] == "年假制度":
            assert "打卡" not in c["content"]
            assert "年假" in c["content"]


def test_chunk_text_long_paragraph_splits_with_overlap():
    body = "这是一句用于测试切块的中文句子。" * 40  # 约 640 字
    text = "## 长段落\n\n" + body
    chunks = chunk_text(text, max_chars=200, overlap=30)
    assert len(chunks) >= 3
    assert all(c["section"] == "长段落" for c in chunks)
    assert all(len(c["content"]) <= 200 for c in chunks)
    # 相邻块之间有重叠文本
    assert chunks[0]["content"][-15:] in chunks[1]["content"]


def test_chunk_text_empty():
    assert chunk_text("") == []
    assert chunk_text("   \n\n  ") == []


def test_hash_embedding_properties():
    dim = get_settings().embedding_dim
    v1 = hash_embed_one("差旅住宿标准一线城市600元", dim)
    v2 = hash_embed_one("差旅住宿标准一线城市600元", dim)
    assert len(v1) == dim and v1 == v2
    assert abs(float(np.linalg.norm(v1)) - 1.0) < 1e-6
    vecs = embed_texts(["住宿标准", "今天天气不错"])
    assert len(vecs) == 2 and len(vecs[0]) == dim


def test_hash_embedding_ranks_relevant_text_higher():
    query = "一线城市住宿标准是多少"
    relevant = "住宿标准\n一线城市（北京、上海、广州、深圳）普通员工 600 元/晚，部门负责人 800 元/晚。"
    irrelevant = "加班与调休\n工作日加班按 1.5 倍计算调休时长，法定节假日加班按 3 倍支付加班工资。"
    qv = hash_embed_one(query, 384)
    assert cosine_similarity(qv, hash_embed_one(relevant, 384)) > cosine_similarity(qv, hash_embed_one(irrelevant, 384))


def test_search_respects_document_min_role(seeded):
    db = SessionLocal()
    try:
        viewer_hits = search_chunks(db, "不良率预警线是多少", "viewer", top_k=5)
        analyst_hits = search_chunks(db, "不良率预警线是多少", "analyst", top_k=5)
        assert all(h["title"] != "信贷业务风险管理指引" for h in viewer_hits)
        assert analyst_hits and analyst_hits[0]["title"] == "信贷业务风险管理指引"
        assert analyst_hits[0]["section"] == "风险指标与预警线"
        assert analyst_hits[0]["score"] >= get_settings().rag_min_score

        hits = search_chunks(db, "出差住宿标准是多少", "viewer", top_k=3)
        assert hits and hits[0]["title"] == "差旅与费用报销制度"
        assert hits[0]["section"] == "住宿标准"
        assert "600" in hits[0]["content"] or "住宿" in hits[0]["content"]
    finally:
        db.close()


def test_search_empty_query_returns_nothing(seeded):
    db = SessionLocal()
    try:
        assert search_chunks(db, "   ", "admin") == []
        assert search_chunks(db, "住宿", "unknown-role") == []
    finally:
        db.close()
