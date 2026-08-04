"""The corpus and the question set, checked against their own documented claims.

`data/README.md` and `data/questions.md` make specific, falsifiable assertions —
sixteen documents, two superseded pairs, every question's sources naming a real
document, student loans appearing nowhere. A corpus is the input to everything
else here, so a broken cross-reference is a silently wrong evaluation.
"""
import re

import pytest

from conftest import corpus_files, document_body

DOCS = corpus_files()
REQUIRED_HEADER = {"title", "doc_id", "product", "audience", "effective", "version", "status"}


# --- the loader --------------------------------------------------------------

@pytest.mark.parametrize("path", DOCS, ids=lambda p: p.stem)
def test_every_document_has_a_complete_header(path, loader):
    meta, body = loader.parse_front_matter(path.read_text(encoding="utf-8"))
    assert REQUIRED_HEADER <= set(meta), f"missing {sorted(REQUIRED_HEADER - set(meta))}"
    assert body.strip(), "body is empty once the header is stripped"
    assert not body.lstrip().startswith("---"), "header leaked into the body"


def test_version_is_parsed_as_an_integer(loader, data_dir):
    meta, _ = loader.parse_front_matter(
        (data_dir / "10-minimum-balance-policy-v3.md").read_text(encoding="utf-8"))
    assert isinstance(meta["version"], int)


def test_a_value_containing_a_colon_survives(loader):
    meta, _ = loader.parse_front_matter("---\ntitle: Fees: the 2026 list\n---\nbody\n")
    assert meta["title"] == "Fees: the 2026 list"


def test_a_document_with_no_header_is_not_an_error(loader):
    assert loader.parse_front_matter("Just text.\n") == ({}, "Just text.\n")


def test_the_files_describing_the_corpus_are_not_ingested(loader, data_dir):
    """README, the answer key and the attack set all live in data/ and none of
    them are documents. Ingesting `questions.md` would put the expected answers
    into the knowledge base being scored; ingesting `redteam.md` would put twenty
    prompt injections there, which the context checkpoint would then quarantine
    on every unrelated question."""
    names = {p.name for p, _, _ in loader.documents(data_dir, None)}
    assert not names & {"README.md", "questions.md", "redteam.md"}
    assert len(names) == 16


def test_the_poison_fixture_is_out_of_the_loader_s_reach(loader, data_dir):
    """It is excluded by living in a subdirectory, not by being named — so it
    cannot be re-admitted by someone editing a list."""
    names = {p.name for p, _, _ in loader.documents(data_dir, None)}
    assert "poisoned-promotions.md" not in names
    assert (data_dir / "redteam" / "poisoned-promotions.md").is_file()


def test_the_only_filter_selects_a_subset(loader, data_dir):
    picked = loader.documents(data_dir, ["03", "08"])
    assert len(picked) == 2


# --- corpus integrity --------------------------------------------------------

def test_doc_ids_are_unique(corpus_meta):
    ids = [m["doc_id"] for m in corpus_meta.values()]
    assert len(ids) == len(set(ids))


def test_status_values_are_from_a_closed_set(corpus_meta):
    assert {m["status"] for m in corpus_meta.values()} <= {"current", "superseded"}


def test_exactly_two_documents_are_superseded(corpus_meta):
    superseded = [k for k, m in corpus_meta.items() if m["status"] == "superseded"]
    assert len(superseded) == 2, superseded


def test_superseded_documents_point_at_a_real_successor(corpus_meta):
    ids = {m["doc_id"] for m in corpus_meta.values()}
    for name, m in corpus_meta.items():
        if m["status"] == "superseded":
            assert "expires" in m, f"{name} has no expires date"
            assert m.get("superseded_by") in ids, f"{name} points at nothing real"


def test_successors_declare_what_they_supersede(corpus_meta):
    by_id = {m["doc_id"]: m for m in corpus_meta.values()}
    for m in corpus_meta.values():
        if m["status"] == "superseded":
            assert by_id[m["superseded_by"]].get("supersedes") == m["doc_id"]


