-- Phase 11.6 Sign-off gate and claim challenges (build guide section 9, human / governance). Additive only.
-- Rollback:  DROP TABLE agent.claim_challenge; DROP TABLE agent.signoff;
-- A dossier is a DRAFT until a pharmacist signs it off. Reviewers are recorded by initials and role only
-- (author's decision 2026-11-21); notes are screened for patient identifiers before they are stored.

CREATE TABLE IF NOT EXISTS agent.signoff (
  signoff_id   bigserial PRIMARY KEY,
  dossier_id   uuid NOT NULL REFERENCES agent.dossier (dossier_id) ON DELETE CASCADE,
  initials     text NOT NULL CHECK (initials ~ '^[A-Z]{2,4}$'),
  role         text NOT NULL CHECK (role IN ('PharmD','RPh','BCPS','BCOP','Other pharmacist')),
  decision     text NOT NULL CHECK (decision IN ('approved','approved_with_changes','rejected')),
  notes        text CHECK (length(notes) <= 1000),
  signed_at    timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS signoff_dossier ON agent.signoff (dossier_id, signed_at DESC);

CREATE TABLE IF NOT EXISTS agent.claim_challenge (
  challenge_id bigserial PRIMARY KEY,
  dossier_id   uuid NOT NULL REFERENCES agent.dossier (dossier_id) ON DELETE CASCADE,
  claim_id     text NOT NULL,
  initials     text NOT NULL CHECK (initials ~ '^[A-Z]{2,4}$'),
  note         text NOT NULL CHECK (length(note) BETWEEN 3 AND 1000),
  created_at   timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS challenge_dossier ON agent.claim_challenge (dossier_id, claim_id);
