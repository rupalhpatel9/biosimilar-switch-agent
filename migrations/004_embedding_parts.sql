-- Embedding tables keyed by (chunk_id, part): a long chunk is embedded as several windows (the model reads at most
-- 512 tokens), the chunk stays whole in evidence.chunk, and search scores a chunk by its best window.
-- Replaces evidence.create_embedding_table from 003. No embedding table exists yet, so nothing is migrated.
-- Rollback: re-run the create_embedding_table definition from migrations/003_evidence_store.sql.

CREATE OR REPLACE FUNCTION evidence.create_embedding_table(p_tag text, p_provider text, p_model text, p_dims int)
RETURNS text LANGUAGE plpgsql AS $$
DECLARE
  tbl      text := 'chunk_embedding_' || p_tag;
  coltype  text := CASE WHEN p_dims > 2000 THEN format('halfvec(%s)', p_dims) ELSE format('vector(%s)', p_dims) END;
  opclass  text := CASE WHEN p_dims > 2000 THEN 'halfvec_cosine_ops' ELSE 'vector_cosine_ops' END;
BEGIN
  INSERT INTO evidence.embedding_model (tag, provider, model_name, dims) VALUES (p_tag, p_provider, p_model, p_dims);
  EXECUTE format(
    'CREATE TABLE evidence.%I (chunk_id bigint NOT NULL REFERENCES evidence.chunk (chunk_id) ON DELETE CASCADE, '
    'part smallint NOT NULL, embedding %s NOT NULL, embedded_at timestamptz NOT NULL DEFAULT now(), '
    'PRIMARY KEY (chunk_id, part))', tbl, coltype);
  EXECUTE format('CREATE INDEX %I ON evidence.%I USING hnsw (embedding %s)', tbl || '_hnsw', tbl, opclass);
  RETURN tbl;
END $$;
