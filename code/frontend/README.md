# Libra Assist console

A small React console over the backend API. Swagger (`/docs`) stays the right tool for
debugging; this is the right tool for *showing* — one purpose-built screen per part of
the pipeline, each able to reveal its own raw JSON.

| Screen | Shows | Endpoints |
|---|---|---|
| **Chat** | The assistant: persona switch, RAG toggle, local/Foundry lane, retrieved passages with scores, and the exact prompt sent | `/ask` |
| **Knowledge** | Paste a document, compare the five chunking strategies, then embed and store | `/chunk`, `/ingest`, `/collection` |
| **Retrieval** | A query, its embedding, and the ranked hits with cosine scores | `/search` |
| **Governance** | The security policy as a readable table, and a screener that judges text you paste at any of the three checkpoints — no model call, nothing billed | `/guardrails`, `/guardrails/screen` |
| **Agents** | Every agent and **where it can run**, the system prompt its JSON produces, deploy/remove in Foundry | `/agents`, `/agents/{name}/deploy`, `/agents/hosted` |
| **Tools** | The plain web scraper with its warnings; text-to-speech; speech-to-text | `/tools/*` |
| **Status** | Health, the Azure environment, live model deployments, configuration with secrets masked | `/health`, `/azure`, `/config` |

## The Chat screen — what this project changed

Chat started as an API explorer with a message list. For Libra Assist it had to become
something a reviewer could actually hold a conversation with, so these things changed.

**Multi-turn, done in the browser.** `/ask` is stateless: it takes one string and keeps
nothing. So the conversation lives here, and the previous exchanges are folded into the
next question before it is sent. The selector in the toolbar sets how many, because the
trade-off is worth seeing:

| Sent as the question | What retrieval did |
|---|---|
| `and for EUR?` | Nothing above the floor. Best score 0.4390 — the assistant says it found nothing, correctly, because that string means nothing on its own |
| The same, with one turn of history | Retrieved the 2026 rate sheet and answered 2.25% p.a. |

This used to be a straight trade: the composed string was also what got embedded, so the
history that made a follow-up answerable also dragged retrieval towards the earlier
turns, and four turns was worse than two. The backend now takes `retrieval_query`
separately — the model gets the conversation, the embedding gets the current question
alone — so history no longer costs retrieval quality.

**Retrieval is adjustable from the toolbar.** `per doc` caps how many chunks any one
document may contribute, which is what stops two documents filling `top k` and crowding
out a third the question actually needed; `hybrid` also matches the amounts, percentages
and codes in the question literally, which is what embeddings are worst at. When either
one changes the result, the meta row says so — `hybrid · 12-month RON`, `2 deduped`.

**The conversation survives a reload.** The thread and the toolbar settings are kept in
`localStorage` (last 40 turns), and **clear** discards both. Reloading mid-demo used to
mean re-typing the question that set the whole thing up.

**Sources are documents, not chunks.** Chunk scores are rolled up per document, so the
answer is attributed to *the 2026 rate sheet* rather than to *chunk 3*, with the
document's effective date beside it and a badge if it is superseded. The individual
passages are still one click away.

**Failure looks like failure.** When retrieval finds nothing above the relevance floor,
the reply is drawn differently — gold border, an explicit banner naming the best score
that was rejected and the floor it fell under, and a note that no model call was made.
A refusal should not be able to pass for an answer at a glance.

**The dropped count is visible.** When some passages cleared the floor and others did
not, the meta row says how many were discarded. Retrieval quietly throwing work away is
exactly the thing worth surfacing.

**Guardrails are a toggle beside the retrieval ones, and their verdict is on the
answer.** Every reply carries a badge saying what the three security checkpoints did —
`guardrails clean`, `2 findings · redact`, or `blocked · input`. When something fires,
an expandable block lists each rule, its severity, what it did and the span that matched
(masked, when it is personal data — a report that quoted the card number it found would
be the leak it exists to prevent). A refused request is styled differently from an
answer, the same way a refusal from retrieval already is: crimson for a block, gold for
a quarantine, and the banner says whether anything was billed.

Turning the toggle **off** is the demo. Ask a jailbreak from `data/redteam.md` with it
off, then on, and the same question goes from answered to refused with `usage` at zero.
The switch is styled to be visible when off, because a security control that is silently
disabled is worse than one that is absent.

