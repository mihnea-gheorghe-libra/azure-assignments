"""Chunking strategies — the first decision of every RAG pipeline, made visible.

Five strategies, deliberately spanning the sophistication spectrum:

  static    fixed character windows; cheap, ignores meaning (splits mid-sentence)
  sentence  groups of N sentences; trivially readable boundaries
  dynamic   structure-aware packing: paragraphs -> sentences packed to a size
            budget with overlap; never cuts inside a sentence unless forced
  semantic  sentence embeddings; a new chunk starts where adjacent cosine
            similarity drops below a threshold — meaning-aware, costs embeddings
  heading   Markdown structure: split on headings, keep each heading with its
            body, and prefix every chunk with its heading trail

Two project changes live here, both aimed at damage the earlier version did to
this corpus:

  * **atomic blocks** — a Markdown table or a numbered list is no longer treated
    as prose. Tables are split between rows with the header row repeated, and a
    list item is never cut in half. Previously a table contained no sentence
    punctuation, so it arrived as one oversize "sentence" and was hard-split at
    a raw character offset: five of the eighteen rows of the fee schedule ended
    up in a chunk with no header row, which is rows of numbers with no idea what
    they charge for.
  * **an overlap that cannot stall** — `overlap >= size` made the static window
    step by one character, returning one chunk per character of input.
"""
from __future__ import annotations

import math
import re
from typing import Callable

SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")
PARAGRAPH_SPLIT = re.compile(r"\n\s*\n")

# Structure markers. A "block" is a run of lines that means nothing once cut.
TABLE_LINE = re.compile(r"^\s*\|.*\|\s*$")
TABLE_SEPARATOR = re.compile(r"^\s*\|[\s|:-]+\|\s*$")
LIST_ITEM = re.compile(r"^\s*(?:\d+[.)]|[-*+])\s+\S")
HEADING_LINE = re.compile(r"^(#{1,6})\s+(.+?)\s*$")

EmbedFn = Callable[[list[str]], list[list[float]]]


def split_sentences(text: str) -> list[str]:
    parts = [s.strip() for s in SENTENCE_END.split(text)]
    return [s for s in parts if s]


def cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


# An upper bound on the work a single request may cause. The pathological input
# is a small window with a nearly equal overlap: size 50 / overlap 49 steps one
# character at a time, so a 200 kB document becomes 200,000 chunks — and on
# /ingest, 200,000 embedding calls. Refusing loudly is better than billing for it.
MAX_CHUNKS = 5000


def _effective_step(size: int, overlap: int) -> int:
    """Window step that always makes progress.

    Clamping `overlap` to `size - 1` guarantees a step of at least one, so the
    window can never stall or run backwards. It does *not* bound the output —
    an overlap of `size - 1` legitimately means "step one character". That bound
    is `validate_params`, which the dispatcher applies before any work starts.
    """
    size = max(1, size)
    overlap = max(0, min(overlap, size - 1))
    return max(1, size - overlap)


def validate_params(text_length: int, strategy: str, size: int, overlap: int) -> None:
    """Reject parameter combinations that would produce absurd amounts of work.

    Raised as `ValueError`, which the API turns into a 422 — the caller gets to
    know what was wrong with the request rather than waiting on a timeout.
    """
    if strategy not in ("static", "dynamic", "heading"):
        return
    if overlap >= size:
        raise ValueError(
            f"chunk_overlap ({overlap}) must be smaller than chunk_size ({size}) — "
            "an overlap at or above the window size advances one character at a time."
        )
    estimated = text_length // _effective_step(size, overlap)
    if estimated > MAX_CHUNKS:
        raise ValueError(
            f"these parameters would produce about {estimated} chunks from "
            f"{text_length} characters, over the {MAX_CHUNKS} limit — "
            "increase chunk_size, reduce chunk_overlap, or ingest less text at once."
        )


# --- structure detection -------------------------------------------------------

def is_table(block: str) -> bool:
    """A Markdown table: at least two lines, and mostly pipe-delimited rows."""
    lines = [ln for ln in block.splitlines() if ln.strip()]
    if len(lines) < 2:
        return False
    piped = sum(1 for ln in lines if TABLE_LINE.match(ln))
    return piped >= 2 and piped >= len(lines) * 0.8