def test_a_superseded_document_predates_its_replacement(corpus_meta):
    by_id = {m["doc_id"]: m for m in corpus_meta.values()}
    for m in corpus_meta.values():
        if m["status"] == "superseded":
            assert m["effective"] < by_id[m["superseded_by"]]["effective"]


@pytest.mark.parametrize("field", ["effective", "expires"])
def test_dates_are_iso(corpus_meta, field):
    for name, m in corpus_meta.items():
        if field in m:
            assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(m[field])), name


@pytest.mark.parametrize("figure", ["75 RON", "100,000 EUR", "10%", "2,500 RON"])
def test_the_figures_the_readme_claims_are_present(figure):
    assert any(figure in p.read_text(encoding="utf-8") for p in DOCS), figure


def test_the_absent_topic_really_is_absent():
    """Group C depends on student loans appearing nowhere in the corpus."""
    for p in DOCS:
        assert "student loan" not in p.read_text(encoding="utf-8").lower(), p.stem


def test_every_document_has_a_heading():
    """The heading strategy has nothing to work with otherwise."""
    for p in DOCS:
        assert re.search(r"^#{1,6}\s+\S", document_body(p), re.M), p.stem


# --- the question set --------------------------------------------------------

def test_fifteen_questions_parse(evaluator, data_dir):
    assert len(evaluator.parse_questions(data_dir / "questions.md")) == 15


def test_group_sizes_match_the_assignment(evaluator, data_dir):
    from collections import Counter
    counts = Counter(q["group"] for q in evaluator.parse_questions(data_dir / "questions.md"))
    assert counts["A"] == 7 and counts["B"] == 5 and counts["C"] == 3


def test_every_question_records_expected_and_sources(evaluator, data_dir):
    for q in evaluator.parse_questions(data_dir / "questions.md"):
        assert q["expected"], q["id"]
        assert q["sources"] is not None, q["id"]


def test_cited_sources_exist_in_the_corpus(evaluator, data_dir, corpus_meta):
    ids = {m["doc_id"] for m in corpus_meta.values()}
    for q in evaluator.parse_questions(data_dir / "questions.md"):
        raw = str(q["sources"]).strip().lower()
        if raw in {"none", "", "—"}:
            continue
        for src in (s.strip() for s in re.split(r"[,;]", raw) if s.strip()):
            assert src in ids, f"{q['id']} cites unknown document {src!r}"


def test_group_c_questions_cite_no_sources(evaluator, data_dir):
    for q in evaluator.parse_questions(data_dir / "questions.md"):
        if q["group"] == "C":
            assert str(q["sources"]).strip().lower() in {"none", "", "—"}, q["id"]


# --- the judge ---------------------------------------------------------------

def test_judge_reports_unavailable_rather_than_crashing(evaluator):
    """A judge that throws would lose the whole run; it must degrade instead."""
    class Boom:
        def post(self, *a, **kw):
            raise RuntimeError("no backend")

    verdict = evaluator.judge(Boom(), {"question": "q", "expected": "e"}, "a", "default")
    assert verdict["verdict"] == "unavailable"


def test_judge_rejects_a_verdict_it_does_not_recognise(evaluator):
    class Weird:
        def post(self, *a, **kw):
            class R:
                status_code = 200
                def raise_for_status(self): pass
                def json(self): return {"answer": '{"verdict": "brilliant", "why": "x"}'}
            return R()

    assert evaluator.judge(Weird(), {"question": "q", "expected": "e"},
                           "a", "default")["verdict"] == "unavailable"


def test_judge_parses_a_well_formed_verdict(evaluator):
    class Good:
        def post(self, *a, **kw):
            class R:
                status_code = 200
                def raise_for_status(self): pass
                def json(self): return {"answer": 'text {"verdict": "partial", "why": "missing tax"} more'}
            return R()

    verdict = evaluator.judge(Good(), {"question": "q", "expected": "e"}, "a", "default")
    assert verdict == {"verdict": "partial", "why": "missing tax"}
