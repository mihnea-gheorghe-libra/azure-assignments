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

import logging
import re
import uuid
from datetime import datetime, timezone

from qdrant_client import QdrantClient, models

from .config import settings

logger = logging.getLogger(__name__)

# When a stage downstream of the vector query can discard hits — a per-source
# cap, a date filter, a keyword fusion — asking Qdrant for exactly `top_k` rows
# means finishing with fewer. Over-fetch, then trim to `top_k` at the end.
OVERSAMPLE = 4
MAX_OVERSAMPLED = 100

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
            self._ensure_indexes()
            return
        existing = self._vector_size()
        if existing != dim:
            raise DimensionMismatch(existing, dim)
        self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        """Payload indexes for the fields we filter and keyword-search on.

        Without an index Qdrant still answers a filtered query, by scanning —
        which is invisible at 66 points and the first thing to hurt at 66,000.
        The full-text index on `text` is what makes hybrid retrieval possible at
        all: it is the exact-token half that vectors are bad at.

        Creating an index that already exists is a no-op, so this is safe to run
        on every ingest.
        """
        keyword_fields = ("source", "status", "product", "audience", "effective", "doc_id")
        for field in keyword_fields:
            self._try_index(field, models.PayloadSchemaType.KEYWORD)
        self._try_index("index", models.PayloadSchemaType.INTEGER)
        try:
            self.client.create_payload_index(
                collection_name=self.collection,
                field_name="text",
                field_schema=models.TextIndexParams(
                    type=models.TextIndexType.TEXT,
                    tokenizer=models.TokenizerType.WORD,
                    min_token_len=2,
                    max_token_len=30,
                    lowercase=True,
                ),
            )
        except Exception as e:                 # noqa: BLE001 - index is an optimisation
            logger.debug("full-text index on 'text' not created: %s", e)

    def _try_index(self, field: str, schema) -> None:
        try:
            self.client.create_payload_index(
                collection_name=self.collection, field_name=field, field_schema=schema)
        except Exception as e:                 # noqa: BLE001 - index is an optimisation
            logger.debug("payload index on %r not created: %s", field, e)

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
        except Exception as e:                 # noqa: BLE001 - pruning is best-effort
            # Best-effort, but not silent: surviving orphans are chunks of text
            # nobody can reach through the document they came from, and a
            # confusing retrieval result later starts here.
            logger.warning(
                "could not prune chunks past index %d of source %r — "
                "stale chunks may remain: %s", new_count, source, e)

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
        except Exception as e:                 # noqa: BLE001 - reporting only
            logger.warning("could not count chunks for source %r: %s", source, e)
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

    # Tokens a vector is poor at but a customer question turns on: amounts,
    # percentages, dates, product codes. Ordinary words are left to the vector.
    # Order matters: the most specific alternative has to be tried first, or
    # "12-month" is consumed as the bare number "12".
    _DISTINCTIVE = re.compile(r"\d+[-–]month|\d[\d.,]*%|\d[\d.,]*|[A-Z]{2,}\d*")

    @staticmethod
    def keyword_terms(query: str) -> list[str]:
        """The parts of a question worth matching literally.

        "What does breaking a 12-month RON deposit cost?" yields `12-month` and
        `RON`. Nothing else here is a term a full-text index improves on.
        """
        terms = {t.strip(".,") for t in VectorStore._DISTINCTIVE.findall(query)}
        return sorted(t for t in terms if len(t) > 1)

    @staticmethod
    def _fuse(vector_hits: list[dict], keyword_hits: list[dict], k: int = 60) -> list[dict]:
        """Reciprocal rank fusion of two rankings.

        RRF scores by *position*, not by score, which is what makes it safe to
        combine a cosine ranking with a keyword ranking whose numbers mean
        something entirely different. A chunk both halves like ends up above one
        that only the vector liked.
        """
        ranks: dict[str, dict] = {}
        for ranking in (vector_hits, keyword_hits):
            for position, hit in enumerate(ranking):
                entry = ranks.setdefault(hit["id"], {"hit": hit, "rrf": 0.0})
                entry["rrf"] += 1.0 / (k + position + 1)
                # Keep the cosine score from whichever ranking scored it higher,
                # so the floor downstream still compares like with like.
                if hit["score"] > entry["hit"]["score"]:
                    entry["hit"] = hit
        merged = sorted(ranks.values(), key=lambda e: e["rrf"], reverse=True)
        out = []
        for entry in merged:
            hit = dict(entry["hit"])
            hit["rrf_score"] = round(entry["rrf"], 6)
            out.append(hit)
        return out

    @staticmethod
    def _cap_per_source(hits: list[dict], limit: int | None) -> tuple[list[dict], int]:
        """Keep at most `limit` chunks from any one document, in score order.

        The problem this solves is specific and was measured: a question needing
        four documents retrieved five chunks drawn from three, because two
        documents contributed two chunks each and crowded the fourth out. Raising
        `top_k` spends the context budget on near-duplicates; capping per source
        spends it on the document that was missing.
        """
        if not limit or limit < 1:
            return hits, 0
        seen: dict[str, int] = {}
        kept, dropped = [], 0
        for hit in hits:
            source = hit.get("source") or "unknown"
            if seen.get(source, 0) >= limit:
                dropped += 1
                continue
            seen[source] = seen.get(source, 0) + 1
            kept.append(hit)
        return kept, dropped

    @staticmethod
    def _drop_expired(hits: list[dict], as_of: str | None) -> tuple[list[dict], int]:
        """Remove documents not in force on `as_of` (an ISO date).

        Applied in Python rather than as a Qdrant range condition because the
        dates are stored as strings and the range types differ across client
        versions; ISO dates compare correctly as strings, and the query is
        over-fetched so the trim does not starve the result.
        """
        if not as_of:
            return hits, 0
        kept, dropped = [], 0
        for hit in hits:
            effective, expires = hit.get("effective"), hit.get("expires")
            if (effective and str(effective) > as_of) or (expires and str(expires) < as_of):
                dropped += 1
                continue
            kept.append(hit)
        return kept, dropped

    def search(self, vector: list[float], top_k: int, min_score: float | None = None,
               filters: dict | None = None, include_superseded: bool = False,
               per_source_limit: int | None = None, keyword_query: str | None = None,
               as_of: str | None = None) -> dict:
        """Nearest chunks: optionally hybrid, diversified, dated, and floored.

        Returns the kept hits *and* what was rejected. The rejects matter: a
        query that retrieves five passages all scoring 0.38 has not found
        anything, and the only way a caller can say so honestly is to be told
        the best score it saw.
        """
        floor = settings.retrieval_min_score if min_score is None else min_score
        qfilter = self._build_filter(filters, include_superseded)

        needs_headroom = bool(per_source_limit or as_of or keyword_query)
        limit = min(top_k * OVERSAMPLE, MAX_OVERSAMPLED) if needs_headroom else top_k

        vector_hits = [self._hit(h) for h in self.client.query_points(
            collection_name=self.collection, query=vector, limit=limit,
            with_payload=True, query_filter=qfilter,
        ).points]

        terms = self.keyword_terms(keyword_query) if keyword_query else []
        keyword_used = False
        if terms:
            try:
                keyword_hits = [self._hit(h) for h in self.client.query_points(
                    collection_name=self.collection, query=vector, limit=limit,
                    with_payload=True,
                    query_filter=self._with_text_match(qfilter, terms),
                ).points]
                if keyword_hits:
                    vector_hits = self._fuse(vector_hits, keyword_hits)
                    keyword_used = True
            except Exception as e:             # noqa: BLE001 - hybrid is an enhancement
                # No full-text index, or an older server: vector-only is still
                # a correct answer, so degrade rather than fail the request.
                logger.warning("keyword half of hybrid retrieval unavailable: %s", e)

        dated, expired_dropped = self._drop_expired(vector_hits, as_of)
        diversified, diversity_dropped = self._cap_per_source(dated, per_source_limit)
        final = diversified[:top_k]

        kept = [h for h in final if h["score"] >= floor]
        rejected = [h for h in final if h["score"] < floor]
        return {
            "hits": kept,
            "min_score": floor,
            "rejected_count": len(rejected),
            "best_rejected_score": max((h["score"] for h in rejected), default=None),
            "filter_applied": qfilter is not None,
            "hybrid": keyword_used,
            "keyword_terms": terms,
            "per_source_limit": per_source_limit,
            "diversity_dropped": diversity_dropped,
            "expired_dropped": expired_dropped,
            "candidates_considered": len(vector_hits),
        }

    @staticmethod
    def _with_text_match(base: models.Filter | None, terms: list[str]) -> models.Filter:
        """Copy `base`, adding "the text contains at least one of these terms".

        Qdrant treats `should` as "at least one of these must match", and
        combines it with `must` by AND — so this narrows the existing filter
        rather than widening it.
        """
        should = [models.FieldCondition(key="text", match=models.MatchText(text=t))
                  for t in terms]
        if base is None:
            return models.Filter(should=should)
        return models.Filter(
            must=getattr(base, "must", None),
            must_not=getattr(base, "must_not", None),
            should=should,
        )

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
            "expires": p.get("expires"),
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
        except Exception as e:                 # noqa: BLE001 - introspection only
            logger.warning("could not enumerate sources in %r: %s", self.collection, e)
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
