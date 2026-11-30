"""Check that the pgvector embedding table is complete and healthy, and record the installed versions.

  .venv/bin/python scripts/evidence/verify_embeddings.py                 # the active model; writes reports/verify_embeddings_<tag>_<date>.txt
  .venv/bin/python scripts/evidence/verify_embeddings.py pubmedbert_768  # another model's table
"""
import platform
import ssl
import sys
from datetime import date
from importlib import metadata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from switchagent import db, embed  # noqa: E402

out = []


def p(line=''):
    print(line)
    out.append(str(line))


def one(sql, params=()):
    r = db.query(sql, params)
    return r[0] if r else {}


ENC = embed.encoder(sys.argv[1] if len(sys.argv) > 1 else None)
TAG = ENC.tag
T = f'evidence.chunk_embedding_{TAG}'
p(f'== Installation  ({date.today()})')
p(f'python {platform.python_version()} | {ssl.OPENSSL_VERSION} | {platform.platform()}')
for pkg in ('sentence-transformers', 'transformers', 'torch', 'psycopg', 'numpy', 'huggingface-hub'):
    try:
        p(f'  {pkg:<22} {metadata.version(pkg)}')
    except metadata.PackageNotFoundError:
        p(f'  {pkg:<22} NOT INSTALLED')
for repo in ('NeuML--pubmedbert-base-embeddings', 'ncbi--MedCPT-Article-Encoder', 'ncbi--MedCPT-Query-Encoder',
             'ncbi--MedCPT-Cross-Encoder'):
    cache = Path.home() / f'.cache/huggingface/hub/models--{repo}'
    size = sum(f.stat().st_size for f in cache.rglob('*') if f.is_file()) / 1e6 if cache.exists() else 0
    p(f'  model cache  {repo:<36} {"present, %.0f MB" % size if size else "MISSING"}')
from switchagent import hf  # noqa: E402
p(f'Hugging Face token (HF_TOKEN in .env): {hf.status()}')
p(f'checking table for: {TAG} ({ENC.model_name}), distance {ENC.distance}, active model: {embed.active_tag()}')

p('\n== Database')
p('pgvector extension      ' + str(one("SELECT extversion FROM pg_extension WHERE extname='vector'").get('extversion')))
p('migration 004 applied   ' + str('part smallint' in one(
    "SELECT pg_get_functiondef('evidence.create_embedding_table(text,text,text,int)'::regprocedure) AS d")['d']))
for r in db.query('SELECT tag, model_name, dims, is_active, created_at FROM evidence.embedding_model ORDER BY created_at'):
    p(f"registry: {r['tag']:<18} {r['model_name']:<36} dims={r['dims']} active={r['is_active']} created={r['created_at']:%Y-%m-%d %H:%M}")
tables = [r['table_name'] for r in db.query("SELECT table_name FROM information_schema.tables WHERE table_schema='evidence' "
                                             "AND table_name LIKE 'chunk_embedding_%' ORDER BY 1")]
p(f'embedding tables        {tables}')
cols = {r['column_name']: r['data_type'] for r in db.query(
    "SELECT column_name, format_type(atttypid, atttypmod) AS data_type FROM pg_attribute a "
    "JOIN information_schema.columns c ON c.column_name = a.attname "
    "WHERE a.attrelid = %s::regclass AND c.table_schema='evidence' AND c.table_name=%s AND a.attnum > 0",
    (T, T.split('.')[1]))}
p(f'columns                 {cols}')
pk = one("SELECT pg_get_constraintdef(oid) AS d FROM pg_constraint WHERE conrelid = %s::regclass AND contype='p'", (T,))
p(f'primary key             {pk.get("d")}')
for r in db.query("SELECT indexname, indexdef FROM pg_indexes WHERE schemaname='evidence' AND tablename=%s", (T.split('.')[1],)):
    p(f"index                   {r['indexname']}: {r['indexdef'].split(' USING ')[1]}")

