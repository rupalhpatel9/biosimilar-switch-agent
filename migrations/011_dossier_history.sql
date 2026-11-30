-- Phase 10.0 Long-term memory: dossier history (build guide Phase 10, section 4.3). Additive only.
-- Rollback:  DROP TABLE agent.dossier_claim; DROP TABLE agent.dossier;
-- One row per finished population dossier, plus one row per cited claim with its date and whether it is
-- time-sensitive. Population level only: patient fit and patient factors are never written here (a CHECK refuses a
-- dossier that carries a patient_fit section).

CREATE SCHEMA IF NOT EXISTS agent;

CREATE TABLE IF NOT EXISTS agent.dossier (
  dossier_id     uuid PRIMARY KEY,                -- the run's session_id (agent.session), or a back-filled run's id
  family         text NOT NULL,                   -- drug family, e.g. infliximab
  path           text NOT NULL CHECK (path IN ('biologic','small_molecule')),
  reference      text NOT NULL,                   -- reference product, e.g. Remicade
  question       text NOT NULL,
  level          text CHECK (level IN ('RECOMMEND','CONDITIONAL','DEFER')),
  best_product   text,
  data_as_of     jsonb,                           -- FDA book releases the run used
  snapshot       jsonb NOT NULL,                  -- time-sensitive facts + verified study ids (Phase 10.1 compare)
  dossier        jsonb NOT NULL CHECK (NOT (dossier ? 'patient_fit')),
  source         text NOT NULL DEFAULT 'run' CHECK (source IN ('run','backfill')),
  created_at     timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS dossier_drug ON agent.dossier (family, lower(reference), created_at DESC);

CREATE TABLE IF NOT EXISTS agent.dossier_claim (
  dossier_id     uuid NOT NULL REFERENCES agent.dossier (dossier_id) ON DELETE CASCADE,
  claim_id       text NOT NULL,                   -- C1, C2, ... as cited in the dossier
  kind           text NOT NULL,                   -- regulatory, study_field, savings, state_rule, ...
  status         text NOT NULL,                   -- VERIFIED, PARTIAL, FDA_TABLE, COMPUTED, AUTHOR_APPROVED
  text           text NOT NULL,
  source         text,
  source_url     text,
  quote          text,
  qualifier      text,
  as_of          text,
  time_sensitive boolean NOT NULL DEFAULT false,  -- re-checked before reuse (Phase 10.1); stable facts are not
  PRIMARY KEY (dossier_id, claim_id)
);
CREATE INDEX IF NOT EXISTS dossier_claim_kind ON agent.dossier_claim (kind, time_sensitive);
