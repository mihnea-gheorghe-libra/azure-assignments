"""The store: stable ids, payload discipline, filters, fusion, diversity, dates."""
import uuid

import pytest

from app.vectorstore import RESERVED_PAYLOAD_KEYS, VectorStore


def hit(hid, score, source, **extra):
    base = {"id": hid, "score": score, "source": source, "text": "", "index": 0,
            "strategy": "dynamic", "title": None, "product": None,
            "effective": None, "expires": None, "version": None, "status": None}
    base.update(extra)
    return base


# --- stable chunk ids --------------------------------------------------------

def test_point_id_is_deterministic():
    assert VectorStore._point_id("dep-rates-2026", 3) == VectorStore._point_id("dep-rates-2026", 3)


def test_point_id_is_unique_per_source_and_index():
    ids = {VectorStore._point_id(s, i)
           for s in ("dep-rates-2026", "dep-rates-2025") for i in range(5)}
    assert len(ids) == 10


def test_point_id_is_a_valid_uuid():
    uuid.UUID(VectorStore._point_id("dep-fees", 0))


def test_reingesting_a_document_reuses_every_id():
    """The claim in NOTES.md: a second ingest replaced rather than duplicated."""
    assert ([VectorStore._point_id("dep-overview", i) for i in range(4)]
            == [VectorStore._point_id("dep-overview", i) for i in range(4)])


# --- payload discipline ------------------------------------------------------

def test_reserved_keys_cannot_be_overwritten_by_a_document_header():
    kept = VectorStore.stored_metadata(
        {"source": "attacker", "text": "x", "index": 99, "title": "Fees", "status": "current"})
    assert set(kept) == {"title", "status"}
    assert not set(kept) & RESERVED_PAYLOAD_KEYS


def test_none_values_are_dropped():
    assert VectorStore.stored_metadata({"title": None, "product": "savings"}) == {
        "product": "savings"}


def test_no_metadata_is_an_empty_payload_not_a_crash():
    assert VectorStore.stored_metadata(None) == {}


# --- filters -----------------------------------------------------------------

def test_superseded_is_excluded_by_default():
    f = VectorStore._build_filter(None, include_superseded=False)
    assert f.must is None
    assert f.must_not[0].key == "status"
    assert f.must_not[0].match.value == "superseded"


def test_no_filter_when_history_is_requested():
    assert VectorStore._build_filter(None, include_superseded=True) is None


def test_list_values_become_match_any():
    f = VectorStore._build_filter({"product": ["savings", "term-deposits"]}, True)
    assert f.must[0].match.any == ["savings", "term-deposits"]


def test_none_valued_filters_are_ignored():
    assert VectorStore._build_filter({"product": None}, include_superseded=True) is None


def test_text_match_narrows_without_losing_the_existing_filter():
    base = VectorStore._build_filter({"product": "savings"}, include_superseded=False)
    combined = VectorStore._with_text_match(base, ["RON", "12-month"])
    assert combined.must == base.must
    assert combined.must_not == base.must_not
    assert len(combined.should) == 2


# --- keyword extraction ------------------------------------------------------

def test_amounts_percentages_and_terms_are_extracted():
    terms = VectorStore.keyword_terms(
        "What does breaking a 12-month RON deposit of 50,000 cost at 6.40%?")
    assert {"12-month", "RON", "50,000", "6.40%"} <= set(terms)


def test_ordinary_prose_yields_no_terms():
    assert VectorStore.keyword_terms("what happens if I want my money back") == []


# --- reciprocal rank fusion --------------------------------------------------

def test_a_hit_both_rankings_like_rises():
    fused = VectorStore._fuse(
        [hit("a", 0.71, "x"), hit("b", 0.68, "y"), hit("c", 0.66, "z")],
        [hit("c", 0.66, "z"), hit("a", 0.71, "x")])
    assert [h["id"] for h in fused[:2]] == ["a", "c"]