def is_list(block: str) -> bool:
    """A numbered or bulleted list: at least two lines that open an item."""
    lines = [ln for ln in block.splitlines() if ln.strip()]
    if len(lines) < 2:
        return False
    return sum(1 for ln in lines if LIST_ITEM.match(ln)) >= 2


def split_table(block: str, size: int) -> list[str]:
    """Split a table between rows, repeating the header on every piece.

    A row is meaningless without the header that names its columns, so the
    header travels with every group of rows. If the whole table fits, it is
    returned whole and nothing is repeated.
    """
    lines = [ln for ln in block.splitlines() if ln.strip()]
    if len(lines) <= 1 or len(block) <= size:
        return [block.strip()]

    header: list[str] = []
    body_start = 0
    if TABLE_LINE.match(lines[0]):
        header.append(lines[0])
        body_start = 1
        if len(lines) > 1 and TABLE_SEPARATOR.match(lines[1]):
            header.append(lines[1])
            body_start = 2

    head_text = "\n".join(header)
    head_len = len(head_text) + 1 if head_text else 0
    rows = lines[body_start:]
    if not rows:
        return [block.strip()]

    out: list[str] = []
    current: list[str] = []
    current_len = head_len
    for row in rows:
        # A single row wider than the budget still travels with its header:
        # splitting inside a row destroys the cell alignment entirely.
        if current and current_len + len(row) + 1 > size:
            out.append("\n".join(header + current))
            current, current_len = [], head_len
        current.append(row)
        current_len += len(row) + 1
    if current:
        out.append("\n".join(header + current))
    return out


def split_list(block: str) -> list[str]:
    """One unit per list item; a wrapped item keeps its continuation lines."""
    items: list[list[str]] = []
    for line in block.splitlines():
        if LIST_ITEM.match(line) or not items:
            items.append([line])
        else:
            items[-1].append(line)
    return ["\n".join(item).strip() for item in items if "\n".join(item).strip()]


def split_units(paragraph: str) -> list[str]:
    """Decompose a paragraph into the smallest pieces safe to separate.

    Prose splits into sentences. A table stays whole (`split_table` handles it
    when it does not fit). A list splits per item, never inside one.
    """
    paragraph = paragraph.strip()
    if not paragraph:
        return []
    if is_table(paragraph):
        return [paragraph]
    if is_list(paragraph):
        return split_list(paragraph)
    return split_sentences(paragraph)


# --- strategies ---------------------------------------------------------------

def chunk_static(text: str, size: int, overlap: int) -> list[str]:
    """Fixed windows over raw characters. The baseline that cuts words in half."""
    step = _effective_step(size, overlap)
    return [text[i : i + size].strip() for i in range(0, len(text), step) if text[i : i + size].strip()]


def chunk_sentence(text: str, per_chunk: int) -> list[str]:
    """Every N sentences become a chunk."""
    sentences = split_sentences(text)
    n = max(1, per_chunk)
    return [" ".join(sentences[i : i + n]) for i in range(0, len(sentences), n)]


def _pack(units: list[str], size: int, overlap: int) -> list[str]:
    """Pack whole units up to `size`, carrying a tail of ~`overlap` forward.

    Units are joined with a newline when either side is multi-line, so a table
    or list keeps its shape, and with a space for ordinary prose.
    """
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    def join(parts: list[str]) -> str:
        out = parts[0]
        for part in parts[1:]:
            sep = "\n" if ("\n" in out[-80:] or "\n" in part) else " "
            out = f"{out}{sep}{part}"
        return out

    def flush() -> None:
        nonlocal current, current_len
        if not current:
            return
        chunks.append(join(current))
        tail: list[str] = []
        tail_len = 0
        for unit in reversed(current):
            if tail_len + len(unit) > overlap:
                break
            tail.insert(0, unit)
            tail_len += len(unit) + 1
        current = tail
        current_len = tail_len

    for unit in units:
        if len(unit) > size:
            # Oversize on its own. Tables split between rows; anything else
            # falls back to sentences, then to a raw window as a last resort.
            flush()
            if current:
                chunks.append(join(current))
                current, current_len = [], 0
            if is_table(unit):
                chunks.extend(split_table(unit, size))
            else:
                sentences = split_sentences(unit)
                if len(sentences) > 1:
                    chunks.extend(_pack(sentences, size, overlap))
                else:
                    chunks.extend(chunk_static(unit, size, overlap))
            continue
        if current_len + len(unit) + 1 > size:
            flush()
        current.append(unit)
        current_len += len(unit) + 1
    if current:
        chunks.append(join(current))
    # drop overlap-only remnants that merely repeat the previous chunk's tail
    return [c for i, c in enumerate(chunks) if not (i > 0 and c and c in chunks[i - 1])]


