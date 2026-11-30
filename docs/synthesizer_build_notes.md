# Phase 8 build notes — Synthesizer with Tree of Thought

Plan approved 2026-11-20 (build guide, Phase 8): 8.0 D1, D9, D14 · 8.1 claim pack · 8.2 product score · 8.3 thought
generator · 8.4 critic · 8.5 beam controller · 8.6 safety outputs · 8.7 dossier writer · 8.8 wiring and run log ·
8.9 tests and final check. LangGraph only; critic Claude Haiku 5.5, generator and writer Claude Sonnet 5.5; ToT
levels 1–2 listed by code, the model proposes level 3. Expected strategies (frozen before any Phase 8 code or run):
`docs/phase8_expected_strategies_v1.json`; pharmacist validation deferred (D16).

## 8.0 Pre-work (done 2026-11-20)

**D1 product-code synonyms** — `switchagent/product_codes.py`.
- Hand table of development codes and EU names for 15 products (infliximab: Inflectra CT-P13/Remsima, Renflexis
  SB2/Flixabi, Avsola ABP 710, Ixifi PF-06438179/Zessly; adalimumab: Amjevita ABP 501/Amgevita, Cyltezo BI 695501,
  Hyrimoz GP2017, Hadlima SB5/Imraldi, Abrilada PF-06410293/Amsparity, Hulio FKB327, Yusimry CHS-1420, Idacio
  MSB11022, Yuflyma CT-P17, Simlandi AVT02/Hukyndra; Semglee MYL-1501D). The FDA proper name with its 4-letter suffix
  comes from the Purple Book data. Lookup is case-insensitive.
- Matching: case-insensitive; spaces and hyphens inside a code optional ("ABP 710", "ABP-710", "ABP710"); never part
  of a longer word or code ("SB2" ≠ "SB25", "CT-P13" ≠ "CT-P131").
- `gather_evidence` adds `product_evidence` (per active alternative: number of abstracts naming it, top 3, and
  LOW_RELEVANCE when none does), computed once per run in code ($0); a lookup failure becomes a gap. Kept in memory
  (`session._products`) for 8.2; counts stored as `product_evidence` evidence.
- Real-data check (`scripts/synthesizer/check_prework.py` → `reports/phase8_prework_2026-11-20.txt`): no false name
  matches found by reading every listed hit; all known product-specific switching trials found (NOR-SWITCH and
  extension via CT-P13, SB2 transition, VOLTAIRE-X, SB5, AVT02, ABP 501 multi-switch, PF-06410293 multi-switch,
  FKB327/adalimumab-fkjp, CT-P17); Avsola 2 studies (earlier runs said none); Yusimry, Rezvoglar, Langlara 0
  (LOW_RELEVANCE).
- **Caveat found:** CT-P13 also names subcutaneous infliximab, so SC-vs-IV trials match Inflectra. Hence the 8.2 rule:
  evidence credit needs a verified switching study whose verified `switch_to` names the product.

**D9 one design per study** — `switchagent/extract/design.py`.
- Verified Extractor design wins (read from the abstract); PARTIAL keeps it with the Verifier's qualifier; otherwise
  (unsupported, contradicted, unverified, not reported) the PubMed publication-type tag; nothing known → other.
- Disagreement across evidence tiers → `design_conflict` shown to the pharmacist; never averaged or upgraded.
- Tiers for 8.2: randomized 3 · extension 2 · systematic review 2 · other clinical trial 2 · observational/registry 1 ·
  other 0.
- `extract_and_verify` reports one `design` per study and stores it with its source in the session evidence.
- Real-data check: 6 infliximab conflicts, resolved as intended (NOR-SWITCH, PLANETRA extensions → extension;
  PMID:33070332 → observational; PMID:33495387 → observational). PLANETAS extension (PMID:27117698) has no stored
  design verdict yet, so the store-only check falls back to the PubMed tag (rct, flagged); in a run the Verifier grades
  it before the rule applies.

**D14 calculator figures** — `switchagent/calculator/savings.py`, `orchestrator/tools.py`, `orchestrator/agent.py`.
- `scenarios` also returns reference and alternative cost per patient-year and savings per patient-year at each
  contract discount; `compact_savings` passes them on.
