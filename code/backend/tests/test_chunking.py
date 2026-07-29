"""Chunking — including the two structures naive splitting damages most."""
import re

import pytest

from app import chunking
from conftest import DATA, corpus_files, document_body

PROSE = (
    "A card is blocked automatically after three failed PIN attempts. "
    "The customer may unblock it in the mobile app. "
    "If the app is unavailable, the branch can do it. "
    "A replacement card takes five working days. "
    "The fee for an urgent replacement is 50 RON."
)
CORPUS = corpus_files()


# --- documented behaviour ----------------------------------------------------

def test_static_respects_size():
    out = chunking.chunk_static(PROSE, size=60, overlap=10)
    assert out and all(len(c) <= 60 for c in out)


def test_sentence_groups_n_sentences():
    out = chunking.chunk_sentence(PROSE, per_chunk=2)
    assert len(out) == 3
    assert out[0].count(".") == 2


def test_dynamic_never_cuts_inside_a_sentence_in_prose():
    for c in chunking.chunk_dynamic(PROSE, size=120, overlap=20):
        assert re.search(r"[.!?…]$", c), f"chunk ends mid-sentence: {c!r}"


def test_semantic_splits_on_topic_shift():
    def embed(items):
        return [[1.0, 0.0] if i < 3 else [0.0, 1.0] for i, _ in enumerate(items)]

    assert len(chunking.chunk_semantic(PROSE, threshold=0.5, embed_fn=embed)) == 2


def test_dispatcher_edges():
    assert chunking.chunk("", "dynamic", size=500, overlap=80,
                          per_chunk=3, threshold=0.75) == []
    with pytest.raises(ValueError):
        chunking.chunk(PROSE, "nope", size=500, overlap=80, per_chunk=3, threshold=0.75)
    with pytest.raises(ValueError):
        chunking.chunk(PROSE, "semantic", size=500, overlap=80, per_chunk=3, threshold=0.75)


# --- content must survive ----------------------------------------------------

def _units(text):
    out = []
    for para in chunking.PARAGRAPH_SPLIT.split(text):
        out.extend(chunking.split_units(para))
    return out


@pytest.mark.parametrize("path", CORPUS, ids=lambda p: p.stem)
def test_dynamic_loses_nothing(path):
    """Production settings from NOTES.md: dynamic, size 700, overlap 100."""
    body = document_body(path)
    joined = " ".join(chunking.chunk_dynamic(body, size=700, overlap=100))
    missing = [u for u in _units(body)
               if 15 < len(u) <= 700 and u not in joined]
    assert not missing, f"{len(missing)} unit(s) dropped, first: {missing[0][:90]!r}"


# --- tables ------------------------------------------------------------------

@pytest.mark.parametrize("strategy", ["dynamic", "heading"])
def test_table_rows_never_lose_their_header(strategy):
    """A chunk of fee rows with no header row is rows of numbers with no meaning.

    Before the structure-aware rewrite, five of the eighteen rows of the fee
    schedule landed in a chunk without the header: a table contains no sentence
    punctuation, so it arrived as one oversize "sentence" and was hard-split at
    a raw character offset.
    """
    body = document_body(DATA / "16-fees-and-charges.md")
    chunks = chunking.chunk(body, strategy, size=700, overlap=100,
                            per_chunk=3, threshold=0.75)
    for i, c in enumerate(chunks):
        rows = [ln for ln in c.splitlines() if ln.strip().startswith("|")]
        data_rows = [r for r in rows if not set(r.strip()) <= set("|- :")]
        if data_rows:
            assert any("---" in r for r in rows), f"chunk {i} carries rows with no header"


def test_split_table_repeats_the_header_on_every_piece():
    table = "| A | B |\n|---|---|\n" + "\n".join(f"| row{i} | val{i} |" for i in range(40))
    pieces = chunking.split_table(table, size=200)
    assert len(pieces) > 1
    for piece in pieces:
        assert piece.startswith("| A | B |\n|---|---|")


def test_a_table_that_fits_is_not_split():
    table = "| A | B |\n|---|---|\n| 1 | 2 |"
    assert chunking.split_table(table, size=700) == [table]


def test_is_table_does_not_fire_on_prose():
    assert not chunking.is_table(PROSE)
    assert chunking.is_table("| A | B |\n|---|---|\n| 1 | 2 |")


# --- lists -------------------------------------------------------------------

def test_list_items_are_never_cut_in_half():
    block = "1. First item here.\n2. Second item here.\n3. Third item here."
    assert chunking.split_list(block) == [
        "1. First item here.", "2. Second item here.", "3. Third item here."]


def test_a_wrapped_list_item_keeps_its_continuation():
    block = "1. First item\n   continues here.\n2. Second item."
    assert chunking.split_list(block) == ["1. First item\n   continues here.", "2. Second item."]


def test_no_chunk_ends_on_a_dangling_list_marker():
    body = document_body(DATA / "05-opening-a-term-deposit.md")
    for i, c in enumerate(chunking.chunk_dynamic(body, size=700, overlap=100)):
        assert not re.search(r"\b\d+[.)]\s*$", c), f"chunk {i} ends on a marker: {c[-40:]!r}"


def test_bullets_count_as_a_list_too():
    assert chunking.is_list("- one thing\n- another thing")


# --- the heading strategy ----------------------------------------------------

def test_heading_strategy_prefixes_the_heading_trail():
    out = chunking.chunk("# Fees\n\nSome text here about fees.\n\n## Cards\n\nCard fees apply.",
                         "heading", size=700, overlap=100, per_chunk=3, threshold=0.75)
    assert any(c.startswith("Fees") for c in out)
    assert any("Fees › Cards" in c for c in out)


def test_heading_falls_back_to_dynamic_without_headings():
    plain = "Alpha beta gamma. Delta epsilon zeta. Eta theta iota."
    assert chunking.chunk_heading(plain, 40, 10) == chunking.chunk_dynamic(plain, 40, 10)


@pytest.mark.parametrize("path", CORPUS, ids=lambda p: p.stem)
def test_heading_strategy_produces_usable_chunks(path):
    out = chunking.chunk(document_body(path), "heading", size=700, overlap=100,
                         per_chunk=3, threshold=0.75)
    assert out
    assert all(c.strip() for c in out)


# --- parameter validation ----------------------------------------------------

def test_overlap_at_or_above_size_is_rejected():
    with pytest.raises(ValueError, match="must be smaller than chunk_size"):
        chunking.chunk("x" * 2000, "static", size=100, overlap=100,
                       per_chunk=3, threshold=0.75)


def test_absurd_chunk_counts_are_refused_before_any_work():
    """size 50 / overlap 49 steps one character at a time — 400k chunks."""
    with pytest.raises(ValueError, match=f"over the {chunking.MAX_CHUNKS} limit"):
        chunking.chunk("x" * 400_000, "static", size=50, overlap=49,
                       per_chunk=3, threshold=0.75)


def test_the_window_always_advances():
    assert 0 < len(chunking.chunk_static("x" * 500, size=100, overlap=100)) <= 500


def test_production_parameters_pass():
    chunking.validate_params(50_000, "dynamic", size=700, overlap=100)
