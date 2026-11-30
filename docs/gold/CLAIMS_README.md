# Verifier claims gold set (Phase 4.3)

The test set for the Verifier: claims about the 16 gold-set abstracts, each labelled true or false, on the same
dev / test split as the Extractor gold set (dev 6 abstracts, test 10), so no test abstract is seen while working on
the Verifier's prompt.

| File | What | Made by |
|---|---|---|
| `claims_v1.jsonl` | One claim per line: sentence, field, value, quote, label, origin, category, split | `scripts/verifier/build_claims_gold.py` |
| `claims_review_sample.csv` → `claims_reviewed.csv` | The spot-check template, and the author's answers (the builder reads `claims_reviewed.csv`) | same script, written once; answered by the author 2026-11-19 |

## What is in it (296 claims)

| Origin | Label | How | dev | test |
|---|---|---|---|---|
| `gold` | true | Every reported field of the reviewed Extractor gold set (`gold_v1.jsonl`) | 50 | 85 |
| `planted` | false | Fixed rules applied to each abstract (below) | 53 | 85 |
| `real_error` | false | Every wrong or made-up value from the Extractor's real runs (Qwen p1–p4, Haiku p4, Sonnet p4). Terser wordings of a correct value (e.g. "RP") are not counted as errors | 15 | 8 |

**Planted rules** (one claim per rule per abstract, where the rule applies). The first five are mostly caught by the
code checks; the rest must be caught by the model.

| Rule | Example |
|---|---|
| `number_changed`, `duration_changed` | patients or weeks doubled, same quote |
| `fake_quote` | a true value with a quote the abstract does not contain |
| `quote_other_study` | another abstract's patient-count claim |
| `wrong_product` | switch_to replaced by a product code the abstract never names |
| `outcome_reversed` | PASS ↔ FAIL on the same quote: **the planted negation** |
| `outcome_overstated` | INCONCLUSIVE → PASS |
| `wrong_design` | e.g. RCT → observational |
| `wrong_indication` | a disease the abstract never mentions |
| `wrong_group_rate` | the other arm's percentage from the same sentence (hard case) |
| `unsupported_funding` | "funded by Pfizer" on an abstract that names no funder |

**Real Extractor errors** are the hard cases: the patterns where the Extractors actually failed (analysis-subset
counts, the wrong group's rate, an adverse-event rate as all discontinuation, funding read from a sentence about the
main trial, overstated outcomes). Each records which runs made it (`sources`), so the **residual** can be measured:
how many of Sonnet 5.5's real test-split errors the Verifier still marks VERIFIED.

## Spot check (author)

`claims_review_sample.csv` holds every real-error claim (their labels need human judgement) plus one planted claim
per model-judged category (planted claims are false by construction). Fill in `agree_false (Y/N)`:
Y = the claim is indeed false; N = it is actually true or too debatable. Then re-run the builder: claims marked N
get label `excluded` and are left out of scoring. The sample file is never overwritten once it exists.

**Spot check result (2026-11-19):** all 29 agreed false (none excluded). `PMID:35471721:outcome:wrong_value:1` (dev) was
first marked N and changed to Y by the author: the claim that ABES's conclusion was "mixed or not definitive" is false,
since the authors conclude similar efficacy and safety. It stays a borderline label under the p4 outcome definition
("no significant difference" in a post hoc subgroup without its own non-inferiority test); the gold outcome stays
PASS, following the authors' stated conclusion. Fix from the review: `wrong_group_rate` no longer takes a "95% CI"
figure as a rate (one test claim dropped).