- Orchestrator rule 7: never compute a figure; a study discontinuation rate used as switch-back is a proxy.
- `SWITCH_BACK_DEFINITION` returned with the assumptions whenever switch-back rates are applied.

**Tests:** `tests/test_phase8_prework.py` (14); full suite 204 passed on the development Mac (2026-11-20).
Backups of the changed files: `reports/_backup_phase8_0/`.

## 8.1 Claim pack (built 2026-11-20)

`switchagent/synthesizer/claims.py` — `build_claim_pack(session, stored_studies, label_products)`.
- Numbered claims C1, C2, … with kind, text, status, citable, subject, source, source URL, quote, as-of date and
  time-sensitive flag. Later steps may cite only claims with a citable status: VERIFIED, PARTIAL (qualifier kept),
  FDA_TABLE (regulatory facts decided by code), COMPUTED (calculator figures and counts), AUTHOR_APPROVED (state
  rules). UNSUPPORTED / CONTRADICTED / NOT_FOUND study fields stay in the pack, not citable.
- Kinds: regulatory (a CONTRADICTED check is restated as the fact the FDA table shows, e.g. "Avsola is a biosimilar
  but not designated interchangeable"); study_field and study_design (one design per study, D9 conflict noted);
  savings (worded by code, figures kept alongside so the writer never types a number); entry_timing; availability
  (NDC Directory listing, A-rated ANDAs); state_rule; label_fact (population-level label statements, "absence is not
  proof" for silent labels); product_mentions (D1 counts).
- Study details come from the run (`session._studies`, kept in memory by `extract_and_verify`) and from earlier
  verified extractions with the pipeline's own schema, prompt, backend and model (`synthesizer/data.py`,
  `stored_studies`), reused at $0 as stable published results (guide 4.3); a run's own extraction always wins.
  Biologics: every study naming a product is looked up; small molecules: every stored study of the family.
- No patient factor enters the pack (tested); repeated gaps are listed once.

## 8.2 Product score (built 2026-11-20)

`switchagent/synthesizer/product_score.py` — `score_products(pack)`, 0–100, every point citing claim ids.
- Evidence 35: a study counts for a product only when it is a verified switching study (switch_to and outcome VERIFIED
  or PARTIAL) whose verified switch_to names the product (D1 names); small molecules: switch_to names a generic.
  Points: randomized 20 · extension / systematic review / other trial 14 · observational / registry 8 · other 4, ×
  PASS 1.0 (VERIFIED) / 0.75 (PARTIAL), INCONCLUSIVE 0.5, FAIL 0 (+ "risk signal"). Best study + 5 per further
  study with points (≤ +15), cap 35. None credited → 0, "evidence gap" with the number of abstracts naming it.
  Studies switching to an unnamed biosimilar are class evidence (`class_evidence`) for the strategy tree.
- Regulatory 25: licensed biosimilar 15, + interchangeable 10; small molecule AB-rated generic 25.
- Cost 25: saving per patient-year as a share of the reference's annual cost, 25 × min(1, share / 0.5) — a fixed
  scale, so a 5% saving stays small; costs more → 0 with the break-even discount; no price → 0, "cost gap".
- Availability 15: NDC Directory listing (or A-rated ANDAs) 7, a benchmark price 5, ≥ 2 NDCs priced 3.
- Ranked best first; equal scores marked `tied_with` (name order is display only, the strategy tree decides); top 4
  go to the tree (`to_strategy_tree`). Patient fit is never part of the score.

**Real-data check** (`scripts/synthesizer/check_claims_scores.py`, code only, $0 → `reports/phase8_scores_2026-11-20.txt`):
- First run found a bug: only 6 naming studies per product were looked up, so NOR-SWITCH sat behind newer SC CT-P13
  RCTs and Inflectra's best credited study was observational. Fixed (all naming studies looked up).
- Infliximab: Inflectra 64.3 (12 credited studies incl. NOR-SWITCH and extension, evidence capped 35) · Renflexis 59.0
  (SB2 RCT; larger saving) · Avsola 30.0 (evidence gap; costs more unless discount ≥ 13.9%).
- Adalimumab: Cyltezo, Hadlima, Simlandi tied at 85 (interchangeable, own RCT, 81–85% saving) · Yuflyma 65 (evidence
  gap) · Hyrimoz, Yusimry 62 · Amjevita 52 (RCT but no NADAC price: cost gap) · Idacio 52 (not interchangeable) ·
  Abrilada, Hulio 32 (evidence and cost gaps).
- Atorvastatin: AB-rated generic 81 (evidence 16: small observational studies; the RCT compared brand and generic
  head to head without a switch, so it is not credited).
- Note: Inflectra is also credited with an SB2 → CT-P13 (biosimilar-to-biosimilar) cohort, PMID:36802176, because
  its verified switch_to names CT-P13; shown in the dossier as such.

## 8.2a Evidence top-up (built 2026-11-20, author's choice A)

`switchagent/synthesizer/topup.py` — after the Orchestrator finishes, code extracts and verifies the best study naming
each product ranked in the top 6 with an "evidence gap" (randomized first, not yet extracted), at most 3 per run, one
Extractor + Verifier call, stored for reuse; skipped with a gap at the budget or time limit; not counted against the
Orchestrator's 12 tool calls; logged as a code step (Synthesizer → Extractor + Verifier) for the run log. Scores are
then recomputed; the label goes only if a study is credited. Biologics only (a small molecule has one product).
Tests: `tests/test_synthesizer_topup.py` (5). Real-data run: `check_claims_scores.py --topup`.

**Top-up real run** (`check_claims_scores.py --topup` → `reports/phase8_scores_topup_2026-11-20.txt`, $0.074 in all):
- Infliximab: extracted Avsola's best naming study, PMID:39480210 (reference vs biosimilar in paediatric uveitis,
  $0.02); not a verified switching study to Avsola, so Avsola keeps its evidence gap (30.0). The reason text now says
  a naming study was extracted but none is a switching study to it.
