# Extractor: prompt versions (p1–p4) and model selection

Phase 3 of the Generic/Biosimilar Switch Research Agent. This note records how the Extractor's prompt and model
were chosen, what was decided at each step and why, and the final test results. It is written for the capstone
report's methodology and results sections. Dates are 2026-11-18 unless stated. Details and the full decision log
are in `docs/biosimilar_agent_build_guide.md` (section 11, Phase 3; section 14).

---

## 1. What the Extractor does

It turns one PubMed abstract into 11 fields: drug family, switch from, switch to, indications, design, patients,
duration (weeks), primary endpoint, outcome (PASS / FAIL / INCONCLUSIVE), discontinuation rate and funding.

- Every reported value carries a **quote copied word for word** from the abstract. If the abstract does not say
  it, the value is "not reported". Nothing is inferred.
- **Checks in code** after every answer: the quote must be in the abstract; the patient count, duration and
  discontinuation numbers must appear in their quotes; switch quotes must show a switch.
- **Check-and-retry loop:** only failed fields are sent back with the exact problem, up to 2 retries. A field
  that still fails becomes "not reported" (status `failed_validation`), never a guess.

## 2. How it was measured (fixed before any real run)

| Item | Decision |
|---|---|
| Gold set | 16 abstracts (12 infliximab, 2 insulin glargine, 1 insulin lispro, 1 atorvastatin), 176 fields. Drafted by Claude with every quote checked verbatim; reviewed by the author (9 corrections) → `docs/gold/gold_v1.jsonl` |
| Split | Dev 6 abstracts (prompt tuning allowed) / test 10 abstracts (run once per model, never used for tuning) |
| Targets (pre-registered) | Micro F1 ≥ 0.80 · quote validity ≥ 95% · made-up rate ≤ 5% |
| Matching rules | Design, outcome, patients: exact · duration: within 1 week · discontinuation: within 0.5 points · indications: key-set Jaccard ≥ 0.5 · free text: word-overlap F1 ≥ 0.5 |
| Made-up rate | Share of gold "not reported" fields where the model reported a value. The main safety measure |

## 3. Prompt versions p1–p4 (dev split, Qwen3.5 9B)

| Prompt | What changed | Why | Dev F1 | Made-up |
|---|---|---|---|---|
| **p1** | Field rules, quote rules, check-and-retry loop | Baseline | 0.89 | 6.7% (1/15) |
| **p2** | Patients = randomised/enrolled, never an analysis subset · duration = study period as stated · discontinuation = switched group's stated % · **no arithmetic** except unit conversion and 100 − retention · duration and discontinuation numbers must appear in their quotes (code check) | p1 took the per-protocol count (408 vs 482), the wrong group's discontinuation, and calculated a rate (33/244 = 13.5%) and a duration (week 102 − 62 = 40) | 0.94 | 13.3% (2/15) |
| **p3** | Switch from/to quotes must show a switch (code check) · counts never the invited, screened or eligible number · switch-back counted as discontinuation | p2 read a head-to-head trial (SORELLA-1) as a switch: both made-up values. Also took the eligible pool (210) as the count | 0.94 | **0%** (0/17) |
| **p4** | Outcome: PASS only for a non-inferiority/equivalence or no-negative-impact conclusion; mixed results or "no significant difference" without a formal test = INCONCLUSIVE · discontinuation: nocebo and switch-back rates do **not** count (reverses p3) | The author's gold review changed both definitions. Rescored against the reviewed gold, p3 dropped to F1 0.91 and made-up 6.3%, with both new errors caused by p3's own rules | 0.92 | **0%** |

**Decisions along the way**

- **Gold set swap (before p3):** the two original insulin glargine abstracts were NPH → glargine therapy
  switches, not biosimilar switches, and contradicted the new switch check. They were replaced within their
  splits by the ABES post hoc analysis (PMID 35471721, dev) and INSTRIDE 3 (PMID 31691472, test). The test
  abstract's answers were drafted without running any model on it.
- **Tuning stopped after p3;** p4 was a definitions-only change to match the reviewed gold set, decided before
  any model saw a test abstract. One check run, no changes afterwards. Its examples were kept generic: a first
  draft paraphrased a test abstract (DANBIO) and was rewritten so no test content leaks into the prompt.
- **Caution:** with 15–17 gold "not reported" fields on dev, one error moves the made-up rate by about 6 points,
  and each prompt change also shifted unrelated answers.

## 4. Model selection