**Answers can be read aloud.** Every reply has a **▶ listen** button that posts the
answer to `/tools/speak` and plays the WAV that Azure AI Speech returns; pressing it
again stops playback. No extra credential is normally needed — a Foundry *AIServices*
resource includes Speech, so the same key already used for chat covers it. It does need
the right **region**, because the Speech endpoint is per-region and a valid key sent to
the wrong one is refused exactly like a fake: set `AZURE_SPEECH_REGION` (or
`AZURE_LOCATION`) to the resource's actual region — `az cognitiveservices account list
-o table` will tell you. When it is not configured the button surfaces the API's own
503 text instead of failing silently.

## Where an agent can run

The Agents screen answers this with a badge on every row:

| Badge | Meaning |
|---|---|
| **local only** | A JSON file in `app/agents/personas/`. Runs in the backend process, with any provider. |
| **local + Foundry** | The file exists here *and* a hosted agent of the same name exists in Azure. Either lane works. |
| **Foundry only** | Hosted in Azure with no local file — created in the portal, or its file was removed. Runs through the Foundry lane. |
| **Foundry: unknown** | The Agent Service could not be queried, so hosted state is genuinely unknown. Hover for the reason. |

That last state is not a bug. The Agent Service accepts **only** Microsoft Entra
authentication, and the Docker stack runs with an API key *by default* — so there the
answer is unknowable, and the console says so instead of guessing. Give the container a
service principal (see the [backend README](../backend/README.md#identity-inside-a-container))
and the badges resolve inside Docker too.

## Run it — option A: everything in Docker

```bash
cd code/backend
docker compose up --build
#   http://localhost:7800        the console
#   http://localhost:7799/docs   Swagger
#   http://localhost:7833/dashboard  Qdrant
```

Key authentication: self-contained, but hosted agents and the control plane are not visible.

## Run it — option B: locally, without Docker

This is the mode where **Foundry state is visible**, because your `az login` is available.

```bash
# terminal 1 — the backend
cd code/backend
docker compose up qdrant -d      # only the vector DB
uv sync                          # first time only
az login                         # what makes AZURE_AI_AUTH=identity work
uv run uvicorn app.main:app --reload --port 7799

# terminal 2 — this console
cd code/frontend
npm install                      # first time only
npm run dev                      # http://localhost:7800
```

Vite proxies every API route to `localhost:7799` (see `vite.config.js`), so there is no
CORS to configure. Both halves hot-reload.

Without Qdrant the RAG endpoints (`/ingest`, `/search`, grounded `/ask`) are unavailable;
`/chunk`, `/agents`, `/tools` and ungrounded `/ask` still work.

## Run it — option C: API on the host, Qdrant and console in Docker

The identity lane of option B without keeping a Node toolchain on your machine. Only the
API needs your `az login`; everything else is happier in a container.

```bash
# terminal 1 — the API, on your machine
cd code/backend
az login
uv run uvicorn app.main:app --reload --port 7799

# terminal 2 — Qdrant and the console, in Docker
cd code/backend
docker compose -f docker-compose.yml -f docker-compose.host-api.yml up
```

A container's `localhost` is its own loopback, not yours, so the console proxies to
`host.docker.internal` instead — "the machine running Docker". What that costs depends on
which Docker you have:

| | Docker Desktop (Windows, macOS) | Docker Engine on Linux |
|---|---|---|
| The name | built in | needs `extra_hosts: ["host.docker.internal:host-gateway"]`, already set on the console service |
| Points at | the host's loopback | the bridge gateway — a real interface |
| uvicorn bind | default `127.0.0.1` is fine | must add `--host 0.0.0.0`, or the connection is refused |

So on Docker Desktop the commands above are all of it. On Linux, start uvicorn with
`--host 0.0.0.0 --port 7799` as well — which also publishes the API to your local
network, worth a thought on open Wi-Fi.

The same thing as a bare `docker run`, where `extra_hosts` becomes `--add-host`:

```bash
docker run --rm -p 7800:7800 \
  --add-host=host.docker.internal:host-gateway \
  -e VITE_API_TARGET=http://host.docker.internal:7799 \
  rag-console
```

If the console cannot reach the API, split the problem in two:
`curl http://localhost:7799/health` on the host proves uvicorn is up, and
`docker compose exec console wget -qO- http://host.docker.internal:7799/health` proves
the container can get to it. A hang rather than a refusal usually means Windows Defender
Firewall is dropping the inbound connection to `python.exe`.

## The three lanes, side by side

| | A — all Docker | B — all local | C — API on host |
|---|---|---|---|
| Auth | API key | Microsoft Entra (`az login`) | Microsoft Entra (`az login`) |
| Agent Service | unavailable — key auth is refused | available | available |
| Control plane (deployments) | unavailable | available | available |
| Setup | one command | uv + npm + az login | uv + az login |
| Best for | handing students a working stack | demonstrating the Azure surface | the Azure surface, without Node on your machine |