**Gold change from the spot check (2026-11-19, dev):** the author set PMID:29368188's duration to **39.1 weeks** ("9 months
of study" in the results) instead of 52.2 ("1-year results" in the aim); recorded in `scripts/gold/convert_review.py`
(`POST_REVIEW`). As a result, Haiku's "39 weeks" is no longer an error (claim dropped), and the Extractor answer
"52 weeks" from "1-year results" becomes a real error (new claim, not in the spot check; false by the author's decision).

## Targets (pre-registered 2026-11-19, before any model run; verdicts count on the test split only)

| | Measure | Target |
|---|---|---|
| T1 | Planted false claims caught (any status but VERIFIED) | ≥ 95% |
| T2 | Planted false claims that passed the code checks, caught by the model | ≥ 90% |
| T3 | Planted outcome reversals (the planted negation) caught | 100% |
| T4 | True claims VERIFIED | ≥ 90% |

T2 is a stricter addition to the plan's targets: without it, the code-caught categories would inflate T1.
Reported without a target: real Extractor errors caught (overall and per model), the Sonnet residual, every
category, true claims marked PARTIAL (review flags), calls, tokens and cost.

**Baseline for the report:** a stand-in "verifier" that marks every claim VERIFIED scores T1 51% on dev (the code
checks alone), T2 0%, T3 0%. That is the floor the model has to lift.

Regulatory claims (interchangeability, biosimilar status, licensure, AB-rated generics) are decided by code from the
Purple Book / Orange Book and are checked separately by `scripts/verifier/check_regulatory.py` (passed 2026-11-19).

## Results (Claude Haiku 5.5, prompt v3.1)

Dev tuning (dev split only):

| Prompt | T1 | T2 | T3 | T4 | Real errors caught | Caught only by the could-not-cite fallback |
|---|---|---|---|---|---|---|
| v1 | 98.1% | 96.2% | 100% | 80% | 15/15 | – |
| v2: judge the value by its field definition, not the template wording; reason before status | 100% | 100% | 100% | 80% | 14/15 | 8 |
| v3: lenient citation matching (®™, dashes, quote styles, case); PASS sentence reworded | 98.1% | 96.2% | 100% | 90% | 14/15 | 5 |
| **v3.1**: a citation is required to pass a claim, not to fail one (uncited downgrades flagged `no_citation`) | 100% | 100% | 100% | 92% | 13/15 | 0 |

v3.1 was frozen for the test run: no claim passes without words from the abstract, and uncitable "absence"
downgrades are no longer counted as model catches.

**Test split, run once 2026-11-19** (`reports/score_verify_claude-haiku-5-5_test_20261119_2023.json`, 178 claims, $0.02):

| | Measure | Target | Result | Met |
|---|---|---|---|---|
| T1 | Planted false claims caught | ≥ 95% | 100% (85/85) | yes |
| T2 | Planted claims reaching the model, caught | ≥ 90% | 100% (44/44) | yes |
| T3 | Planted reversals caught | 100% | 100% (8/8) | yes |
| T4 | True claims VERIFIED | ≥ 90% | 83.5% (71/85) | **no** |

Reported without targets: real Extractor errors caught 8/8 (Qwen, Haiku, Sonnet all 100%); Sonnet residual 0 of 2;
every planted category 100%; true claims PARTIAL 10.6%, rejected 5.9%; could-not-cite 0; uncited downgrades 25.

**Decision (author, 2026-11-19):** Haiku v3.1 stays the Verifier with T4 reported as missed; no re-scoring and no
re-test on these abstracts. "True claims not rejected" (94.1%) is a secondary figure, not pre-registered. Main cause
of the miss: 5 "similar outcomes" claims without a formal non-inferiority test, where the p4 definition and the
authors' conclusion disagree (as with ABES on dev).

**Why the 14 true test claims were not VERIFIED** (9 PARTIAL, shown with a qualifier; 5 rejected): 5 outcome
"similar outcomes" claims without a formal non-inferiority test; 3 duration conversions; 3 discontinuation claims (one
100 − retention rate rejected, two flagged PARTIAL); 2 generic product names in a systematic review; 1 "main outcome"
read as not the primary endpoint; 1 malformed downgrade ("duplicate placeholder").
