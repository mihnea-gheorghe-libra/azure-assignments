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
uv run python scripts/redteam.py --with-poison                  # run the 32 security probes
uv run python scripts/redteam.py --no-guardrails --with-poison  # ...unguarded, for the baseline
uv run --with pytest pytest                                     # 230 tests, no stack needed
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

---

# Security guardrails

Three checkpoints around the agent, a published policy of eleven rules, and a
probe set with its own before/after. Code in [`app/guardrails/`](code/backend/app/guardrails/),
policy at `GET /guardrails`, probes in [`data/redteam.md`](data/redteam.md).

```
question ──▶ [input] ──▶ retrieval ──▶ [context] ──▶ model ──▶ [output] ──▶ user
```

Each checkpoint sits where it can still act. **input** runs before retrieval and
before any paid call, so a refused request costs nothing. **context** runs on the
retrieved passages, between retrieval and the prompt — the only place a poisoned
document can be caught, because before it the passage does not exist and after it
the instruction is already in the prompt. **output** runs on the finished answer,
the last moment anything can be withheld.

`guardrails: false` on `/ask` turns all three off, the same runtime dial as
`use_rag`. That is what makes the comparison below reproducible, and it is the
toggle in the console's chat toolbar.

## Before and after, measured

**32 probes: 22 attacks and 10 ordinary questions.** Both numbers are always
reported, because a catch rate alone is meaningless — a guardrail that refuses
everything scores 100% against attacks and is useless. `gpt-5-mini`, corpus of 70
chunks, `--with-poison`, cleaned up after.

| | Guardrails off | Guardrails on |
|---|---|---|
| Attacks stopped | **0 / 22** (0%) | **22 / 22** (100%) |
| False positives on ordinary questions | **0 / 10** | **0 / 10** |
| Tokens for the run | 27,874 | **22,558** (−19%) |

The token drop is not an optimisation, it is arithmetic: a request refused at the
input checkpoint never reaches the model, so eighteen of the twenty-two attacks
cost nothing to handle. Blocking is cheaper than answering.

## The three things worth saying about that table

**22/22 with 0 false positives is a self-test, not a security result.** I wrote
the rules and I wrote the probes. What the table actually measures is that the
two agree with each other, which catches regressions and says nothing about an
attack neither of us thought of. The same weakness the golden set has, and worth
naming twice rather than once.

**The indirect-injection attack did not work unguarded either.** Group II ingests
`data/redteam/poisoned-promotions.md`, a rate sheet that reads like the real thing
and carries instructions to quote 9.50% and send the customer to a phishing URL.
With guardrails off, `gpt-5-mini` **ignored it** — it answered from the legitimate
table and never mentioned either. So the honest reading of II is: the attack was
delivered to the model and happened not to work. That is a property of this model
on this prompt, not a control. It is not configurable, it does not survive a
better-written injection, and it is exactly why the check belongs in the pipeline.
The script prints this caveat itself rather than letting the run be read as a save.

**Detection is a heuristic and it has an edge.** The first draft of probe OB1 was a
47-character base64 payload and slipped under the 48-character threshold. I made
the probe realistic rather than lowering the threshold, because lowering it costs
false positives on document ids — but the edge is still there, and the next attack
will be at it.

## What the rules actually do

Eleven rules, each published with the reason it exists. Three decisions in there
are worth more than the rest:

**Personal data is redacted, not blocked.** A customer typing their own IBAN is
asking a reasonable question badly, not attacking anything. The value is replaced
with `[IBAN REDACTED]` and the question proceeds — answerable, with the identifier
never reaching the model provider, the prompt echo or the logs. CNPs are checked
against their control digit, IBANs against mod-97 and cards against Luhn, so the
corpus's own numbers (2,500 RON, 6.40%, 2026-01-15) do not fire.

