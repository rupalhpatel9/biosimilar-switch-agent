# Phase 6 build notes — Calculator

Per-phase notes, like `orchestrator_build_notes.md`. The build guide keeps the summary; dated decisions are in
`decision_log.md`; deferred items in `deferred_enhancements.md`.

**Phase 6 — Calculator** · *plan approved 2026-11-20*
- Before it: load CMS ASP, NADAC and the state rules table (deferred from Phases 1–2).
- Earliest-entry logic (guide 7.2) and savings scenarios (guide 7.3) as deterministic functions.
- Done when: unit tests pass on hand-computed cases.
- **Plan (approved 2026-11-20, all recommendations):**
  - 6.0 sources: the author downloads the October 2026 Medicare Part B payment limit files and the October 2026 NDC-HCPCS crosswalk (CMS, quarterly; final files 2026-09-17), the latest NADAC 2026 CSV (data.medicaid.gov, weekly) and the FDA NDC Directory text file, into `data/pricing/` (git-ignored).
  - 6.1 schema (migration 009): `pricing.payment_limit`, `pricing.ndc_hcpcs`, `pricing.nadac` (latest rate per NDC), `fda.ndc_product` (NDC → application number), `policy.state_substitution` (statute and as-of date per row).
  - 6.2 loaders and code mapping HCPCS → NDC → application number → Purple / Orange Book product (replaces the hand-typed HCPCS codes marked VERIFY in guide section 3); coverage report per demo product.
  - 6.3 state rules for Pennsylvania, New York, California, Texas and Florida: drafted from the statutes with citations, each row approved by the author before use.
  - 6.4 earliest-entry calculator (small molecules: Orange Book patents by type, PED, PC exclusivity; biologics: 12-year BPCIA exclusivity plus Purple Book dates; litigation and settlements as gaps).
  - 6.5 savings scenarios (deterministic; always a range; benchmark source and date on every figure; Part B figures labelled as Medicare payment limits, not acquisition cost).
  - 6.6 Orchestrator tools (`benchmark_prices`, `entry_timing`, `savings_scenarios`, `state_rules`); cost, patent-timing and state-rule sections become planned when data is present.
  - 6.7 real-data check (Remicade, Humira, Lipitor) and an author spot check of 5 prices against the CMS file.
  - Choices: only the October 2026 quarter (no history yet); FDA NDC Directory added as a source; adalimumab priced from NADAC where present, otherwise a stated gap (Part D Spending Dashboard deferred, D12); D1 and D9 left for the start of Phase 8.

## 6.1–6.2 Pricing data loaded (2026-11-20)

- Migration `009_pricing.sql`: schemas `pricing` and `policy`, `fda.ndc_product` / `fda.ndc_package`, release table with file hashes, `latest_*` views, `pricing.ndc_family` (package NDC → application → latest Purple / Orange Book family) and `pricing.hcpcs_family` (HCPCS → payment limit → NDC → family).
- Parsers `switchagent/pricing/parse.py` (stdlib only, 19 tests in `tests/test_pricing_parse.py`); loader `scripts/pricing/load_pricing.py` (dry run, `--only`, `--replace`; a source is refused if more than 0.5% of rows fail to parse); report `scripts/pricing/coverage.py`.
- Loaded: Part B payment limits Oct–Dec 2026 (918 HCPCS codes); ASP crosswalk (7,402 rows; 1 CMS typo skipped: a 12-digit NDC under J7331); NADAC as of 2026-11-18 (30,211 NDCs; 2,969 NDCs priced only in earlier weeks of the file are left out, so no stale rate is used as current); FDA NDC Directory of 2026-11-19 (336,255 product and package rows; 78 packages without a listed product skipped).
- Not loaded: the AWP, OPPS and PrEP crosswalks and the "Drugs not payable under Part B" list (not needed for the demo drugs).
- **Coverage** (`reports/pricing_coverage_2026-11-20.txt`): 50 active demo products, 46 with an NDC, 40 with a benchmark price.
  - Infliximab: all 4 products priced by Part B (per 10 mg: Remicade J1745 $29.856, Inflectra Q5103 $28.456, Renflexis Q5104 $25.649, Avsola Q5121 $34.686).
  - Adalimumab: no Part B code (self-administered); NADAC prices Humira and 7 of 10 biosimilars. **No benchmark for Abrilada, Amjevita and Hulio** → stated gaps (decision E); this meets D12's trigger in part, D12 stays deferred.
  - Atorvastatin: Lipitor $13.38–19.12 and generics $0.02–0.07 per tablet; 4 ANDAs list no NDC (approved, not marketed) and 2 marketed ANDAs have no NADAC rate.
  - Insulins: priced by NADAC per mL; Langlara has no rate yet.
