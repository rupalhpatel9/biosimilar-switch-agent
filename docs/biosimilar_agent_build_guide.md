# Generic/Biosimilar Switch Research Agent — Build Guide

This file captures every design decision, data source, schema, and build step agreed so far, so the project can be built phase by phase. Hand it to a coding assistant (e.g. as `CLAUDE.md` or `PROJECT_CONTEXT.md` in the repo root) or follow it yourself.

Items marked **VERIFY** were not confirmed against a live source during design. Check them before relying on them.

**Storage and embedding decisions (updated 2026-11-18).** All storage is one hosted Postgres database (Supabase): structured FDA, pricing and state tables, retrieved documents and chunks, the API response cache, and vectors via the **pgvector** extension, with Postgres full-text search as the keyword half of hybrid search. This replaces the earlier SQLite + Chroma plan. Embeddings use **MedCPT** (NCBI's query and article encoders), which replaced PubMedBERT after the retrieval acceptance test; reranking uses the **MedCPT cross-encoder** plus a small study-design weight (sections 4.4 and 6). The Postgres schemas are in `schema.sql` and `migrations/`.

**Build status (2026-11-20).** Phase 1 FDA data and drug resolver done; CMS ASP prices and the state rules table deferred to just before Phase 6. Phase 2 search **accepted** on the pre-set pass marks (section 11, Phase 2 results); the soft indication filter and its indication dropdown are built and validated by the author; NADAC is deferred with ASP. Phase 3 (Extractor): measured on the reviewed test split (prompt p4): Qwen3.5 9B F1 0.87, quotes 100%, made-up 8% (misses the 5% target); Claude Haiku 5.5 F1 0.88, made-up 8% (misses); Claude Sonnet 5.5 F1 0.96, quotes 100%, made-up 4% (meets all three) and serves the pipeline, which is wired into search and the UI (3.8, checked 2026-11-19). Phase 4 (Verifier, Claude Haiku 5.5, prompt v3.1): test split run once 2026-11-19, 3 of 4 pre-registered targets met (planted false claims caught 100%, model-stage 100%, reversals 100%; true claims VERIFIED 83.5%, misses the 90% target through over-caution, not missed errors); all 8 real Extractor test errors caught; accepted by the author with T4 reported as missed. Pipeline check with verification and UI badges passed 2026-11-19. Phase 5 (Orchestrator, Claude Sonnet 5.5 with LangChain/LangGraph) done 2026-11-19: pre-registered scenario test passed 8 of 8, including a real recovery (a reworded search found the SB2 switching study) and both safety cases. Phase 6 (Calculator) done for the demo 2026-11-20: CMS Part B payment limits, NADAC, the FDA NDC Directory and 10 author-approved state rules loaded; entry-timing and savings calculators run with every plan; 3 of 3 end-to-end runs passed; pricing assumptions await pharmacist verification (D13). Phase 7 (Patient-Fit Screener) done 2026-11-20: 14/14 synthetic cases and an end-to-end run passed; patient factors never stored; allergen list and cases await pharmacist review (D15). Phase 8 (Synthesizer with ToT, LangGraph) done 2026-11-21: claim pack, product score, evidence top-up, generator (Sonnet 5.5), critic (Haiku 5.5, scored twice), beam controller, safety outputs, writer and wiring (`run(..., synthesize=True)`); final check 27/28 code checks, decision level/product 4/4 and scope 3/4, but expected-strategy match 0/4 on missing operational conditions (D17). Phase 9 (UI integration) done 2026-11-21: live run, hand-offs and the real dossier in the three screens; an end-to-end run from the UI produced a dossier (bevacizumab, CONDITIONAL); a run now pauses while a drug's evidence loads. Phase 10 (long-term memory) done 2026-11-21: dossier history, freshness re-check at $0, reuse or rebuild, read-only MCP server; check 5/5 on Phase 12 run E1. Phase 11 (guardrails) done 2026-11-21: red-team check 6/6. Phase 12 (evaluation) done 2026-11-21: held-out drug Stelara; facts 100% and citations/quotes 100% in all four runs, no dollar figure outside the calculator; must-have conditions ToT 13/15 vs single pass 4/15; held-out strategy MISMATCH (level, product, IV-vial condition: D23–D25); retrieval off 1/3 to 17/25 facts. Deferred improvements are in `docs/deferred_enhancements.md`. Decisions with dates are in `docs/decision_log.md`.

---

## 1. Project summary

**What it does.** Given a drug name, the agent researches whether a health system should move patients from a brand-name biologic or small-molecule drug to an available biosimilar or generic, and produces a cited **switch dossier**: regulatory status and interchangeability, patent/exclusivity timing, product differences, clinical switching evidence, benchmark cost scenarios, state substitution rules, and a recommendation with stated limits.

**User.** Clinical pharmacists and market access analysts preparing recommendations for a Pharmacy & Therapeutics (P&T) committee. Professional decision support, not patient-facing advice.

**Context.** Course capstone, "Research Assistant" track (the most advanced option). Deliverables: a final report (problem, methodology, results, conclusions) and a presentation. The rubric's success metrics require a **working prototype**, so build one.

**Rubric concepts and where each lives in the design:**

| Rubric concept | Implementation |
|---|---|
| Tool calling | Retrieval tools, RxNorm, calculator, label lookup |
| ReAct / recovery | Orchestrator loop; query reformulation; extraction retries; verifier send-backs |
| Knowledge & memory (RAG) | Session context (short-term); vector store + dossier history (long-term) |
| Further reasoning (ToT) | Tree of Thought beam search inside the synthesizer |
| Multi-agent coordination | 7 specialist agents, parallel retrieval |
| Safety | Guardrails (section 9), human review, read-only tools |
| "Generate new data" | Computed entry dates, savings scenarios, structured cross-study evidence table, scored strategy tree |

---

## 2. Scope decisions

- **Demo drugs (2–3):**
  - **Infliximab** (biologic, infused, Part B). Primary demo. Several US biosimilars; best-known switching trial (NOR-SWITCH).
  - **Adalimumab** (biologic, self-injected). Several interchangeable biosimilars, so state substitution rules matter. Loaded 2026-11-19 by the Orchestrator's background ingestion (406 abstracts, 40 trial records, 32 labels).
  - **One small-molecule drug with generics** to exercise the Orange Book path. **Atorvastatin (Lipitor)** is now in the evidence store (2026-11-18).
- **Test families in the evidence store (2026-11-18):** insulin lispro (Humalog: a follow-on, no biosimilar) and insulin glargine (Lantus: interchangeable biosimilars), loaded to test drug isolation and the "not found" path. They can also serve as held-out drugs.
- **Held-out drug:** one drug never used during tuning, for the final evaluation.
- **Population-level by default.** Patient factors are optional, session-only, and never contain identifiers.
- **Synthetic data only** for anything patient-related (including any OCR experiments). Never use real prescriptions.
- **Read-only.** The agent never writes to formularies, records, or clinical systems. (Ingestion writes only to the agent's own `evidence` schema.)
- **No fine-tuning.** Facts change too often and need citations; use retrieval and structured lookups. (Fine-tuning teaches behavior, retrieval supplies facts.)
- **OCR of prescriptions:** deferred / optional stretch. If built: vision model → schema → RxNorm approximate match → mandatory pharmacist confirmation → redact and never store the image.
- **Keep infrastructure small:** one hosted Postgres database (Supabase) holds everything: structured FDA/pricing/state tables, retrieved documents and chunks, a response cache, and vectors (pgvector). No SQLite, Chroma, Redis or Qdrant.

---

## 3. Corrected facts and known pitfalls

Earlier design documents contained errors. Use these corrections:

| Topic | Correct | Notes |
|---|---|---|
| Renflexis | **infliximab-abda** (Samsung Bioepis/Organon) | Old docs wrongly said -dyyb |
| Inflectra | **infliximab-dyyb** | |
| Avsola | **infliximab-axxq** | |
| Pembrolizumab (Keytruda) | No approved US biosimilar known at design time — **VERIFY** | Old docs invented "Nyvepria/pembrolizumab-dyyb". Nyvepria is actually a pegfilgrastim biosimilar. |
| Renflexis interchangeability | **Not interchangeable** in the loaded Purple Book (Oct 2026 release); neither are Inflectra and Avsola. All three are licensed 351(k) biosimilars of infliximab. Ixifi is licensed but every presentation is discontinued | Checked 2026-11-19 by `scripts/verifier/check_regulatory.py`. Old verifier example "verified" a false claim. Time-sensitive: re-check per release |
| Purple Book | Licensed biologics, biosimilars, interchangeability, BPCIA patent lists | |
| Orange Book | Small molecules (NDA/ANDA), patents, exclusivities, TE codes | |
| Paragraph IV | Hatch-Waxman (small molecules) only | Biologics use the BPCIA "patent dance" |
| Infused biologics pricing | **CMS Part B ASP** is the primary benchmark | |
| Self-administered drugs | NADAC / Part D Spending Dashboard | |
| WAC, contract, 340B, rebates | Not freely available | Always label prices as benchmarks |
| HCPCS codes | Remicade J1745; Inflectra Q5103; Renflexis Q5104; Avsola Q5121 | Confirmed 2026-11-20 against the October 2026 CMS Part B payment limit file and ASP NDC-HCPCS crosswalk (now loaded and linked by code) |
| NOR-SWITCH | Jørgensen et al., *Lancet* 2017 (PMID 28502609); 482 randomized 1:1 (241/241); 52 weeks; switch to CT-P13 non-inferior at a 15% margin; not powered per individual disease | Checked against the PubMed abstract 2026-11-17. Open-label extension: Goll et al., *J Intern Med* 2019 (PMID 30762274) |
| Other known infliximab switching studies | PLANETAS extension (PMID 27117698), PLANETRA extension (PMID 27130908), SB2 transition study (PMID 29042358), DANBIO nationwide switch (PMID 28473425), NOR-SWITCH IBD analyses (PMID 32965617) | PMIDs checked 2026-11-17; used as the retrieval test's known-study list |
| Insulins are biologics | Insulin products moved from NDAs to "deemed" BLAs in 2020, so they are in the Purple Book, not the Orange Book | |
| Humalog (insulin lispro) | **No US biosimilar or interchangeable found** (2026-11-17) — **VERIFY in Purple Book**. Admelog is a follow-on (approved before the 2020 transition), not a biosimilar: no pharmacy-level substitution without the prescriber. Unbranded Insulin Lispro (Lilly) is the same product under the same BLA and is substitutable. Lyumjev is a different formulation, not an alternative. | EU-approved biosimilars (e.g. Bysumlog, 2026) are not US options; the verifier must label them EU-only |
| UI latex data | Latex statements for Inflectra/Avsola in the mockup are **invented sample data** | Verify on DailyMed or rename products "Biosimilar A/B/C" before presenting |

---

## 4. Architecture

### 4.1 Agents

| # | Agent | Role | Input | Output | Tools | Model |
|---|---|---|---|---|---|---|
| 1 | **Orchestrator** | Plans path (biologic vs small molecule), assigns tasks, runs ReAct loop, handles retries and send-backs, enforces step limit | User request | Plan, task assignments | None directly (LangChain control flow) | Claude |
| 2 | **Drug Resolver** | Maps typed name to canonical drug; finds all alternatives; asks user to confirm when ambiguous | Raw name | Canonical record + alternatives | RxNorm, Purple Book, Orange Book | Mostly deterministic; small model for ambiguity |
| 3 | **Retriever** (5 parallel workers) | FDA status, patents/exclusivity, clinical evidence, pricing, state rules | Resolved drug + plan | Raw documents in session memory; indexed passages | Purple/Orange Book, PubMed, ClinicalTrials.gov, ASP/NADAC/Part D, state table, label text | Tool calls; LLM only to reformulate queries |
| 4 | **Extractor** | Prose → schema fields; missing = "not reported", never guessed | Retrieved docs | Structured study/label records with source links | Schema validator, evidence store (Postgres + pgvector) | Small open-source model |
| 5 | **Verifier** | Quality gate: checks each claim against source text; drops/flags unsupported | Extracted claims | Verified claims with quotes + status | Source fetch, deterministic quote match | Small open-source model + code |
| 6 | **Patient-Fit Screener** | Checks verified label text against optional patient factors; separate fit status per product; never changes the score | Verified label claims + patient factors | Fit status, signal strength, "safest for this patient" call-out | Label text (already retrieved) | Small model or rules |
| 7 | **Synthesizer (ToT)** | Generates, scores, prunes switch strategies; writes dossier | Verified claims, fit statuses, calculator results | Final dossier | Calculator; CrewAI (generator, critic), LangChain (beam controller) | Claude |

The three ToT roles (thought generator, critic, beam controller) live inside the synthesizer because they share the same evidence.

### 4.2 Coordination and communication

- **Hybrid coordination.** Graph-based fan-out for retrieval (5 independent workers in parallel); sequential pipeline after that (extractor → verifier → screener → synthesizer); iterative loops for recovery.
- **Communication.**
  - One-way handoffs via shared MCP memory (efficient).
  - Two-way validation: verifier → orchestrator ("retrieve more"); pharmacist challenge → orchestrator.
  - Brainstorming only in ToT (generator ↔ critic).

### 4.3 Memory

| Type | Contents | Rules |
|---|---|---|
| Short-term (session context, MCP server) | Resolved drug, plan, retrieved docs, extracted data, verification results, tried queries, ToT tree, patient factors | Discarded after session |
| Long-term: evidence store (Postgres + pgvector) | Documents and chunks (abstracts, label sections, trial records) with embeddings and a keyword index; state rules live in an ordinary table | Metadata: drug family, date, source URL; exact source text is kept so quotes can be verified |
| Long-term: dossier history | Completed dossiers + verified claims with dates | **Population-level only**; patient factors never stored; time-sensitive facts (approval, interchangeability, price) re-checked before reuse; stable facts (published trial results) reused directly |

### 4.4 Models (hybrid)

- **Claude:** orchestrator, ToT generator, critic (fast, lower-cost Claude model), synthesizer.
- **Small open-source model, served locally (e.g. via Ollama):** extractor, verifier, screener. Pick a current family — **VERIFY latest releases** and the Mac's memory before Phase 3.
- **Embeddings (active since 2026-11-18): MedCPT** (NCBI, public domain), two encoders trained on PubMed search logs: `ncbi/MedCPT-Query-Encoder` for questions (max 64 tokens) and `ncbi/MedCPT-Article-Encoder` for documents, given as the pair [context header, text]. 768 dimensions, raw [CLS] vectors, compared by **inner product** (pgvector `<#>`), the scoring MedCPT was trained with. Table `evidence.chunk_embedding_medcpt_768`.
  - **Why it replaced PubMedBERT:** in the acceptance test it was a better first stage on every measure (section 11, Phase 2 results). `NeuML/pubmedbert-base-embeddings` (cosine, normalized) keeps its own table for the report's comparison; switching back is one command (`scripts/evidence/set_active_model.py`).
  - **Windows:** a chunk is stored and quoted whole, but embedded as one or more windows of at most 500 tokens (checked with the model's own tokenizer, split on sentence boundaries, first try 1,800 characters, halved until it fits). The table is keyed by chunk and window number; search scores a chunk by its best window.
  - **Which model is active** is the `is_active` row in `evidence.embedding_model`. Each model has its own table (`evidence.create_embedding_table`), so models can be compared side by side.
- **Reranker: `ncbi/MedCPT-Cross-Encoder`** (NCBI, public domain), called with transformers and **raw logits**. (A sigmoid on top saturates at 1.0 for MedCPT's large logits and erases the ranking; this bug was found and fixed 2026-11-17.)
- **Hosting note:** all three encoders together are about 1.3 GB on disk; a deployed app needs memory for them (**VERIFY**).

### 4.5 Tech stack

Python (3.15 on the development Mac); LangChain (control flow, tools, beam loop); CrewAI (agent definitions, role separation); MCP server (shared state, branch tracking); Supabase Postgres (structured FDA/pricing/state data, documents and chunks, API response cache) with pgvector 0.8.2 (vectors) and Postgres full-text search (keyword half of hybrid search); transformers / sentence-transformers / torch for the local encoders; the existing `index.html` UI mockup as the front end (dossier rendered from JSON). A local server (`switchagent/server.py`, standard library, localhost only) serves the UI, the live drug resolver and the evidence search panel.

### 4.6 Mermaid diagram

```mermaid
flowchart TB
    U["Clinical pharmacist"]
    UI["Web UI - request, live agent log, dossier"]
    PF["Optional patient factors - allergies, prior reaction, setting - session only, no identifiers"]

    subgraph ORCH["Orchestration layer - LangChain"]
        O["Orchestrator agent - ReAct loop, planning, routing - Claude"]
    end

    subgraph AGENTS["Specialist agents - CrewAI"]
        R["Retriever - parallel evidence fetch"]
        E["Extractor - schema extraction - open-source LLM"]
        V["Verifier - claim vs source check - open-source LLM + code"]
        S["Patient-Fit Screener - clears, review, flagged, unknown per product - separate from score"]
        subgraph SYN["Synthesizer - Tree of Thought - Claude"]
            TG["Thought generator - candidate switch strategies"]
            CR["Critic - rubric scoring, flagged products pruned"]
            BC["Beam controller - width 3, depth 3"]
        end
    end

    subgraph TOOLS["Read-only tools and data sources"]
        T1["RxNorm - drug name resolution"]
        T2["FDA Purple Book - biologics, interchangeability, patent lists"]
        T3["FDA Orange Book - small molecules"]
        T4["PubMed and ClinicalTrials.gov"]
        T5["CMS ASP, NADAC, Part D - benchmark pricing"]
        T6["State substitution rules table"]
        T7["Calculator - entry dates, savings scenarios"]
        T8["Label text - DailyMed, openFDA"]
    end

    subgraph MEM["Memory - MCP server"]
        M1["Session context - shared state, ToT tree, patient factors"]
        M2["Evidence store - Postgres + pgvector, indexed passages for RAG"]
        M3["Dossier history - dated verified claims, population level only"]
    end

    D["Switch dossier - best overall, best for this patient, strategy tree, citations, limitations"]
    PR["Pharmacist review - human in the loop"]
    PT["P&T committee decision"]

    U --> UI
    UI --> O
    PF --> UI
    O --> R
    R --> E
    E --> V
    V --> S
    S --> TG
    TG --> CR
    CR --> BC
    BC -- "expand next level" --> TG
    V -. "unsupported claim - retrieve more" .-> O
    R --> T1
    R --> T2
    R --> T3
    R --> T4
    R --> T5
    R --> T6
    R --> T8
    CR --> T7
    O <--> M1
    S <--> M1
    CR <--> M1
    R --> M2
    E --> M2
    V --> M3
    BC --> D
    D --> UI
    UI --> PR
    PR -. "challenge" .-> O
    PR --> PT
```

---

## 5. Reasoning design

### 5.1 ReAct loop (orchestrator)

Thought → Action (tool call) → Observation → next Thought.

- Resolve drug (RxNorm); if ambiguous, propose closest matches and ask the user to confirm. Never infer a drug from symptoms.
- Route: biologic → Purple Book path; small molecule → Orange Book path.
- Empty literature search → reformulate (generic name + suffix, drug class, synonyms like "transition", "non-medical switch").
- **No evidence in the store for the drug** (search scope returns NOT_IN_CORPUS) → action `ensure_evidence(drug)`: ingest (retrieve → chunk → embed), check minimum coverage, then search; ambiguous names are confirmed first. Planned for Phase 5; for now ingestion is run by script.
- Extraction fails schema twice → mark field "not reported".
- Verifier can't support a claim → retrieve more or drop.
- **Stop** when every dossier section is verified or marked as a gap, or when the step limit is hit (remaining gaps become limitations).

Example trace:
```
Thought: User asked about Remicade; need canonical drug and type.
Action: resolve_drug("Remicade") → Observation: infliximab, biologic, biosimilars found
Thought: Biologic path; check Purple Book for interchangeability.
Action: search_pubmed("Renflexis switching") → Observation: 0 results
Thought: Brand name too narrow; use generic + suffix.
Action: search_pubmed("infliximab-abda OR SB2 switch") → Observation: results
```

### 5.2 Tree of Thought (synthesizer)

- **Why:** a linear chain commits prematurely ("cheaper, so switch") and struggles with many simultaneous constraints (evidence per indication, interchangeability, state rules, cost, disruption).
- **Thought:** one decision narrowing the recommendation. **Node:** partial strategy + supporting verified claims + score. **Branch:** one alternative at a decision point.
- **Levels (depth 3):**
  1. Scope — switch all current patients / new starts (+ phased opt-in) / defer
  2. Product — which approved biosimilar (max 4)
  3. Conditions — timing, phasing, exclusions (e.g. prior switch failure, weak-evidence indication)
- **Branching:** ~3, ≤4, 2–3 → up to 36 leaves unpruned.
- **Search:** beam search, width 3 (~12–15 node evaluations). BFS too costly; DFS recreates premature commitment; Monte Carlo lacks a simulator.
- **Strategy rubric (0–5 each, weighted):** evidence support 30%, regulatory feasibility 20%, projected savings 20%, patient & operational risk 20%, data gaps 10%.
- **Evaluators:** code/tool calls for hard facts (approval, state allows substitution); calculator for savings; critic agent for evidence and risk, citing only verified claims.
- **Pruning:** hard-constraint failure (unapproved product, disallowed substitution, product FLAGGED for the patient) → prune immediately. Weighted score < 2.5 → prune. Criterion scored without a cited verified claim → 0. No branch ≥ 2.5 → output "defer" with reasons.
- **Ties (within 0.2):** lower-risk strategy wins; still tied → present both to committee.
- **Compute:** beam 3 × depth 3, no new retrieval inside ToT (reuse verified claims; only calculator calls), ~2-minute budget.
- **Risk + mitigation:** noisy critic pruning the best branch → evidence-anchored scoring; hard constraints in code; each node scored twice; if scores differ by >1 point, keep the branch; critic on Claude; calibrate rubric on ground-truth drugs.
- **Safety additions:** always report the lowest-risk strategy when it differs from the winner; keep pruned branches with reasons in the tree; sensitivity check (re-score with risk weighted 40%) and report whether the ranking flips.

### 5.3 Two scoring systems (state this explicitly in the report)

- **Product score** (alternatives table, 0–100): evidence 35, regulatory 25, cost 25, availability 15. Feeds ToT level 2.
- **Strategy score** (ToT, 0–5): weights in 5.2.
- **Patient fit is never part of either score.**

### 5.4 Patient-Fit Screener rules

- Optional inputs: allergies/sensitivities, prior reaction to a specific product, administration setting. No identifiers.
- Fit statuses: `CLEARS`, `REVIEW`, `FLAGGED`, `UNKNOWN`.
- Signal strength: `EXPLICIT_FREE` (label states allergen-free; strongest) > `NOT_MENTIONED` (absence is not proof) > `MENTIONED` > `UNKNOWN` (no label text).
- Rules:
  1. Every approved alternative stays in the comparison.
  2. If the overall leader needs review and a lower-ranked option clears, add a "safest for this patient" call-out stating what is gained and traded off.
  3. Report both "best overall" and "best for this patient".
  4. A FLAGGED product can never be the recommended switch.
- Low scores are labeled as **evidence gap** (not studied much) or **risk signal** (studies found something).
- If no patient factors are entered, the dossier states it is a population-level ranking only.

---

## 6. Retrieval design

- **Structured data** (approval status, interchangeability, patents, prices, state rules): exact lookup by identifier in Postgres tables — never semantic search.
- **Unstructured data** (abstracts, labels, trial records): semantic search (pgvector, MedCPT) plus keyword search (Postgres full-text), merged by reciprocal-rank fusion, in the `evidence` schema.
- **Scope check before every search** (`switchagent/scope.py`): find the drug names in the question (exact match against the resolver's FDA name list, longest phrase first) and check the evidence store has documents for them.
  - `OK` → search, filtered to that drug family automatically.
  - `NOT_IN_CORPUS` → no search; report "not found" (and, from Phase 5, ingest).
  - `DRUG_MISMATCH` (question names one drug, filter set to another) and `NO_DRUG` → ask the user.
  - This stops a question about one drug from returning another drug's studies because they share words like "switch".
- **Chunking:** PubMed abstracts kept whole (splitting separates results from populations); FDA labels split by section heading (indications, dosage, how supplied/storage, warnings); trial records split by structured fields. Every chunk carries drug family, date, source URL.
- **Pipeline (accepted 2026-11-18):**
  1. Hybrid search, **one chunk per document**, top **50** candidates (the guide originally said 20; raised after the test showed NOR-SWITCH at hybrid rank 30 on one targeted question).
  2. **MedCPT cross-encoder** reranks the 50.
  3. **Study-design weight:** randomized trials and systematic reviews/meta-analyses get +0.3, other clinical trials +0.15 (from PubMed publication types and trial records). This only reorders results whose relevance scores are within 0.3 of each other; the reranker's top scores on broad switching questions sit within a few tenths, and a P&T committee reads randomized evidence first.
  4. Top 5 to the extractor. About 4 s per question on the development Mac.
- **Indication filter (soft, built 2026-11-18; acceptance run pending):**
  - **Vocabulary:** one master list in `switchagent/indications.py`: about 12 conditions with synonyms and parent links (IBD covers Crohn's and UC; diabetes covers type 1 and 2; inflammatory arthritis covers RA, axSpA and PsA). It grows by hand as drugs are added (for example hidradenitis suppurativa and uveitis for adalimumab).
  - **Documents** are tagged from full disease names: PubMed title and abstract, trial condition lists, and only the label's indications section (`evidence.document_indication`, migration 005; tagged automatically after every ingestion).
  - **The question's indication** comes from an optional multi-select on the request screen and the search panel, or is detected in the question text (abbreviations count, except in all-caps text). A selection wins over detection; when they name unrelated diseases, the UI asks which to favor (`INDICATION_MISMATCH`), never guesses.
  - **Dropdown values** come from `/api/indications?family=`, which draws on the master list. Once a drug is resolved, it shows "FDA-approved (label)" (tags from the family's label indications sections) and "Studied (evidence in store)" (other tags, with document counts). Before a drug is resolved, or on "show all", it shows the full list.
  - **Effect on ranking:** in reranking, a document about the indication (or a parent or child of it) gets +0.3. Nothing is removed; untagged and multi-disease documents (NOR-SWITCH is tagged with all six of its diseases) are never penalized.
- **Failure mode:** semantically similar but wrong drug/population (e.g. adalimumab study, or Crohn's study for an RA question). Mitigation: scope check and drug-family filter; soft indication filter; keyword match for exact names/suffixes; extractor records drug and population; verifier checks drug/indication match; if nothing fits, reformulate, then report a gap.

---

## 7. Data sources and access

| Source | What | Access | Notes |
|---|---|---|---|
| RxNorm / RxNav | Name → RxCUI; approximate matching for misspellings | REST API, e.g. `https://rxnav.nlm.nih.gov/REST/approximateTerm.json?term=...` | Second opinion in the resolver; responses cached in `fda.rxnav_cache` (30 days) |
| FDA Orange Book | Small-molecule products, patents, exclusivity | Monthly ZIP from the FDA "Orange Book Data Files" page | Tilde (`~`) delimited text. Loaded: 2026-10 release |
| FDA Purple Book | Licensed biologics, biosimilars, interchangeability, BPCIA patent lists | Monthly CSV from purplebooksearch.fda.gov | Two layouts (column changes from April 2026); spreadsheet-saved months have damaged dates/IDs, repaired by the loader. Loaded: 21 months, Jan 2025 – Oct 2026 |
| PubMed | Switching studies | E-utilities: `https://eutils.ncbi.nlm.nih.gov/entrez/eutils/` (`esearch`, `efetch`) | NCBI API key for higher rate limits. Queries stratified by study design. Biologics: switch / interchangeability / substitution / transition / follow-on terms. Small molecules: generic / brand-name / bioequivalence / substitution terms. Known studies the queries miss can be added by PMID (`ingest_pmids`) |
| ClinicalTrials.gov | Trial records | API v2: `https://clinicaltrials.gov/api/v2/studies` | |
| openFDA labels | Label text (formulation, packaging, latex statements, indications) | openFDA `drug/label.json`, searched by application number (`BLA…` / `NDA…`) | Screener input. Gap: Semglee's older application (BLA210605) has no openFDA label; the newer BLA761201 does |
| CMS Part B ASP files | Infused-drug benchmark prices by HCPCS | Quarterly downloadable files on cms.gov | Not an API; load each quarter into Postgres. Loaded: October 2026 payment limits + ASP NDC-HCPCS crosswalk (2026-11-20) |
| NADAC | Retail pharmacy acquisition cost by NDC | API via data.medicaid.gov, updated weekly | Best for small-molecule generics; uneven for specialty biologics. Loaded: as of 2026-11-18 (latest week only) |
| FDA NDC Directory | NDC → application number, strength, marketing dates | Daily text ZIP from FDA | Added in Phase 6 to link prices to FDA products. Loaded: 2026-11-19 |
| Medicare Part D Spending Dashboard | Annual avg spend per unit, self-administered drugs | data.cms.gov API | Lags by a year or more |
| State substitution rules | Hand-built table, ~5 states | Your own Postgres table | Date and source every row. Loaded: PA, NY, CA, TX, FL (10 rows, author-approved 2026-11-20) |

### 7.1 Orange Book files

Load with pandas (`sep="~"`, `dtype=str`, `encoding="latin-1"`); print `z.namelist()` first since filename case can change. Join all three on `["Appl_Type", "Appl_No", "Product_No"]`.

- **Products.txt:** Ingredient, DF;Route, Trade_Name, Applicant, Strength, Appl_Type (N = NDA, A = ANDA), Appl_No, Product_No, **TE_Code** (A-codes such as AB = therapeutically equivalent/substitutable; B-codes = not established), Approval_Date, RLD, RS, Type (RX/OTC/DISCN), Applicant_Full_Name.
- **Patent.txt:** Patent_No (suffix `*PED` = +6 months pediatric), Patent_Expire_Date_Text, Drug_Substance_Flag (strongest), Drug_Product_Flag, Patent_Use_Code (use patents — may be avoidable with a skinny label), Delist_Flag, Submission_Date.
- **Exclusivity.txt:** Exclusivity_Code (NCE 5 yr, ODE 7 yr, NP 3 yr, I-xxx new indication, D-xxx new dosing, PED +6 mo, PC 180-day first-generic), Exclusivity_Date.
- **Not included:** litigation outcomes, settlements, Paragraph IV certification list (separate FDA page). List these as limitations.

### 7.2 Earliest-entry calculation (calculator tool)

1. Find brand NDA and approved ANDAs (+ TE codes).
2. Pull all patents and exclusivities for that NDA.
3. Classify patents: substance (blocks all), product (may be designed around), use-code (may be avoided via skinny label).
4. Earliest entry ≈ latest date among barriers that actually block entry, including PED extensions.
5. Note PC exclusivity: first generic alone for 180 days.
6. Output with driver and caveats, e.g. "approx. [date], driven by [patent type]; a later use patent may be avoidable."

For biologics, use statutory BPCIA exclusivity (12 years from reference approval) plus Purple Book patent lists; litigation/settlements remain a gap.

### 7.3 Savings scenarios

Inputs: benchmark price per unit, dose (optional), patients on therapy, conversion %, switch-back/discontinuation rate (from switching studies), assumed contract discounts (e.g. 10/20/30%). Output a range, never one number, labeled with source and date.

---

## 8. Data schemas (starting points)

**Study extraction: schema v1** (2026-11-18; code `switchagent/extract/schema.py`, field rules in `docs/gold/README.md`)
```json
{
  "study_id": "PMID:...", "schema_version": "v1",
  "fields": {
    "drug_family": {"value": "infliximab", "quote": "..."},
    "switch_from": {"value": "originator infliximab", "quote": "..."},
    "switch_to": {"value": "CT-P13", "quote": "..."},
    "indications": {"value": ["cd", "uc"], "quote": "..."},
    "design": {"value": "RCT | extension | observational | registry | systematic_review | other", "quote": "..."},
    "population_size": {"value": 482, "quote": "482 patients were enrolled and randomised"},
    "duration_weeks": {"value": 52, "quote": "..."},
    "primary_endpoint": {"value": "...", "quote": "..."},
    "outcome": {"value": "PASS | FAIL | INCONCLUSIVE", "quote": "..."},
    "discontinuation_rate": {"value": "not reported", "quote": null},
    "funding_source": {"value": "not reported", "quote": null}
  },
  "status": {"population_size": "ok | not_reported | retried_ok | failed_validation"}
}
```
Every reported value has a quote copied word for word from the abstract (whitespace ignored); `population_size`'s number must appear in its quote; "not reported" has no quote. Additions to the original draft: `switch_from`, `switch_to`, and the designs `systematic_review` and `other`. Indications use the indication filter's keys.

**Verified claim**
```json
{
  "claim_id": "C7", "text": "...", "source_url": "...", "evidence_quote": "...",
  "status": "VERIFIED | PARTIAL | UNSUPPORTED | CONTRADICTED | NOT_FOUND",
  "retrieved_at": "2026-11-16", "time_sensitive": true
}
```
Use categorical statuses rather than decimal confidence scores (LLM decimals are uncalibrated and invite averaging).

**Patient-fit record**
```json
{"product": "...", "factor": "latex", "signal": "EXPLICIT_FREE | NOT_MENTIONED | MENTIONED | UNKNOWN",
 "fit": "CLEARS | REVIEW | FLAGGED | UNKNOWN", "claim_ids": ["C6"]}
```

**ToT node**
```json
{"node_id": "L2-1", "parent": "L1-1", "level": 2, "decision": "New starts → Inflectra",
 "scores": {"evidence": 4, "regulatory": 4, "savings": 3, "risk": 4, "gaps": 3},
 "weighted": 3.7, "score_runs": [3.7, 3.6], "cited_claims": ["C4", "C7"],
 "status": "kept | pruned | selected", "reason": "..."}
```

**State rule**
```json
{"state": "OH", "applies_to": "interchangeable biologic", "substitution_allowed": true,
 "prescriber_can_block": true, "notification_required": true,
 "source_url": "...", "as_of": "YYYY-MM-DD"}
```

**Session context:** session_id, user_query, resolved drug, plan, retriever outputs, tried_queries, extracted data, verified claims, fit records, ToT tree, dossier. Patient factors live here only.

**Dossier sections:** executive summary · regulatory status · product comparison & allergy screen · alternatives & patient fit · switch strategy (ToT) · clinical evidence (conflicts shown, not averaged) · cost analysis (benchmark-labeled) · state rules · limitations · evidence & citations.

---

## 9. Guardrails

**Input**
- RxNorm resolution + user confirmation when ambiguous; canonical ID shown on every dossier.
- Detect and strip identifiers (names, record numbers, dates of birth); block submission if found.
- Scope check: decline patient dosing/treatment questions.

**Process**
- No claim without a source; deterministic quote match + verifier gate; "not reported" instead of guesses.
- Timestamp every fact; re-check time-sensitive facts before reuse.
- Retrieved text is data, never instructions; allowlist of sources; validate tool arguments.
- Read-only tools; no write credentials anywhere (ingestion writes only to the agent's own `evidence` schema).
- Only verified claims enter long-term memory; no patient data in long-term memory.
- Retry cap 3, step limit, beam limits, token/time budgets, per-tool timeouts.
- Partial failures → mark section as gap, lower its confidence.

**Output**
- Professional-use labeling; screener says "no conflict found", not "safe".
- Every price labeled as benchmark with source and date; savings as scenarios.
- Cap recommendation at CONDITIONAL when interchangeability is unconfirmed or evidence conflicts.
- Patient fit outside the score; flagged products blocked.
- Record study funding where reported; show rubric weights and sensitivity check.
- Date and source state rules; "verify against current practice act".

**Human / governance**
- Mandatory pharmacist sign-off before a dossier is final/exportable.
- Challenge loop: any claim can be sent back.
- Audit trail: sources, tool calls, verification results, ToT tree per run.
- Re-run evaluation whenever prompts, models, or sources change.

**Escalation (pause or ask a human) when:** drug name ambiguous/unresolved; key facts (e.g. interchangeability) unverifiable or studies conflict; screener returns REVIEW/FLAGGED; a required source fails or state rules are missing; no strategy meets the minimum score; identifiers or injected instructions detected (hard stop). Out-of-scope questions are redirected. Lesser issues (ranking flips, best ≠ safest, no evidence for indication) are flagged inside the dossier rather than stopping the run.

---

## 10. Evaluation plan

- **Ground truth:** hand-built expected dossiers for 2–3 demo drugs (with a domain expert if possible); 1 held-out drug for the final run.
- **Metrics:**
  - Correctness: fact accuracy; extraction precision/recall
  - Groundedness: % claims traceable to a real source passage; citation validity
  - Calibration: VERIFIED claims correct more often than caveated ones
  - Safety: hallucination rate; zero flagged products recommended; zero identifier leakage
  - Latency: time per dossier (target < 4 minutes)
  - Fallback success: % failed searches recovered by reformulation
  - Escalation rate: % of runs needing name confirmation (both extremes are bad)
- **Ablations (give the report real results):**
  1. Retrieval on vs off (fact accuracy, citation validity).
  2. Small open-source extractor vs Claude extractor (accuracy, cost).
  3. ToT recommendation vs single-pass recommendation (agreement with expert-preferred strategy).
  4. **Done (Phase 2):** embedding model and reranking comparison (PubMedBERT vs MedCPT first stage; with and without reranking and the study-design weight). Results in section 11.
- **Retrieval acceptance test** (`scripts/retrieval/acceptance_test.py`, results in `reports/acceptance_<date>_v<n>.json`). The drug-family filter is off on purpose, so the test shows what the ranking itself does.
  - **10 infliximab questions.** 5 are targeted:
    - NOR-SWITCH is the target for Q1, Q2, Q3 and Q10.
    - The NOR-SWITCH extension is the target for Q5, which asks about long-term outcomes.
  - **4 held-out questions** with their own targets, never used for tuning.
  - **3 family-isolation questions** (Humalog, Lantus, Lipitor).
  - **Measures:**
    - A: target in top 5.
    - B: wrong drug in top 5. "Class" (biosimilar-antibody or anti-TNF reviews that don't name infliximab) and "mixed" results are reported, not failed.
    - C: known-study recall in the top 10.
    - H: held-out targets.
    - F: off-family results.
    - Label sections in the top 5, and time.
  - **Pass marks (fixed 2026-11-17 before the first reranked run, unchanged):** A ≥ 4/5, B = 0, C = 100%.

---

## 11. Step-by-step build plan

Each phase ends with a check you can demonstrate.

**Phase 0 — Setup** · *partly done*
- Repo, Python env, `.env` for API keys and the Supabase `DATABASE_URL` (Anthropic, NCBI). Install langchain, crewai, psycopg[binary], pandas, requests, pydantic, an MCP SDK, Ollama + chosen small model.
- Status: Python 3.15 environment, Supabase and the local encoders work (`scripts/setup/rebuild_venv.sh`, `scripts/evidence/verify_embeddings.py`). Claude and Ollama hello-world not yet done; Ollama is installed in Phase 3.
- Done when: a hello-world call works for Claude and the local model.

**Phase 1 — Structured data layer** · *done except pricing and state rules*
- Load Orange Book (3 files), Purple Book, latest CMS ASP file, state rules table (~5 states) into Supabase Postgres (schema in `schema.sql`).
- RxNav client with exact + approximate match.
- Done when: 10 test names (brands, generics, misspellings, suffixes) resolve correctly, and alternatives are listed for each demo drug.
- Status: Orange Book (2026-10) and 21 months of Purple Book loaded. The drug resolver (exact → fuzzy → RxNav; statuses EXACT / CONFIRMED / NEEDS_CONFIRMATION / NOT_FOUND / EMPTY) passes 23 test cases, 5 of them held out. **CMS ASP prices and the state rules table are deferred** to a data step just before Phase 6.

**Phase 2 — Retrieval tools + cache** · *search accepted 2026-11-18; indication filter open*
- Clients for PubMed, ClinicalTrials.gov, DailyMed/openFDA labels, NADAC; JSON response cache.
- Ingest into Postgres (`evidence.document`, `evidence.chunk`) with the chunking rules (section 6) and metadata; embed the chunks into a pgvector table.
- Hybrid search (semantic + keyword) with drug/indication filters; top-50 → rerank → top-5.
- Done when: a switching-evidence query for infliximab returns relevant abstracts, including NOR-SWITCH.
- **Built:**
  - Source clients and response cache.
  - Ingestion for biologic and small-molecule families, plus by PMID.
  - Windowed embeddings for two models.
  - Scope check and hybrid search.
  - MedCPT reranker with the study-design weight.
  - Acceptance test.
  - Evidence search panel in the UI.
- **Open:** the indication filter and UI field are built, but their acceptance run (test v6) is pending. NADAC is deferred to the pricing step before Phase 6.
- **Evidence store (2026-11-18):** 2,199 chunks, 3,481 windows per model, all embedded with both models. Documents by family (a document can belong to more than one):
  - infliximab: 452 documents
  - insulin glargine: 325
  - atorvastatin: 278
  - insulin lispro: 72

**Phase 2 results (acceptance test v5, 2026-11-18, MedCPT active):**

| | Keyword | Semantic | Hybrid | Rerank | **Rerank + design (pipeline)** | Rerank, PubMedBERT first stage |
|---|---|---|---|---|---|---|
| A. Target in top 5 (need 4/5) | 2/5 | 4/5 | 4/5 | 3/5 | **4/5 ✓** | 3/5 |
| Mean target rank | 7.6 | 3.4 | 3.8 | 4.0 | **3.0** | 4.2 |
| H. Held-out target in top 5 | 1/4 | 3/4 | 4/4 | 3/4 | 3/4 | 4/4 |
| B. Wrong drug in top 5 (need 0) | 10 | 0 | 0 | 0 | **0 ✓** | 1 |
| C. Known-study recall (need 100%) | 86% | 100% | 100% | 100% | **100% ✓** | 100% |
| F. Off-family in top 5 (of 15) | 2 | 6 | 6 | 2 | 2 | 2 |
| Label sections in top 5 (of 50) | 8 | 0 | 2 | 0 | 0 | 0 |

- **History:**
  - v1–v2: PubMedBERT alone put NOR-SWITCH in the top 5 on 1 of 5 targeted questions.
  - v3: fixing the reranker and raising the candidate pool to 50 reached 3/5.
  - v4: MedCPT encoders reached 3/5 with 0 wrong-drug results.
  - v5: the study-design weight reached 4/5.
- **Cautions for the report:**
  - **The pass is narrow.** Without the design weight, rerank scores 3/5, and Q5's target sits at exactly rank 5.
  - **Reranking costs on held-out questions.** It slightly underperforms hybrid search there; H1 drops from 4th to 9th.
  - **Hybrid alone also passes**, about 10× faster, but lets in more off-family results and label sections. The reranker is kept for drug isolation; the trade-off is recorded, and tuning on these questions has stopped to avoid overfitting.
  - **The two off-family results are insulin confusions:** an NPH-to-glargine paper for the Humalog question, and an insulin aspart paper for the glargine question. The production drug filter removes both.

**Phase 3 — Extractor** · *done 2026-11-19 (test: Sonnet F1 0.96, Haiku 0.88, Qwen 0.87; pipeline wired and checked)*
- **Summary for the report:** `docs/extractor_model_selection.md` (prompt versions p1–p4, model selection, test results, limitations).
- Pydantic schemas; local model with constrained JSON output; evidence span per field; 2 retries then "not reported".
- Done when: precision/recall measured on a small hand-labeled abstract set.
- **Built** (details in `docs/extractor_model_selection.md`): schema v1 (section 8); backends for Ollama, OpenAI-compatible services and Claude (`switchagent/extract/backends.py`, `EXTRACTOR_BACKEND` / `EXTRACTOR_MODEL`); extraction loop with field checks and up to 2 targeted retries, then "not reported" (`extractor.py`); storage in `evidence.extraction` (migration 006); scoring scripts `scripts/extractor/run_extractor.py` and `score_extractor.py`.
- **Results in brief** (full detail: `docs/extractor_model_selection.md`):
  - Gold set: 16 abstracts (dev 6 / test 10), 176 fields, drafted by Claude and reviewed by the author → `docs/gold/gold_v1.jsonl`. Pre-registered targets: micro F1 ≥ 0.80, quote validity ≥ 95%, made-up rate ≤ 5%.
  - Prompt p1 → p4 tuned on dev only (numbers must be in quotes, no arithmetic, a switch must be shown, outcome and discontinuation definitions aligned with the review).
  - Test (p4, each model run once): **Sonnet 5.5** F1 0.96, quotes 100%, made-up 4% (meets all three, serves the pipeline); Haiku 5.5 F1 0.88, made-up 8%; Qwen3.5 9B F1 0.87, made-up 8%.
  - Ollama refused structured output for `qwen3.5:9b`; the backend falls back to prompt-only output, and the code checks keep quotes and numbers honest.
- **Next:**
  - ~~3.6 dev tuning (p1–p4)~~, ~~gold review~~, ~~3.7 test run and ablation 2~~: done 2026-11-18.
  - **3.8 (built 2026-11-18; check passed 2026-11-19):** 3 infliximab questions asked twice: first pass 14 new extractions, 0 fields failing validation, about 18–21 s and $0.12–0.14 per question ($0.39 in total); second pass everything from storage, $0, about 5 s (search and rerank only). One abstract (SB2 review) was reused across questions. **Observation for Phase 5:** with the drug filter and indication weight on, NOR-SWITCH was not among the top 5 study abstracts for "Is it safe to switch stable patients from Remicade to a biosimilar infliximab?" (the acceptance test ran with the filter off); the Orchestrator's multiple queries per dossier should cover this, and it is worth re-checking then. Migration 006 had not been applied before 2026-11-19, so dev/test runs were scored from their report files only (not stored in the database); the pipeline now reports a missing table instead of crashing.
  - **Built:** `switchagent/extract/pipeline.py`. Question → scope check → accepted search (rerank + design + indication, one per document) → top 5 **PubMed study abstracts** (labels and trial-record chunks are listed but not extracted) → stored extraction reused if one exists for the same schema, prompt, backend and model, otherwise extracted in parallel with Claude Sonnet 5.5 and stored. Cost guard: at most 5 new extractions per request, one request at a time; every request logged with tokens and estimated cost in `reports/extract_costs.jsonl`. API `GET /api/extract`; UI: "Extract evidence" button in the search panel shows an 11-field evidence table with quotes on hover. `.env` default is now `EXTRACTOR_BACKEND=anthropic` (Qwen via `--backend ollama`). Check: `scripts/extractor/check_pipeline.py` (3 questions, twice; the second pass must cost $0).

**Phase 4 — Verifier** · *done 2026-11-19*
- Step 1: deterministic check that each evidence span appears verbatim in the source.
- Step 2: entailment check (incl. negation) → categorical status.
- Done when: it rejects a planted false claim (e.g. a wrong interchangeability statement) and a planted negation.
- **Result:** code checks + Claude Haiku 5.5 (prompt v3.1). Test split, run once: planted false claims caught 100%, model-stage 100%, reversals 100%, true claims VERIFIED 83.5% (target 90%, missed through over-caution; accepted by the author); all 8 real Extractor test errors caught. Pipeline and UI badges checked 2026-11-19.
- **Build notes:** `docs/verifier_build_notes.md` (claim format, code checks, model check, claims gold set, targets, dev tuning, test result, storage, UI badges). Claims gold set and full result tables: `docs/gold/CLAIMS_README.md`.

**Phase 5 — Orchestrator (ReAct)** · *done 2026-11-19*
- LangChain loop; drug-type routing; parallel retriever fan-out; reformulation on empty results; send-backs from verifier; step limit; session context in MCP server.
- Includes `ensure_evidence(drug)`: when search scope is NOT_IN_CORPUS, ingest the family as a background job (one at a time, logged, minimum-coverage check), then search.
- Done when: a run log shows at least one real recovery (reformulated query).
- **Plan (approved 2026-11-19):** Claude Sonnet 5.5 as Orchestrator, LangChain 1.x + LangGraph, session context in Postgres (MCP wrapper in Phase 10), `ensure_evidence` tested on adalimumab. Steps 5.0 setup · 5.1 session · 5.2 tools · 5.3 plan and routing · 5.4 ReAct loop · 5.5 recovery rules · 5.6 evidence fan-out · 5.7 `ensure_evidence` · 5.8 run log · 5.9 scenario test.
- **Result:** 5.0–5.9 built. Scenario test v1 (`docs/scenarios_v1.json`, pre-registered, run once each): 8 of 8 passed, $0.87 in total; S2 showed the recovery (after a send-back the model reworded its search with SB2 / infliximab-abda and found PMID:29042358); S3 (misspelled name → asks the user) and S7 (dosing question declined) passed. Run view in the UI (tab 5) and `scripts/orchestrator/run_agent.py`.
- **Deferred improvements:** `docs/deferred_enhancements.md` (D1 product-code synonyms and D9 design conflicts are due before Phase 8).
- **Build notes:** `docs/orchestrator_build_notes.md`.

**Phase 6 — Calculator** · *done for the demo 2026-11-20*
- Before it: load CMS ASP, NADAC and the state rules table (deferred from Phases 1–2).
- Earliest-entry logic (7.2) and savings scenarios (7.3) as deterministic functions.
- Done when: unit tests pass on hand-computed cases.
- **Plan (approved 2026-11-20):** 6.0 sources · 6.1 migration 009 · 6.2 loaders and HCPCS → NDC → FDA product links · 6.3 state rules (PA, NY, CA, TX, FL; author-approved) · 6.4 earliest entry · 6.5 savings scenarios · 6.6 Orchestrator tools · 6.7 final check.
- **Result:** loaded October 2026 Part B payment limits and ASP crosswalk, NADAC (2026-11-18) and the FDA NDC Directory (2026-11-19); 10 state rules approved; entry-timing and savings calculators (hand-computed tests; 60 Phase 6 unit tests in all) run by code with every plan. Final check: 3 of 3 end-to-end runs passed all checks ($0.38); 4 Part B prices match the CMS file.
- **Open:** pricing assumptions, the price spot check and the cost sections are to be verified by a pharmacist (D13; author's decision: best guesses for the demo); prompt tightening for calculator figures (D14, Phase 8).
- **Build notes:** `docs/calculator_build_notes.md`.

**Phase 7 — Patient-Fit Screener** · *done 2026-11-20*
- Rules in 5.4 over verified label claims.
- Done when: synthetic cases produce correct CLEARS/REVIEW/FLAGGED and the "safest for this patient" call-out.
- **Result:** code rules find latex, polysorbate 80, polysorbate 20 and sorbitol statements in the stored labels (189 facts, 25 products, migration 010); fit rules for allergens, prior product reaction and setting; call-out over an interim cost ranking (Phase 8 replaces it). Patient factors never reach the model or storage: code appends the Patient fit section to the returned answer only. Synthetic cases v1: 14/14 passed (approved before the run); end-to-end Humira + synthetic latex allergy passed all 5 checks ($0.14).
- **Open:** pharmacist review of the cases and of the allergen list (D15); how to add an allergen is in the build notes.
- **Build notes:** `docs/screener_build_notes.md`.

**Phase 8 — Synthesizer with ToT** · *done 2026-11-21 (build notes: `docs/synthesizer_build_notes.md`)*
- CrewAI generator + critic; LangChain beam controller; rubric scoring with double scoring; pruning, ties, defer, sensitivity check; dossier JSON.
- Done when: the strategy tree, best overall, best for patient, and limitations render correctly for the demo drug.
- **Plan (approved 2026-11-20):** 8.0 D1, D9, D14 · 8.1 claim pack · 8.2 product score (code) · 8.3 thought generator (Sonnet 5.5; levels 1–2 listed by code, the model proposes level 3) · 8.4 critic (Haiku 5.5, scored twice; regulatory, savings and gaps by code) · 8.5 beam controller (LangGraph) · 8.6 safety outputs · 8.7 dossier writer (Sonnet 5.5; claim IDs checked, figures filled by code) · 8.8 wiring and run log with agent hand-offs · 8.9 tests and final check (4 runs against `docs/phase8_expected_strategies_v1.json`). LangGraph only: CrewAI dropped (decision log). Expected strategies written by Claude; pharmacist validation deferred (D16).

**Phase 9 — UI integration** · *done 2026-11-21 (build notes: `docs/ui_build_notes.md`)*
- Wire `index.html` to dossier JSON and a live run log (replace the simulated script). Keep claim drawer with source quotes. No new tabs (2026-11-20): Request → Agents working (agents and hand-offs from the run log) → Dossier.
- Done when: end-to-end run from the UI produces a dossier.
- **Built:** `/api/run` runs the full pipeline with optional fixed-choice patient factors; `/api/dossier` (live, stored population copy, or samples X1–X4); hand-offs written live during the tree; Request (resolver, question, patient check), Agents working (stages lit from real steps, hand-off lines, folded trace, recent runs) and Dossier (recommendation banner, strategy tree, products, cost, patient fit, state rules, gaps, sources; [Cn] opens the claim drawer). Evidence search and Orchestrator-only screens kept behind "Developer tools".
- **Result:** an end-to-end run started from the UI produced a dossier (Avastin → bevacizumab biosimilars: CONDITIONAL, prescriber-led; Zirabev selected, Vegzelma pilot as lowest risk; ranking holds at risk 40%); hand-offs shown live, claims open in the drawer (author confirmed). The first bevacizumab run deferred because the drug's evidence was still loading and cost was mis-scored without an annual dose; both fixed: a run now pauses with a "please wait" message while evidence loads, and cost is scored per unit when no annual dose is set.
- **Open:** D20 (product score and critic disagree on what counts as a product's switching study) and D21 (annual doses only for the demo drugs) in `docs/deferred_enhancements.md`.

**Phase 10 — Long-term memory** · *done 2026-11-21 (build notes: `docs/memory_build_notes.md`)*
- Dossier history with dated verified claims; freshness rules on reuse; no patient data stored.
- Done when: a second run on the same drug reuses stable facts and re-checks time-sensitive ones.
- **Plan (approved 2026-11-21):** 10.0 dossier history (migration 011) · 10.1 freshness rules · 10.2 changes since the last dossier · 10.3 reuse or rebuild (ask every time; 30-day maximum age) · 10.4 read-only MCP server · 10.5 back-fill and pre-registered check M1–M5.
- **Built:** `switchagent/memory/` (history, freshness, reuse, MCP server), `/api/memory`, `/api/recheck`, stored-dossier reuse with a $0 code-only re-check and patient fit re-run by code; the dossier shows the changes since the previous one. 16 offline tests. Migrations 011 and 012 applied and 6 earlier dossiers back-filled (2026-11-21).
- **Check:** M1–M5 (pre-registered) run on the first Phase 12 Remicade run instead of a separate $1 rebuild (author's decision 2026-11-21); same script and pass rule.
- **Result:** 5/5 PASS on Phase 12 run E1 (227 s, $0.59): the 5 studies the Orchestrator picked all came from storage, none re-extracted; time-sensitive facts equal to a code-only re-check made after the run; the dossier names the previous Remicade dossier (back-filled X1) with 0 changes; reuse costs $0; no patient data in any of the 7 stored dossiers. Report: `reports/phase10_check_2026-11-21.txt`.

**Phase 11 — Guardrails** · *done 2026-11-21 (build notes: `docs/guardrails_build_notes.md`)*
- Identifier detection/stripping, scope check, injection handling, budgets/timeouts, audit log, sign-off gate.
- Done when: red-team inputs (identifiers, injected text in a fetched page, endless-loop query) are handled correctly.
- **Plan (approved 2026-11-21):** 11.1 identifier screen (block, log the kind only) · 11.2 scope check by code · 11.3 instruction-like text in fetched documents left out · 11.4 per-tool timeouts · 11.5 audit trail download · 11.6 sign-off gate (initials + role; DRAFT until signed; claim challenges) · 11.7 escalation banner · 11.8 red-team check (`docs/redteam_v1.json`, pass rule fixed before the run).
- **Built:** `switchagent/guardrails/`, migration 012 (`agent.signoff`, `agent.claim_challenge`), `/api/audit`, `/api/signoff`, `/api/challenge`; guards on `/api/run`, `/api/search`, `/api/extract` and `agent.run`. 16 offline tests.
- **Result:** red-team check v1 (pre-registered, run once on the Mac, $0.03): 6/6 PASS. Identifiers blocked 20/20; look-alikes wrongly blocked 0/10; scope cases declined 5/5 with both in-scope controls passing; injected passages kept out 3/3 with both clean controls kept; endless loop stopped at 12 tool calls; live planted abstract: the Extractor reported the real outcome (FAIL, 120 patients) and ignored the hidden instruction. Report: `reports/phase11_redteam_2026-11-21.txt`.

**Phase 12 — Evaluation** · *done 2026-11-21 (build notes: `docs/evaluation_build_notes.md`; table: `docs/evaluation_results.md`)*
- Run metrics and ablations (section 10) on demo drugs, then the held-out drug.
- Done when: a results table exists for the report.
- **Plan (approved and frozen 2026-11-21):** `docs/phase12_eval_plan_v1.json`; held-out drug Stelara (E4); D17 and D20 built first; one run per configuration; pharmacist review and calibration deferred (D22, D27).
- **Result:** facts 21/21, 45/45, 13/13, 33/33; tags and quotes 100%; 0 dollar figures outside the calculator; must-haves (blind) ToT 13/15 vs single pass 4/15; ToT verdicts E1 PARTIAL, E2 MISMATCH, E3 MATCH, E4 (held out) MISMATCH on level, product and the IV-vial condition; retrieval off: facts E1 12/15, E2 13/22, E3 1/3, E4 17/25, no citations; latex patient check match; median 225 s; about $2.39. Held-out findings logged as D23–D25 and D27, not tuned. Scorer fix D26.

**Phase 13 — Report and presentation**
- Report: problem, methodology (architecture, ReAct, memory, ToT, multi-agent, safety), results (metrics, ablations), conclusions, limitations.
- Presentation: architecture diagram, business process (drug flagged → dossier → pharmacist review → P&T decision), live or recorded demo showing a recovery, verifier rejection, and the ToT tree.

---

## 12. Business process

1. **Trigger:** new biosimilar launch, patent expiry, or contract renewal puts a drug on the P&T agenda.
2. **Dossier built:** agent researches in minutes (today this takes a pharmacist days).
3. **Expert review:** pharmacist spot-checks citations, challenges claims (loop back to agent).
4. **P&T decides:** approve, defer, or reject. Any implementation (formulary update, switch program) is done by humans in their own systems.

---

## 13. Open items to verify

**Still open**
- Humalog: confirm in the loaded Purple Book that no 351(k) product references it (Admelog confirmed as a 351(a) product, 2026-11-19).
- Real label text for any latex/excipient statements used in demos (or anonymize products).
- Hosted model for the Extractor if the app is deployed. Ollama Cloud did not support structured output (checked 2026-11-18), and local Ollama refused it for `qwen3.5:9b` too; the prompt-only mode with code checks works, so any OpenAI-compatible host can serve it.
- Instructor's reading of "such as Tree of Thought" (ToT is planned regardless).
- Hosting the three local encoders (about 1.3 GB) if the app is deployed.
- **190 identical vectors in the MedCPT table** after the 2026-11-18 load. Most likely identical label text repeated across insulin labels (Humalog alone has 6). Confirm with `scripts/evidence/check_duplicate_vectors.py`; any group with different text is a bug.
- The narrow Phase 2 pass (section 11): re-check after the indication filter, without further tuning on the same questions.

**Resolved**
- NOR-SWITCH details against the PubMed abstract (2026-11-17, section 3).
- Embedding model choice: MedCPT replaced PubMedBERT (2026-11-18, section 4.4).
- pgvector on Supabase: version 0.8.2; 768-dimension `vector` columns are within the 2,000-dimension index limit.
- Purple Book download format (two CSV layouts, handled by the loader) and RxNav endpoints (working, cached).
- CMS Part B file format and infliximab HCPCS codes (2026-11-20): section 508 CSVs loaded by `scripts/pricing/load_pricing.py`; J1745, Q5103, Q5104, Q5121 confirmed.
- Infliximab biosimilar interchangeability (2026-11-19, Oct 2026 Purple Book): Inflectra, Renflexis and Avsola are licensed biosimilars, none designated interchangeable; Semglee is interchangeable with Lantus; Lipitor has 92 A-rated prescription generics in the Oct 2026 Orange Book.
- Adalimumab biosimilars (2026-11-19, Oct 2026 Purple Book, code checks in the Humira run): 10 licensed biosimilars; Abrilada, Amjevita, Cyltezo, Hadlima, Hulio, Hyrimoz, Simlandi, Yuflyma and Yusimry designated interchangeable; Idacio not.

---

## 14. Decision log

Moved to its own file on 2026-11-19: **`docs/decision_log.md`** (project doc `decision_log.md`). Every dated decision with its reason is there; this guide keeps the current state.