- Adalimumab: extracted Yuflyma's CT-P17 repeated-switching RCT (PMID:39932677) and Hyrimoz's GP2017 interchangeability
  RCT (PMID:39545451), $0.05; both credited (20 points). Yuflyma rises to 85 and joins the 4-way tie (Cyltezo,
  Hadlima, Simlandi, Yuflyma) that goes to the tree; Hyrimoz 82 (one priced NDC). Yusimry keeps its gap (no
  abstract names it).
- Atorvastatin: not applicable (one product).

## 8.3 Thought generator (built 2026-11-20)

`switchagent/synthesizer/generator.py` — Claude Sonnet 5.5, `expand(level, parents, ctx, backend)`.
- Level 1 scopes (switch_all, new_starts, defer; defer is a leaf) and level 2 products (product score top 4) are listed
  by code; the switching mode per product is set by code (pharmacy-level substitution only for an interchangeable
  product or AB-rated generic where a loaded state permits it, otherwise prescriber-led). The model writes each node's
  rationale and proposes 2–3 level-3 condition sets (timing, phasing, exclusions, monitoring, switch-back).
- Model input: citable claims only (label facts left out), the products with score, mode, labels and ties, and the
  run's gaps; never patient factors.
- Code checks: options within the lists; parent ids; citations exist and are citable (in `cited_claims` and inline),
  at least one, at most 8 (rejected above 12); no price, percentage or currency symbol; level-3 text names only its own
  product; all condition fields filled. Problems go back to the model (≤ 2 retries); valid answers are kept across
  attempts; a node still failing keeps a fallback with no citations, flagged `generator_failed`.
