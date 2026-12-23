"""文本向量化。

默认 provider = hash：
  基于“特征哈希（hashing trick）”的离线向量——英文按词、中文按字/二元/三元组切分，
  带符号哈希到固定维度并 L2 归一化。零外部依赖、零费用、跨进程确定，适合演示与中小知识库；
  语义泛化能力有限，生产环境可切换 provider=openai 接任意 OpenAI 兼容 /embeddings 服务。
"""
from __future__ import annotations

import hashlib
import math
import re
from collections import Counter

import httpx
import numpy as np

from ..config import get_settings

_WORD_RE = re.compile(r"[a-z0-9_]+")
_CJK_RE = re.compile(r"[一-鿿]+")

_FEATURE_WEIGHTS = {"w": 1.5, "c1": 0.5, "c2": 2.0, "c3": 1.2}


class EmbeddingError(Exception):
    pass


def _extract_features(text: str) -> Counter:
    counter: Counter = Counter()
    lowered = text.lower()
    for m in _WORD_RE.finditer(lowered):
        counter["w:" + m.group()] += 1
    for m in _CJK_RE.finditer(lowered):
        run = m.group()
        for ch in run:
            counter["c1:" + ch] += 1
        for i in range(len(run) - 1):
            counter["c2:" + run[i : i + 2]] += 1
        for i in range(len(run) - 2):
            counter["c3:" + run[i : i + 3]] += 1
    return counter


def hash_embed_one(text: str, dim: int) -> list[float]:
    vec = np.zeros(dim, dtype=np.float64)
    for feature, count in _extract_features(text).items():
        kind = feature.split(":", 1)[0]
        weight = _FEATURE_WEIGHTS.get(kind, 1.0)
        digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
        h = int.from_bytes(digest, "big")
        idx = h % dim
        sign = 1.0 if (h >> 63) & 1 else -1.0
        vec[idx] += sign * weight * (1.0 + math.log(count))
    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return [float(x) for x in vec]


def cosine_similarity(a: list[float] | np.ndarray, b: list[float] | np.ndarray) -> float:
    va = np.asarray(a, dtype=np.float64)
    vb = np.asarray(b, dtype=np.float64)
    na = float(np.linalg.norm(va))
    nb = float(np.linalg.norm(vb))
    if na == 0 or nb == 0:
        return 0.0
    return float(np.dot(va, vb) / (na * nb))


def _openai_embed(texts: list[str]) -> list[list[float]]:
    settings = get_settings()
    base = (settings.embedding_base_url or settings.llm_base_url).rstrip("/")
    url = base if base.endswith("/embeddings") else base + "/embeddings"
    api_key = settings.embedding_api_key or settings.llm_api_key
    model = settings.embedding_model or "text-embedding-3-small"
    out: list[list[float]] = []
    try:
        with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0)) as client:
            for i in range(0, len(texts), 32):
                batch = texts[i : i + 32]
                resp = client.post(
                    url,
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json={"model": model, "input": batch},
                )
                if resp.status_code >= 400:
                    raise EmbeddingError(f"Embedding 服务返回 HTTP {resp.status_code}: {resp.text[:200]}")
                data = sorted(resp.json().get("data", []), key=lambda d: d.get("index", 0))
                if len(data) != len(batch):
                    raise EmbeddingError("Embedding 服务返回条数与输入不一致")
                out.extend([list(map(float, d["embedding"])) for d in data])
    except httpx.HTTPError as exc:
        raise EmbeddingError(f"Embedding 服务网络错误：{exc.__class__.__name__}") from exc
    return out


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    settings = get_settings()
    if settings.embedding_provider.lower() == "openai":
        vectors = _openai_embed(texts)
    else:
        vectors = [hash_embed_one(t, settings.embedding_dim) for t in texts]
    expected = settings.embedding_dim
    for v in vectors:
        if len(v) != expected:
            raise EmbeddingError(
                f"向量维度不一致：期望 {expected}，实际 {len(v)}（请检查 EMBEDDING_DIM 与模型维度）"
            )
    return vectors


def embed_query(text: str) -> list[float]:
    return embed_texts([text])[0]
