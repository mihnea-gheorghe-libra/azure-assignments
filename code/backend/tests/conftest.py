"""Shared fixtures and paths.

These tests are deliberately dependency-light: they exercise the pure logic —
chunking, id derivation, filter construction, ranking, the fetch guard, and the
corpus itself — and never require a running Qdrant, an Azure credential, or a
network call. That is what lets them run in CI on every push, which is the only
kind of test that actually catches a regression.

What they do *not* cover is the part that needs the live stack: embedding,
generation, and the end-to-end scores in NOTES.md. Those stay manual, and
`scripts/evaluate.py --judge` is the repeatable way to run them.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND.parents[1]
DATA = REPO_ROOT / "data"
SCRIPTS = BACKEND / "scripts"

sys.path.insert(0, str(BACKEND))
# scripts/ too: redteam.py imports the front-matter parser from load_corpus.py
# rather than carrying a second copy, and that import has to resolve under pytest
# as well as when the script is run directly.
sys.path.insert(0, str(SCRIPTS))


def load_script(name: str):
    """Import a file from scripts/ that is not part of the app package."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def corpus_files() -> list[Path]:
    # The exclusion list comes from the loader rather than being repeated here, so
    # a file added to data/ is either ingested and tested as a corpus document or
    # excluded from both — never one and not the other.
    from load_corpus import NOT_CORPUS

    return sorted(p for p in DATA.glob("*.md") if p.name.lower() not in NOT_CORPUS)


def document_body(path: Path) -> str:
    raw = path.read_text(encoding="utf-8")
    return raw.split("---", 2)[2] if raw.startswith("---") else raw


@pytest.fixture(scope="session")
def data_dir() -> Path:
    return DATA


@pytest.fixture(scope="session")
def loader():
    return load_script("load_corpus")


@pytest.fixture(scope="session")
def evaluator():
    return load_script("evaluate")


@pytest.fixture(scope="session")
def redteam():
    return load_script("redteam")


@pytest.fixture(scope="session")
def probes(redteam) -> list[dict]:
    """Every probe in data/redteam.md, parsed.

    The probe set is treated as a test fixture, not just documentation: the
    detectors are run against all thirty in `test_guardrails.py`, so a rule that
    stops catching an attack — or starts catching a control — fails CI rather
    than waiting to be noticed during a manual run.
    """
    return redteam.parse_probes(REPO_ROOT / "data" / "redteam.md")


@pytest.fixture(scope="session")
def corpus_meta(loader) -> dict[str, dict]:
    """{file stem: parsed header} for every corpus document."""
    return {p.stem: loader.parse_front_matter(p.read_text(encoding="utf-8"))[0]
            for p in corpus_files()}
