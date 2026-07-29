# Libra Assist — project notes

**Corpus:** 16 fabricated documents on retail deposits and savings, in [`data/`](data/).
**Stack for every number below:** API on the host (`uvicorn`, identity lane after
`az login`), Qdrant and the console in Docker, `gpt-5-mini` + `text-embedding-3-small`
on the `ai-academy-foundry` project. Chunking `dynamic`, size 700, overlap 100 → **66
chunks from 16 documents**, 1536 dimensions.

Reproduce with:

```bash
uv run python scripts/load_corpus.py --reset     # ingest the corpus
uv run python scripts/evaluate.py                # run the 15 questions
uv run python scripts/evaluate.py --no-filter --min-score 0.0   # ...as the pipeline was before
```

---

## The four improvements, and why those

### Ingestion 1 — stable chunk ids (`app/vectorstore.py`)

`upsert()` minted a fresh `uuid.uuid4()` for every chunk, so ingesting a document twice
stored it twice. With 16 documents that is not a curiosity, it is the normal case: every
time I edited a document and re-ran the loader, the old version stayed in the collection
and competed with the new one.

The id is now `uuid5(namespace, f"{source}:{index}")`, which makes the write idempotent.
A `_prune_tail` call handles the case the id scheme alone does not: if a document gets
*shorter*, chunks past the new end keep their old ids and would survive as orphans.

**Chosen first because everything else depends on it.** Measuring a retrieval change is
meaningless if re-ingesting between measurements changes the corpus size.

### Ingestion 2 — real metadata in the payload (`app/vectorstore.py`, the loader)

The payload held `text`, `index`, `strategy`, `source`, `ingested_at`. The document
header — title, product, audience, effective date, version, status — was parsed by
nobody and stored nowhere.

Now the loader parses the YAML header and `/ingest` accepts a `metadata` object that
lands in the payload. Reserved keys are protected, so a stray `source:` in a document
header cannot overwrite the one the store manages.

**Chosen because nothing can be filtered by what was never stored** — this is what makes
the retrieval work below possible at all, and on its own it changes nothing.

### Retrieval 1 — a relevance floor (`app/vectorstore.py`, `app/main.py`)

`/search` returned the *k* nearest vectors whatever their scores, which in a non-empty
collection is always exactly *k* rows. There was no state meaning "found nothing".

Now hits below `RETRIEVAL_MIN_SCORE` (**0.45**) are reported as rejected rather than
returned, and `/ask` refuses **before the model call** when nothing clears the floor —
returning the floor and the best rejected score so the refusal can explain itself.

Refusing in the API rather than trusting the persona is deliberate. There is nothing to
ground an answer in, so a model call could only produce something ungrounded; and it
costs tokens to find that out.

**Where 0.45 comes from.** Across the 15-question set, genuine questions score
0.5854–0.7452 at rank 1, and the three out-of-scope questions score 0.2559, 0.3817 and
0.4573. The gap between 0.4573 and 0.5854 is where the floor has to sit, and 0.45 is at
the bottom of it. That is thinner than it looks and it is the pipeline's weakest number —
see *what is still wrong*.

### Retrieval 2 — metadata filters, superseded excluded by default

`search()` takes a `filters` dict of exact matches, and `include_superseded` (default
**false**) adds `must_not status=superseded`.

This is the corpus's central trap. The 2025 and 2026 rate sheets have the same structure,
same headings, same currencies — only the numbers differ — so they embed almost
identically and cosine has no reason to prefer either. Points ingested without metadata
have no `status` field and are unaffected by the condition, so the change is backwards
compatible with ad-hoc `/ingest`.

---

## Before and after, with real numbers

### The duplicate-ingest bug

| Loader runs | Points before | Points after |
|---|---|---|
| 1st (`--reset`) | 66 | 66 |
| 2nd (no reset) | **132** | **66** |
| 3rd (no reset) | 198 (extrapolated) | **66** |

### The headline case — "What is the interest rate on a 12-month RON term deposit?"

The superseded 2025 sheet **outranked** the current one, by 0.0015:

| Rank | Before | | After | |
|---|---|---|---|---|
| 1 | `dep-rates-2025` *(superseded)* | **0.6995** | `dep-rates-2026` | 0.6980 |
| 2 | `dep-rates-2026` | 0.6980 | `dep-rates-2026` | 0.6167 |
| 3 | `dep-rates-2026` | 0.6163 | `dep-penalties` | 0.6147 |
| 4 | `dep-penalties` | 0.6159 | `dep-overview` | 0.5831 |
| 5 | `dep-rates-2025` *(superseded)* | 0.6146 | `dep-overview` | 0.5768 |