- **Unit caution for 6.5:** NADAC prices per EA (pen or syringe) or per ML, and this differs between products of the same strength (Hadlima per mL, Simlandi per syringe); Humira's range ($3,366–6,745 per EA) mixes 40 mg and 80 mg presentations. Savings must be computed per dose (strength and volume from the NDC Directory), never by comparing per-unit rates directly.

## 6.3 State substitution rules (2026-11-20)

- Drafted from the statutes (`docs/state_rules_draft_v1.csv`, 10 rows: PA, NY, CA, TX, FL × A-rated generics and interchangeable biologics), each with citation, source link, as-of date and a `verify` note where the source was a summary or an older copy (Texas § 562.009(a) patient choice, Florida's missing prescriber-notice duty, New York patient refusal).
- **Author approved all 10 rows as drafted** (`docs/state_rules_reviewed_v1.csv`); loaded with `scripts/pricing/load_state_rules.py` into `policy.state_substitution` (status `approved`). The Calculator and the Orchestrator use approved rows only; a correction is a CSV edit and a reload.
- Summary: generics mandatory in PA, NY, FL, permitted in CA, TX; interchangeable biologics mandatory in NY, permitted elsewhere; prescriber notice after a biologic substitution 72 h (PA), 5 business days (NY), 5 days (CA), 3rd business day (TX), none found (FL).

## 6.4 Earliest-entry calculator (2026-11-20)

- `switchagent/calculator/entry.py`: pure functions `small_molecule_entry` and `biologic_entry` (tested on 11 hand-computed cases, `tests/test_entry.py`) and `entry_timing(family, path, typed, today)` which reads the latest Orange / Purple Book, the FDA NDC Directory and uses the Orchestrator's `pick_reference`.
- **Rules:** barriers classified `blocks_all` (drug-substance patent, NCE, NP, BPCIA 12-year), `design_around` (drug-product patent), `carve_out` (method-of-use patent; I, D, M, ODE exclusivity), `unclassified` (codes with unconfirmed meaning), `first_generic` (PC 180 days, reported separately). Output is a range: earliest possible (blocks_all only) to latest listed, with the driving barrier named. Orange Book `*PED` dates already include the 6 months; a PED exclusivity takes the kind of the term it extends. Delisted patents are excluded and named. BPCIA exclusivity from the Purple Book date, else first licensure + 12 years (said so). "Listed in the NDC Directory" is used as evidence of marketing and is labelled as a listing date, not a launch date. Other 351(a) products of the same molecule are named as not substitutable.
- **Real-data check** (`reports/entry_timing_2026-11-20.txt`, checked against known market history): Remicade — 3 biosimilars listed (Inflectra 2016-11, Renflexis 2017-04, Avsola 2019-12); Humira — all 10 biosimilars listed, Amjevita 2023-01-31 and the July 2023 wave match the known launches, orphan exclusivity to 2028-02-24 (carve-out); Lipitor — 24 active A-rated ANDAs; Humalog — no biosimilar and no statutory barrier; Lantus — 3 interchangeable biosimilars listed.
- Fixed after the check: (1) NDC listing dates can precede launch (Rezvoglar listed at approval 2021-12, launched later) or reflect a relabel (Semglee 2023-07), so the output says "listing date" with a caveat; (2) Lipitor's 2012-05-29 is the earliest *active* A-rated approval (the first generic, 2011-11-30, is no longer listed), so the field was renamed and a caveat added that the Orange Book drops expired patents and discontinued ANDAs; (3) other 351(a) products (e.g. Admelog for insulin lispro) are now listed as not substitutable.
- Gaps (stated in every result): litigation, settlements, Paragraph IV certifications, BPCIA patent dates.

## 6.5 Savings scenarios (2026-11-20)

- `switchagent/calculator/savings.py`: pure functions (unit conversion, per-product prices, scenario grid and range; 41 hand-computed tests in `tests/test_savings.py`) and `benchmark_prices` / `savings_scenarios` for real data; report `scripts/pricing/savings_report.py`.
- **Defaults** (`docs/savings_defaults_v1.json`, author accepted the recommendations; **unvalidated, pharmacist check deferred as D13**): 100 patients; conversion 50/75/90%; contract discount 0/10/20/30% on the alternative's benchmark; annual quantity per patient for each demo drug (cost-modelling assumptions, not dosing guidance). Every result prints the defaults' status.
- **Rules:** biologics compared per mg or insulin unit (NADAC EA / ML converted using the NDC Directory strength, or NADAC's description for kits); small molecules per tablet of the same strength. One source per comparison: Part B payment limits only when every presentation of the reference is intravenous (Remicade), otherwise NADAC. Authorized generics count as generics; a brand's unbranded version (e.g. Lilly's insulin lispro, Celltrion's adalimumab-aaty) is named with its labeler and never sets the reference price. Output: savings per patient-year at benchmark, a 12-cell grid (conversion × discount), a worst-to-best range, and the discount needed to break even when the alternative costs more. Switch-back applied only when rates from verified studies are passed; otherwise a stated gap.
- **Real-data check** (`reports/savings_2026-11-20.txt`): Infliximab (Part B, per patient-year at benchmark) Renflexis +$957, Inflectra +$318, Avsola −$1,099 (needs ≥ 13.9% discount). Adalimumab (NADAC) Humira $84.19/mg vs biosimilars $12.06–22.61/mg, about $64,000–75,000 per patient-year; Abrilada, Amjevita, Hulio have no NADAC price (stated gaps). Lipitor $13.38–19.12 vs generics $0.02–0.07 per tablet, about $4,900–7,000 per patient-year. Lantus $0.0616/unit: branded Semglee costs more (needs ≥ 76.2% discount), its unbranded versions and Rezvoglar cost less. Humalog: no biosimilar, so no scenario.
- Fixed during the check: kits (Humira and kit-packed biosimilars) have no strength in the NDC Directory, so the strength is read from NADAC's description; Humalog was wrongly priced from Part B because its label allows IV use, so Part B now needs every presentation to be IV; unbranded versions are named with their labeler.

## 6.6 Orchestrator tools (2026-11-20)

- `switchagent/calculator/state_rules.py` (approved rows only) and four tools in `switchagent/orchestrator/tools.py`: `entry_timing`, `benchmark_prices`, `savings_scenarios`, `state_rules` (Deps fields with the real functions; tests use fakes).
- `resolve_drug` runs the planned calculators in code (`run_planned_calculators`: entry timing, savings, state rules for the drug type) and returns them as `calculator_results`; no model step is used. A failure becomes a gap in its section; the run continues.
- `savings_scenarios` accepts switch-back rates only as fractions with `switch_back_sources` naming studies extracted and verified in the run; otherwise REFUSED.
- Plan: `patent_timing`, `cost_analysis`, `state_rules` are now planned sections. Missing inputs (switch-back not applied, products without a price) are listed under `cost_inputs` (renamed after 6.7).
- Prompt: rule 7 (use the calculator results, ranges, price label and date, defaults unvalidated) and the final answer adds Market entry, Cost scenarios and State substitution rules (limit 600 words).
- Tests: 6 new calculator-tool tests; 60 Orchestrator tests pass on Python 3.15 and 3.14.

## 6.7 Final check (2026-11-20)

- Script `scripts/pricing/check_phase6.py` (checks fixed in its docstring before the runs).
- **Prices** (`reports/phase6_price_check_2026-11-20.csv`): J1745 $29.856, Q5103 $28.456, Q5104 $25.649, Q5121 $34.686 per 10 mg — all match the CMS file in code and were marked Y by the author. J0135 (adalimumab) is not in the Part B file (self-administered); no replacement was checked.
- **End-to-end** (`reports/phase6_e2e_2026-11-20.txt`, run once each): Remicade, Humira and Lipitor all PASS on C1–C5 (done; calculators stored, none ERROR; right price source; defaults called unvalidated; ≥ 3 states); 59–100 s, $0.38 in total.
- Reading of the answers: market entry, regulatory facts, price figures and state rules match the calculator outputs; Remicade correctly notes that the state rules apply to interchangeable biologics and none of its biosimilars is interchangeable; the Verifier caught a wrong population size (15 for 15,726) in the Lipitor evidence. Issues: "cost analysis" listed as a gap (fixed: `cost_inputs`); the Humira run did its own per-patient-year multiplication and used discontinuation rates (0%, 9.8%) as switch-back inputs, both flagged in its answer (D14).
- **Author:** cannot confirm pricing assumptions; best guesses stand for the demo, and pharmacist verification of the defaults, the spot check and the cost sections is deferred (D13).

**Phase 6 status: done for the demo (2026-11-20)**, with pricing verification open as D13 and prompt tightening as D14.
