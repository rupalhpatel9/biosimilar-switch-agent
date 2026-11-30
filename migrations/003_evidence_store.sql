-- Evidence store: retrieved documents, quotable chunks, a keyword index, and per-model embedding tables (pgvector).
-- NOT YET APPLIED. Additive only: creates schema "evidence"; nothing in schema "fda" is touched.
-- Rollback:  DROP SCHEMA evidence CASCADE;
--
-- Design notes
--  * Postgres is the source of truth. chunk.text holds the exact source wording, so the Verifier can match quotes
--    against it. Embeddings are derived data and can be rebuilt from chunk.
--  * The embedding model is not chosen yet, and a vector index needs a fixed dimension. So embeddings live in one
--    table PER MODEL, created by evidence.create_embedding_table(). Comparing two providers = two tables over the
--    same chunks; switching providers = a new table plus a re-embed run. Nothing else changes.
--  * Keyword search uses the generated tsvector column on chunk. Semantic search uses the per-model table.
--    The merge of the two (reciprocal-rank fusion) and the rerank live in Python, where they are easy to test.
--  * Only public literature, trial and label text is stored. No patient information.

CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS evidence;

-- Cache for raw API responses (PubMed, ClinicalTrials.gov, openFDA, NADAC). RxNav keeps its own table in fda.
CREATE TABLE evidence.http_cache (
  cache_key  text PRIMARY KEY,              -- source + normalized request
  response   jsonb       NOT NULL,
  fetched_at timestamptz NOT NULL DEFAULT now()
);

-- One row per search we ran, so every reformulation after an empty result is on the record (the ReAct trace).
CREATE TABLE evidence.retrieval_run (
  run_id           bigserial PRIMARY KEY,
  session_id       text,
  source           text NOT NULL CHECK (source IN ('pubmed', 'clinicaltrials', 'label')),
  query_text       text NOT NULL,
  params           jsonb NOT NULL DEFAULT '{}',
  attempt          int  NOT NULL DEFAULT 1,
  reformulation_of bigint REFERENCES evidence.retrieval_run (run_id),
  n_results        int,
  note             text,
  started_at       timestamptz NOT NULL DEFAULT now()
);

-- One row per retrieved item: a PubMed article, a trial record, or a drug label.
CREATE TABLE evidence.document (
  doc_id       bigserial PRIMARY KEY,
  source       text NOT NULL CHECK (source IN ('pubmed', 'clinicaltrials', 'label')),
  external_id  text NOT NULL,               -- PMID, NCT number, or label set_id
  url          text NOT NULL,               -- resolvable citation link
  title        text,
  published_on date,
  product_ref  text,                        -- labels: 'BLA125057' / 'NDA020702', links to fda.pb_product / fda.ob_product
  metadata     jsonb NOT NULL DEFAULT '{}', -- journal, publication types, trial phase/status, manufacturer, ...
  raw          jsonb,                       -- original API payload, kept for audit
  body_sha256  text NOT NULL,               -- hash of the source text; a change means re-chunk and re-embed
  retrieved_at timestamptz NOT NULL DEFAULT now(),
  run_id       bigint REFERENCES evidence.retrieval_run (run_id),
  UNIQUE (source, external_id)
);
CREATE INDEX document_product_ref ON evidence.document (product_ref) WHERE product_ref IS NOT NULL;

-- Which drug family a document is about (same keys as fda.drug_names). Many-to-many: a review can cover several.
CREATE TABLE evidence.document_family (
  doc_id     bigint NOT NULL REFERENCES evidence.document (doc_id) ON DELETE CASCADE,
  path       text   NOT NULL CHECK (path IN ('biologic', 'small_molecule')),
  family_key text   NOT NULL,
  PRIMARY KEY (doc_id, path, family_key)
);
CREATE INDEX document_family_lookup ON evidence.document_family (path, family_key);

