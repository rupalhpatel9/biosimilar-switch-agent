-- Phase 4.6 Verifier results (build guide Phase 4). Additive only.
-- Rollback:  DROP TABLE evidence.verification;
-- One row per (extraction, field, verifier prompt, backend, model): re-running the same setup replaces its row, a new
-- prompt or model adds a row. Regulatory claims are not stored here: they are re-checked against the FDA tables
-- every time (they change with each Purple/Orange Book release).

CREATE TABLE evidence.verification (
  verification_id bigserial PRIMARY KEY,
  extraction_id   bigint NOT NULL REFERENCES evidence.extraction (extraction_id) ON DELETE CASCADE,
  doc_id          bigint NOT NULL REFERENCES evidence.document (doc_id) ON DELETE CASCADE,
  field           text   NOT NULL,            -- schema v1 field the claim was made from
  claim_text      text   NOT NULL,            -- the sentence that was graded
  value           jsonb,                      -- the extracted value (the Verifier never changes it)
  status          text   NOT NULL CHECK (status IN ('VERIFIED','PARTIAL','UNSUPPORTED','CONTRADICTED','NOT_FOUND')),
  stage           text   NOT NULL CHECK (stage IN ('code','model')),
  reason          text,
  deciding_words  text,                       -- copied from the abstract (model stage)
  flags           jsonb,                      -- code flags, e.g. negation_in_quote, verifier_could_not_cite
  next_action     text,                       -- for the Orchestrator (Phase 5): accept | show_with_qualifier | ...
  prompt_version  text   NOT NULL,            -- 'v2'
  backend         text   NOT NULL,
  model           text   NOT NULL,
  created_at      timestamptz NOT NULL DEFAULT now(),
  UNIQUE (extraction_id, field, prompt_version, backend, model)
);
CREATE INDEX verification_doc ON evidence.verification (doc_id);