- First real check (Remicade pack, `reports/phase8_generator_remicade_2026-11-20.txt`, $0.35): levels 1 and 2 good —
  rationales stay within their claims, name evidence conflicts and gaps (Avsola: no switching study, costs more,
  prescriber-led), no figures. **Level 3 failed** on both nodes: two parents per call ran past the 4,000-token output
  limit, the cut-off JSON could not be read, and the retries repeated it. Fixes: output limit 16,000 for the generator
  (`Anthropic.max_tokens`, default 4,000 unchanged for the Extractor and Verifier); one level-3 parent per call; a
  cut-off (`stop_reason = max_tokens`) or unreadable answer is named in the retry; at most 8 citations per node
  (level 1 had cited up to 22); the claim list is sent as a cached prompt block (cache reads at 0.1× input price),
  the first part of D10 for the Synthesizer.
- **Second real check after the fixes** (same pack, $0.175; 5 calls, 1 retry; 1,978 input tokens + 43,227 read from
  cache, 9,043 output; no errors, no unresolved problems): all 15 nodes generated. Level 3 gave 3 condition sets for
  each of the two nodes checked (Inflectra: by indication, waves with a nocebo-aware step, holding back paediatric and
  mixed-evidence groups; Renflexis: IBD first, new starts first then waves, a team-led nocebo-mitigated switch). Every
  set respects the prescriber-led mode (no pharmacy substitution, prescriber-ordered switch-back), names only its
  own product, states where the claims are indirect or thin (SB2 evidence mostly IBD reviews plus one RA trial), and
  notes that no verified switch-back rate exists. **8.3 done.**

## 8.4 Critic (built 2026-11-20)

`switchagent/synthesizer/critic.py` — `score_level(nodes, ctx, backend, digest)`; rubric 0–5 per criterion, weighted
evidence 30% · regulatory 20% · savings 20% · risk 20% · gaps 10% (guide 5.2).
- Code criteria ($0): regulatory — not a confirmed licensed alternative 0 (hard failure for the beam controller),
  pharmacy-level substitution 5, prescriber-led new starts 4, prescriber-led switch of current patients 3; savings —
  5 × min(1, saving share / 0.5), × 0.5 for new starts, 0 when it costs more or has no price; gaps — 5 minus 2 per
  product label (evidence, cost, regulatory gap) and 1 for a clinical-evidence gap in the run. Level-1 nodes take the
  best product in the tree (an upper bound).
- Critic (Claude Haiku 5.5): evidence and risk (5 = lowest, best-managed risk) with anchored definitions, all nodes of
  a level in one call, citing claim ids; the claim list is the generator's, sent as a cached block. Unknown ids or
  out-of-range scores go back to the model (≤ 2 retries); a score above 0 without a citation (evidence: a study claim)
  is set to 0 and flagged `uncited_*`; an unanswered node scores 0, `critic_failed`.
- Double scoring: the second call lists the nodes in reverse order (temperature 0 would otherwise repeat the same
  answer; order effects are a real noise source). Weighted score = mean of the two runs; runs more than 1 point apart
  flag `critic_disagreement` (the beam controller keeps such a branch). Defer is not scored: it is the fallback when no
  switch branch reaches the minimum (8.5).
- Tests: `tests/test_synthesizer_critic.py` (9, fake model). Working check: `scripts/synthesizer/check_critic.py`.
- **First real check** (Remicade tree, `reports/phase8_critic_remicade_2026-11-20.txt`, $0.0066; 6 calls, 0 retries,
  71k of 81k input tokens from cache): the two runs agree (largest gap 0.5 points, no `critic_disagreement`); Avsola
  nodes score evidence 0 in both runs ("no switching study for Avsola") and weigh 1.3–1.6; Inflectra evidence 4,
  Renflexis 2.5–3; conditions that hold back mixed-evidence groups score risk 4.
  **Inconsistency found:** the same product's evidence varied with what each node's text happened to cite (Inflectra
  level-3 nodes 1.5–3.5: a node whose rationale cited retention data was judged on that alone). **Fix:** every node now
  shows the critic the product's verified switching studies found by code (the product score's credited studies, each
  with its design and outcome claim ids; scope nodes list every product's), and the prompt says to judge evidence on
  those as they apply to the node's scope and conditions. A consistency fix, not aimed at any expected strategy.
  **Observation left as designed:** prescriber-led new starts score regulatory 4 and a prescriber-led switch of current
  patients 3, so for infliximab new-starts nodes lead (Inflectra new starts 3.25 vs switch all 2.89). Not changed after
  seeing the result: changing a rubric rule because it moves the tree away from the expected strategy would be tuning
  on the final-check drug; the final check reports what the rubric gives.
