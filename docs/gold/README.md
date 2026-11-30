# Extractor gold set (Phase 3)

The hand-checked answers the Extractor is scored against (build guide section 11, Phase 3: "precision/recall
measured on a small hand-labeled abstract set").

**Provenance (state this in the report):** labels were **drafted by Claude from the stored abstract text, then
reviewed and corrected by the project author**. Every quote is checked by script to appear word for word in the
stored chunk, the same text the Verifier will check.

## Files

| File | What | Who writes it |
|---|---|---|
| `abstracts.json` | The 16 selected abstracts with their exact stored text (`chunk_text`) | `scripts/gold/export_gold_candidates.py` |
| `gold_draft.jsonl` | Draft labels, one study per line | Claude |
| `review.csv` | One row per study × field, for you to review | `scripts/gold/gold_review.py make-csv` |
| `reviewed_switch_studies.csv` | The author's review of `review.csv` (2026-11-18) | author |
| `gold_v1.jsonl` | The reviewed gold set the Extractor is scored against | `scripts/gold/convert_review.py` (maps the review's decisions into schema v1; each correction listed in the script) |

## Split (fixed before any extraction run)

- **dev (6):** NOR-SWITCH (28502609), PLANETAS extension (27117698), nocebo study (29368188), the ABES glargine
  post hoc switch analysis (35471721), the atorvastatin study (21095484), the lispro study (28722480). Used while
  writing prompts; prompts may be tuned on these.
- **test (10):** everything else, including INSTRIDE 3 (31691472). Never looked at while tuning; the reported
  precision/recall come from these.
- **Change 2026-11-18 (before prompt p3):** the two original glargine picks (17546241 dev, 16239201 test) were therapy
  switches from NPH insulin, not biosimilar switches, and failed the new "switch must be shown" check. They were
  replaced one-for-one within their split by 35471721 (dev) and 31691472 (test). The test abstract's answers were
  drafted without running any model on it. Old files: `reports/_to_delete/gold_before_swap/`.

## Schema v1 (from build guide section 8, small additions marked +)

Each field has a `value` and an exact `quote` from the abstract. If the abstract does not report it:
`value = "not reported"`, `quote = null`. **Never infer**: if the abstract does not say it, it is not reported.

| Field | Value | Rule |
|---|---|---|
| `drug_family` | e.g. `infliximab` | The molecule studied |
| `switch_from` + | text | The product patients switched FROM, as written (e.g. "originator infliximab", "Remicade") |
| `switch_to` + | text | The product switched TO (e.g. "CT-P13"). Not reported if the abstract does not name it |
| `indications` | list of keys: `ra axspa psa pso cd uc ibd t1d t2d diabetes lipids` | Diseases of the patients studied. Use `ibd` only if the abstract does not split Crohn's / UC |
| `design` | `RCT` `extension` `observational` `registry` `systematic_review` + `other` + | `extension` = open-label continuation of an RCT. `registry` = analysis of a national/disease registry |
| `population_size` | integer | Patients randomised or enrolled in the switching comparison (all arms) if stated as one total, otherwise the switched group. Never a per-protocol/safety/analysis subset or a sum worked out by hand. The quote must contain the number (rule tightened 2026-11-18, prompt p2) |
| `duration_weeks` | number | The study period as stated (e.g. "52 weeks", "1-year results", "up to week 102"); convert days ÷7, months ×4.345, years ×52.18. Not treatment exposure or a difference between two time points. The quote must contain the number converted (checked in code from p2) |
| `primary_endpoint` | text | As written. Not reported if the abstract names no primary endpoint |
| `outcome` | `PASS` `FAIL` `INCONCLUSIVE` `not reported` | PASS only when authors conclude non-inferiority/equivalence or no negative impact, with nothing against it. INCONCLUSIVE = mixed findings, "no significant difference" without a formal non-inferiority/equivalence test, or authors say more data are needed. FAIL = switching was worse. Quote the deciding conclusion sentence (definition aligned with the author's review, p4) |
| `discontinuation_rate` | number (%) | Stated discontinuation % of the switched group, or 100 minus a stated retention. Only rates called discontinuation, withdrawal, dropout or retention; nocebo, switch-back or response rates are not discontinuation (author's review, p4). Never calculated from counts; not reported if no % is stated. The quote must contain the % (checked in code from p2) |
| `funding_source` | text | Who funded it (e.g. "Norwegian government", "Celltrion"). Most abstracts do not say: not reported |

## How to review (about 1–2 hours)

1. Open `review.csv` in Numbers or Excel. One row per study × field (16 × 11 = 176 rows). Keep
   `abstracts.json` (or the PubMed link in the `url` column) open beside it.
2. For each row, read `draft_value` and `draft_quote` against the abstract and fill **`decision`**:
   - `ok`: value and quote are right.
   - `fix`: write the right value in `corrected_value` and, if needed, the right quote in `corrected_quote`
     (copy-paste from `abstracts.json`, not from PubMed, so the text matches exactly).
   - `unsure`: leave a note in `reviewer_note`; we decide together. Unsure rows are left out of scoring until settled.
3. Check `quote_found`: `no` means the draft quote is not word-for-word in the stored text. Those rows must be fixed.
4. Things to watch: numbers (N, weeks, %) must be the switching population, not the whole trial; `outcome` is about
   the switch, not the drug; `not reported` is correct far more often than it feels.
5. Save as CSV (same name), then run `.venv/bin/python scripts/gold/gold_review.py merge`. It refuses to write
   `gold_v1.jsonl` while any row is blank, any quote is not found, or any value breaks the schema, and tells you which.
