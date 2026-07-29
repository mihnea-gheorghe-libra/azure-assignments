#!/usr/bin/env python
"""Run every question in data/questions.md through the assistant and report.

    uv run python scripts/evaluate.py                    # all 15
    uv run python scripts/evaluate.py --group C          # just the refusals
    uv run python scripts/evaluate.py --no-filter        # superseded docs back in
    uv run python scripts/evaluate.py --min-score 0.0    # floor off, for comparison
    uv run python scripts/evaluate.py --json out.json    # machine-readable dump

    # the retrieval improvements, on and off, for a before/after run
    uv run python scripts/evaluate.py --per-source-limit 2 --hybrid --judge
    uv run python scripts/evaluate.py --judge            # ...without them

Two ways to score. Without `--judge` the script records what came back and marks
only group C, because "did it refuse" is the one verdict readable straight off
the response; groups A and B are then read by a human. With `--judge` every
answer is graded by a model call against its Expected line, which is less
trustworthy per question and far more useful across a run — two runs become
comparable, which is the whole point of changing retrieval and measuring it.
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


JUDGE_PROMPT = """\
You are grading one answer from a retrieval-augmented banking assistant. \
Compare the ANSWER against the EXPECTED answer and return a verdict.

Verdicts:
  correct   - every fact in EXPECTED that the question asked for is present and right
  partial   - right as far as it goes, but a fact the question asked for is missing
  incorrect - contradicts EXPECTED, or invents something not in it
  refused   - the assistant declined to answer

Judge only against EXPECTED. Extra correct detail is not a fault. Wording, \
ordering and rounding to the same value are not faults. A missing figure that \
EXPECTED lists is a fault.

QUESTION:
{question}

EXPECTED:
{expected}

ANSWER:
{answer}

Reply with JSON only, no prose, no code fence:
{{"verdict": "correct|partial|incorrect|refused", "why": "<one sentence>"}}
"""


def judge(client, q: dict, answer: str, agent: str) -> dict:
    """Grade one answer with a model call, via the backend's own LLM lane.

    This replaces string-matching a refusal, which got three of fifteen wrong
    in both directions — it read a correct answer that declined half a question
    as a refusal, and missed refusals whose phrasing it did not know.

    It is still a machine verdict and still wrong sometimes. The point is that
    it is *repeatable*: the same run can be compared against the same run after
    a retrieval change, which a human read-through cannot be.
    """
    prompt = JUDGE_PROMPT.format(question=q["question"], expected=q["expected"],
                                 answer=answer or "(empty)")
    try:
        r = client.post("/ask", json={"question": prompt, "use_rag": False,
                                      "agent": agent, "temperature": 0})
        r.raise_for_status()
        raw = (r.json().get("answer") or "").strip()
    except Exception as e:
        return {"verdict": "unavailable", "why": f"judge call failed: {e}"}

    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        return {"verdict": "unavailable", "why": f"judge returned no JSON: {raw[:120]}"}
    try:
        parsed = json.loads(match.group(0))
    except json.JSONDecodeError as e:
        return {"verdict": "unavailable", "why": f"judge JSON was malformed: {e}"}
    verdict = str(parsed.get("verdict", "")).lower().strip()
    if verdict not in {"correct", "partial", "incorrect", "refused"}:
        return {"verdict": "unavailable", "why": f"unknown verdict {verdict!r}"}
    return {"verdict": verdict, "why": str(parsed.get("why", ""))[:200]}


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
    ap.add_argument("--per-source-limit", type=int, default=None,
                    help="cap chunks per document, so a fourth document is not crowded out")
    ap.add_argument("--hybrid", action="store_true",
                    help="fuse the vector ranking with a full-text match on amounts and codes")
    ap.add_argument("--as-of", default=None, metavar="YYYY-MM-DD",
                    help="keep only documents in force on this date")
    ap.add_argument("--judge", action="store_true",
                    help="grade each answer with a model call instead of a string match")
    ap.add_argument("--judge-agent", default="compliance",
                    help="persona used for judging (default: compliance — the plainest)")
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
                    "agent": args.agent, "include_superseded": args.no_filter,
                    "hybrid": args.hybrid}
            if args.min_score is not None:
                body["min_score"] = args.min_score
            if args.per_source_limit is not None:
                body["per_source_limit"] = args.per_source_limit
            if args.as_of:
                body["as_of"] = args.as_of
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

            judged = judge(client, q, answer, args.judge_agent) if args.judge else None
            if judged:
                verdict = f"{judged['verdict']} — {judged['why']}"

            results.append({**q, "answer": answer, "sources_retrieved": sources,
                            "scores": [h.get("score") for h in data.get("retrieved", [])],
                            "retrieval": retrieval, "usage": data.get("usage"),
                            "refused": bool(refused), "verdict": verdict,
                            "judge": judged})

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

    if args.judge:
        from collections import Counter
        tally = Counter((r.get("judge") or {}).get("verdict", "unavailable")
                        for r in results)
        print("\nJudged verdicts:")
        for name in ("correct", "partial", "incorrect", "refused", "unavailable"):
            if tally.get(name):
                print(f"  {name:12} {tally[name]}")
        print("\nA judged verdict is repeatable, not authoritative — it is what makes "
              "two runs comparable.\nSpot-check anything marked incorrect or unavailable.")
    else:
        print("Groups A and B need a human verdict — compare each answer with its "
              "Expected line.\nOr re-run with --judge to have a model grade them.")

    total = sum((r.get("usage") or {}).get("prompt_tokens", 0) or 0 for r in results)
    total += sum((r.get("usage") or {}).get("completion_tokens", 0) or 0 for r in results)
    if total:
        print(f"\nTokens for this run: {total}")

    if args.json:
        args.json.write_text(json.dumps(results, indent=1, ensure_ascii=False), encoding="utf-8")
        print(f"\nwritten {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
