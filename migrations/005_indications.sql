-- Indication tags for the soft indication filter (build guide section 6). Additive only.
-- Rollback:  DROP TABLE evidence.document_indication_checked; DROP TABLE evidence.document_indication;
-- Keys and their parents live in switchagent/indications.py (LEXICON). Filled by scripts/tag_indications.py and,
-- for new documents, at the end of every ingestion.

CREATE TABLE evidence.document_indication (
  doc_id     bigint NOT NULL REFERENCES evidence.document (doc_id) ON DELETE CASCADE,
  indication text   NOT NULL,                       -- e.g. 'ra', 'cd', 'ibd', 't2d', 'lipids'
  source     text   NOT NULL CHECK (source IN ('title', 'text', 'trial_conditions', 'label_indications')),
  tagged_at  timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (doc_id, indication)
);
CREATE INDEX document_indication_key ON evidence.document_indication (indication);

-- Documents already checked (including those where no indication was found), so re-runs skip them.
CREATE TABLE evidence.document_indication_checked (
  doc_id     bigint PRIMARY KEY REFERENCES evidence.document (doc_id) ON DELETE CASCADE,
  checked_at timestamptz NOT NULL DEFAULT now()
);
