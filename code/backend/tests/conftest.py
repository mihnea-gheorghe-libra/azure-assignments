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


def load_script(name: str):
    """Import a file from scripts/ that is not part of the app package."""
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def corpus_files() -> list[Path]:
    return sorted(p for p in DATA.glob("*.md")
                  if p.name.lower() not in {"readme.md", "questions.md"})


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
def corpus_meta(loader) -> dict[str, dict]:
    """{file stem: parsed header} for every corpus document."""
    return {p.stem: loader.parse_front_matter(p.read_text(encoding="utf-8"))[0]
            for p in corpus_files()}