def test_fusion_keeps_each_candidate_once():
    fused = VectorStore._fuse([hit("a", 0.7, "x"), hit("b", 0.6, "y")],
                              [hit("b", 0.6, "y"), hit("c", 0.5, "z")])
    assert sorted(h["id"] for h in fused) == ["a", "b", "c"]


def test_fusion_preserves_the_cosine_score_for_the_floor():
    fused = VectorStore._fuse([hit("a", 0.73, "x")], [hit("a", 0.73, "x")])
    assert fused[0]["score"] == 0.73 and "rrf_score" in fused[0]


def test_fusion_with_no_keyword_hits_is_the_vector_ranking():
    vector = [hit("a", 0.7, "x"), hit("b", 0.6, "y")]
    assert [h["id"] for h in VectorStore._fuse(vector, [])] == ["a", "b"]


# --- per-source diversity ----------------------------------------------------

def test_the_fourth_document_survives_a_per_source_cap():
    """The measured B2/B5 failure: five chunks from three documents, and the
    fourth document — which held the missing fact — never made it in."""
    capped, dropped = VectorStore._cap_per_source([
        hit("1", 0.71, "dep-penalties"), hit("2", 0.70, "dep-penalties"),
        hit("3", 0.69, "dep-rates-2026"), hit("4", 0.68, "dep-rates-2026"),
        hit("5", 0.67, "dep-fees"), hit("6", 0.51, "dep-interest-tax"),
    ], limit=1)
    assert [h["source"] for h in capped] == [
        "dep-penalties", "dep-rates-2026", "dep-fees", "dep-interest-tax"]
    assert dropped == 2


def test_cap_preserves_score_order():
    capped, _ = VectorStore._cap_per_source(
        [hit("1", 0.9, "a"), hit("2", 0.8, "b"), hit("3", 0.7, "a")], limit=2)
    assert [h["score"] for h in capped] == [0.9, 0.8, 0.7]


@pytest.mark.parametrize("limit", [None, 0])
def test_no_cap_is_a_passthrough(limit):
    hits = [hit("1", 0.9, "a"), hit("2", 0.8, "a")]
    assert VectorStore._cap_per_source(hits, limit) == (hits, 0)


def test_hits_with_no_source_are_grouped_not_crashed():
    capped, dropped = VectorStore._cap_per_source(
        [hit("1", 0.9, None), hit("2", 0.8, None)], limit=1)
    assert len(capped) == 1 and dropped == 1


# --- currency by date --------------------------------------------------------

def test_an_expired_document_is_dropped():
    kept, dropped = VectorStore._drop_expired([
        hit("1", 0.7, "dep-rates-2025", effective="2025-01-01", expires="2025-12-31"),
        hit("2", 0.6, "dep-rates-2026", effective="2026-01-01"),
    ], as_of="2026-07-29")
    assert [h["source"] for h in kept] == ["dep-rates-2026"] and dropped == 1


def test_a_document_not_yet_in_force_is_dropped():
    kept, dropped = VectorStore._drop_expired(
        [hit("1", 0.7, "future", effective="2027-01-01")], as_of="2026-07-29")
    assert kept == [] and dropped == 1


def test_a_document_with_no_dates_stays():
    """Ad-hoc /ingest stores no metadata; it must remain searchable."""
    hits = [hit("1", 0.7, "adhoc")]
    assert VectorStore._drop_expired(hits, as_of="2026-07-29") == (hits, 0)


def test_no_as_of_is_a_passthrough():
    hits = [hit("1", 0.7, "x", expires="2020-01-01")]
    assert VectorStore._drop_expired(hits, None) == (hits, 0)


def test_the_boundary_date_is_inclusive():
    kept, _ = VectorStore._drop_expired(
        [hit("1", 0.7, "x", effective="2026-07-29", expires="2026-07-29")],
        as_of="2026-07-29")
    assert len(kept) == 1
