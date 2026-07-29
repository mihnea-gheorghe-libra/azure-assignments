# Appendix to NOTES.md

Detail that would push [`NOTES.md`](NOTES.md) past the two pages the assignment asks
for. Nothing here is required reading; everything here is the working behind a
number or a claim in that file.

---

## Where the 0.45 floor comes from

Across the 15-question set, rank-1 scores separate into two populations:

| | range |
|---|---|
| Genuine questions (A and B), rank 1 | 0.5854 – 0.7452 |
| Out-of-scope questions (C), rank 1 | 0.2559, 0.3817, 0.4573 |

The gap between 0.4573 and 0.5854 is where the floor has to sit, and 0.45 is at the
bottom of it. That is thinner than it looks and it is the pipeline's weakest number:
C2 cleared the floor by 0.007 and was caught by the model rather than by the pipeline.

## The headline retrieval case, in full

*"What is the interest rate on a 12-month RON term deposit?"*

| Rank | Before | | After | |
|---|---|---|---|---|
| 1 | `dep-rates-2025` *(superseded)* | **0.6995** | `dep-rates-2026` | 0.6980 |
| 2 | `dep-rates-2026` | 0.6980 | `dep-rates-2026` | 0.6167 |
| 3 | `dep-rates-2026` | 0.6163 | `dep-penalties` | 0.6147 |
| 4 | `dep-penalties` | 0.6159 | `dep-overview` | 0.5831 |
| 5 | `dep-rates-2025` *(superseded)* | 0.6146 | `dep-overview` | 0.5768 |

**Before**, the answer hedged: *"6.40% for deposits opened on or after 1 Jan 2026, and
was 5.85% for deposits opened between 1 Jan–31 Dec 2025… for 2025 premiums add 0.25
percentage points"* — technically true, useless to a customer asking what the rate is,
and built on a document that is not in force.

**After**: *"The 12-month RON term deposit rate (Standard tier) is 6.40% p.a. For
deposits of 100,000 RON or more you add 0.35 percentage points, giving 6.75%."*

## Token cost of the refusals

| | Before | After |
|---|---|---|
| Tokens spent on C1 | 1,746 | **0** |
| Tokens spent on C3 | 1,291 | **0** |

Refusing in the API rather than trusting the persona is deliberate. With nothing above
the floor there is nothing to ground an answer in, so a model call could only produce
something ungrounded — and it costs tokens to find that out.

## C2 before the improvements

> **No.** Libra Savings Plus is a holding savings account and cannot be used for
> payments to third parties (so you can't use it directly for buying shares or
> investment funds).

Confident, wrong, and assembled from an adjacent fact. Precisely the failure the corpus
was built to provoke.

---

## `noir` — a fifth persona, with its instructions living in Foundry

The four course personas vary tone within a narrow band. `noir.json` pushes the
behaviour-is-data claim harder: **Libra Noir** is a 1940s private investigator who treats
every deposit question as a case file. Same pipeline, same retrieval, same corpus — only
the JSON differs.

The style rules are where the interesting constraint sits. A voice this strong is exactly
the voice that would round 2.56% to "a number that hurt", so the rules separate the two
explicitly: *atmosphere is free, numbers are evidence*. Each answer opens by naming the
case and **closes with the answer stated straight, no metaphor**, so a customer cannot
misread the fiction as the fact. Asked what breaking a 12-month RON deposit after seven
months costs, it returns the file in character and still lands on 40% of the contracted
rate, 2.56% p.a., the 75 RON fee, the Premium waiver and the pre-2026 exemption — with
citations.

It is deployed to the **Foundry Agent Service**, so its instructions live in Azure rather
than only on disk:

```bash
curl -X POST http://localhost:7799/agents/noir/deploy   # -> asst_TSf3Kc4aDFzh3yN4BIrNH7mJ
```

`/agents` then reports `noir` as `runs_on: both`, and `/ask` with `"agent_mode": "foundry"`
returns `agent.mode: "foundry"`, `provider: azure-foundry-agent` and `system_prompt:
"(stored in Foundry with the agent definition)"` — the honest answer, because at that point
this process no longer holds the instructions. Deploying publishes to both Foundry surfaces
(`/assistants`, which executes, and `/agents`, which the portal lists), so the agent is
visible in the portal as well as runnable from here.

## Text to speech, and the region that costs an afternoon

Read-aloud uses `/tools/speak` (Azure AI Speech over plain REST). A Foundry *AIServices*
resource is multi-service, so the chat key already covers Speech and no new credential was
needed.

What was needed was the right **region**, and this is worth writing down because the failure
is silent and misleading. `AZURE_LOCATION` defaults to `swedencentral` in `config.py`; the
`ai-academy-foundry` resource is actually in **francecentral**. The Speech hostname is
regional, so a perfectly valid key aimed at `swedencentral.tts.speech.microsoft.com` comes
back **HTTP 401 with an empty body** — indistinguishable, from the outside, from a bad key.
Two hours are available to be lost here.

The fix is one line in `.env` (`AZURE_SPEECH_REGION=francecentral`). The lasting fix is in
`app/services/speech.py`: a 401 now says which region was used and that a region mismatch,
not a bad key, is the usual cause — the same principle as the relevance floor, that a
failure should explain itself rather than merely occur.

> Confirm the region rather than assuming it: `az cognitiveservices account list -o table`.

---

## The frontend

The course console's Chat screen, rebuilt into a conversational surface
([`code/frontend/`](code/frontend/README.md)).

- **Multi-turn is the browser's job**, because `/ask` is stateless. The last turns are
  folded into the next question; `retrieval_query` now carries the current question alone,
  so history no longer costs retrieval quality.
- **Sources are shown per document**, not per chunk — title, effective date, best score,
  and a badge if superseded.
- **Refusals are drawn differently** from answers: gold border, and a banner naming the best
  rejected score and the floor it fell under.
- **Answers can be spoken**, via `/tools/speak`. Synthesis takes seconds, so every request
  stamps a ticket and a response whose ticket is stale is discarded — without it, pressing
  stop during the wait left the request running and the audio started anyway.
- **The conversation and the toolbar survive a reload** (`localStorage`, last 40 turns).
- The persona selector, RAG toggle, local/Foundry lane and token counts were already there
  and were kept.

## What the test suite does and does not cover

142 tests, no Qdrant, no Azure credential, no network — which is what lets them run on
every push. They cover chunking and its structure handling, id derivation, payload
discipline, filter construction, rank fusion, the diversity cap, date filtering, the fetch
guard, the loader, the corpus's own cross-references, and the judge's failure modes.

They do **not** cover embedding, generation, or the end-to-end scores above: those need the
live stack. `scripts/evaluate.py --judge` is the repeatable way to run that half.
