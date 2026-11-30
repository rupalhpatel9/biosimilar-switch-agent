# Phase 12 — Evaluation: build notes and results

Closed 2026-11-21. Plan: `docs/phase12_eval_plan_v1.json` (frozen before any run and before ustekinumab evidence was
loaded). Script: `scripts/evaluation/phase12.py`. Generated table: `docs/evaluation_results.md`. Raw outputs:
`reports/phase12/`.

## Author's decisions (2026-11-21)
1. Held-out drug: **Stelara (ustekinumab)**, run E4. It is the primary result; E1–E3 were seen while building.
2. Pharmacist review left out for now; current assumptions used and labelled "not pharmacist-validated".
3. D17 (operational conditions by code) and D20 (one definition of a product's switching study) built before the runs.
4. Calibration labels skipped (D22).
5. One run per configuration; a re-run only for a technical error (used once: ablation 1, E4).

## What ran
| Run | Question | Seconds | Cost |
|---|---|---|---|
| E1 | Remicade → infliximab biosimilar | 227.1 | $0.589 |
| E2 | Humira → adalimumab biosimilar | 256.9 | $0.642 |
| E2b | E2 dossier + latex allergy (code only, stored dossier) | – | $0 |
| E3 | Lipitor → generic atorvastatin | 160.7 | $0.283 |
| E4 | **Stelara → ustekinumab biosimilar (held out)** | 259.6 | $0.632 |
| Ablation 3 | single pass instead of ToT, same claim pack (E1–E4) | – | $0.120 |
| Ablation 1 | retrieval off: model answers from memory (E1–E4, E4 re-run once) | – | $0.120 |

Total paid for Phase 12 runs and ablations: about **$2.39**. Ablation 2 (no memory) reuses the Phase 10 check.

## Results

**Facts and groundedness (full system)**
- Facts correct against a code-only re-read of the loaded FDA/CMS data: E1 21/21, E2 45/45, E3 13/13, E4 33/33.
- Citation tags resolved: 100% in every run (180, 80, 115, 123). Quotes found in their source: 100% (78, 18, 30, 26).
- Dollar amounts not produced by the calculator: 0 in every run.

**Strategy (expected strategies X1–X3, X5; Phase 8 matching rules)**

| Run | ToT: code checks · must-haves | ToT verdict | Single pass: code · must-haves | Single-pass verdict |
|---|---|---|---|---|
| E1 | 3/4 · 4/4 | PARTIAL (scope) | 4/4 · 1/4 | MISMATCH |
| E2 | 3/4 · 3/4 | MISMATCH (product, 1 must-have) | 3/4 · 1/4 | MISMATCH |
| E3 | 4/4 · 2/2 | **MATCH** | 4/4 · 0/2 | MISMATCH |
| E4 | 2/4 · 4/5 | MISMATCH (level, product, 1 must-have) | 3/4 · 2/5 | MISMATCH |

- Must-have conditions, marked blind by the author (arms A/B, key opened after marking): **ToT 13/15 vs single pass 4/15**. This is the D17 effect: in Phase 8 the ToT dossiers had 3/12.
- Code checks: single pass 14/16, ToT 13/16. The single pass did as well on level/product/scope; ToT's advantage is the conditions a committee needs.
- ToT misses: E2 the state notification rule (NY); E4 the IV induction vial for Crohn's disease / UC.

**Ablation 1 — retrieval off (same model, from memory)**
- Facts correct: E1 12/15, E2 13/22, E3 1/3, E4 17/25 (vs 100% with retrieval).
- Typical errors: missing licensed products (5 adalimumab biosimilars; Starjemza), wrong interchangeability flags (Amjevita, Yusimry, 4 ustekinumab products), prices off the NADAC/ASP benchmark, and no citations at all.
- The E4 answer was cut off at the token limit twice; the complete alternatives list was read (D26).

**Patient fit (E2b)**: latex allergy on the stored E2 dossier → best for this patient Hyrimoz, no latex-flagged product recommended: match.

**Over all 43 stored sessions**
- Search fallback: 3 failed searches, 1 recovered by a later search.
- Escalations: asked for a drug name 1/43; 1 of 6 dossiers has a stop-level escalation.
- Latency: median 224.7 s; 5 of 6 synthesized runs under 240 s (E2 and E4 above; the table's 6 are the historical runs).
- Identifier scan: 0 hits in 679 stored texts.

## Findings on the held-out drug (not fixed: fixing them now would be tuning on the test)
- **D23** — the D1 product-code table has no ustekinumab codes (SB17, ABP 654, AVT04, CT-P43), so no ustekinumab study was credited to a product.
- **D24** — the RECOMMEND level needs only an interchangeable product; it ignores whether that product has a credited switching study. X5 expected CONDITIONAL in that case; the ToT returned RECOMMEND (the single pass said CONDITIONAL).
- **D25** — the IV-induction vial condition was missed by both arms: D17's presentation rule reads the label routes and does not know that Crohn's/UC induction is intravenous.
- **D27** — E2 chose Hyrimoz (interchangeable, low price) where the expectation listed Simlandi, Hadlima or Cyltezo. The expectation was written by Claude, not a pharmacist; it goes to the pharmacist review with D13.

## Measurement fixes made while reading results (D26)
The retrieval-off scorer compared names exactly, so "Inflectra (infliximab-dyyb)" counted as missing and made up. It now matches exact names first, then a stated name that starts with the product name; an unbranded generic matches "generic" or the ingredient. "Made up" became "not in code list". The first version broke the E3 generic's own match (13/13 → 10/11), caught by comparing tables and fixed. No metric or threshold changed; 6 offline tests (`tests/test_phase12_scorer.py`).

## Limitations
- Expected strategies and ground-truth conditions were written by Claude and approved by the author; no pharmacist validated them (D13, D15, D16).
- One run per configuration: no variance estimate.
- Only one held-out drug.
- E2 and E4 took over 240 s (D18).
- Calibration not reported (D22).
- The retrieval-off arm had no citation format to follow, so its citation validity is 0 by design.
