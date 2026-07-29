"""Qdrant wrapper — collection lifecycle, upsert, similarity search.

The collection is created lazily with the dimension of the first embedding that
arrives. If a later embedding model produces a different dimension, we refuse
loudly: vectors from different models live in different spaces and comparing
them is meaningless — reset the collection and re-ingest instead.

Three things here are project changes rather than course code, and each fixes a
weakness that this corpus makes visible:

  * **stable point ids** — an id derived from `source` and chunk index, so
    re-ingesting a document *replaces* its chunks instead of adding a second
    copy of them (see `_point_id`);
  * **real metadata** — the document header travels into the payload, because
    nothing can be filtered by what was never stored;
  * **filtered, thresholded search** — retrieval that can be restricted by
    payload and that reports what it rejected, rather than always returning
    `top_k` rows whatever their quality.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

from qdrant_client import QdrantClient, models

from .config import settings

# A fixed namespace makes uuid5 deterministic across processes and restarts.
# Any constant UUID works; this one is arbitrary and must simply never change,
# because changing it orphans every point already stored.
POINT_NAMESPACE = uuid.UUID("8f6b6b7a-0d2e-4a5f-9c3b-1e7d4a2c6f10")

# Payload keys the store writes itself. Document metadata may not overwrite
# them, so a stray `source:` in a document header cannot corrupt retrieval.
RESERVED_PAYLOAD_KEYS = {"text", "index", "strategy", "source", "ingested_at"}


class DimensionMismatch(Exception):
    def __init__(self, existing: int, incoming: int) -> None:
        self.existing = existing
        self.incoming = incoming
        super().__init__(
            f"Collection stores {existing}-dimensional vectors but the current embedding "
            f"model produces {incoming} dimensions. Vectors from different embedding models "
            f"are not comparable — DELETE /collection and re-ingest."
        )


class VectorStore:
    def __init__(self) -> None:
        self.client = QdrantClient(url=settings.qdrant_url, timeout=10)
        self.collection = settings.qdrant_collection

    # --- lifecycle -----------------------------------------------------------
    def ensure_collection(self, dim: int) -> None:
        if not self.client.collection_exists(self.collection):
            self.client.create_collection(
                collection_name=self.collection,
                vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE),
            )
            return
        existing = self._vector_size()
        if existing != dim:
            raise DimensionMismatch(existing, dim)

    def reset(self) -> bool:
        if self.client.collection_exists(self.collection):
            self.client.delete_collection(self.collection)
            return True
        return False

    # --- data ----------------------------------------------------------------
    @staticmethod
    def _point_id(source: str, index: int) -> str:
        """A deterministic id for chunk `index` of document `source`.

        The course version minted `uuid.uuid4()` per chunk, which meant every
        ingest of the same document created a fresh set of points and the old
        ones stayed. Ingesting the 16-document corpus twice produced 132 points
        for 66 chunks, and retrieval then returned the same passage repeatedly.

        Deriving the id from `source:index` makes the write idempotent: the
        second ingest overwrites the first in place. The trade is that a chunk's
        identity is now its *position* in a document, so editing a document
        shifts the content of every id after the edit — which is correct here,
        because those chunks did change.
        """
        return str(uuid.uuid5(POINT_NAMESPACE, f"{source}:{index}"))

    def upsert(self, chunks: list[str], vectors: list[list[float]], strategy: str,
               source: str | None, metadata: dict | None = None) -> list[str]:
        source = source or "adhoc"
        ids = [self._point_id(source, i) for i in range(len(chunks))]
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        extra = {k: v for k, v in (metadata or {}).items()
                 if k not in RESERVED_PAYLOAD_KEYS and v is not None}
        self.client.upsert(
            collection_name=self.collection,
            points=[
                models.PointStruct(
                    id=pid,
                    vector=vec,
                    payload={
                        **extra,
                        "text": text,
                        "index": i,
                        "strategy": strategy,
                        "source": source,
                        "ingested_at": now,
                    },
                )
                for i, (pid, text, vec) in enumerate(zip(ids, chunks, vectors))
            ],
        )
        self._prune_tail(source, len(chunks))
        return ids

    def _prune_tail(self, source: str, new_count: int) -> None:
        """Drop chunks left over when a document gets *shorter*.

        Stable ids overwrite chunks 0..n-1, but if the previous ingest produced
        more chunks than this one, the surplus keeps its old ids and would
        otherwise survive as orphaned text nobody can reach through the file it
        came from.
        """
        try:
            self.client.delete(
                collection_name=self.collection,
                points_selector=models.FilterSelector(filter=models.Filter(must=[
                    models.FieldCondition(key="source", match=models.MatchValue(value=source)),
                    models.FieldCondition(key="index", range=models.Range(gte=new_count)),
                ])),
            )
        except Exception:                      # noqa: BLE001 - pruning is best-effort
            pass

    def count_source(self, source: str) -> int:
        """How many chunks this document already has stored."""
        if not self.client.collection_exists(self.collection):
            return 0
        try:
            return self.client.count(
                collection_name=self.collection,
                count_filter=models.Filter(must=[
                    models.FieldCondition(key="source", match=models.MatchValue(value=source)),
                ]),
                exact=True,
            ).count
        except Exception:                      # noqa: BLE001 - reporting only
            return 0

    @staticmethod
    def stored_metadata(metadata: dict | None) -> dict:
        """The subset of the supplied metadata that upsert would actually keep."""
        return {k: v for k, v in (metadata or {}).items()
                if k not in RESERVED_PAYLOAD_KEYS and v is not None}

    def delete_source(self, source: str) -> None:
        """Remove one document's chunks without touching the rest."""
        self.client.delete(
            collection_name=self.collection,
            points_selector=models.FilterSelector(filter=models.Filter(must=[
                models.FieldCondition(key="source", match=models.MatchValue(value=source)),
            ])),
        )

    # --- search ---------------------------------------------------------------
    @staticmethod
    def _build_filter(filters: dict | None, include_superseded: bool) -> models.Filter | None:
        """Payload filter from a plain dict of exact matches.

        `include_superseded` is separate because it is the default the corpus
        needs: two rate sheets and two policy versions differ only in their
        dates, embed almost identically, and the superseded one wins on cosine
        roughly half the time. `must_not status=superseded` costs nothing and
        removes the whole class of error. Points ingested without metadata have
        no `status` field at all, so they are unaffected by the condition.
        """
        must: list[models.Condition] = []
        must_not: list[models.Condition] = []

        for key, value in (filters or {}).items():
            if value is None:
                continue
            if isinstance(value, (list, tuple, set)):
                must.append(models.FieldCondition(
                    key=key, match=models.MatchAny(any=list(value))))
            else:
                must.append(models.FieldCondition(
                    key=key, match=models.MatchValue(value=value)))

        if not include_superseded:
            must_not.append(models.FieldCondition(
                key="status", match=models.MatchValue(value="superseded")))

        if not must and not must_not:
            return None
        return models.Filter(must=must or None, must_not=must_not or None)

    def search(self, vector: list[float], top_k: int, min_score: float | None = None,
               filters: dict | None = None, include_superseded: bool = False) -> dict:
        """Nearest chunks, filtered by payload and floored by score.

        Returns the kept hits *and* what was rejected. The rejects matter: a
        query that retrieves five passages all scoring 0.38 has not found
        anything, and the only way a caller can say so honestly is to be told
        the best score it saw.
        """
        floor = settings.retrieval_min_score if min_score is None else min_score
        qfilter = self._build_filter(filters, include_superseded)

        hits = self.client.query_points(
            collection_name=self.collection, query=vector, limit=top_k,
            with_payload=True, query_filter=qfilter,
        ).points

        scored = [self._hit(h) for h in hits]
        kept = [h for h in scored if h["score"] >= floor]
        rejected = [h for h in scored if h["score"] < floor]
        return {
            "hits": kept,
            "min_score": floor,
            "rejected_count": len(rejected),
            "best_rejected_score": max((h["score"] for h in rejected), default=None),
            "filter_applied": qfilter is not None,
        }

    @staticmethod
    def _hit(h) -> dict:
        p = h.payload or {}
        return {
            "id": str(h.id),
            "score": round(float(h.score), 4),
            "text": p.get("text", ""),
            "index": p.get("index"),
            "strategy": p.get("strategy"),
            "source": p.get("source"),
            "title": p.get("title"),
            "product": p.get("product"),
            "effective": p.get("effective"),
            "version": p.get("version"),
            "status": p.get("status"),
        }

    # --- introspection --------------------------------------------------------
    def info(self) -> dict:
        if not self.client.collection_exists(self.collection):
            return {"exists": False, "name": self.collection, "points_count": 0,
                    "vector_dimension": None, "distance": None, "sources": []}
        c = self.client.get_collection(self.collection)
        return {
            "exists": True,
            "name": self.collection,
            "points_count": c.points_count or 0,
            "vector_dimension": self._vector_size(),
            "distance": "cosine",
            "sources": self._sources(),
        }

    def _sources(self) -> list[dict]:
        """What documents are in the collection, and how many chunks each has.

        Qdrant has no GROUP BY, so this scrolls payloads. Fine at corpus scale
        and honest about why: knowing *what is loaded* is most of debugging a
        retrieval problem.
        """
        counts: dict[str, dict] = {}
        offset = None
        try:
            while True:
                points, offset = self.client.scroll(
                    collection_name=self.collection, limit=256, offset=offset,
                    with_payload=True, with_vectors=False,
                )
                for p in points:
                    pl = p.payload or {}
                    key = pl.get("source", "adhoc")
                    entry = counts.setdefault(key, {
                        "source": key, "chunks": 0, "title": pl.get("title"),
                        "product": pl.get("product"), "status": pl.get("status"),
                        "effective": pl.get("effective"),
                    })
                    entry["chunks"] += 1
                if offset is None:
                    break
        except Exception:                      # noqa: BLE001 - introspection only
            return []
        return sorted(counts.values(), key=lambda e: e["source"])

    def ping(self) -> bool:
        try:
            self.client.get_collections()
            return True
        except Exception:
            return False

    def _vector_size(self) -> int:
        cfg = self.client.get_collection(self.collection).config.params.vectors
        return cfg.size if hasattr(cfg, "size") else next(iter(cfg.values())).size
