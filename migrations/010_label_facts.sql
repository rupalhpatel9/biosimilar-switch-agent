-- Phase 7.1 Patient-Fit Screener: label facts (build guide 5.4). Additive only.
-- Rollback:  DROP VIEW evidence.product_label; DROP TABLE evidence.label_fact;
-- One row per label statement about a screened factor (latex, polysorbate 80, polysorbate 20, sorbitol), found by
-- code rules in switchagent/screener/label_facts.py. The quote is an exact substring of the stored label chunk.
-- Population-level label data only: no patient data is ever written here.

CREATE TABLE evidence.label_fact (
  fact_id       bigserial PRIMARY KEY,
  doc_id        bigint NOT NULL REFERENCES evidence.document (doc_id) ON DELETE CASCADE,
  chunk_id      bigint NOT NULL REFERENCES evidence.chunk (chunk_id) ON DELETE CASCADE,
  product_ref   text   NOT NULL,                -- 'BLA125057' / 'NDA020702' (evidence.document.product_ref)
  factor        text   NOT NULL CHECK (factor IN ('latex','polysorbate_80','polysorbate_20','sorbitol')),
  signal        text   NOT NULL CHECK (signal IN ('EXPLICIT_FREE','MENTIONED')),
  section       text   NOT NULL,
  quote         text   NOT NULL,
  rule_id       text   NOT NULL,                -- which pattern matched (audit)
  rules_version text   NOT NULL,
  extracted_at  timestamptz NOT NULL DEFAULT now(),
  UNIQUE (chunk_id, factor, signal, quote)
);
CREATE INDEX label_fact_product ON evidence.label_fact (product_ref, factor);

-- Which products have at least one label loaded (NOT_MENTIONED needs a label; no label means UNKNOWN).
CREATE VIEW evidence.product_label AS
  SELECT d.product_ref, count(*) AS labels, max(d.published_on) AS latest_label,
         array_agg(DISTINCT f.path || ':' || f.family_key) AS families
  FROM evidence.document d LEFT JOIN evidence.document_family f USING (doc_id)
  WHERE d.source = 'label' AND d.product_ref IS NOT NULL
  GROUP BY d.product_ref;
