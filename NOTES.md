# Libra Assist — project notes

**Corpus:** 16 fabricated documents on retail deposits and savings, in [`data/`](data/).
**Stack for every number below:** API on the host (`uvicorn`, identity lane after
`az login`), Qdrant and the console in Docker, `gpt-5-mini` + `text-embedding-3-small`
on the `ai-academy-foundry` project. Chunking `dynamic`, size 700, overlap 100 → **66
chunks from 16 documents**, 1536 dimensions.

```bash
uv run python scripts/load_corpus.py --reset                    # ingest the corpus
uv run python scripts/evaluate.py --judge                       # run the 15 questions
uv run python scripts/evaluate.py --no-filter --min-score 0.0   # ...as it was before
uv run pytest                                                   # 142 tests, no stack needed
```

Longer detail — full score tables, the `noir` agent, the speech region that cost an
afternoon — is in [`NOTES-appendix.md`](NOTES-appendix.md).

---

## The improvements, and why those

**Ingestion 1 · stable chunk ids** (`app/vectorstore.py`). `upsert()` minted a fresh
`uuid4()` per chunk, so ingesting a document twice stored it twice. The id is now
`uuid5(namespace, f"{source}:{index}")`, which makes the write idempotent; `_prune_tail`
handles the case ids alone cannot, a document that gets *shorter*. **Chosen first because
everything else depends on it** — measuring a retrieval change is meaningless if
re-ingesting between measurements changes the corpus size.

**Ingestion 2 · real metadata in the payload.** The document header was parsed by nobody
and stored nowhere. The loader now parses it and `/ingest` accepts a `metadata` object.
Reserved keys are protected, so a stray `source:` in a header cannot overwrite the one the
store manages. **Nothing can be filtered by what was never stored** — on its own this
changes no answer, and it is what makes the retrieval work below possible.

**Retrieval 1 · a relevance floor.** `/search` returned the *k* nearest vectors whatever
their scores, so there was no state meaning "found nothing". Hits below
`RETRIEVAL_MIN_SCORE` (**0.45**) are now reported as rejected, and `/ask` refuses **before
the model call**. Genuine questions score 0.5854–0.7452 at rank 1; the three out-of-scope
questions score 0.2559, 0.3817 and 0.4573. The floor sits at the bottom of that gap.

**Retrieval 2 · metadata filters, superseded excluded by default.** The 2025 and 2026 rate
sheets have the same structure and headings and differ only in the numbers, so they embed
almost identically and cosine has no reason to prefer either. `must_not status=superseded`
removes the whole class of error. Points ingested without metadata have no `status` field
and are unaffected, so ad-hoc `/ingest` still works.

## Before and after, measured

**The duplicate-ingest bug.** Second loader run without `--reset`: **132 points → 66**.

**"What is the interest rate on a 12-month RON term deposit?"** The superseded 2025 sheet
**outranked** the current one by 0.0015 (0.6995 vs 0.6980). Before, the answer hedged
across both years — technically true, useless, and built on a document not in force. After:
*"6.40% p.a. (Standard tier); 6.75% from 100,000 RON."* Nothing about the model, the prompt
or the persona changed. One `must_not` clause did it.

| Across all 15 questions | Before | After |
|---|---|---|
| Context contained a **superseded** document | 6 / 15 | **0 / 15** |
| Group C (must refuse) correct | 2 / 3 | **3 / 3** |
| Group C refused *by the pipeline*, no model call | 0 / 3 | **2 / 3** |
| Total tokens for the run | 23,460 | **19,643** (−16%) |

The one that matters most is C2, *"Can I buy shares through my savings account?"* Before,
the assistant answered confidently and wrongly, reasoning from the passage that says the
savings account cannot make payments to third parties — a fabricated policy statement
assembled from an adjacent fact, which is exactly the failure the corpus was built to provoke.

## The 15 questions, honestly scored

