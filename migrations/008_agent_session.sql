-- Phase 5.1 Orchestrator session context (build guide Phase 5). Additive only.
-- Rollback:  DROP SCHEMA agent CASCADE;
-- One row per Orchestrator run, plus one row per step (thought, tool call, observation): the audit trail of a run.
-- No patient data is ever written here: patient factors live only in the running process (guide 4.3, section 9).

CREATE SCHEMA IF NOT EXISTS agent;

CREATE TABLE agent.session (
  session_id     uuid PRIMARY KEY,
  question       text NOT NULL,
  status         text NOT NULL CHECK (status IN ('running','done','needs_user','stopped_steps','stopped_budget',
                                                 'stopped_time','error')),
  resolved       jsonb,                         -- drug resolver result (canonical drug, type, alternatives)
  plan           jsonb,                         -- route (purple_book | orange_book) and dossier sections to fill
  tried_queries  jsonb NOT NULL DEFAULT '[]',   -- every search query, normalised, with its result count
  evidence       jsonb NOT NULL DEFAULT '{}',   -- study ids -> extraction ids and verifier verdict counts
  gaps           jsonb NOT NULL DEFAULT '[]',   -- dossier sections left as gaps, with reasons
  limits         jsonb,                         -- step, retry, cost and time limits in force
  totals         jsonb,                         -- steps, tokens, estimated cost
  models         jsonb,                         -- orchestrator / extractor / verifier models used
  error          text,
  created_at     timestamptz NOT NULL DEFAULT now(),
  updated_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX session_created ON agent.session (created_at DESC);

CREATE TABLE agent.step (
  session_id     uuid NOT NULL REFERENCES agent.session (session_id) ON DELETE CASCADE,
  step_no        int  NOT NULL,
  kind           text NOT NULL CHECK (kind IN ('thought','action','observation','system')),
  tool           text,
  args           jsonb,
  summary        jsonb,                         -- short result summary (full documents stay in evidence.*)
  input_tokens   int  NOT NULL DEFAULT 0,
  output_tokens  int  NOT NULL DEFAULT 0,
  cost_usd       numeric(10,5) NOT NULL DEFAULT 0,
  ms             int  NOT NULL DEFAULT 0,
  at             timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (session_id, step_no)
);
