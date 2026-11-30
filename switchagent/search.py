"""Hybrid evidence search: semantic (pgvector) + keyword (Postgres full-text), merged by reciprocal-rank fusion.

search(query, family='infliximab', mode='hybrid' | 'semantic' | 'keyword' | 'rerank') returns chunks with their
document metadata and each method's rank. mode='rerank' is the full pipeline from the build guide: hybrid top 50
(one chunk per document) -> MedCPT cross-encoder -> top k.
"""
import re

from . import db, embed

RRF_K = 60
RERANK_POOL = 50      # hybrid candidates (one per document) handed to the cross-encoder.
                      # Guide said 20; raised to 50 on 2026-11-17 after the acceptance test (v3): NOR-SWITCH sat at
                      # hybrid rank 30 on one targeted question, outside a 20-candidate pool. Costs ~4 s per question.


def _table(tag: str) -> str:
    tag = tag or embed.active_tag()
    if not re.fullmatch(r'[a-z][a-z0-9_]{2,40}', tag):
        raise ValueError('bad embedding tag')
    return f'evidence.chunk_embedding_{tag}'


_ind_table = {'ok': None}


def _has_indications() -> bool:
    """True once migration 005 is applied (checked once per process)."""
    if _ind_table['ok'] is None:
        _ind_table['ok'] = bool(db.query("SELECT to_regclass('evidence.document_indication') IS NOT NULL AS ok")[0]['ok'])
    return _ind_table['ok']


def _family_clause(family):
    """family: None, one family key, or a list of keys."""
    if not family:
        return '', []
    fams = [family] if isinstance(family, str) else list(family)
    return (' AND EXISTS (SELECT 1 FROM evidence.document_family f WHERE f.doc_id = c.doc_id AND f.family_key = ANY(%s))',
            [fams])


def semantic(query: str, family: str = None, k: int = 50, tag: str = None) -> list:
    """[(chunk_id, similarity)] best first; a chunk scores by its best window.
    Cosine models: similarity = 1 - cosine distance. Inner-product models (MedCPT): similarity = dot product."""
    enc = embed.encoder(tag)
    tag = enc.tag
    fam, fp = _family_clause(family)
    qv = embed.vec_literal(enc.query(query))
    op = '<#>' if enc.distance == 'inner_product' else '<=>'     # <#> is the NEGATIVE inner product
    rows = db.query(f'SELECT e.chunk_id, min(e.embedding {op} %s::vector) AS dist FROM {_table(tag)} e '
                    f'JOIN evidence.chunk c USING (chunk_id) WHERE true{fam} GROUP BY e.chunk_id ORDER BY dist LIMIT %s',
                    [qv] + fp + [k])
    if enc.distance == 'inner_product':
        return [(r['chunk_id'], -r['dist']) for r in rows]
    return [(r['chunk_id'], 1 - r['dist']) for r in rows]


def keyword(query: str, family: str = None, k: int = 50) -> list:
    """[(chunk_id, rank score)] best first. Words are OR-ed so a long natural-language question still matches."""
    words = re.findall(r'[A-Za-z0-9][A-Za-z0-9\-]*', query)
    if not words:
        return []
    q = ' or '.join(words)
    fam, fp = _family_clause(family)
    rows = db.query("SELECT c.chunk_id, ts_rank_cd(c.fts, websearch_to_tsquery('english', %s)) AS rk "
                    f"FROM evidence.chunk c WHERE c.fts @@ websearch_to_tsquery('english', %s){fam} "
                    'ORDER BY rk DESC LIMIT %s', [q, q] + fp + [k])
    return [(r['chunk_id'], r['rk']) for r in rows]


def _fuse(*ranked_lists) -> dict:
    score = {}
    for lst in ranked_lists:
        for rank, (cid, _) in enumerate(lst, 1):
            score[cid] = score.get(cid, 0.0) + 1.0 / (RRF_K + rank)
    return score


def search(query: str, family: str = None, mode: str = 'hybrid', k: int = 10, pool: int = 50, tag: str = None,
           per_doc: bool = False, rerank_pool: int = None, design_weight: bool = False,
           indication_weight: bool = False, question_indications: list = None) -> list:
    """Top-k chunks. per_doc=True keeps only the best chunk of each document (so one label cannot fill the list)."""
    if mode == 'rerank':
        from . import rerank
        n = rerank_pool or RERANK_POOL
        pool_rows = search(query, family, 'hybrid', k=n, pool=max(pool, n), tag=tag, per_doc=True)
        from . import indications
        # indications picked by the user win; otherwise detect them in the question (if the indication weight is on)
        q_inds = question_indications or (indications.detect(query) if indication_weight else None)
        return rerank.rerank(query, pool_rows, k, design_weight=design_weight, question_indications=q_inds)
    sem = semantic(query, family, pool, tag) if mode in ('hybrid', 'semantic') else []
    kw = keyword(query, family, pool) if mode in ('hybrid', 'keyword') else []
    sem_rank = {cid: i for i, (cid, _) in enumerate(sem, 1)}
    sem_sim = dict(sem)
    kw_rank = {cid: i for i, (cid, _) in enumerate(kw, 1)}
    if mode == 'semantic':
        order = [cid for cid, _ in sem]
    elif mode == 'keyword':
        order = [cid for cid, _ in kw]
    else:
        fused = _fuse(sem, kw)
        order = sorted(fused, key=lambda c: -fused[c])
    cand = order if per_doc else order[:k]
    if not cand:
        return []
    info = {r['chunk_id']: r for r in db.query(
        'SELECT chunk_id, doc_id, source, external_id, title, section, url, published_on, text, families, metadata'
        + (', (SELECT array_agg(i.indication ORDER BY i.indication) FROM evidence.document_indication i '
           'WHERE i.doc_id = s.doc_id) AS indications' if _has_indications() else '')
        + ' FROM evidence.chunk_search s WHERE chunk_id = ANY(%s)', (cand,))}
    if per_doc:
        seen, order = set(), []
        for c in cand:
            if info[c]['doc_id'] not in seen:
                seen.add(info[c]['doc_id'])
                order.append(c)
            if len(order) == k:
                break
    else:
        order = cand
    return [dict(info[c], rank=i, sem_rank=sem_rank.get(c), kw_rank=kw_rank.get(c),
                 sem_sim=round(float(sem_sim[c]), 4) if c in sem_sim else None) for i, c in enumerate(order, 1)]