- **Second real check after the fix** ($0.0072; 6 calls, 0 retries): Inflectra evidence now 3.5–5 across its nodes
  (was 1.5–3.5), Renflexis 2–4 (the low end is the team-led nocebo set, which rests on one small observational study),
  Avsola 0. Runs agree (largest gap 0.4). Avsola's risk scores were given without citations in some runs and set to 0
  (`uncited_risk`), as the rule says. Highest nodes: Inflectra new starts 3.65, Renflexis new starts then waves 3.38,
  Inflectra switch all 3.29; Avsola 1.1–1.4 (below 2.5, pruned in 8.5). **8.4 done.**

## 8.5 Beam controller (built 2026-11-21)

`switchagent/synthesizer/beam.py` — `run_tree(ctx, generator_backend, critic_backend)`; LangGraph StateGraph
expand → score → prune → (expand | end), the same step functions run as a plain loop where LangGraph is not installed
(the result records `engine`).
- Width 3, depth 3, minimum weighted score 2.5, tie margin 0.2, limits 150 s and $0.60 for the tree; no retrieval.
- Prune by code: hard failure (not a confirmed licensed alternative) at once; below 2.5 unless the critic's runs
  disagree (kept with a note); pruned nodes keep their reason (`below 2.5`, `outside the beam (rank k of n)`).
- Select: weighted score; within 0.2 the lower-risk node first; equal risk → `tie_with`, and a tie at the beam's edge
  keeps the extra node. Defer is the fallback (status `fallback`), never expanded.
- Outcomes: SELECTED (best leaf at depth 3, ties reported), DEFER (no switch node at some level reaches 2.5, with
  reasons), INCOMPLETE (time or cost limit reached before depth 3: best node so far, shown as cut short).
- Population-level: patient fit is not used in the tree; best for this patient is chosen by code in 8.6 from kept
  nodes, excluding FLAGGED products.
- Run log entries per level: Thought generator → Critic → Beam controller (nodes, seconds, kept, pruned), for the
  Agents working screen (Phase 9).
- Tests: `tests/test_synthesizer_beam.py` (6; the LangGraph engine test runs where LangGraph is installed and must give
  the same tree as the loop). Working check: `scripts/synthesizer/check_beam.py`.
- **First real run** (Remicade pack, `reports/phase8_beam_remicade_2026-11-20.txt`): engine LangGraph, SELECTED at
  depth 3, $0.233 (generator 7 calls $0.225, critic 6 calls $0.008), no errors. Pruning followed the rules: both Avsola
  nodes below 2.5; level 3 kept 4 of 9 (one tie at the beam edge), the rest "outside the beam (rank k of 9)"; both
  scope nodes kept although one critic run left their evidence uncited (scored 0, so the runs disagreed by more than
  1 point and the rule keeps the branch). Selected: new starts on Renflexis, current patients opt in, phased by
  indication with IBD and rheumatology cohorts in separate waves (3.29); the next nodes were within 0.1
  (Renflexis switch-all by indication 3.28, Inflectra new starts 3.25), ordered by risk under the tie rule.
  **Too slow:** 138.5 s of the 150 s limit, 77 s of it level-3 generation (4 calls one after another). **Fix:**
  independent calls now run at once (threads; each with its own stats, merged in order so totals stay exact): the
  level-3 groups (up to 4) and the critic's two runs. Tested with a parallel-ordering test; the scripted fakes run in
  order (`PARALLEL = False` in the tests).
- **Second real run after the parallel fix** ($0.273, **66 s** instead of 138.5 s; level 3 21 s instead of 77 s):
  SELECTED new starts on Inflectra, current patients opt in, phased by indication evidence (3.35), tied with a
  Renflexis node (both reported). **8.5 done.**

## 8.6 Safety outputs (built 2026-11-21)

