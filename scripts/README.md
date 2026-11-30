# scripts/

Command-line tools, grouped by what they work on. Run them from the repo root with the project's Python, e.g.
`.venv/bin/python scripts/extractor/run_extractor.py --split dev`. Shared helpers for the FDA loaders and SQL
tools are in `scripts/common.py`. Reorganised 2026-11-19 (old flat layout backed up in `reports/_to_delete/`).

| Folder | Script | What it does |
|---|---|---|
| `setup/` | `rebuild_venv.sh` | Rebuild `.venv` on the newest Python and run the quick checks |
| | `apply_sql.py` | Apply one migration file, e.g. `migrations/006_extraction.sql` |
| | `create_tables.py` | Create the base schema (`schema.sql`) |
| | `check_models.py` | Check Claude and the local Ollama models answer (Phase 3.0) |
| | `check_langchain.py` | Check LangChain, Claude through LangChain with a tool call, and the session tables (Phase 5.0) |
| | `dry_run_evidence_migration.py`, `dry_run_migration_004.py` | Dry runs of past migrations (kept for the record) |
| `fda/` | `load_orange_book.py`, `load_purple_book.py` | Load the FDA Orange Book and Purple Book releases (Phase 1) |
| `evidence/` | `ingest_family.py` | Add a drug family's PubMed abstracts, trial records and labels to the evidence store |
| | `load_test_families.py` | Load the test families (atorvastatin, insulin lispro, insulin glargine) |
| | `embed_chunks.py` | Embed new chunks with the registered models |
| | `tag_indications.py` | Tag documents with indications (migration 005) |
| | `ensure_family.py` | Load one drug family end to end as a background job: ingest, tag, embed, coverage check (Phase 5.7; started by the Orchestrator's `ensure_evidence`) |
| | `set_active_model.py` | Switch the active embedding model (MedCPT / PubMedBERT) |
| | `verify_embeddings.py`, `check_duplicate_vectors.py` | Embedding health checks |
| | `run_embedding_phase.sh` | The one-off Phase 2 embedding run (kept for the record) |
| `retrieval/` | `acceptance_test.py` | Retrieval acceptance test (Phase 2) |
| `extractor/` | `run_extractor.py` | Run the Extractor on the gold set's dev or test split (Phase 3) |
| | `score_extractor.py` | Score a run against the gold set |
| | `check_pipeline.py` | End-to-end check: search → extract → store → reuse (Phase 3.8) |
| `gold/` | `export_gold_candidates.py` | Export the gold-set abstracts with their exact stored text |
| | `gold_review.py` | Check the draft gold set and make `review.csv` |
| | `convert_review.py` | Turn the author's review into `gold_v1.jsonl` |
| `verifier/` | `check_regulatory.py` | Run the Verifier's regulatory checks against the real Purple Book / Orange Book (Phase 4.1) |
| | `build_claims_gold.py` | Build the Verifier's claims gold set (`docs/gold/claims_v1.jsonl`) and the spot-check sample (Phase 4.3) |
| | `run_verifier.py` | Run the Verifier (code checks + Haiku) on the claims gold set and score it (Phase 4.5) |
| `orchestrator/` | `check_tools.py` | Run the Orchestrator's tools and plan on real data without the model (Phase 5.2-5.3) |
| | `run_agent.py` | Run the Orchestrator (Claude Sonnet 5.5, ReAct) on one question and print its trace (Phase 5.4) |
| | `run_scenarios.py` | Run the pre-registered scenario test (`docs/scenarios_v1.json`) once per scenario and score it (Phase 5.9) |
