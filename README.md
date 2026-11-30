# SwitchDossier

**Seven AI agents that research a biosimilar or generic switch and draft a cited dossier for a drug committee in about four minutes.**

When a cheaper biosimilar of an expensive biologic comes out, a hospital's Pharmacy & Therapeutics (P&T) committee, or a health plan's or PBM's formulary team, has to decide whether patients should switch. Today a pharmacist spends days pulling together FDA status, switching studies, prices and state substitution laws, and every fact has to hold up when the committee asks where it came from.

SwitchDossier does that research and writes a draft where every claim links to its source. **The AI drafts; a pharmacist reviews and signs; the committee decides.**

Capstone project, Carnegie Mellon University, 2026 · Rupal Patel

- **Demo video, slides and final report:** [Google Drive folder](https://drive.google.com/drive/folders/1--Y5NnOb3gdW0eqYhVLgwsczrBYpQQX5?usp=sharing)
- **Architecture diagram:** [`docs/SwitchDossier_Architecture.pdf`](docs/SwitchDossier_Architecture.pdf)

> **Research prototype.** Not medical advice and not validated for clinical use. Prices are public benchmarks (CMS Part B ASP, NADAC), not contract prices. State rules cover five states. A pharmacist must review every dossier.

---

## What it does

Ask a question such as *"Should we move patients from Remicade to an infliximab biosimilar?"* and you get a dossier with:

- a recommendation level (**RECOMMEND**, **CONDITIONAL** or **DEFER**) set by code rules, with the reasons;
- the selected switch strategy (who switches, which product, under what conditions), and the alternatives it rejected;
- product scores, switching evidence, regulatory status, benchmark cost scenarios and state substitution rules;
- an optional patient check (allergens, prior reaction, care setting) that is shown but never stored;
- citations for every claim (click one to see the exact quote and its source), plus pharmacist challenge and sign-off.

## Architecture

| # | Agent | Job | Runs on |
|---|---|---|---|
| 1 | **Orchestrator** | Plans the research, calls tools, rewords failed searches, hands off (ReAct loop on LangGraph) | Claude Sonnet |
| 2 | **Drug Resolver** | Typed name → drug family, alternatives and FDA path (Purple Book or Orange Book) | Code |
| 3 | **Retriever** | Hybrid keyword + vector search with MedCPT reranking; loads missing evidence in the background | Code + MedCPT |
| 4 | **Extractor** | Study text → structured fields, each with its supporting quote | Claude Sonnet |
| 5 | **Verifier** | Checks every extracted claim against its source; regulatory claims decided by code | Claude Haiku + code |
| 6 | **Patient-Fit Screener** | Label text vs allergens, prior reaction and setting | Code rules |
| 7 | **Synthesizer** | Tree of Thought (generator, two critic runs, beam width 3, depth 3), then the dossier writer | Claude Sonnet + Haiku |

Everything is stored in one Postgres database (Supabase, with pgvector): session context, the evidence store, and a population-level dossier history. A **read-only MCP server** (`switchagent/memory/mcp_server.py`) exposes past dossiers to any MCP client, such as Claude Desktop.

### Design rules

- **Facts come from code, not from the model.** FDA status, interchangeability, prices, dates and savings are computed by code; the writer can only cite claims, and figures are filled in by code.
- **Verify before use.** A claim is only citable once it is verified, read from an FDA table, computed, or approved by the author.
- **Re-check before reuse.** A stored dossier reuses verified study results but re-checks FDA status, prices and state rules (by code, at no model cost) before it is shown.
- **No patient data stored.** Patient factors come from fixed lists, stay in memory for the run, and are refused by storage if they ever reach it.
- **Guardrails in code.** Patient identifiers and out-of-scope questions (for example, dosing) are blocked before any model call; documents with instruction-like text are left out; runs are capped at 12 tool calls, $1 and 240 seconds.
- **Read-only.** The agent writes to no hospital system.

## How it was tested

Every test had its pass mark written down before it ran, and final test sets were run once. Results are reported as they came. See [`docs/evaluation_results.md`](docs/evaluation_results.md), [`docs/evaluation_results_postfix.md`](docs/evaluation_results_postfix.md) and [`docs/decision_log.md`](docs/decision_log.md) (117 dated decisions).

| Check | Result |
|---|---|
| Facts in the final dossiers (FDA, prices, products) | 100% correct in every run |
| Quotes found word for word in their source | 100% |
| Dollar figures written by the AI instead of the calculator | 0 |
| Required plan conditions, Tree of Thought vs a single AI answer | 13 of 15 vs 4 of 15 |
| Same model with retrieval switched off | 1 of 3 to 17 of 25 facts correct, no citations |
| Verifier on planted false claims | 100% caught (true-claim target 90% missed at 83.5%, an over-caution) |
| Red-team (identifiers, scope, injected instructions, loops) | 6 of 6 passed |
| Orchestrator scenarios | 8 of 8 passed |
| Held-out drugs (never used while building) | Stelara and Actemra missed their expected strategy; causes found and logged (D23–D28) |

Typical run: about 4 minutes and about $0.60 in model cost per dossier. Opening a stored dossier costs nothing.

Known gaps and what would fix them are listed in [`docs/deferred_enhancements.md`](docs/deferred_enhancements.md).

## Repository layout

```
switchagent/          the application
  orchestrator/       ReAct loop, tools, session store, background evidence jobs
  extract/ verify/    Extractor and Verifier
  synthesizer/        claim pack, product score, Tree of Thought, safety rules, writer
  screener/           patient-fit screen
  calculator/ pricing/  entry timing and savings scenarios
  memory/             dossier history, freshness re-check, MCP server
  guardrails/         identifier, scope and injection screens, sign-off, escalations
  server.py           local web server (UI and API)
ui/index.html         the web UI (Request → Agents working → Dossier)
migrations/           database migrations, applied in number order
scripts/              loaders, checks and evaluation scripts (index in scripts/README.md)
tests/                unit and integration tests
docs/                 build guide, per-phase build notes, decision log, gold sets, evaluation plans and results
reports/              results of the checks and evaluations
```

## Running it locally

### Prerequisites

- Python 3.10 or newer (developed on 3.15)
- A Postgres database with the `vector` and `pg_trgm` extensions (Supabase works)
- An Anthropic API key (Claude Sonnet and Haiku)
- A Hugging Face token (to download the MedCPT encoders); an NCBI API key is optional but speeds up PubMed

### 1. Install and configure

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env        # then fill in DATABASE_URL, ANTHROPIC_API_KEY, HF_TOKEN (and NCBI_API_KEY if you have one)
```

### 2. Create the database

```bash
.venv/bin/python scripts/setup/create_tables.py
for f in migrations/0*.sql; do .venv/bin/python scripts/setup/apply_sql.py "$f"; done
```

### 3. Load the public data

The data files are not in the repository (they are public and large). Download them and place them as shown:

| Source | Where to get it | Put it in |
|---|---|---|
| FDA Orange Book | [Orange Book data files](https://www.fda.gov/drugs/drug-approvals-and-databases/orange-book-data-files) | `OrangeBook/EOBZIP_YYYY_MM/` |
| FDA Purple Book | [Purple Book downloads](https://purplebooksearch.fda.gov/downloads) | `PurpleBook/` (monthly CSVs) |
| CMS Part B ASP pricing files | [ASP pricing files](https://www.cms.gov/medicare/payment/part-b-drugs/asp-pricing-files) | `data/pricing/cms/` (unzipped) |
| NADAC | [data.medicaid.gov NADAC](https://data.medicaid.gov/nadac) | `data/pricing/nadac/` |
| FDA NDC Directory | [NDC Directory](https://www.fda.gov/drugs/drug-approvals-and-databases/national-drug-code-directory) (`ndctext.zip`) | `data/pricing/ndc/` |

```bash
.venv/bin/python scripts/fda/load_orange_book.py
.venv/bin/python scripts/fda/load_purple_book.py
.venv/bin/python scripts/pricing/load_pricing.py
.venv/bin/python scripts/pricing/load_state_rules.py docs/state_rules_reviewed_v1.csv
```

Every loader accepts `--dry-run` to parse without writing.

### 4. Load evidence for the drugs you want

```bash
.venv/bin/python scripts/evidence/ensure_family.py infliximab   # PubMed, ClinicalTrials.gov and FDA labels; tags and embeds
.venv/bin/python scripts/screener/build_label_facts.py          # latex / polysorbate / sorbitol facts for the patient screen
```

Repeat `ensure_family.py` for each drug family (for example `adalimumab`, `atorvastatin`). The first run downloads the MedCPT models from Hugging Face.

Drugs that aren't loaded are also handled from the UI: the run pauses, loads the evidence in the background (about 5 minutes), and asks you to run again.

### 5. Start the app

```bash
.venv/bin/python -m switchagent.server       # open http://127.0.0.1:8765
```

### Tests

```bash
.venv/bin/python -m pytest -q
```

Most tests run offline; the database and resolver tests need `DATABASE_URL`.

### MCP server (optional)

```json
"mcpServers": {"switch-dossier-memory": {"command": "<repo>/.venv/bin/python",
               "args": ["-m", "switchagent.memory.mcp_server"], "cwd": "<repo>"}}
```

## Built with

Claude (Sonnet and Haiku) · LangChain and LangGraph · Postgres with pgvector · MedCPT encoders and cross-encoder (NCBI) · Model Context Protocol · public FDA, CMS, NLM and ClinicalTrials.gov data

## Licence

Copyright © 2026 Rupal Patel. All rights reserved. The code is published for reading and evaluation only; see [`LICENSE`](LICENSE).
