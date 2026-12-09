"""Milvus Lite setup, runbook ingestion, and filtered retrieval."""

import json
from pathlib import Path
from typing import Any
from pymilvus import MilvusClient
from incidentops.config import settings

COLLECTION_NAME = "incidentops_runbooks"
EMBED_DIM = 384

_embedder = None


def _get_embedder():
    global _embedder
    if _embedder is not None:
        return _embedder
    try:
        from sentence_transformers import SentenceTransformer

        _embedder = SentenceTransformer("all-MiniLM-L6-v2", local_files_only=True)
    except Exception:
        _embedder = False
    return _embedder


def embed_text(text: str) -> list[float]:
    model = _get_embedder()
    if model:
        vec = model.encode(text, normalize_embeddings=True)
        return [float(x) for x in vec]

    # Deterministic fallback embedding if sentence-transformers isn't loaded
    import hashlib

    vec = [0.0] * EMBED_DIM
    words = text.lower().split()
    for i, w in enumerate(words):
        digest = hashlib.sha256(f"{i}:{w}".encode()).digest()
        idx = int.from_bytes(digest[:4], "little") % EMBED_DIM
        sign = 1.0 if digest[4] % 2 == 0 else -1.0
        vec[idx] += sign
    norm = sum(v * v for v in vec) ** 0.5 or 1.0
    return [v / norm for v in vec]


class RunbookStore:
    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or settings.milvus_db_path
        Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._fallback_path = Path(f"{self.db_path}.json")
        self._rows: list[dict[str, Any]] = []
        try:
            self.client: MilvusClient | None = MilvusClient(uri=self.db_path)
            self._ensure_collection()
        except Exception:
            # milvus-lite has no native Windows wheel; persist vectors locally in JSON
            self.client = None
            if self._fallback_path.exists():
                self._rows = json.loads(self._fallback_path.read_text(encoding="utf-8"))

    def _ensure_collection(self) -> None:
        if self.client and not self.client.has_collection(collection_name=COLLECTION_NAME):
            self.client.create_collection(
                collection_name=COLLECTION_NAME,
                dimension=EMBED_DIM,
                metric_type="COSINE",
                auto_id=True,
            )

    def upsert_runbooks(self, records: list[dict[str, Any]]) -> int:
        if not records:
            return 0

        rows = []
        for rec in records:
            searchable = f"{rec.get('title', '')} {rec.get('service', '')} {rec.get('content', '')}"
            rows.append(
                {
                    "vector": embed_text(searchable),
                    "runbook_id": rec["runbook_id"],
                    "service": rec.get("service", "general"),
                    "severity": rec.get("severity", "P2"),
                    "title": rec.get("title", "Runbook"),
                    "content": rec["content"],
                }
            )

        if self.client is not None:
            self.client.drop_collection(collection_name=COLLECTION_NAME)
            self._ensure_collection()
            self.client.insert(collection_name=COLLECTION_NAME, data=rows)
        else:
            self._rows = rows
            self._fallback_path.write_text(json.dumps(rows), encoding="utf-8")
        return len(rows)

    def search(
        self,
        query: str,
        service: str | None = None,
        top_k: int = 3,
    ) -> list[dict[str, Any]]:
        query_vec = embed_text(f"{service or ''} {query}")
        hits: list[dict[str, Any]] = []

        if self.client is not None:
            results = self.client.search(
                collection_name=COLLECTION_NAME,
                data=[query_vec],
                limit=top_k * 2,
                output_fields=["runbook_id", "service", "severity", "title", "content"],
            )
            for hit in results[0] if results else []:
                entity = hit.get("entity", {})
                hits.append(
                    {
                        "runbook_id": entity.get("runbook_id", "UNKNOWN"),
                        "service": entity.get("service", "general"),
                        "severity": entity.get("severity", "P2"),
                        "title": entity.get("title", ""),
                        "content": entity.get("content", ""),
                        "score": float(hit.get("distance", 0.0)),
                    }
                )
        else:
            for row in self._rows:
                vec = row.get("vector", [])
                score = sum(a * b for a, b in zip(query_vec, vec))
                hits.append(
                    {
                        "runbook_id": row.get("runbook_id", "UNKNOWN"),
                        "service": row.get("service", "general"),
                        "severity": row.get("severity", "P2"),
                        "title": row.get("title", ""),
                        "content": row.get("content", ""),
                        "score": float(score),
                    }
                )
            hits.sort(key=lambda h: -h["score"])

        # Prefer matching service first while keeping top_k results
        if service:
            hits.sort(key=lambda h: (0 if h["service"] == service else 1, -h["score"]))
        return hits[:top_k]