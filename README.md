# AI Engineering on Azure — Libra Bank Academy

Course materials for **Lucian Gruia's** module (sessions 9–15) of the Libra Bank
Academy, delivered by **Digital Stack** for **Libra Bank**. Seven sessions ×
2.5h = 17.5h, Wed 22 Jul → Thu 30 Jul 2026, on Azure AI Foundry.

The module is one continuous build: students extend the agent they already built
with George (given a banking persona) into a production-grade, Azure-native
solution — grounded, measured, observable, cost-bounded, able to act.

## Repository layout

```
ai-acad-foundry-2026/
├── curriculum-ai-engineering-on-azure.md   ← v1 plan (superseded by docs/curriculum.html; kept for depth)
├── HANDOFF.md                              ← context dump — read this first if you're a new agent
├── resources/                              ← shared assets
│   ├── theme.css                           ← the one stylesheet every page links
│   ├── nav.js                              ← shared page behaviour (section nav, theme toggle)
│   └── ui-kit.md                           ← design system + component reference
├── docs/                                   ← student-facing course material (standalone HTML)
│   ├── curriculum.html                     ← the living curriculum — module homepage
│   ├── session-template.html               ← clone this per session
│   ├── sessions/                           ← one page per session (sNN-<slug>.html)
│   │   ├── s01-foundations.html            ← Session 1 · Foundations
│   │   ├── s02-foundry.html                ← Session 2 · Microsoft Foundry
│   │   └── s03-model-integration.html      ← Session 3 · Model Integration
│   ├── topics/                             ← reference deep-dives (cross-linked from sessions)
│   │   ├── ref-foundry.html                ← Microsoft Foundry, step by step
│   │   ├── ref-cloud-computing.html        ← cloud computing overview
│   │   └── ref-git.html                    ← how git works
│   └── assignments/                        ← homework briefs (aNN.md)
│       └── a1.md                           ← Assignment 1 · run backend, build admin UI
├── code/                                   ← demo code shown live
│   ├── backend/                            ← RAG Teaching API (FastAPI + Qdrant, uv, docker compose;
│   │                                          see its README for run & credentials guides)
│   └── frontend/                           ← the console: a React GUI over the same API
├── data/                                   ← the final-project corpus and its measurements
│   ├── 01..16-*.md                         ← 16 documents on retail deposits and savings
│   ├── questions.md                        ← the golden set: 15 questions with known answers
│   ├── redteam.md                          ← the security probe set: 22 attacks + 10 controls
│   └── redteam/                            ← the poisoned-document fixture (never ingested)
├── NOTES.md                                ← what was built and what it measures — read this for the project
└── _raw_inputs/   (git-ignored)            ← private source material (WhatsApp, spreadsheet, logs)
```

## Presenting it

[`DEMO.md`](DEMO.md) is a presenter's runbook — what to start, what to click, what
should appear, and one line per step saying why it matters. Romanian version:
[`DEMO.ro.md`](DEMO.ro.md).

## The final project, in three commands

Full instructions in [`code/backend/README.md`](code/backend/README.md); the short version,
with the backend running and the corpus loaded:

```bash
cd code/backend
uv run python scripts/evaluate.py --judge                       # the 15 golden questions
uv run python scripts/redteam.py --with-poison                  # the 32 security probes
uv run --with pytest pytest                                     # 230 tests, no stack needed
```

Both measured runs, and the honest account of what the numbers do and do not prove, are
in [`NOTES.md`](NOTES.md).

## Conventions

- **Docs are plain HTML.** Each session page links `resources/theme.css` and uses
  the classes documented in `resources/ui-kit.md`. Start from `session-template.html`.
- **Palette is locked.** Primary `#2c2d2f · #0de7e7 · #c73a52 · #eeeeee`;
  secondary `#1cb9c8 · #001240 · #ed6a5a · #292f36 · #e4c02e`. Reference tokens,
  never hardcode hexes. See the UI kit.
- **Demos live in `code/`.** Python against Azure AI Foundry (`azure-ai-projects`,
  `azure-ai-inference`), keyless auth (`DefaultAzureCredential`). Models in play:
  `gpt-5.1` + `text-embedding-3-small`. Never commit endpoints or keys.
- **`_raw_inputs/` is git-ignored** and stays local.

## Getting oriented

1. Read `curriculum-ai-engineering-on-azure.md` — what's being taught and why.
2. Read `HANDOFF.md` — where we are, decisions locked, and open blockers.
3. Read `resources/ui-kit.md` — how to make anything look right.
