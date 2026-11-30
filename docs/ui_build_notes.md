# Phase 9 build notes — UI integration

Scope (build guide, Phase 9): wire `ui/index.html` to a real run, the hand-off log and the dossier JSON; replace the
simulated script and the sample dossier; keep the claim drawer with source quotes; no new tabs (author, 2026-11-20).
Done when: an end-to-end run started from the UI produces a dossier.

## Server (`switchagent/server.py`)

- `GET /api/run?q=…` now runs the whole pipeline by default (`synthesize=1`; `synthesize=0` = Orchestrator only, used by
  the developer screen). Optional patient factors from the screener's fixed vocabulary only:
  `allergies=latex,polysorbate_80`, `prior_reaction=<product name>`, `setting=infusion_center|clinic|home_self_injection`.
  They are validated by `screener.screen.validate` before the run starts; a bad value is refused and the run lock released.
- The returned dossier is kept in server memory per session (`_runs[sid]['dossier']`); that copy may hold the patient
  fit. A **population-only** copy (patient fit removed) is written to `reports/dossiers/<session_id>.json` so a stored
  run can be reopened after a restart. Patient factors are never written to disk or the database.
- `GET /api/dossier?id=<session_id>` → memory copy, else the stored population copy (with a note that patient fit is
  not kept). `GET /api/dossier?sample=X1..X4` → the Phase 8 final-check dossiers, no cost.
- `GET /api/factors` → allergen and setting vocabulary. `/api/session` gains `has_dossier`; `/api/sessions` gains
  `has_dossier` per row.

## Live hand-offs (`synthesizer/beam.py`, `synthesizer/synth_pipeline.py`)

- Before Phase 9 the tree's hand-offs were written as session steps only after the whole tree finished, so the UI could
  not show them live. `run_tree(..., on_log=)` now wraps the tree log in a list that also calls `on_log` on each entry;
  the pipeline writes each hand-off step as it happens. The Beam controller's hand-off goes back to the Thought generator
  when it kept nodes below depth 3, otherwise to Safety outputs; if the tree stops at a limit mid-way a closing
  Beam controller → Safety outputs step is added. Order of steps unchanged.
- Stale plan gaps removed: the placeholders "The Patient-Fit Screener is Phase 7…" and "The Tree of Thought synthesizer
  is Phase 8…" (`orchestrator/plan.DEFERRED`) are filtered out of the claim pack's gaps, since those phases now run.
  They appeared in the X2–X4 final-check dossiers.

## UI (`ui/index.html`)

Three screens, as decided. The Evidence search and Orchestrator-only screens are kept for development behind
"Developer tools" (top right, or `?dev=1`); nothing was removed.

1. **Request** — drug name with the live resolver (product tables folded behind a one-line count), indications, an
   editable committee question filled from the resolved drug, and an optional *Patient-specific check* with fixed
   choices only (allergen chips, prior reaction from the resolved products, setting). Unwired fields from the mock
   (free-text dosage, free-text allergies, state, second indication box) were removed. Stored dossiers X1–X4 open at
   no cost.
2. **Agents working** — polls `/api/session` every 1.5 s. Two rows of stages: Research (Drug Resolver, Regulatory
   checks, Evidence retrieval, Extractor + Verifier, Calculators) and Synthesis (Synthesizer, Thought generator, Critic,
   Beam controller, Safety outputs, Dossier writer), each lit from the real steps, with call counts and the tree level.
   Status, elapsed time, model cost and tool calls on top. *Hand-offs between agents*: one line per hand-off
   (Orchestrator → tool and back, then each Synthesizer hand-off with claims, nodes, kept/pruned, seconds). The full
   developer trace (thoughts, tokens, cost) is folded below. Recent runs list opens a run's trace or its dossier. When
   the run finishes with a dossier it opens automatically.
3. **Dossier** — renders `dossier/v1`: header (drug, path, alternatives, FDA data date, patient check, session),
   use/price labels, recommendation banner (level by code with reasons; best overall; lowest risk; best for this patient
   with "never for this patient", or robustness when no patient check), then Summary with the selected strategy's
   conditions, Products (products in the tree; others folded), Switch strategy (3-level tree, click a node for scores,
   rationale, conditions and citations), Patient fit (label quotes), Cost (sorted by saving, selected product marked,
   discount scenarios, break-even), Clinical evidence, Regulatory status, State rules, Limitations & gaps, Sources (all
   claims by status, the Orchestrator's research notes, synthesis run stats). Writer text for Products, Strategy and Cost
   is folded under "Written explanation, with citations" because the tables carry the figures. Every [Cn] opens the
   claim drawer: claim, status meaning, quote, qualifier, source link, as-of date. Export JSON leaves the patient fit out.

## Tests (offline, $0)

- `tests/test_server_phase9.py` (4): dossier with patient fit in memory and population copy on disk with no patient
  data; bad factors refused and lock released; Orchestrator-only run has no dossier; samples and bad ids.
- `tests/test_synthesizer_dossier.py` +1: hand-offs are written live through the LangGraph engine (2, 5, 8 hand-off
  steps exist when the critic scores levels 1–3) and the closing order is unchanged.
- UI checked in a headless browser against a mock API (request, live run, X1/X3/X4 dossiers, claim and node drawers):
  no script errors.

## Demo run (the Done-when check)

One paid run from the UI, about $1: Remicade, no patient check. Pass when the run finishes with a dossier shown on
screen 3, hand-offs appear live on screen 2, and every [Cn] tag in the summary opens a claim in the drawer.

## Changes after the first Mvasi run (2026-11-21)

- **Pause while evidence loads.** `orchestrator.agent.loading_evidence` finds an observation from `ensure_evidence`,
  `gather_evidence`, `search_evidence` or `extract_and_verify` with status STARTED, INGESTING or BUSY. The graph then
  ends right after that tool (no further model call), the run finishes as `needs_user` with a code-written "Please
  wait" answer and a `wait_for_evidence` step, and no dossier is built. `/api/session` adds `waiting_evidence` with
  the load's status (`/api/ingest?family=`); the Agents working screen shows a yellow box with the load's step and
  document counts (polled every 5 s) and a "Run again" button that is enabled when loading has finished. The run's
  parameters, including any patient factors, are kept only in the browser tab for the re-run.
- **Per-unit cost.** When the savings defaults have no annual quantity for a drug, the claim pack adds a savings claim
  with the per-unit prices and `unit_saving_share`; the product score (and so the critic's savings score) uses that
  share; the writer can cite it with `{{Cn.unit_saving_share}}`; the dossier's cost table shows "x% less per mg".
- Tests: `tests/test_wait_and_unit_cost.py` (6).