**Before**, the answer hedged across both years — *"6.40% for deposits opened on or after
1 Jan 2026, and was 5.85% for deposits opened between 1 Jan–31 Dec 2025… for 2025
premiums add 0.25 percentage points"* — technically true, useless to a customer asking
what the rate is, and built on a document that is not in force.

**After**: *"The 12-month RON term deposit rate (Standard tier) is 6.40% p.a. For deposits
of 100,000 RON or more you add 0.35 percentage points, giving 6.75%."*

Nothing about the model, the prompt or the persona changed. One `must_not` clause did it.

### Across all 15 questions

| | Before | After |
|---|---|---|
| Questions whose context contained a **superseded** document | **6 / 15** | **0 / 15** |
| Group C (must refuse) answered correctly | 2 / 3 | **3 / 3** |
| Group C refused *by the pipeline*, without a model call | 0 / 3 | **2 / 3** |
| Total tokens for the 15-question run | 23,460 | **19,643** (−16%) |
| Tokens spent on C1 and C3 | 1,746 + 1,291 | **0 + 0** |

The one that matters most is C2, *"Can I buy shares or investment funds through my
savings account?"* Before, the assistant answered confidently and wrongly, reasoning from
the passage that says the savings account cannot make payments to third parties:

> **No.** Libra Savings Plus is a holding savings account and cannot be used for payments
> to third parties (so you can't use it directly for buying shares or investment funds).

That is a fabricated policy statement assembled from an adjacent fact. It is precisely
the failure the corpus was built to provoke.

---

## The 15 questions, honestly scored

Full detail in [`data/questions.md`](data/questions.md). **12 correct, 2 partially
correct, 1 correct for the wrong reason.**

| Group | Result |
|---|---|
| **A** · simple retrieval (7) | 7/7 correct |
| **B** · multi-step (5) | 3/5 correct, 2 partial |
| **C** · must refuse (3) | 3/3 refused, but one of them only because the model was careful |

### The two partial failures share one cause

**B2** (break a deposit early — needs the penalty band, the rate, the fee and the tax)
got the band, the 2.56% and the 75 RON fee right, then said the withholding rate was not
in the context. It is, in `dep-interest-tax`, which was not retrieved.

**B5** (savings tier versus a 12-month deposit) got the tier right, then claimed *"the
documents do not include the bank's current 12-month term deposit rate"*. They do, in
`dep-rates-2026`, which was not retrieved.

Both need four documents. `top_k=5` returned five chunks drawn from three, and the fourth
document lost. Neither is a reasoning failure — in both cases the model reported the gap
honestly instead of inventing a number, which is the persona doing its job. But the
answer is still incomplete, and no amount of prompt work fixes it, because the fact never
reached the prompt.

---

## The frontend

The course console's Chat screen, rebuilt into a conversational surface
([`code/frontend/`](code/frontend/README.md)).

- **Multi-turn is the browser's job**, because `/ask` is stateless. The last two
  exchanges are folded into the next question. `and for EUR?` sent alone retrieves
  nothing (best score 0.4395, below the floor) and the assistant says so; sent with one
  turn of history it retrieves the 2026 sheet and answers 2.25%. The turn count is a
  selector so that difference can be demonstrated live.
- **Sources are shown per document**, not per chunk — title, effective date, best score,
  and a badge if superseded.
- **Refusals are drawn differently** from answers: gold border, and a banner naming the
  best rejected score and the floor it fell under.
- **Answers can be spoken.** Every reply has a *listen* button that posts the answer to
  `/tools/speak` and plays the WAV Azure AI Speech returns. See *A fifth voice, and an
  actual one* below.
- The persona selector, RAG toggle, local/Foundry lane and token counts were already
  there and were kept.

---

## A fifth voice, and an actual one

### `noir` — a fifth persona, with its instructions living in Foundry

The four course personas vary tone within a narrow band. `noir.json` pushes the
behaviour-is-data claim harder: **Libra Noir** is a 1940s private investigator who
treats every deposit question as a case file. It is the same pipeline, the same
retrieval and the same corpus — only the JSON differs.

The style rules are where the interesting constraint sits. A voice this strong is
exactly the voice that would round 2.56% to "a number that hurt", so the rules separate
the two explicitly: *atmosphere is free, numbers are evidence*, each answer must open by
naming the case and **close with the answer stated straight, no metaphor**, so the
customer cannot misread the fiction as the fact. Asked what breaking a 12-month RON
deposit after seven months costs, it returns the file in character and still lands on
40% of the contracted rate, 2.56% p.a., the 75 RON fee, the Premium waiver and the
pre-2026 exemption — with citations.

It is deployed to the **Foundry Agent Service**, so its instructions live in Azure
rather than only on disk:

```bash
curl -X POST http://localhost:7799/agents/noir/deploy   # -> asst_TSf3Kc4aDFzh3yN4BIrNH7mJ
```

`/agents` then reports `noir` as `runs_on: both`, and `/ask` with
`"agent_mode": "foundry"` returns `agent.mode: "foundry"`, `provider:
azure-foundry-agent` and `system_prompt: "(stored in Foundry with the agent
definition)"` — the honest answer, because at that point this process no longer holds
the instructions. Deploying publishes to both Foundry surfaces (`/assistants`, which
executes, and `/agents`, which the portal lists), so the agent is visible in the portal
as well as runnable from here.

### Text to speech, and the region that costs an afternoon

Read-aloud uses the existing `/tools/speak` (Azure AI Speech over plain REST). A Foundry
*AIServices* resource is multi-service, so the chat key already covers Speech and no new
credential was needed.

What was needed was the right **region**, and this is worth writing down because the
failure is silent and misleading. `AZURE_LOCATION` defaults to `swedencentral` in
`config.py`; the `ai-academy-foundry` resource is actually in **francecentral**. The
Speech hostname is regional, so a perfectly valid key aimed at
`swedencentral.tts.speech.microsoft.com` comes back **HTTP 401 with an empty body** —
indistinguishable, from the outside, from a bad key. Two hours are available to be lost
here.

The fix is one line in `.env` (`AZURE_SPEECH_REGION=francecentral`). The lasting fix is
in `app/services/speech.py`: a 401 now says which region was used and that a region
mismatch, not a bad key, is the usual cause — the same principle as the relevance floor,
that a failure should explain itself rather than merely occur.

> Confirm the region rather than assuming it: `az cognitiveservices account list -o table`.

---

## What is still wrong

**The floor is one number doing a job that needs two.** 0.45 sits in a gap only 0.128
wide, and C2's best chunk scored 0.4573 — it cleared by 0.007. Raise the floor to catch
it and A5 (0.5854 at rank 1, with rank 3 at 0.4503) starts losing real passages. A single
global threshold cannot separate these; a relative one — reject when rank 1 is not
meaningfully ahead of the corpus mean — probably can, and I have not tried it.

**Multi-document questions fail silently at `top_k`.** B2 and B5 are the demonstration.
Raising `top_k` is the cheap fix and the wrong one: it spends context on near-duplicate
chunks. The right fix is to let the agent notice a missing fact and search again for it,
which is Session 6's tools. These two questions were written to make that comparison
measurable.

**Chunking still ignores structure.** Improvements #3 and #4 from the assignment —
heading-aware chunking, never splitting a table — are not implemented. `16-fees-and-charges.md`
is a 16-row table and `dynamic` cuts it in the middle, so a retrieved chunk can be rows of
numbers with the header row in a different chunk. It has not produced a wrong answer yet
in these 15 questions, which is luck rather than design.

**Scoring is manual and the automatic verdict is unreliable.** `evaluate.py` string-matches
refusal phrasings and got 3 of 15 wrong in both directions — it read B1's correct answer as
a refusal, and missed two genuine refusals whose wording it did not know. Every verdict in
`questions.md` is a human one. Measuring this properly is what Session 5 is for.

**One question set, written by the same person who wrote the corpus.** Fifteen questions
I designed against documents I designed is the weakest kind of evaluation. It catches
regressions; it does not tell me how the assistant behaves on a question neither of us
anticipated.

### What I would do next, in order

1. Replace the fixed floor with a relative one, and re-run the 15 to see what it costs.
2. Heading-aware chunking, so the fee table stops being cut — improvement #4.
3. Let the agent re-query when it notices a missing fact, and re-run B2 and B5 as the
   before/after.
4. Have someone else write 15 questions against this corpus without seeing the current
   ones.
