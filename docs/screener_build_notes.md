# Phase 7 build notes — Patient-Fit Screener

Per-phase notes, like `calculator_build_notes.md`. The build guide keeps the summary; dated decisions are in
`decision_log.md`; deferred items in `deferred_enhancements.md`.

**Phase 7 — Patient-Fit Screener** · *done 2026-11-20*
- Guide 5.4: fit per product from verified label text (CLEARS / REVIEW / FLAGGED / UNKNOWN); never part of any score;
  every alternative stays in the comparison; a FLAGGED product can never be the recommended switch; wording is
  "no conflict found in the label", never "safe"; "best overall" and "best for this patient" both reported.
- Done when: synthetic cases produce the expected statuses and the "safest for this patient" call-out.
- **Plan (2026-11-20, recommendations A–E taken as approved when the author asked to build without delay):**
  A silent label → REVIEW · B allergens latex, polysorbate 80, polysorbate 20, sorbitol, plus prior product reaction and
  setting · C code rules, no model · D interim cost order for the call-out until Phase 8 · E expected results drafted by
  Claude from label text, approved by the author, pharmacist check deferred (D15).

## What was built

- **Label facts** (`switchagent/screener/label_facts.py`, migration `010_label_facts.sql`, builder
  `scripts/screener/build_label_facts.py`): code rules over the stored label sections (description, inactive ingredient,
  how supplied, storage, dosage, warnings). Per sentence: EXPLICIT_FREE ("not made with / not manufactured from natural
  rubber latex", "latex free", "does not contain polysorbate 80") or MENTIONED (natural rubber or latex, polysorbate 80,
  polysorbate 20, sorbitol). Quotes are exact substrings (a window of about 300 characters for very long how-supplied
  paragraphs). Sentences split on ". ", ";" and line breaks, never on decimal points ("0.8 mL"). "Rubber stopper" alone
  is not latex. Per product: MIXED when some statements say free and others present (Humira's needle covers).
  Loaded: 189 facts from 2,263 label chunks, 25 products with labels (`reports/label_facts_2026-11-20.txt`).
- **Fit rules and call-out** (`switchagent/screener/screen.py`): allergen MENTIONED → FLAGGED, MIXED → REVIEW
  ("choose a presentation free of it"), EXPLICIT_FREE → CLEARS, NOT_MENTIONED → REVIEW (absence is not proof), no label
  → UNKNOWN; prior reaction to the product → FLAGGED, to another product of the same molecule → REVIEW; home
  self-injection with an IV-only product → REVIEW; worst status wins. Factors only from fixed lists (no free text, so no
  identifiers). Call-out when the ranked leader does not clear and a lower-ranked product does; otherwise "no ranked
  alternative clears; pharmacist review needed".
- **Agent integration, privacy by design** (`switchagent/screener/data.py`, `orchestrator/agent.py`): the model never
  sees patient factors. Code runs the screen after the model's answer is stored and appends the "Patient fit" section to
  the returned answer only; the stored session keeps the population-level answer and `screener:patient_fit` (ran, number
  of products). Interim ranking: savings per patient-year at benchmark (Phase 8 replaces it). A failed screen becomes a
  stated gap ("treat every product as UNKNOWN"). `run_agent.py --allergy/--prior-reaction/--setting`.
- **Tests:** 18 Screener tests (rules on real label sentences, fit rules, call-out, ranking, section text) and 5 new
  Orchestrator tests (factors never stored or sent to the model, section returned, call-out, no factors →
  population-level, bad factor rejected before any call, screen failure as a gap); 82 offline tests pass on 3.15.

## Results

- **Synthetic cases v1** (`docs/screener_cases_v1.json`, 14 cases, expected results drafted from the label sentences in
  `reports/label_mentions_2026-11-20.txt`, approved by the author before the run, run once): **14/14 PASS**
  (`reports/screener_cases_v1_2026-11-20.txt`). Covered: latex (leader needs review → call-out; leader clears → none),
  polysorbate 80, sorbitol, latex + prior reaction, prior reaction to Remicade, home self-injection (IV-only and
  subcutaneous), polysorbate 20 for insulin glargine, Lipitor with no generic labels (UNKNOWN), no factors, and a
  rejected free-text allergen.
- **Hyrimoz** (not asserted in the cases): latex EXPLICIT_FREE from "Prefilled syringes and injection devices are not made
  with natural rubber latex", confirmed in the facts report.
- **End-to-end** (`reports/phase7_e2e_2026-11-20.txt`, Humira + synthetic latex allergy, run once): E1–E5 all Y, $0.14,
  94 s. Cyltezo FLAGGED; Humira, Hadlima, Hulio, Yuflyma REVIEW; Abrilada, Amjevita, Hyrimoz, Idacio, Simlandi, Yusimry
  CLEARS; best overall and best for this patient Yusimry (leads the interim cost order and clears). Neither "latex" nor
  the section was stored.

## Limits

- Only four allergens plus prior reaction and setting (D15). Label text only: device parts not described in the label
  are invisible (hence REVIEW for silence). Generic small-molecule labels are not loaded (generics UNKNOWN). Statuses are
  per product, not per presentation (MIXED points to presentation choice). Ranking is interim until Phase 8.

## How to add or change an allergen

1. `switchagent/screener/label_facts.py`: add the key to `FACTORS` and its patterns to `FREE_RULES` / `MENTION_RULES`.
2. `switchagent/screener/screen.py`: add the key and its display name to `ALLERGENS` (the fixed list users choose from).
3. `scripts/orchestrator/run_agent.py`: add it to the `--allergy` choices (and the UI list in Phase 9).
4. A new migration widening the `factor` CHECK on `evidence.label_fact` (e.g. `011_label_fact_factors.sql`).
5. Run `scripts/screener/dump_label_mentions.py` with the new keyword to read the real label wording first, then
   `scripts/screener/build_label_facts.py` and check its report.
6. Add tests on real label sentences and new synthetic cases (a `screener_cases_v2.json`, approved before its run).