-- Retrievable passages. Abstracts stay whole (one chunk); labels split by section heading; trials by structured field.
CREATE TABLE evidence.chunk (
  chunk_id       bigserial PRIMARY KEY,
  doc_id         bigint NOT NULL REFERENCES evidence.document (doc_id) ON DELETE CASCADE,
  chunk_index    int    NOT NULL,
  section        text   NOT NULL,           -- 'abstract', 'indications_and_usage', 'how_supplied', 'outcomes', ...
  context        text,                      -- short header added when embedding (title, journal, year); NOT quotable text
  text           text   NOT NULL,           -- exact source wording; the Verifier matches quotes against this
  text_sha256    text   NOT NULL,
  token_estimate int,
  fts            tsvector GENERATED ALWAYS AS
                   (to_tsvector('english', coalesce(context, '') || ' ' || text)) STORED,
  UNIQUE (doc_id, chunk_index)
);
CREATE INDEX chunk_fts ON evidence.chunk USING gin (fts);
CREATE INDEX chunk_doc ON evidence.chunk (doc_id);

-- Registry of embedding models that have a table. Exactly the models we have tried or use.
CREATE TABLE evidence.embedding_model (
  tag        text PRIMARY KEY CHECK (tag ~ '^[a-z][a-z0-9_]{2,40}$'),   -- e.g. 'voyage_large_1024'
  provider   text NOT NULL,
  model_name text NOT NULL,
  dims       int  NOT NULL CHECK (dims BETWEEN 8 AND 4000),
  distance   text NOT NULL DEFAULT 'cosine',
  is_active  boolean NOT NULL DEFAULT false,                               -- the model production search uses
  created_at timestamptz NOT NULL DEFAULT now(),
  notes      text
);
CREATE UNIQUE INDEX embedding_model_one_active ON evidence.embedding_model (is_active) WHERE is_active;

-- Creates evidence.chunk_embedding_<tag> with a cosine HNSW index and registers the model.
-- pgvector indexes `vector` up to 2000 dimensions; above that the table uses `halfvec` (indexable to 4000).
-- Example:  SELECT evidence.create_embedding_table('voyage_large_1024', 'voyage', 'voyage-3-large', 1024);
CREATE OR REPLACE FUNCTION evidence.create_embedding_table(p_tag text, p_provider text, p_model text, p_dims int)
RETURNS text LANGUAGE plpgsql AS $$
DECLARE
  tbl      text := 'chunk_embedding_' || p_tag;
  coltype  text := CASE WHEN p_dims > 2000 THEN format('halfvec(%s)', p_dims) ELSE format('vector(%s)', p_dims) END;
  opclass  text := CASE WHEN p_dims > 2000 THEN 'halfvec_cosine_ops' ELSE 'vector_cosine_ops' END;
BEGIN
  INSERT INTO evidence.embedding_model (tag, provider, model_name, dims) VALUES (p_tag, p_provider, p_model, p_dims);
  EXECUTE format(
    'CREATE TABLE evidence.%I (chunk_id bigint PRIMARY KEY REFERENCES evidence.chunk (chunk_id) ON DELETE CASCADE, '
    'embedding %s NOT NULL, embedded_at timestamptz NOT NULL DEFAULT now())', tbl, coltype);
  EXECUTE format('CREATE INDEX %I ON evidence.%I USING hnsw (embedding %s)', tbl || '_hnsw', tbl, opclass);
  RETURN tbl;
END $$;

-- Convenience view for search results: a chunk with its document and families.
CREATE VIEW evidence.chunk_search AS
SELECT c.chunk_id, c.doc_id, c.section, c.text, c.context, c.fts,
       d.source, d.external_id, d.url, d.title, d.published_on, d.product_ref, d.metadata,
       (SELECT array_agg(f.path || ':' || f.family_key) FROM evidence.document_family f WHERE f.doc_id = d.doc_id) AS families
FROM evidence.chunk c JOIN evidence.document d USING (doc_id);
