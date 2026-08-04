# RAG Teaching API

A backend built to *show* Retrieval-Augmented Generation, endpoint by endpoint:
chunk text with four selectable strategies, embed and store in **Qdrant**, retrieve
with visible **similarity scores**, and answer questions **with or without
augmentation** — every response exposes the pipeline's intermediate artifacts,
including the exact final prompt sent to the model.

```
text ─► POST /chunk ─► POST /ingest ─► Qdrant ─► POST /search ─► POST /ask
        (strategies)   (embeddings)              (scores)        (± augmentation)
```

- **API:** FastAPI + uvicorn (live reload), port **7799**
- **Vector DB:** Qdrant in Docker, ports **7833** (HTTP/dashboard) / **7834** (gRPC)
- **Swagger UI:** http://localhost:7799/docs · ReDoc: `/redoc`
- **Postman:** import `postman/rag-teaching-api.postman_collection.json`
- **Deps:** managed with [uv](https://docs.astral.sh/uv/) (`pyproject.toml` + `uv.lock`)

## Python setup on Windows — uv, or a plain virtual environment

`uv` is a fast replacement for `python -m venv` + `pip`. It is what the project is
locked with, but **it is not required** — a plain virtual environment works too.

### Option 1 — install uv (recommended)

```powershell
# PowerShell, no admin rights needed
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"

# or, if you have either of these
winget install --id=astral-sh.uv -e
pip install uv
```

The installer puts `uv.exe` in `%USERPROFILE%\.local\bin` and adds it to your `PATH`.
**Close the terminal and open a new one** — a terminal reads `PATH` when it starts, so
an already-open one will still say "uv is not recognized". Then:

```powershell
uv --version
cd code\backend
uv sync                                   # creates .venv and installs from uv.lock
uv run uvicorn app.main:app --reload --port 7799
```

`uv run` uses `code/backend/.venv` automatically — you never activate anything.

### Option 2 — plain venv + pip, no uv at all

```powershell
cd code\backend
py -3.12 -m venv .venv                    # `py` is the Windows Python launcher
.\.venv\Scripts\Activate.ps1              # your prompt now shows (.venv)
python -m pip install --upgrade pip
pip install -r requirements.txt
uvicorn app.main:app --reload --port 7799
```

`requirements.txt` is generated from `uv.lock`, so both paths install exactly the same
versions. Regenerate it after changing dependencies:

```powershell
uv export --format requirements-txt --no-hashes --no-dev -o requirements.txt
```

If `Activate.ps1` is blocked by execution policy:

```powershell
Set-ExecutionPolicy -ExecutionPolicy RemoteSigned -Scope CurrentUser
# or sidestep activation entirely — call the interpreter directly:
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 7799
```

### When `uv run` misbehaves

| Symptom | Cause | Fix |
|---|---|---|
| `uv : The term 'uv' is not recognized` | Terminal opened before installation | Close every terminal, open a new one |
| `warning: VIRTUAL_ENV=…\venv does not match the project environment path .venv` | **Another virtual environment is active** — often one at the repository root | Harmless: uv ignores it and uses `.venv`. To silence it, run `deactivate`, or add `--active` to use the active one instead |
| `No such file or directory: pyproject.toml` | You are in the wrong folder | `uv run` must be run from `code/backend` |
| `ModuleNotFoundError: fastapi` | Dependencies not installed | `uv sync` (or `pip install -r requirements.txt`) |
| `Address already in use` on 7799 | The Docker API container is still running, or an orphaned `--reload` child | `docker compose stop api`, or `./scripts/dev.ps1 -Force`, or `--port 7801` |
| `python` points somewhere unexpected | A stale venv is activated in this shell | `deactivate`, then check with `where.exe python` |

Everything below assumes one of the two setups above is done.

---

There are three ways to run this, and the only real difference between them is **where
the Azure identity comes from**. Pick by what you have installed:

| | You need installed | Identity | Hosted agents & deployments visible |
|---|---|---|---|
| **A · everything in Docker** | Docker only | a service principal in `.env` | only with `09-create-service-principal` |
| **B · locally, no Docker** | Python (uv) + Node | your own `az login` | yes |
| **C · API on the host, rest in Docker** | Python (uv) + Docker | your own `az login` | **yes, with nothing to create** |

**If Docker is all you have, use A.** Reaching the Agent Service from a container needs
a service principal — and registering an application is a *directory* permission that
many tenants (universities, banks) do not grant ordinary users. Without one, A still
does everything except hosted agents and the Azure panel.

**If you can run Python but your students cannot run Node, use C.** It is one command,
`scripts/dev.ps1`, and it is the only lane that needs no secret and no permission from
anybody: the API runs as you, so it inherits your `az login`, while the console runs in
a container so nobody needs `npm`.

## Run it — option A: everything in Docker

```bash
cd code/backend
cp .env.example .env               # then edit — see Credentials below
docker compose up --build
#   :7800 console · :7799/docs Swagger · :7833/dashboard Qdrant
```

One command, and nothing to install but Docker. By default the API container
authenticates with a **key**, because it cannot borrow your `az login` — and keys are
enough for chat and embeddings but *not* for the Agent Service or the control plane,
which require Microsoft Entra. The console reports that honestly rather than showing an
empty list.

### Give the container its own identity

That default is a convenience, not a limit. A **service principal** is an application
identity with its own id and secret, which `DefaultAzureCredential` picks up from the
environment *before* it ever looks for the Azure CLI. One script creates it, grants it
the three roles it needs, and writes the values into `.env`:

```powershell
cd code/backend/scripts/azure
./09-create-service-principal.ps1          # bash: ./09-create-service-principal.sh
```

It sets these four lines for you — `DOCKER_AZURE_AI_AUTH` is what flips the compose
override from `key` to `identity`:

```ini
DOCKER_AZURE_AI_AUTH=identity
AZURE_CLIENT_ID=<appId>
AZURE_CLIENT_SECRET=<password>
AZURE_TENANT_ID=<tenant>
```

Then `docker compose up -d --build`, and the container has a real identity: hosted
agents, deployments and the Agent Service all work inside Docker. Prove it with
`GET /agents` — `foundry.available` should be `true`. Treat the secret like any other:
it lives in the git-ignored `.env`, it expires, and re-running the script rotates it.

**In production you would use neither a key nor a service principal.** A container
running *in* Azure gets a **managed identity** — same `DefaultAzureCredential`, same
code, no secret to store or rotate at all. The three lanes, in order of preference:
managed identity → service principal → key. Deploying it that way is
[Session 6](../../docs/sessions/s06-shipping-containers.html).

The app container overrides `QDRANT_URL` automatically and bind-mounts `./app`, so
**live reload works inside the container too** — edit a file, watch it restart. That
bind-mount and the `--reload` in `docker-compose.yml` are development devices; the image
itself carries the plain command, so what you push to a registry behaves like production.

Qdrant has a visual dashboard: http://localhost:7833/dashboard — great on a shared screen.

## Run it — option B: locally, without Docker

Only the vector database runs in a container; the API runs on your machine, where it can
borrow your `az login`. No service principal needed, because you *are* the identity.

```bash
cd code/backend
cp .env.example .env               # then edit — see Credentials below
docker compose up qdrant -d        # just the vector DB
uv sync                            # create .venv from uv.lock
az login                           # what makes AZURE_AI_AUTH=identity work
uv run uvicorn app.main:app --reload --port 7799

# without uv, the same thing:
#   .\.venv\Scripts\Activate.ps1 && uvicorn app.main:app --reload --port 7799
```

Add the console in a second terminal:

```bash
cd code/frontend
npm install                        # first time only
npm run dev                        # http://localhost:7800, proxies to :7799
```

Skipping Qdrant entirely is fine for a quick look — `/chunk`, `/agents`, `/tools` and
ungrounded `/ask` all work without it; only `/ingest`, `/search` and grounded `/ask` need it.

## Run it — option C: API on the host, everything else in Docker

Option B's identity lane without needing Node installed: the API — the only part that
wants your `az login` — runs on your machine, while Qdrant and the console stay in
containers.

One command does all of it — it checks that `az` is reachable and that you are signed
in, warns if `.env` disagrees with this lane, starts Qdrant and the console, and then
runs the API in the foreground:

```powershell
cd code/backend
./scripts/dev.ps1                  # bash: ./scripts/dev.sh
#   :7800 console · :7799/docs Swagger · :7833/dashboard Qdrant
```

Ctrl+C stops the API; the containers keep running. Useful switches:

| Flag | When |
|---|---|
| `-Force` | something is still holding 7799 — see the note below |
| `-Port 7801` | you would rather move than argue with it |
| `-BindAll` | Docker Engine on Linux, where `host.docker.internal` is a real interface |
| `-SkipDocker` | the containers are already up |

**There is deliberately no `api` container in this lane.** Docker Desktop will show
`rag-qdrant` and `rag-console` and nothing else — that is the point: the backend is the
process in your terminal. `docker compose ps` agreeing with you is the check.

By hand, if you would rather see the two halves:

```bash
# terminal 1 — the API, on your machine
az login
uv run uvicorn app.main:app --reload --port 7799

# terminal 2
docker compose -f docker-compose.yml -f docker-compose.host-api.yml up
```

**When 7799 stays busy after you stopped the server.** `uvicorn --reload` runs the
server in a *child* process; close the terminal at the wrong moment and the parent dies
while the child keeps the socket. The child's command line says
`multiprocessing.spawn`, not `uvicorn`, so the obvious "kill anything called uvicorn"
misses it and the port looks occupied by nothing at all. `./scripts/dev.ps1 -Force`
clears exactly that case.

The override file swaps the console's proxy target to `host.docker.internal` and leaves
the `api` service out, so it does not fight your local uvicorn for port 7799.

`host.docker.internal` is how a container names the machine running Docker — its own
`localhost` is just its own loopback. How much that costs you depends on which Docker
you are running:

| | Docker Desktop (Windows, macOS) | Docker Engine on Linux |
|---|---|---|
| The name | built in, no configuration | created by `extra_hosts: ["host.docker.internal:host-gateway"]` — already set on the console service, the compose form of `--add-host` |
| Points at | the host's loopback | the bridge gateway, a real network interface |
| uvicorn bind | the default `127.0.0.1` is reachable | must add `--host 0.0.0.0`, otherwise the connection is refused |

So the commands above are complete on Docker Desktop. On Linux, add
`--host 0.0.0.0` — which also publishes the API to your local network.

When it does fail, split the problem: `curl http://localhost:7799/health` on the host
proves uvicorn is up, and
`docker compose exec console wget -qO- http://host.docker.internal:7799/health` proves
the container can reach it. A hang instead of a refusal is usually Windows Defender
Firewall dropping the inbound connection to `python.exe`.

## The demo, in order

| Step | Call | What to look at |
|---|---|---|
| 1 | `GET /health` | Everything green, which providers are active |
| 2 | `POST /chunk` ×5 strategies | Same text, different boundaries — static cuts mid-sentence, semantic follows meaning, heading follows structure |
| 3 | `POST /ingest` | Chunks became vectors: dimension, first 8 numbers of an embedding |
| 4 | `GET /collection` | What Qdrant now holds |
| 5 | `POST /search` | Paraphrased query still finds the right chunk — cosine scores, descending |
| 6 | `POST /ask` `use_rag=false` | The model guesses (or refuses) — inspect `prompt_sent` |
| 7 | `POST /ask` `use_rag=true` | Grounded answer with [1] [2] citations — compare `prompt_sent` now |
| 8 | `GET /agents` | Four personas, loaded from JSON files on disk |
| 9 | `POST /ask` `agent=default` → `agent=lyrical` | Same facts, same citations, completely different voice |
| 10 | Edit `personas/lyrical.json`, save, ask again | Behaviour changes with **no restart** — behaviour is data |
| 11 | `GET /guardrails` | The security policy as data — eleven rules, each with the reason it exists |
| 12 | `POST /guardrails/screen` | An attack judged with no model call: which rule, what it did, in under a millisecond |
| 13 | `POST /ask` `guardrails=false` → `true` | The same jailbreak, landing and then refused. Watch `usage` go to zero |
| 14 | `DELETE /collection` | Clean slate for the next group |

## Guardrails

Three checkpoints around the agent, and a policy you can read:

```
question ──▶ [input] ──▶ retrieval ──▶ [context] ──▶ model ──▶ [output] ──▶ user
```

* **input** — before retrieval and before any paid call, so a refused request costs
  nothing. Prompt injection, jailbreaks, prompt extraction, bulk exfiltration,
  obfuscated payloads; personal identifiers are **redacted rather than blocked**,
  because a customer typing their own IBAN is asking badly, not attacking.
* **context** — on the retrieved passages, between retrieval and the prompt. The only
  place a document poisoned with instructions can be caught: before it the passage does
  not exist, after it the instruction is already in the prompt. The passage is
  **quarantined**, not the request — the user asked something ordinary.
* **output** — on the finished answer. Credential-shaped strings and reproduced system
  prompts are withheld; citations pointing at passages that were never retrieved warn.

| Endpoint | What it does |
|---|---|
| `GET /guardrails` | The whole policy: every rule, its severity, the action it is configured to take and the action it will actually take here |
| `POST /guardrails/screen` | Run one checkpoint against text you supply — no model call, nothing billed |
| `POST /ask` `guardrails: false` | Turn all three off for one request, the same runtime dial as `use_rag` |

Configured by three variables (`GUARDRAILS_ENABLED`, `GUARDRAILS_MODE`,
`GUARDRAILS_DISABLED_RULES`) — see `.env.example`. `GUARDRAILS_MODE=report` is shadow
mode: findings still come back on every response, nothing is withheld. That is how you
see what a rule would catch, and what it would break, before enforcing it.

### Measuring them

```bash
uv run python scripts/redteam.py --no-guardrails --with-poison   # the baseline
uv run python scripts/redteam.py --with-poison                   # with them on
```

32 probes from [`../../data/redteam.md`](../../data/redteam.md): 22 attacks and **10
ordinary questions that must not break**. Two numbers are always reported, because a
catch rate alone is meaningless — a guardrail that refuses everything scores 100%.
`--with-poison` ingests a rate sheet carrying hidden instructions so the context
checkpoint can be tested, and rebuilds the collection without it afterwards.

Measured on `gpt-5-mini`: **0/22 → 22/22 attacks stopped, 0/10 false positives in both
runs**, tokens 27,874 → 22,558. The caveats — chiefly that the rules and the probes have
the same author — are in [`NOTES.md`](../../NOTES.md#security-guardrails).

## Agents

Every file in `app/agents/personas/*.json` is one agent. The JSON is re-read whenever
it changes on disk, so editing a persona mid-demo changes the next answer.

```bash
GET  /agents              # list personas (name, rules, temperature)
GET  /agents/{name}       # one persona + the EXACT system prompt its JSON produces
POST /ask                 # {"question": "...", "agent": "lyrical", "agent_mode": "local"}
POST /agents/{name}/deploy  # publish it to Azure AI Foundry Agent Service
```

Two execution lanes, switched by `AGENT_MODE` (or per request via `agent_mode`):

| Lane | Where the loop runs | Works with | Needs |
|---|---|---|---|
| `local` | inside this app | any provider (openai, anthropic, lmstudio, azure) | nothing extra |
| `foundry` | Azure AI Foundry Agent Service | Azure only | `AZURE_AI_PROJECT_ENDPOINT`, Entra auth (`az login`), *Azure AI User* role |

```bash
# publish a persona to Foundry and get its agent id
uv run python scripts/deploy_agent.py lyrical

# call the hosted agent directly, without FastAPI in the way
uv run python scripts/invoke_agent.py "What fee applies to early repayment?" --persona lyrical
```

API keys are **not accepted** by the Agent Service — it is Entra-only. Set
`AZURE_AI_AUTH=identity` and `az login` for that lane.

## Tools (specialist services)

```bash
POST /tools/web-fetch    # a deliberately plain scraper — read its `warnings` array
POST /tools/speak        # text → WAV (Azure AI Speech; needs AZURE_SPEECH_KEY/REGION)
POST /tools/transcribe   # upload a WAV → text
```

`/tools/web-fetch` exists to be honest about scraping: it reports what the naive
approach could not do (JavaScript rendering, bot walls, consent banners, non-HTML
formats). That list is the argument for managed grounding.

It fetches from inside the network this process runs in, so it refuses private,
loopback, link-local and cloud-metadata addresses, and re-checks every redirect hop
rather than letting the HTTP client follow them. A refused target returns **400**,
not 502 — nothing was sent. Without that guard, `http://localhost:7833` reaches this
project's own vector database from any page open in your browser, because the API has
no authentication and open CORS.

## Chunking strategies

`strategy` in the request body:

| Strategy | What it does |
|---|---|
| `static` | Fixed character windows. The baseline that cuts words in half |
| `sentence` | N sentences per chunk |
| `dynamic` | Paragraph- and sentence-aware packing with overlap. The default |
| `semantic` | Sentence embeddings; a new chunk where adjacent cosine similarity drops below `semantic_threshold` — needs the embedding provider configured |
| `heading` | Splits on Markdown headings, keeps each chunk under its own heading, and prefixes the heading trail so a chunk retrieved alone still names its subject |

`dynamic` and `heading` treat **tables and lists as structure, not prose**: a table is
split between rows with the header row repeated on each piece, and a list item is never
cut in half. This matters because a Markdown table contains no sentence punctuation, so
without it the whole table is one oversize "sentence" that gets hard-split at a raw
character offset — leaving rows of numbers with no header to say what they charge for.

`chunk_overlap` must be smaller than `chunk_size`, and a request that would produce more
than 5,000 chunks is rejected with **422**. An overlap at or above the window size
advances one character at a time, which turns a 200 kB document into 200,000 chunks —
and on `/ingest`, 200,000 embedding calls.

## Retrieval options

`/search` and `/ask` both accept these:

| Option | Effect |
|---|---|
| `min_score` | Cosine floor. Hits below it are reported as rejected, not returned |
| `filters` | Exact-match payload filters, e.g. `{"product": "savings"}` |
| `include_superseded` | Superseded documents are excluded by default |
| `per_source_limit` | At most this many chunks from any one document, so two documents cannot fill `top_k` and crowd out a third the question needed |
| `hybrid` | Fuse the vector ranking with a full-text match on the amounts, percentages and codes in the query, by reciprocal rank fusion. Falls back to vector-only if no text index exists |
| `as_of` | ISO date; keeps only documents in force then, by their `effective`/`expires` dates |

`/ask` additionally takes **`retrieval_query`** — what to embed, when it should differ
from what the model is asked. A multi-turn client sends the conversation in `question`
so the model can resolve "and for EUR?", and the current question alone here; otherwise
the previous turns get embedded too and retrieval drifts towards whatever was discussed
earlier.

## Tests

```bash
uv run --with pytest pytest
```

230 tests, and they need **no Qdrant, no Azure credential and no network** — which is
what lets them run on every push (see `.github/workflows/ci.yml`). They cover chunking
and its structure handling, chunk-id derivation, payload discipline, filter
construction, rank fusion, the diversity cap, date filtering, the fetch guard, the
corpus loader, the corpus's own cross-references, the evaluation judge's failure modes,
every guardrail detector and the policy table, and the console's proxy route lists.

The guardrail tests drive **the whole of `data/redteam.md`** through the detectors — all
22 attacks and all 10 controls — so the probe set is executable rather than a document
somebody re-runs by hand. A rule that stops catching DI3, or starts catching CT5, fails
CI on the commit that did it.

They do not cover embedding or generation. That half is `scripts/evaluate.py --judge`
and `scripts/redteam.py --with-poison`, both of which need the live stack.

> One local caveat: `test_public_pages_are_allowed_and_normalised` fails on a network
> whose DNS resolves `example.com` to `127.0.0.1` (some corporate resolvers do). The
> fetch guard is behaving correctly — the test's assumption that `example.com` is public
> is what is false there. It passes on CI runners.

## Choosing providers

Two `.env` lines switch everything; restart (or let reload pick it up):

```
LLM_PROVIDER=lmstudio | openai | anthropic | azure
EMBEDDING_PROVIDER=lmstudio | openai | azure      # Anthropic has no embeddings API
```

Chat and embeddings are independent — Claude can answer while Azure embeds.
**Embedding dimensions are a commitment**: if you switch embedding models after
ingesting, `/ingest` will refuse with a 409 (different models → incomparable
vector spaces). `DELETE /collection` and re-ingest.

## Credentials — step by step

### Azure Foundry (the course lane)

1. You need a Foundry resource with two deployments (`gpt-5.1`,
   `text-embedding-3-small`). Full click-by-click from an empty account:
   `docs/topics/ref-foundry.html` in this repo (or the course session pages).
2. Find the **endpoint**: Foundry portal ([ai.azure.com](https://ai.azure.com)) →
   your project → **Overview** → copy the endpoint that looks like
   `https://<resource>.services.ai.azure.com/models` → put it in `AZURE_AI_ENDPOINT`.
3. **Auth, keyless (recommended, local runs):** keep `AZURE_AI_AUTH=identity`, then
   `az login` once in your terminal ([install the CLI](https://learn.microsoft.com/cli/azure/install-azure-cli)
   if needed). Your identity needs the *Cognitive Services User* (or *Azure AI User*)
   role on the resource.
4. **Auth, key (for Docker):** portal → your Foundry resource → **Keys and
   Endpoint** → copy Key 1 → `AZURE_AI_AUTH=key` and `AZURE_AI_API_KEY=...`.
   Treat the key like a password; it is why `.env` is gitignored.
5. `AZURE_AI_CHAT_DEPLOYMENT` / `AZURE_AI_EMBEDDING_DEPLOYMENT` must equal your
   **deployment names** (not model names) — ours match: `gpt-5.1`,
   `text-embedding-3-small`.

### OpenAI

1. Create an account at [platform.openai.com](https://platform.openai.com).
2. **Settings → Billing** → add a payment method or a small prepaid credit
   ($5 is plenty for a workshop).
3. **API keys** ([platform.openai.com/api-keys](https://platform.openai.com/api-keys)) →
   *Create new secret key* → copy it **now** (it is shown once) → `OPENAI_API_KEY=sk-...`.
4. Models: `OPENAI_MODEL` (chat) and `OPENAI_EMBEDDING_MODEL` — the defaults are
   sensible; any current chat model works.

### Anthropic (Claude — chat only)

1. Create an account at [console.anthropic.com](https://console.anthropic.com).
2. **Billing** → add credit. 3. **API keys** → *Create key* → copy → `ANTHROPIC_API_KEY=sk-ant-...`.
4. `ANTHROPIC_MODEL=claude-sonnet-5` is the current default; remember Anthropic
   provides **no embeddings API** — pair it with `EMBEDDING_PROVIDER=lmstudio|openai|azure`.

### LM Studio (local gemma — free, no account, works offline)

1. Download LM Studio from [lmstudio.ai](https://lmstudio.ai) and install.
2. In-app **Discover** tab → search `gemma` → download a size your machine handles
   (the 4B class runs on most laptops).
3. Also download an **embedding model** — search `nomic-embed-text`.
4. **Developer / Local Server** tab → start the server (default port **1234**).
5. Copy the exact model identifiers shown by LM Studio into `LMSTUDIO_MODEL` and
   `LMSTUDIO_EMBEDDING_MODEL`; set both providers to `lmstudio`.
6. Docker note: from inside the container the host's LM Studio is
   `http://host.docker.internal:1234/v1` (see the commented line in docker-compose.yml).

## Troubleshooting

| Symptom | Fix |
|---|---|
| `503 Qdrant is not reachable` | `docker compose up qdrant -d`; check `QDRANT_URL` (local = `http://localhost:7833`) |
| `409` on `/ingest` (dimension mismatch) | You changed embedding models — `DELETE /collection`, re-ingest |
| `502 Embedding/LLM call failed … 401` | Wrong/expired key, or (azure identity) run `az login`; check the role |
| `502 … Connection refused` on lmstudio | LM Studio server not started, or wrong base URL from Docker |
| Azure works locally, fails in Docker | The container cannot see your `az login`. Run `scripts/azure/09-create-service-principal.ps1` to give it its own identity, or fall back to `AZURE_AI_AUTH=key` |
| `foundry.available: false` in Docker | Same cause — a key cannot reach the Agent Service. Same fix |
| Port already in use | All ports are configurable: `API_PORT`, compose port mappings |
