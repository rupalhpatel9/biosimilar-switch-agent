# Phase 10 build notes — Long-term memory

Plan approved 2026-11-21 with the author's decisions: (1) when a stored dossier exists, **ask every time** (open the
stored one or rebuild); (2) a stored dossier older than **30 days** is suggested for a rebuild; (3) build the
**read-only MCP server**. Done when (build guide): a second run on the same drug reuses stable facts and re-checks
time-sensitive ones.

## 10.0 Dossier history (migration 011)

- `agent.dossier`: one row per finished population dossier: drug family, path, reference, question, level, best
  product, FDA data dates, the **snapshot** (below), the dossier JSON, source (`run` or `backfill`), created_at. A CHECK
  refuses any dossier that carries a `patient_fit` section.
- `agent.dossier_claim`: one row per cited claim: kind, status, text, source, URL, quote, qualifier, as-of date,
  time-sensitive flag.
- Written by `switchagent/memory/history.py`; every function returns nothing (never fails a run) when the tables are
  missing. `population()` strips patient fit and runs the session's patient-key check before anything is stored.
- `orchestrator/agent.run(..., synthesize=True)` stores the dossier when the session store is the database
  (`memory.reuse.remember`). The `reports/dossiers/` file copy stays as a fallback.

## 10.1 Freshness rules (`switchagent/memory/freshness.py`)

| Kind of fact | Class | Rule |
|---|---|---|
| study fields, study design | stable | reused from the stored extraction and verification (same pipeline config) |
| regulatory (licensure, interchangeability) | time-sensitive | re-read from the latest loaded Purple / Orange Book |
| benchmark prices (savings) | time-sensitive | re-read from the latest loaded price file; a move over 5% is a change |
| NDC listings, entry timing | time-sensitive | re-read from the NDC Directory |
| state substitution rules | time-sensitive | re-read from the approved rules; older than 180 days is flagged for re-verification |

Time-sensitive facts are never taken from an old dossier. A **snapshot** is a dossier's time-sensitive facts
(alternatives with active and interchangeable status, benchmark prices, state rules, FDA data dates) plus the ids of
the verified studies in the store. `snapshot_now()` builds one by code only: the same resolver, FDA checks and
calculators a run starts with, in a throwaway in-memory session (no model call, $0).

## 10.2 What changed since the last dossier

`compare(old, new)` lists: new or withdrawn alternatives; interchangeability or marketing-status changes; benchmark
prices that moved more than 5%, appeared or disappeared; state rules added, removed or changed; newly verified
studies; new data-file releases (reported, but not counted as a change of fact). After a run, the dossier's `memory`
section names the previous dossier for the same drug and lists these changes; the Dossier screen shows them at the
top. Back-filled dossiers have no study ids recorded, which the comparison says instead of guessing.

## 10.3 Reuse or rebuild (UI and server)

- When the drug is recognised on the Request screen, `/api/memory` lists stored dossiers for it. If one exists, the
  screen shows it (level, best product, age) and `/api/recheck` re-checks it by code ($0, a few seconds).
- The answer is shown with two buttons, every time: **Open stored dossier ($0)** and **Rebuild (~$1)**. Rebuild is
  recommended when the dossier is older than 30 days or anything changed; otherwise opening it is recommended. The
  Generate button is hidden while there is a choice to make.
- Opening it serves the stored dossier with a banner: stored date, age, when it was re-checked, and the changes. With
  a patient check, the Phase 7 screen and the best-for-patient rule are re-run by code on the stored products and
  strategy tree (`memory.reuse.patient_fit`); the result is shown, never stored.

## 10.4 MCP server (`switchagent/memory/mcp_server.py`)

Read-only, standard input/output. Tools: `dossier_history(family, reference, limit)`, `get_dossier(dossier_id, full)`,
`get_claims(dossier_id, kind)`, `freshness(dossier_id)`. Population-level data only. Works with the mcp SDK 2.x
(`MCPServer`) and 1.x (`FastMCP`); `requirements.txt` adds `mcp>=1.0,<3`. Register in Claude Desktop:

```json
"mcpServers": {"switch-dossier-memory": {"command": "<repo>/.venv/bin/python",
               "args": ["-m", "switchagent.memory.mcp_server"], "cwd": "<repo>"}}
```

## 10.5 Back-fill, tests, check

- `scripts/memory/backfill.py --apply` loads the 4 Phase 8 final-check dossiers and the server's saved dossiers
  (patient fit removed; created_at = file time; study ids "not recorded").
- Offline tests: `tests/test_memory.py` (16): snapshots, comparison (including a 2% price move that is not a change),
  age and recommendation rules, stale state rules, code-only re-check, history save/read with a fake database,
  patient fit never stored, `remember` never failing a run, re-check and stored view, patient fit on a stored dossier
  (FLAGGED never chosen), server endpoints, MCP tools, run stores only with a persistent store.
- **Pre-registered check** (`scripts/memory/check_phase10.py`, fixed 2026-11-21 before the paid run): one Remicade
  rebuild from the UI, then M1 stable facts reused (at least one study from storage, none re-extracted), M2
  time-sensitive facts re-read (no difference from a code-only re-check now; regulatory checks run in the run), M3
  changes since the previous Remicade dossier shown, M4 reuse costs $0, M5 no patient data in any stored dossier.
  Pass = 5/5. The rebuild runs once; only a technical error allows a re-run.
