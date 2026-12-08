"""Precision retrieval over a ChromaDB vector store (multi-query, threshold-filtered, merged)."""
import logging
from dataclasses import dataclass
from typing import Protocol

import chromadb
import numpy as np

logger = logging.getLogger("cura.retrieval")


class Embedder(Protocol):
    def encode(self, texts: list[str]) -> list[list[float]]: ...


class SentenceTransformerEmbedder:
    """Loads the sentence-transformers model lazily (first use downloads it from Hugging Face)."""

    def __init__(self, model_name: str):
        self.model_name = model_name
        self._model = None

    def encode(self, texts: list[str]) -> list[list[float]]:
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(self.model_name)
        return self._model.encode(texts, normalize_embeddings=True, show_progress_bar=False).tolist()


@dataclass
class Passage:
    id: str
    text: str
    title: str
    url: str
    publisher: str
    similarity: float
    hits: int = 1


class KnowledgeBase:
    def __init__(self, path: str, collection: str, embedder: Embedder):
        self.embedder = embedder
        self.client = chromadb.PersistentClient(path=path)
        self.col = self.client.get_or_create_collection(
            name=collection, metadata={"hnsw:space": "cosine"}, embedding_function=None)

    def count(self) -> int:
        return self.col.count()

    def add(self, ids: list[str], texts: list[str], metadatas: list[dict], batch: int = 128) -> None:
        for i in range(0, len(ids), batch):
            chunk = slice(i, i + batch)
            self.col.upsert(ids=ids[chunk], documents=texts[chunk], metadatas=metadatas[chunk],
                            embeddings=self.embedder.encode(texts[chunk]))

    def search(self, queries: list[str], k: int, min_similarity: float,
               relative_margin: float = 0.12, max_per_title: int = 2,
               limit: int | None = None) -> list[Passage]:
        """Gather candidates with every sub-query, but score each candidate by its similarity to
        the FIRST query (the standalone question). Sub-queries widen recall; they cannot vouch for
        relevance. A bare keyword query ("cough") matches any page that merely lists the word,
        so letting it set the score let unrelated pages through.
        Then: absolute floor, relative margin to the best candidate, at most `max_per_title`
        passages per page, and at most `limit` (default k) results."""
        if not queries or self.count() == 0:
            return []
        q_vecs = self.embedder.encode(queries)
        anchor = np.asarray(q_vecs[0], dtype=float)
        res = self.col.query(query_embeddings=q_vecs, n_results=min(k * 3, self.count()),
                             include=["documents", "metadatas", "embeddings"])
        merged: dict[str, Passage] = {}
        for qi in range(len(queries)):
            for pid, doc, meta, emb in zip(res["ids"][qi], res["documents"][qi],
                                           res["metadatas"][qi], res["embeddings"][qi]):
                if pid in merged:
                    merged[pid].hits += 1
                    continue
                e = np.asarray(emb, dtype=float)
                sim = float(np.dot(anchor, e) / (np.linalg.norm(anchor) * np.linalg.norm(e) + 1e-9))
                meta = meta or {}
                merged[pid] = Passage(pid, doc, meta.get("title", "Untitled"), meta.get("url", ""),
                                      meta.get("publisher", ""), sim)
        ranked = sorted(merged.values(), key=lambda p: p.similarity + 0.02 * (p.hits - 1), reverse=True)
        best = ranked[0].similarity if ranked else 0.0
        cap = limit or k
        kept, per_title = [], {}
        for p in ranked:
            if p.similarity < min_similarity or p.similarity < best - relative_margin:
                continue
            if per_title.get(p.title, 0) >= max_per_title:
                continue
            per_title[p.title] = per_title.get(p.title, 0) + 1
            kept.append(p)
            if len(kept) == cap:
                break
        logger.info("retrieval: %d queries, %d candidates, %d kept (best=%.3f)",
                    len(queries), len(merged), len(kept), best)
        return kept


def evidence_block(passages: list[Passage]) -> str:
    if not passages:
        return "(no evidence retrieved)"
    return "\n\n".join(f"[{i}] {p.title} ({p.publisher})\n{p.text}" for i, p in enumerate(passages, 1))