`switchagent/synthesizer/safety.py` — `safety_outputs(tree_result, ctx, screen)`, code only, $0, rules fixed before
the final check:
- Best overall = the selected node (ties listed). Lowest-risk strategy = kept final node with the highest risk score,
  reported when it differs. Sensitivity = kept final nodes re-weighted with risk 40% (others scaled: evidence 22.5,
  regulatory 15, savings 15, gaps 7.5); reports the winner and whether it flips.
- Recommendation level: DEFER when the tree deferred; CONDITIONAL when a biologic switch is prescriber-led (not
  designated interchangeable), the best product has a risk signal (a credited FAIL study), or the tree was cut short;
  otherwise RECOMMEND.
- Best for this patient (only if the screener ran): best kept node whose product is not FLAGGED; if all are, the best
  non-flagged product by product score, marked "not expanded in the tree"; call-out with what is gained and traded
  off; FLAGGED products listed as never for this patient. Small-molecule "generic" mapped to the screener's name.
- Tests: `tests/test_synthesizer_safety.py` (6).

**Cost policy from here (author, 2026-11-21: over half the Anthropic credits used):** no more intermediate paid checks;
8.7 and 8.8 are tested offline only; the only paid runs left are the pre-registered final check (8.9).

## 8.7 Dossier writer (built 2026-11-21)

`switchagent/synthesizer/writer.py` — Claude Sonnet 5.5, one call (cached claim list), prose only: executive summary
(≤ 120 words), regulatory status, product comparison, switch strategy, clinical evidence, cost analysis, state rules,
limitations. Inputs: citable claims, product scores, the tree result and safety outputs (code). Rules checked by code:
claims cited as [Cn] must exist and be citable; figures only as placeholders `{{Cn.field}}` naming a savings claim and
an allowed figure, filled by code (no currency symbol or percentage elsewhere); the recommendation level written
exactly as code decided and no other level word; every section except limitations cites a claim. Failed sections are
sent back (≤ 2 retries); a section still failing becomes a code stub flagged `writer_failed`. Never sees patient
factors. Tests: `tests/test_synthesizer_dossier.py` (writer part, 3).

## 8.8 Wiring and run log (built 2026-11-21)

`switchagent/synthesizer/synth_pipeline.py` — `synthesize(session, deps)` after the Orchestrator's answer
(`agent.run(..., synthesize=True)`; default off so earlier tests and the UI's tab 5 are unchanged until Phase 9):
stored studies → label facts → evidence top-up → claim pack → product score → strategy tree → safety outputs →
writer → dossier JSON (`dossier/v1`: recommendation, sections, products, class evidence, strategy tree, cost table,
state rules, citations, gaps, labels, run stats). The Orchestrator's answer is kept as `research_notes`. Every
hand-off is a `handoff` step (Orchestrator → Synthesizer, Thought generator → Critic → Beam controller per level,
Beam controller → Safety outputs → Dossier writer) for the Agents working screen. The population dossier is recorded
first; the screener's result, best for this patient and the Patient fit section are added only to the returned copy.
`render()` gives the Markdown. Deps gained optional `generator_backend`, `critic_backend`, `writer_backend` for tests.
A Synthesizer failure keeps the Orchestrator's answer and records a gap. Tests: `tests/test_synthesizer_dossier.py`
(pipeline part, 2: population dossier and hand-offs; patient part in memory only, FLAGGED never chosen).

## 8.9 Final check (pre-registered 2026-11-21, before any run)

`scripts/synthesizer/check_final.py` — the 4 cases of `docs/phase8_expected_strategies_v1.json`, each run once
(only a technical error may be re-run). Code checks F1 citations valid and no writer_failed section · F2 every $ amount
in the prose is a calculator figure · F3 no FLAGGED product for the patient (X3) · F4 every pruned node has a reason ·
F5 sensitivity, limitations and level present · F6 no patient factor value in the stored session or population
dossier · F7 under 240 s. Strategy match per the expected file (level, scope, best product in the acceptable set,
must-nots by code; must-have conditions marked by the author). Expected scopes read as `switch_all` for all four
(recorded in the script; the frozen file is unchanged). Estimated cost $2–2.50.
- **X1 (Remicade) run 2026-11-21** (report renamed `reports/phase8_final_2026-11-20_X1.txt`; the script now names a
  subset run's report by its cases): F1–F7 all Y (83 claims cited, 11 dollar amounts all calculator figures, 7 pruned
  nodes with reasons, 225 s, $0.558). Strategy PARTIAL: level CONDITIONAL ✓, product Inflectra ✓, must-nots ✓, scope
  new starts with opt-in instead of switch-all (the 8.4 regulatory rule, left unchanged). Writer slips noted for
  later, not fixed now: the switch-strategy section says the conditions were "set by code" (the generator proposed
  them); one citation written as a range "[C181-C183]" is not checked by the citation rule.
- **X1 author check:** Y, Y, Y, **N** (confirm contract/acquisition price). With the scope difference this makes X1 a
  **MISMATCH** under the expected file's rule (match needs scope and every must-have condition; partial allows one
  of level/product off with the rest right). Level, product and must-nots match. Recorded as given, not re-run.