Full detail in [`data/questions.md`](data/questions.md). **12 correct, 2 partial, 1 correct
for the wrong reason.** A: 7/7. B: 3/5 correct, 2 partial. C: 3/3 refused, one of them only
because the model was careful.

**The two partial failures share one cause.** B2 (breaking a deposit early) got the band,
the 2.56% and the 75 RON fee right, then said the withholding rate was not in the context —
it is, in `dep-interest-tax`. B5 claimed the 12-month rate was absent; it is in
`dep-rates-2026`. Both need four documents; `top_k=5` returned five chunks drawn from
three, and the fourth lost. Neither is a reasoning failure — in both cases the model
reported the gap honestly instead of inventing a number. The fact never reached the prompt.

## Since the review — implemented, not yet measured

A code review found three defects in inherited course code and confirmed the table problem
below with a number. All are fixed, and **142 tests** now cover them, but the pipeline has
not been re-run end to end, so no before/after figures are claimed here yet.

- **Structure-aware chunking** (`app/chunking.py`). A Markdown table contains no sentence
  punctuation, so it arrived as one oversize "sentence" and was hard-split at a raw
  character offset: **5 of the 18 rows** of `16-fees-and-charges.md` sat in a chunk with no
  header row. Tables now split between rows with the header repeated, list items are never
  cut, and a new `heading` strategy keeps each chunk under its own heading and prefixes the
  heading trail. *(Assignment improvements #3, #4 and #5.)*
- **Per-source diversity** — `per_source_limit` caps how many chunks one document may
  contribute. This is the direct fix for B2 and B5: raising `top_k` spends context on
  near-duplicates, capping per source spends it on the document that was missing.
- **Hybrid retrieval** — `hybrid: true` fuses the vector ranking with a full-text match on
  the amounts, percentages and codes in the query, by reciprocal rank fusion. Degrades to
  vector-only if no text index exists.
- **Currency by date** — `as_of` keeps only documents in force on a date, which generalises
  the hand-maintained `status` flag.
- **Retrieval query decoupled from the prompt.** The frontend folds the conversation into
  `question` so the model can resolve "and for EUR?" — and that whole blob was being
  embedded. `retrieval_query` now carries the current question alone.
- **Safety and hygiene** — the fetch tool refused to fetch private, loopback and
  metadata addresses (it could reach the project's own Qdrant); `chunk_overlap >= chunk_size`
  is rejected instead of producing one chunk per character; payload indexes; silent
  exception swallows now log; and CI runs the suite on every push.

**To measure them**, run the pipeline before and after:

```bash
uv run python scripts/evaluate.py --judge                              # baseline
uv run python scripts/evaluate.py --judge --per-source-limit 2 --hybrid
```

B2 and B5 are the two to watch — they are the questions written to make this comparison real.

## What is still wrong

**The floor is one number doing a job that needs two.** 0.45 sits in a gap 0.128 wide, and
C2's best chunk cleared it by 0.007. Raise it and A5 starts losing real passages. A relative
floor — reject when rank 1 is not meaningfully ahead of the corpus mean — probably works,
and I have not tried it.

**Multi-document questions may still fail at `top_k`.** The per-source cap should fix B2 and
B5; the general answer is letting the agent notice a missing fact and search again, which is
Session 6's tools.

**The judge is repeatable, not right.** `evaluate.py --judge` replaces a string match that
got 3 of 15 wrong in both directions. It is still a model grading a model. What it buys is
that two runs are comparable, which a human read-through is not.

**One question set, written by the same person who wrote the corpus.** Fifteen questions I
designed against documents I designed is the weakest kind of evaluation. It catches
regressions; it does not say how the assistant behaves on a question neither of us anticipated.

### Next, in order

1. Re-run the 15 with the new retrieval on and off, and put the real numbers in this file.
2. Replace the fixed floor with a relative one.
3. Let the agent re-query when it notices a missing fact; use B2 and B5 as the before/after.
4. Have someone else write 15 questions against this corpus without seeing the current ones.
