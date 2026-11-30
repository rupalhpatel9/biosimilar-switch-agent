-- Phase 3 Extractor results (build guide section 8, Phase 3). Additive only.
-- Rollback:  DROP TABLE evidence.extraction;
-- One row per (document, schema version, prompt version, backend, model): re-running the same setup replaces its row,
-- a different model or prompt adds a row, so runs can be compared side by side (ablation 2).

CREATE TABLE evidence.extraction (
  extraction_id  bigserial PRIMARY KEY,
  doc_id         bigint NOT NULL REFERENCES evidence.document (doc_id) ON DELETE CASCADE,
  chunk_id       bigint REFERENCES evidence.chunk (chunk_id) ON DELETE SET NULL,   -- the text the quotes come from
  schema_version text   NOT NULL,          -- 'v1'
  prompt_version text   NOT NULL,          -- 'p1'
  backend        text   NOT NULL,          -- ollama | openai_compatible | anthropic
  model          text   NOT NULL,          -- e.g. qwen3.5:9b
  fields         jsonb  NOT NULL,          -- {field: {value, quote}}
  field_status   jsonb  NOT NULL,          -- {field: ok | not_reported | retried_ok | failed_validation}
  attempts       int    NOT NULL,
  input_tokens   int,
  output_tokens  int,
  latency_ms     int,
  errors         jsonb  NOT NULL DEFAULT '[]'::jsonb,
  created_at     timestamptz NOT NULL DEFAULT now(),
  UNIQUE (doc_id, schema_version, prompt_version, backend, model)
);
CREATE INDEX extraction_doc ON evidence.extraction (doc_id);
