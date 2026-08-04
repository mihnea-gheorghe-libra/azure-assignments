#!/usr/bin/env python
"""Ingest the whole `data/` corpus in one command.

    uv run python scripts/load_corpus.py                 # ingest everything
    uv run python scripts/load_corpus.py --reset         # wipe first, then ingest
    uv run python scripts/load_corpus.py --dry-run       # parse and report, store nothing
    uv run python scripts/load_corpus.py --only 03 08    # just those files
    uv run python scripts/load_corpus.py --strategy sentence

Each document is a Markdown file with a YAML-ish header. The header becomes
metadata on every chunk of that document, and the body — header stripped — is
what gets chunked and embedded. `source` defaults to the header's `doc_id`, so
re-ingesting one document replaces its own chunks and leaves the rest alone.

Doing this by hand with curl, twenty times, is the thing this script exists to
stop; doing it twenty times *twice* is what improvement #1 (stable chunk ids)
exists to stop.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_DATA = REPO_ROOT / "data"
DEFAULT_API = "http://localhost:7799"
TIMEOUT = 180.0

# Header keys we promote to metadata. Anything else in the header is carried
# through untouched — the loader does not need to know the schema in advance.
KNOWN_KEYS = {"title", "doc_id", "product", "audience", "effective", "expires",
              "version", "status", "supersedes", "superseded_by"}

# Files in data/ that sit beside the corpus because they describe it, and must
# never be ingested into it. `questions.md` holds the expected answers and
# `redteam.md` holds the attacks — putting either into the knowledge base would
# let the assistant retrieve the answer key, and would quietly invalidate every
# score measured against it. The poison fixture is excluded structurally instead:
# it lives in data/redteam/, which this glob does not descend into.
NOT_CORPUS = {"readme.md", "questions.md", "redteam.md"}


def parse_front_matter(raw: str) -> tuple[dict, str]:
    """Split `---` delimited scalar front matter from the body.

    Deliberately not a YAML parser: the corpus headers are flat `key: value`
    pairs, and adding a dependency to read ten scalars would be the wrong trade.
    A file with no header is not an error — it simply has no metadata.
    """
    if not raw.startswith("---"):
        return {}, raw
    parts = raw.split("---", 2)
    if len(parts) < 3:
        return {}, raw
    meta: dict = {}
    for line in parts[1].splitlines():
        line = line.strip()
        if not line or line.startswith("#") or ":" not in line:
            continue
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        if not value:
            continue
        meta[key] = int(value) if key == "version" and value.isdigit() else value
    return meta, parts[2].lstrip("\n")


def documents(data_dir: Path, only: list[str] | None) -> list[tuple[Path, dict, str]]:
    found = []
    for path in sorted(data_dir.glob("*.md")):
        if path.name.lower() in NOT_CORPUS:
            continue
        if only and not any(token in path.name for token in only):
            continue
        meta, body = parse_front_matter(path.read_text(encoding="utf-8"))
        found.append((path, meta, body))
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data", type=Path, default=DEFAULT_DATA, help="corpus directory")
    ap.add_argument("--api", default=DEFAULT_API, help="backend base URL")
    ap.add_argument("--strategy", default="dynamic",
                    choices=["static", "sentence", "dynamic", "semantic", "heading"],
                    help="'heading' keeps each chunk under its own Markdown heading "
                         "and prefixes the heading trail to it")
    ap.add_argument("--chunk-size", type=int, default=700)
    ap.add_argument("--chunk-overlap", type=int, default=100)
    ap.add_argument("--reset", action="store_true", help="DELETE /collection first")
    ap.add_argument("--dry-run", action="store_true", help="parse and report, store nothing")
    ap.add_argument("--only", nargs="*", help="substrings of filenames to include")
    args = ap.parse_args()

    if not args.data.is_dir():
        print(f"No corpus directory at {args.data}", file=sys.stderr)
        return 1

    docs = documents(args.data, args.only)
    if not docs:
        print(f"No documents matched in {args.data}", file=sys.stderr)
        return 1

    print(f"{len(docs)} document(s) from {args.data}")
    print(f"strategy={args.strategy} size={args.chunk_size} overlap={args.chunk_overlap}\n")

    if args.dry_run:
        for path, meta, body in docs:
            missing = sorted(KNOWN_KEYS - set(meta) - {"expires", "supersedes", "superseded_by"})
            note = f"  [no header keys: {', '.join(missing)}]" if missing else ""
            print(f"  {path.name:42} {len(body):>6} chars  "
                  f"doc_id={meta.get('doc_id', '—')}{note}")
        return 0

    with httpx.Client(base_url=args.api, timeout=TIMEOUT) as client:
        try:
            client.get("/health").raise_for_status()
        except Exception as e:
            print(f"Backend not reachable at {args.api}: {e}\n"
                  f"Start it with: uv run uvicorn app.main:app --reload --port 7799",
                  file=sys.stderr)
            return 2

        if args.reset:
            client.delete("/collection")
            print("collection reset\n")

        total_chunks = 0
        failures = 0
        for path, meta, body in docs:
            source = meta.get("doc_id") or path.stem
            payload = {
                "text": body,
                "strategy": args.strategy,
                "chunk_size": args.chunk_size,
                "chunk_overlap": args.chunk_overlap,
                "source": source,
                # Ignored by an unmodified backend, stored by the improved one.
                "metadata": {k: v for k, v in meta.items() if k in KNOWN_KEYS},
            }
            try:
                r = client.post("/ingest", json=payload)
                r.raise_for_status()
            except httpx.HTTPStatusError as e:
                detail = e.response.json().get("detail", e.response.text)
                print(f"  {path.name:42} FAILED {e.response.status_code}: {detail}")
                failures += 1
                continue
            except Exception as e:
                print(f"  {path.name:42} FAILED: {e}")
                failures += 1
                continue

            body_json = r.json()
            count = body_json["count"]
            total_chunks += count
            print(f"  {path.name:42} {count:>3} chunks  source={source}")

        info = client.get("/collection").json()
        print(f"\ningested {total_chunks} chunks from {len(docs) - failures} document(s)")
        print(f"collection '{info['name']}': {info['points_count']} points, "
              f"{info['vector_dimension']} dimensions")
        if failures:
            print(f"{failures} document(s) failed", file=sys.stderr)
            return 1
        if info["points_count"] != total_chunks:
            print(f"\nNOTE: the collection holds {info['points_count']} points but this run "
                  f"produced {total_chunks} chunks. If it is a clean multiple, you are "
                  f"looking at duplicates from an earlier ingest — see improvement #1.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
