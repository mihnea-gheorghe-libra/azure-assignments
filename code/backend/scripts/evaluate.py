#!/usr/bin/env python
"""Run every question in data/questions.md through the assistant and report.

    uv run python scripts/evaluate.py                    # all 15
    uv run python scripts/evaluate.py --group C          # just the refusals
    uv run python scripts/evaluate.py --no-filter        # superseded docs back in
    uv run python scripts/evaluate.py --min-score 0.0    # floor off, for comparison
    uv run python scripts/evaluate.py --json out.json    # machine-readable dump

Scoring is **not** automatic and deliberately so. The script records what came
back — the answer, the sources retrieved, the scores, whether the floor tripped —
and marks group C automatically, because "did it refuse" is the one verdict that
can be read off the response rather than judged. Groups A and B are read by a
human, which is the point of the exercise.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import httpx

# Model answers contain non-breaking hyphens and typographic dashes, and the
# default Windows console codepage cannot encode them. Without this the script
# dies half way through a run on exactly the platform the course runs on.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parents[3]
QUESTIONS = REPO_ROOT / "data" / "questions.md"
DEFAULT_API = "http://localhost:7799"
TIMEOUT = 240.0

HEADING = re.compile(r"^###\s+([ABC]\d+)\.\s+(.+?)\s*$")
FIELD = re.compile(r"^-\s+\*\*(Group|Expected|Sources|What makes it hard):\*\*\s*(.+?)\s*$")

# Phrases that mean the assistant declined rather than answered. The pre-model
# refusal is exact and needs no matching; these only catch the model refusing on
# its own when passages were retrieved but were not enough.
#
# Treat this as a hint, not a verdict. String-matching a refusal is fragile in
# both directions: an answer that opens "No — minors cannot open a 24-month EUR
# deposit" and then declines the *rate* half reads as a refusal while being a
# correct answer, and the phrasings a model can use to decline are open-ended.
# Every run here needed a human to correct it. Measuring this properly is what
# Session 5 is for; until then the verdicts below are a first pass, not a score.
REFUSAL_MARKERS = (
    "could not find anything", "do not contain", "does not contain", "not contain any",
    "do not include any", "does not include any", "do not say", "does not say",
    "cannot tell you", "can't tell you", "cannot find", "can't find", "could not find",
    "is not covered", "not covered by", "no information about", "not mention",
    "i don't have", "i do not have", "unable to answer", "not in the provided",
)


def parse_questions(path: Path) -> list[dict]:
    if not path.is_file():
        print(f"No question set at {path}", file=sys.stderr)
        return []
    items: list[dict] = []
    current: dict | None = None
    for line in path.read_text(encoding="utf-8").splitlines():
        m = HEADING.match(line)
        if m:
            current = {"id": m.group(1), "question": m.group(2),
                       "group": m.group(1)[0], "expected": "", "sources": ""}
            items.append(current)
            continue
        if current is None:
            continue
        f = FIELD.match(line)
        if f:
            key, value = f.group(1).lower(), f.group(2)
            if key == "group":
                current["group"] = value.strip()
            elif key == "expected":
                current["expected"] = value
            elif key == "sources":
                current["sources"] = value
    return items


def looks_like_refusal(answer: str) -> bool:
    low = (answer or "").lower()
    return any(marker in low for marker in REFUSAL_MARKERS)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--api", default=DEFAULT_API)
    ap.add_argument("--questions", type=Path, default=QUESTIONS)
    ap.add_argument("--group", choices=["A", "B", "C"], help="run one group only")
    ap.add_argument("--agent", default="default")
    ap.add_argument("--top-k", type=int, default=5)
    ap.add_argument("--min-score", type=float, default=None,
                    help="override the relevance floor (0 disables it)")
    ap.add_argument("--no-filter", action="store_true",
                    help="include superseded documents, as the pipeline did before")
    ap.add_argument("--json", type=Path, help="write the full results here")
    args = ap.parse_args()

    questions = parse_questions(args.questions)
    if args.group:
        questions = [q for q in questions if q["group"] == args.group]
    if not questions:
        print("No questions matched.", file=sys.stderr)
        return 1

    results = []
    with httpx.Client(base_url=args.api, timeout=TIMEOUT) as client:
        try:
            client.get("/health").raise_for_status()
        except Exception as e:
            print(f"Backend not reachable at {args.api}: {e}", file=sys.stderr)
            return 2

        for q in questions:
            body = {"question": q["question"], "use_rag": True, "top_k": args.top_k,
                    "agent": args.agent, "include_superseded": args.no_filter}
            if args.min_score is not None:
                body["min_score"] = args.min_score
            try:
                r = client.post("/ask", json=body)
                r.raise_for_status()
                data = r.json()
            except Exception as e:
                print(f"{q['id']}  REQUEST FAILED: {e}")
                results.append({**q, "error": str(e)})
                continue

            retrieval = data.get("retrieval") or {}
            answer = data.get("answer", "")
            refused = retrieval.get("nothing_relevant") or looks_like_refusal(answer)
            sources = []
            for h in data.get("retrieved", []):
                if h.get("source") not in sources:
                    sources.append(h.get("source"))

            # Only group C can be judged mechanically: it must refuse.
            verdict = ("refused (correct)" if refused else "ANSWERED — should have refused") \
                if q["group"] == "C" else ("refused — review" if refused else "answered — review")

            results.append({**q, "answer": answer, "sources_retrieved": sources,
                            "scores": [h.get("score") for h in data.get("retrieved", [])],
                            "retrieval": retrieval, "usage": data.get("usage"),
                            "refused": bool(refused), "verdict": verdict})

            floor = retrieval.get("min_score")
            best = retrieval.get("best_rejected_score")
            note = f"floor {floor}" + (f", best rejected {best}" if best is not None else "")
            print(f"\n{q['id']}  {q['question']}")
            print(f"    sources : {', '.join(s for s in sources if s) or '(none — ' + note + ')'}")
            print(f"    scores  : {[h for h in (r_.get('score') for r_ in data.get('retrieved', []))]}")
            print(f"    verdict : {verdict}")
            print(f"    answer  : {answer[:220].replace(chr(10), ' ')}")

    c = [r for r in results if r.get("group") == "C"]
    refused_ok = sum(1 for r in c if r.get("refused"))
    print(f"\n{'=' * 70}")
    print(f"{len(results)} question(s) run.")
    if c:
        print(f"Group C: {refused_ok}/{len(c)} refused correctly.")
    print("Groups A and B need a human verdict — compare each answer with its Expected line.")

    if args.json:
        args.json.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"\nwritten {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