p('\n== Coverage')
c = one('SELECT count(*) n FROM evidence.chunk')['n']
s = one(f'SELECT count(*) windows, count(DISTINCT chunk_id) chunks, max(part)+1 max_parts, '
        f'min(embedded_at) first, max(embedded_at) last FROM {T}')
missing = one(f'SELECT count(*) n FROM evidence.chunk c WHERE NOT EXISTS (SELECT 1 FROM {T} e WHERE e.chunk_id=c.chunk_id)')['n']
p(f"chunks in evidence.chunk {c} | chunks embedded {s['chunks']} | missing {missing}")
p(f"windows (rows)           {s['windows']} | most windows in one chunk {s['max_parts']}")
p(f"embedded_at              first {s['first']} | last {s['last']}")
for r in db.query(f'SELECT embedded_at::date d, count(*) n FROM {T} GROUP BY 1 ORDER BY 1'):
    p(f"   rows embedded on {r['d']}: {r['n']}")
for r in db.query(f'SELECT d.source, count(DISTINCT c.chunk_id) chunks, count(e.*) windows FROM evidence.chunk c '
                  f'JOIN evidence.document d USING (doc_id) LEFT JOIN {T} e USING (chunk_id) GROUP BY 1 ORDER BY 1'):
    p(f"   {r['source']:<15} chunks {r['chunks']:>5}  windows {r['windows']:>5}")
gaps = one(f'SELECT count(*) n FROM (SELECT chunk_id, max(part)+1 mx, count(*) ct FROM {T} GROUP BY 1) x WHERE mx <> ct')['n']
p(f'chunks with a gap in part numbers   {gaps}')

p('\n== Vector sanity')
v = one(f"SELECT min(vector_dims(embedding)) mind, max(vector_dims(embedding)) maxd, "
        f"min(vector_norm(embedding)) minn, max(vector_norm(embedding)) maxn FROM {T}")
p(f"dims {v['mind']}..{v['maxd']} (expect 768) | L2 norm {v['minn']:.4f}..{v['maxn']:.4f} "
  f"({'expect 1.0000' if ENC.distance == 'cosine' else 'raw vectors, any norm; expect no zeros'})")
dup = one(f'SELECT count(*) n FROM (SELECT embedding FROM {T} GROUP BY embedding HAVING count(*) > 1) x')['n']
p(f'identical vectors shared by >1 window   {dup}')
nor = db.query(f"SELECT c.chunk_id, count(e.*) parts FROM evidence.chunk c JOIN evidence.document d USING (doc_id) "
               f"LEFT JOIN {T} e USING (chunk_id) WHERE d.source='pubmed' AND d.external_id='28502609' GROUP BY 1")
p(f'NOR-SWITCH (PMID 28502609) chunks/windows   {[(r["chunk_id"], r["parts"]) for r in nor] or "NOT IN CORPUS"}')
if nor:   # re-embed one stored window and compare with the stored vector: proves the stored vectors came from this model
    r = one('SELECT text, context FROM evidence.chunk WHERE chunk_id=%s', (nor[0]['chunk_id'],))
    w = embed.windows_for(r['text'], r['context'], TAG)[0]
    sim = one(f"SELECT 1 - (embedding <=> %s::vector) s FROM {T} WHERE chunk_id=%s AND part=0",
              (embed.vec_literal(ENC.docs([w])[0]), nor[0]['chunk_id']))['s']
    p(f're-embed check: stored vs fresh vector cosine similarity {sim:.6f} (expect ~1.000000)')

fams = db.query('SELECT path, family_key, count(*) n FROM evidence.document_family GROUP BY 1,2 ORDER BY 3 DESC')
p('\n== Corpus families (wrong-drug test is only meaningful with more than one)')
for r in fams:
    p(f"   {r['path']}:{r['family_key']}  {r['n']} documents")

rep = Path(__file__).resolve().parents[2] / 'reports' / f'verify_embeddings_{TAG}_{date.today()}.txt'
rep.write_text('\n'.join(out) + '\n', encoding='utf-8')
print(f'\nSaved: {rep}')