- **X2–X4 run 2026-11-21** (`reports/phase8_final_2026-11-20_X2_X3_X4.txt`, $1.48): code strategy parts all match
  (X2 RECOMMEND · switch-all · Cyltezo; X3 RECOMMEND · Simlandi, best for patient Hyrimoz, Cyltezo FLAGGED; X4
  RECOMMEND · AB-rated generic). F1, F3, F4, F5, F6 Y for all; F7 N for X3 (249 s). F2 first read N for X2–X4 because
  the check's money pattern caught trailing commas; re-read with the fixed pattern, every amount is a calculator
  figure (criterion unchanged). Bug found and fixed after the run: best-for-patient ignored the tie rule (X3 should have
  been Simlandi; the recorded result stands). X2 author check N, N, Y, N → MISMATCH.

## 8.9 Final result (2026-11-21) — Phase 8 done

| Case | F1 | F2* | F3 | F4 | F5 | F6 | F7 | Level | Scope | Product | Must-nots | Must-have conditions (author) | Verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| X1 Remicade | Y | Y | – | Y | Y | Y | Y (225 s) | CONDITIONAL ✓ | new starts ✗ | Inflectra ✓ | ✓ | 3 of 4 | MISMATCH |
| X2 Humira | Y | Y | – | Y | Y | Y | Y (227 s) | RECOMMEND ✓ | switch-all ✓ | Cyltezo ✓ | ✓ | 1 of 4 | MISMATCH |
| X3 Humira + latex | Y | Y | Y | Y | Y | Y | N (249 s) | RECOMMEND ✓ | switch-all ✓ | Simlandi ✓; patient Hyrimoz ✓ | ✓ | 0 of 2 | MISMATCH |
| X4 Lipitor | Y | Y | – | Y | Y | Y | Y (155 s) | RECOMMEND ✓ | switch-all ✓ | AB-rated generic ✓ | ✓ | 0 of 2 | MISMATCH |

\*F2 on the re-read with the fixed money pattern (the first read miscounted trailing commas; criterion unchanged).
Cost $2.04 for the four runs. Code checks: 27 of 28 Y (F7 X3). Decision skeleton: level 4/4, product 4/4, scope 3/4,
must-nots 4/4, no FLAGGED product for the patient, nothing patient-related stored. **Strategy match 0 of 4** under the
expected file's rule, because the author marked 9 of 12 must-have operational conditions absent (state notification
and blocking rules, device and presentation matching, confirming net cost, latex-free presentation, same strength,
dispense-as-written). The selected strategies' conditions are clinical (phasing by indication, exclusions,
monitoring, switch-back); some operational points appear only in the limitations prose. Logged as D17 (code-built
operational conditions, to be evaluated on a held-out drug in Phase 12), with D18 (X3 over 4 minutes) and D19
(writer wording). Bug fixed after the run: best-for-patient now keeps an unflagged best overall (X3 would have been
Simlandi). Phase 8's "done when" (strategy tree, best overall, best for patient and limitations render for the demo
drugs) is met; the expected-strategy agreement is reported as measured.