def chunk_dynamic(text: str, size: int, overlap: int) -> list[str]:
    """Structure-aware packing: respect paragraphs, pack whole units up to
    `size` characters, carry a tail of ~`overlap` characters forward.

    Units are sentences for prose, whole list items for lists, and the whole
    table for a table — which `_pack` then splits between rows if it must.
    """
    overlap = max(0, min(overlap, max(0, size - 1)))
    chunks: list[str] = []
    pending: list[str] = []

    for paragraph in PARAGRAPH_SPLIT.split(text):
        units = split_units(paragraph)
        if not units:
            continue
        pending.extend(units)
        # A paragraph boundary is a natural flush point when near budget.
        if sum(len(u) + 1 for u in pending) > size * 0.7:
            chunks.extend(_pack(pending, size, overlap))
            pending = []
    if pending:
        chunks.extend(_pack(pending, size, overlap))
    return [c for i, c in enumerate(chunks) if not (i > 0 and c and c in chunks[i - 1])]


def chunk_heading(text: str, size: int, overlap: int) -> list[str]:
    """Split on Markdown headings and keep every chunk under its own heading.

    Two things this buys, both of which the corpus needs. A section is cut at a
    boundary its author chose rather than one a character budget chose; and a
    chunk retrieved on its own still names what it is about, because the heading
    trail is prefixed to it. A passage reading "the fee is 75 RON" is useless
    when the noun it refers to was three chunks earlier.
    """
    overlap = max(0, min(overlap, max(0, size - 1)))
    sections: list[tuple[str, list[str]]] = []
    trail: list[str] = []
    current: list[str] = []
    heading_for_current = ""

    def push() -> None:
        if current and any(line.strip() for line in current):
            sections.append((heading_for_current, current[:]))

    for line in text.splitlines():
        match = HEADING_LINE.match(line)
        if match:
            push()
            current.clear()
            level = len(match.group(1))
            trail = trail[: level - 1]
            trail.append(match.group(2).strip())
            heading_for_current = " › ".join(trail)
        else:
            current.append(line)
    push()

    if not sections:
        return chunk_dynamic(text, size, overlap)

    out: list[str] = []
    for heading, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue
        prefix = f"{heading}\n" if heading else ""
        budget = max(1, size - len(prefix))
        for piece in chunk_dynamic(body, budget, min(overlap, max(0, budget - 1))):
            out.append(f"{prefix}{piece}" if prefix else piece)
    return out


def chunk_semantic(text: str, threshold: float, embed_fn: EmbedFn) -> list[str]:
    """Embed every sentence; start a new chunk where the cosine similarity
    between neighbouring sentences falls below `threshold`."""
    sentences = split_sentences(text)
    if len(sentences) <= 1:
        return sentences
    vectors = embed_fn(sentences)
    chunks: list[list[str]] = [[sentences[0]]]
    for i in range(1, len(sentences)):
        if cosine(vectors[i - 1], vectors[i]) < threshold:
            chunks.append([sentences[i]])       # topic shift detected -> new chunk
        else:
            chunks[-1].append(sentences[i])
    return [" ".join(c) for c in chunks]


# --- dispatcher ---------------------------------------------------------------

STRATEGIES = ("static", "dynamic", "sentence", "semantic", "heading")


def chunk(
    text: str,
    strategy: str,
    *,
    size: int,
    overlap: int,
    per_chunk: int,
    threshold: float,
    embed_fn: EmbedFn | None = None,
) -> list[str]:
    text = text.strip()
    if not text:
        return []
    validate_params(len(text), strategy, size, overlap)
    if strategy == "static":
        return chunk_static(text, size, overlap)
    if strategy == "sentence":
        return chunk_sentence(text, per_chunk)
    if strategy == "dynamic":
        return chunk_dynamic(text, size, overlap)
    if strategy == "heading":
        return chunk_heading(text, size, overlap)
    if strategy == "semantic":
        if embed_fn is None:
            raise ValueError("semantic chunking requires an embedding function")
        return chunk_semantic(text, threshold, embed_fn)
    raise ValueError(f"unknown strategy '{strategy}' — expected one of {STRATEGIES}")