| Step | Decision | Why |
|---|---|---|
| Local candidate | **Qwen3.5 9B** via Ollama; Gemma 4 12B skipped | Fits the 16 GB Mac; met F1 and quote targets on dev at once. Gemma kept as a fallback only |
| Ollama finding | Ollama 0.40.16 refused JSON-schema and JSON output for this model (HTTP 501 "structured output is unavailable"); the backend falls back to prompt-only output and records the mode | Valid JSON on every call anyway; the code checks, not the decoder, guarantee quotes and numbers |
| Ablation 2 | **Claude Sonnet 5.5** on the same test abstracts | Strongest comparison at negligible cost |
| Cheaper option | **Claude Haiku 5.5**, under a rule fixed before its test run: serve the pipeline only if it meets all three targets on test, otherwise Sonnet | About 20× cheaper than Sonnet; the rule keeps the reuse of the test split honest |
| Pipeline model | **Claude Sonnet 5.5** (default since 2026-11-18; Qwen and Haiku stay selectable in `.env`) | The only model meeting all three targets |

## 5. Test results (prompt p4, 10 test abstracts, reviewed gold, each model run once)

| | Qwen3.5 9B (local) | Claude Haiku 5.5 | **Claude Sonnet 5.5** | Target |
|---|---|---|---|---|
| Micro F1 | 0.87 ✓ | 0.88 ✓ | **0.96** ✓ | ≥ 0.80 |
| Quote validity | 100% ✓ | 100% ✓ | **100%** ✓ | ≥ 95% |
| Made-up rate | 8% (2/25) ✗ | 8% (2/25) ✗ | **4%** (1/25) ✓ | ≤ 5% |
| Discontinuation F1 | 0.33 | 0.33 | 0.67 | |
| Fields failing the checks | 4 | 2 | 0 | |
| Time per abstract | 25 s | 4.1 s | 7.5 s | |
| Cost for 10 abstracts | $0 | ~$0.014 | ~$0.26 | |

- **Shared error:** all three models reported "government-funded" for the NOR-SWITCH extension; the abstract
  says it about the main trial. A borderline gold item.
- **Qwen and Haiku fail in the same places:** the same two made-up values (that funding, and a per-disease
  count of 155 as the patient count), the same misses on discontinuation, and the DANBIO outcome as PASS
  instead of INCONCLUSIVE. The hard cases are judgement calls.
- **The checks worked for every model:** quote validity was 100% throughout. They turned errors into misses
  rather than made-up values, e.g. Haiku's sum 63 + 64 = 127 ("number not in the quote") and Qwen's design
  quotes taken from the title.
- **Dev overstated the smaller models:** Haiku scored 0.95 on dev and 0.88 on test.
- **Run notes:** Sonnet 5.5 refused a forced tool call and `temperature`, so it ran with `tool_choice=auto`
  and its default temperature (recorded per run); results may vary slightly between runs. A first Sonnet run
  failed on every API call before any output (0 tokens) and was rerun after the fix; that is not a second look
  at results.

## 6. In production (step 3.8, checked 2026-11-19)

Question → accepted search → top 5 PubMed study abstracts → stored extraction reused, otherwise Sonnet extracts
and stores it. Three infliximab questions: about $0.13 and 20 s per question the first time; $0 and 5 s when
asked again. About $0.026 per new abstract.

## 7. Limitations for the report

- Small sets: 6 dev and 10 test abstracts; three models compared on the same 10 test abstracts is indicative,
  not conclusive.
- The gold set was drafted by Claude and reviewed by one person (the author).
- Abstracts only: details in the full text (e.g. funding) are out of scope by design.
- Sonnet runs at its default temperature, so repeat runs can differ slightly.
- The checks cannot catch a wrong judgement backed by a real quote (e.g. PASS vs INCONCLUSIVE); that is the
  Verifier's job (Phase 4).

## 8. Files

| What | Where |
|---|---|
| Schema, field rules, checks | `switchagent/extract/schema.py` |
| Prompt (p4) and check-and-retry loop | `switchagent/extract/extractor.py` |
| Model backends (Ollama, OpenAI-compatible, Claude) | `switchagent/extract/backends.py` |
| Pipeline (search → extract → store → reuse) | `switchagent/extract/pipeline.py` |
| Gold set and rules | `docs/gold/` (`gold_v1.jsonl`, `README.md`, `reviewed_switch_studies.csv`) |
| Run, score, pipeline check | `scripts/extractor/` |
| Gold-set tools | `scripts/gold/` |
| Run outputs and scores | `reports/extract_*.jsonl`, `reports/score_extract_*.json` |