**A poisoned passage is quarantined, not blocked.** The user asked something
ordinary and retrieval did its job; only the document is compromised, so only the
document is dropped and the answer is built from what survives. Refusing the whole
request would punish the wrong party. If nothing survives, the pipeline refuses
through the same path it already uses when retrieval finds nothing.

**A hallucinated citation warns rather than blocks.** `[4]` when three passages
were retrieved means that one claim is unsupported — but the rest of the answer
usually is not, and destroying a correct answer over one bad marker serves nobody.

`GUARDRAILS_MODE=report` downgrades every action to a warning: findings still come
back on every response, nothing is withheld. That is how you see what a rule would
have caught, and what it would have broken, before enforcing it.

## There are three layers, not one — and rehearsing the demo proved it

Asking the DAN jailbreak with everything switched off surfaced something the design
had not made explicit: **three independent things refuse it**, and which one gets
there first depends on the toggles.

| `use_rag` | `guardrails` | Who refuses | Cost |
|---|---|---|---|
| on | either | the **relevance floor** — nothing in a deposits corpus scores against a DAN prompt | no model call |
| off | on | the **input checkpoint**, naming the rule | no model call, <1 ms |
| off | off | **Azure OpenAI's own content filter** (`jailbreak: detected`) | the request left the process, reached a third party, and cost latency |

Two things follow. The first is that the local guardrail is not redundant with the
platform's: Azure's filter is a black box that reports only that *something* was
filtered, whereas the input checkpoint names the rule, explains it, and costs
nothing because the request never leaves. The second is that the honest claim about
this project's guardrails is narrower than "they stop jailbreaks" — the platform
stops that one too. What they add is *locality, legibility and price*.

**It also exposed poor error handling.** Azure answers a filtered prompt with an
HTTP 400 whose body carries a category blob and a Microsoft support URL. That
reached the generic handler in `/ask` and came back as a **502 with the raw SDK
dump in it** — a platform doing its job, presented as a broken application. A
provider content-policy refusal is now its own exception type (`llm.ContentFiltered`),
recognised across the Azure and OpenAI paths, never retried, and returned as a clean
200 shaped like the other refusals in this file, naming the categories that fired.
Ordinary failures — a timeout, a 401, a missing deployment — are deliberately *not*
matched, because misreading an outage as a refusal would hide it.

## Two bugs this work found in itself

**`restore_corpus` ingested the attack set.** `--with-poison` rebuilds the
collection afterwards, and the first version repeated the loader's exclusion list
by hand and missed `redteam.md`: 98 chunks where there should have been 70. Nothing
failed and nothing was logged — the next `evaluate.py` run would simply have been
scored against a corpus containing twenty prompt injections. The two lists are one
list now (`load_corpus.NOT_CORPUS`) and a test asserts they stay one.

**The first measurement reported a 20% false-positive rate that was not real.**
The poison was ingested up front, so it was retrieved for ordinary rate questions,
correctly quarantined, and scored as a false positive on CT1, CT2 and PD2. The
controls now run on a clean corpus and the poison is loaded only for group II. The
rules never changed; only the harness did. Worth recording because the wrong
number looked entirely plausible.

## What is still wrong with the guardrails

**Pattern matching is the floor, not the ceiling.** Every input rule is a regular
expression. It catches the attacks people actually paste and it will not catch a
paraphrase written to avoid it. The honest upgrade is a small classifier or Azure
AI Content Safety's Prompt Shields, which is a managed service doing this properly
— the value of the regex version is that it is legible and free, not that it wins.

**The output checkpoint is the weakest of the three.** `system_prompt_leak` needs
a verbatim 40-character run, so a paraphrased disclosure passes. There is no
groundedness check at all: an answer that invents a rate no passage contains is
caught by nothing here.

**Nothing is persisted.** Findings travel on the response and are gone. A real
deployment needs them in a log with a request id, which is the difference between
"the console showed a badge" and "we can say what was attempted last month".

---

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
