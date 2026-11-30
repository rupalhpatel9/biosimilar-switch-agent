"""Evidence ingestion for one drug family: search -> fetch -> store documents -> chunk -> store chunks.

Uses the resolver to learn the family's names, then fills evidence.document / document_family / chunk.
Embeddings are a separate later step. Re-running is safe: an unchanged document keeps its chunks, a changed one
is re-chunked (which drops its embeddings so they get rebuilt).
"""
import json
import re

from . import chunker, db
from .resolver import resolve
from .sources import clinicaltrials, labels, pubmed
from .sources.http import sha256_text

PUBMED_TARGET = 30      # distinct abstracts before we stop reformulating
SWITCH_TERMS = 'switch*[tiab] OR interchangeab*[tiab] OR substitut*[tiab] OR transition*[tiab] OR "follow-on"[tiab]'
# Small molecules: the switch is brand -> generic (Hatch-Waxman), so the vocabulary differs from biosimilars.
GENERIC_TERMS = ('generic*[tiab] OR "brand-name"[tiab] OR "brand name"[tiab] OR bioequivalen*[tiab] OR '
                 'switch*[tiab] OR substitut*[tiab] OR interchangeab*[tiab]')


class IngestError(RuntimeError):
    """The family cannot be ingested as asked (unresolved name, unsupported path). Raised instead of exiting."""


# ------------------------------------------------------------------ names and queries
def family_names(res: dict) -> list:
    """Generic name plus brands and biosimilar/generic names for the family, deduplicated, brands first-class."""
    f = res['resolved']
    names = [f['canonical_generic']]
    for p in f['reference_products'] + f.get('alternatives', []):
        names += [p.get('brand'), p.get('generic_name')]
    seen, out = set(), []
    for n in names:
        k = (n or '').strip().lower()
        if k and k != 'n/a' and k not in seen:
            seen.add(k)
            out.append(n.strip())
    return out[:14]


TITLE_SWITCH = 'switch*[ti] OR interchangeab*[ti] OR substitut*[ti] OR transition*[ti] OR "non-medical"[ti]'
PRIMARY_STUDY = ('"clinical trial"[pt] OR "randomized controlled trial"[pt] OR "observational study"[pt] OR '
                 '"multicenter study"[pt] OR "comparative study"[pt] OR "cohort studies"[mh]')


def pubmed_queries(names: list, path: str = 'biologic') -> list:
    """Complementary queries, all run and merged: PubMed's relevance order buried the NOR-SWITCH trial at rank 216
    of 456 on the broad query alone, so we also ask for switching-in-the-title and for primary study types.
    Returns [(label, query, retmax)]. The last query is a fallback that only runs if the merge is still too small.
    """
    anyname = ' OR '.join(f'"{n}"[tiab]' for n in names)
    core = f'"{names[0]}"[tiab]'
    if path == 'small_molecule':
        base = f'({anyname}) AND ({GENERIC_TERMS})'
        return [
            ('rct', f'{base} AND "randomized controlled trial"[pt]', 150),
            ('observational', f'{base} AND ("observational study"[pt] OR "cohort studies"[mh])', 150),
            ('reviews', f'{base} AND ("systematic review"[pt] OR "meta-analysis"[pt])', 80),
            ('title', f'({anyname}) AND (generic*[ti] OR switch*[ti] OR substitut*[ti] OR bioequivalen*[ti])', 100),
            ('fallback', f'{core} AND (generic*[tiab] OR bioequivalen*[tiab])', 60),
        ]
    base = f'({anyname}) AND ({SWITCH_TERMS})'
    # Stratified by study design: each stratum is small enough to take whole, and the strata match how the dossier
    # weighs evidence. Measured for infliximab: the RCT stratum has 47 papers and ranks NOR-SWITCH 10th.
    return [
        ('rct', f'{base} AND "randomized controlled trial"[pt]', 200),
        ('trial_other', f'{base} AND "clinical trial"[pt] NOT "randomized controlled trial"[pt]', 200),
        ('observational', f'{base} AND ("observational study"[pt] OR "cohort studies"[mh])', 150),
        ('reviews', f'{base} AND ("systematic review"[pt] OR "meta-analysis"[pt])', 100),
        ('title', f'({anyname}) AND ({TITLE_SWITCH})', 100),
        ('broad', f'{base} AND (biosimilar*[tiab] OR originator[tiab] OR "reference product"[tiab])', 60),
        ('fallback', f'{core} AND biosimilar*[tiab] AND (efficacy[tiab] OR safety[tiab] OR immunogenicity[tiab])', 60),
    ]


def trial_query(names: list, path: str = 'biologic') -> str:
    if path == 'small_molecule':
        return '(' + ' OR '.join(names[:8]) + ') AND (generic OR bioequivalence OR switch OR switching OR substitution)'
    return '(' + ' OR '.join(names[:8]) + ') AND (switch OR switching OR interchangeability OR transition OR biosimilar)'


# ------------------------------------------------------------------ persistence
def _log_run(source, query, attempt, prev, n, params=None, note=None):
    return db.query(
        'INSERT INTO evidence.retrieval_run (source, query_text, attempt, reformulation_of, n_results, params, note) '
        'VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s) RETURNING run_id',
        (source, query, attempt, prev, n, json.dumps(params or {}), note))[0]['run_id']


def _store(source, external_id, url, title, published_on, product_ref, metadata, raw, body_text, chunks, path, family, run_id):
    """Upsert one document and its chunks atomically. Returns 'new' | 'updated' | 'unchanged'."""
    body_sha = sha256_text(body_text)

    def tx(conn):
        row = conn.execute('SELECT doc_id, body_sha256, (SELECT count(*) FROM evidence.chunk c WHERE c.doc_id = d.doc_id) AS n '
                           'FROM evidence.document d WHERE source = %s AND external_id = %s', (source, external_id)).fetchone()
        if row and row['body_sha256'] == body_sha and row['n'] > 0:
            conn.execute('INSERT INTO evidence.document_family VALUES (%s, %s, %s) ON CONFLICT DO NOTHING',
                         (row['doc_id'], path, family))
            return 'unchanged'
        if row:
            doc_id, status = row['doc_id'], 'updated'
            conn.execute('UPDATE evidence.document SET url=%s, title=%s, published_on=%s, product_ref=%s, metadata=%s::jsonb, '
                         'raw=%s::jsonb, body_sha256=%s, retrieved_at=now(), run_id=%s WHERE doc_id=%s',
                         (url, title, published_on, product_ref, json.dumps(metadata), json.dumps(raw, default=str),
                          body_sha, run_id, doc_id))
            conn.execute('DELETE FROM evidence.chunk WHERE doc_id = %s', (doc_id,))   # cascades to embeddings
        else:
            status = 'new'
            doc_id = conn.execute(
                'INSERT INTO evidence.document (source, external_id, url, title, published_on, product_ref, metadata, raw, '
                'body_sha256, run_id) VALUES (%s,%s,%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s) RETURNING doc_id',
                (source, external_id, url, title, published_on, product_ref, json.dumps(metadata),
                 json.dumps(raw, default=str), body_sha, run_id)).fetchone()['doc_id']
        conn.execute('INSERT INTO evidence.document_family VALUES (%s, %s, %s) ON CONFLICT DO NOTHING', (doc_id, path, family))
        for i, c in enumerate(chunks):
            conn.execute('INSERT INTO evidence.chunk (doc_id, chunk_index, section, context, text, text_sha256, token_estimate) '
                         'VALUES (%s,%s,%s,%s,%s,%s,%s)',
                         (doc_id, i, c['section'], c['context'], c['text'], c['text_sha256'], c['token_estimate']))
        return status

    return db.run_in_tx(tx)


# ------------------------------------------------------------------ per-source ingestion
def ingest_pubmed(names, path, family, log, target=PUBMED_TARGET, retmax=60) -> dict:
    stats = {'new': 0, 'updated': 0, 'unchanged': 0, 'no_abstract': 0, 'attempts': 0}
    seen, prev = [], None
    for attempt, (label, q, qmax) in enumerate(pubmed_queries(names, path), 1):
        if label == 'fallback' and len(seen) >= target:
            break                                   # the fallback only runs when the merged set is still too small
        pmids = pubmed.search(q, qmax)
        new_ids = [p for p in pmids if p not in seen]
        run_id = _log_run('pubmed', q, attempt, prev, len(pmids), {'retmax': qmax, 'label': label},
                          None if pmids else 'empty result; reformulating')
        log(f'  PubMed {label}: {len(pmids)} results ({len(new_ids)} new)')
        stats['attempts'] = attempt
        seen += new_ids
        _store_articles(pubmed.fetch_articles(new_ids), path, family, run_id, stats)
        prev = run_id
    return stats


def _store_articles(articles, path, family, run_id, stats):
    for a in articles:
        chunks = chunker.chunk_pubmed(a)
        if not chunks:
            stats['no_abstract'] += 1
            continue
        meta = {'journal': a['journal'], 'publication_types': a['publication_types'], 'doi': a['doi'],
                'date_precision': a['date_precision']}
        stats[_store('pubmed', a['pmid'], f"https://pubmed.ncbi.nlm.nih.gov/{a['pmid']}/", a['title'],
                     a['published_on'], None, meta, a, chunks[0]['text'], chunks, path, family, run_id)] += 1


def ingest_pmids(pmids: list, family_text: str, log=print) -> dict:
    """Add specific PubMed articles (e.g. a known study the queries missed) to a family. Logged as a retrieval run."""
    res = resolve(family_text, with_rxcui=False)
    if res['status'] not in ('EXACT', 'CONFIRMED'):
        raise IngestError(f"Cannot ingest: {family_text!r} resolved to {res['status']}. Resolve or confirm it first.")
    path, family = res['resolved']['path'], res['resolved']['canonical_generic']
    stats = {'new': 0, 'updated': 0, 'unchanged': 0, 'no_abstract': 0}
    run_id = _log_run('pubmed', 'PMID list: ' + ','.join(pmids), 1, None, len(pmids), {'pmids': pmids},
                      'known study added by PMID')
    _store_articles(pubmed.fetch_articles(list(pmids)), path, family, run_id, stats)
    log(f'  PubMed by PMID ({family}): {stats}')
    _tag_indications(log)
    return stats


def ingest_trials(names, path, family, log) -> dict:
    stats = {'new': 0, 'updated': 0, 'unchanged': 0}
    q = trial_query(names, path)
    studies = clinicaltrials.search(q)
    run_id = _log_run('clinicaltrials', q, 1, None, len(studies))
    log(f'  ClinicalTrials.gov: {len(studies)} studies')
    for t in studies:
        chunks = chunker.chunk_trial(t)
        if not t['nct_id'] or not chunks:
            continue
        meta = {k: t[k] for k in ('status', 'phases', 'enrollment', 'sponsor', 'conditions', 'interventions',
                                  'start_date', 'completion_date', 'study_type')}
        body = '\n'.join(c['text'] for c in chunks)
        stats[_store('clinicaltrials', t['nct_id'], f"https://clinicaltrials.gov/study/{t['nct_id']}", t['title'],
                     None, None, meta, t, body, chunks, path, family, run_id)] += 1
    return stats


def ingest_labels(res, path, family, log) -> dict:
    stats = {'new': 0, 'updated': 0, 'unchanged': 0, 'products_without_label': 0}
    f = res['resolved']
    products = f['reference_products'] + f.get('alternatives', [])
    if path == 'small_molecule':
        products = [p for p in products if p.get('active')] or products   # discontinued NDAs rarely have a live label
    for p in products:
        app = f"BLA{p['bla_number']}" if path == 'biologic' else f"NDA{p.get('nda_number', '')}"
        recs = labels.by_application(app)
        run_id = _log_run('label', app, 1, None, len(recs), {'brand': p.get('brand')})
        if not recs:
            stats['products_without_label'] += 1
            log(f"  label: no openFDA label found for {p.get('brand')} ({app})")
            continue
        for lab in recs:
            chunks = chunker.chunk_label(lab)
            if not chunks:
                continue
            meta = {k: lab[k] for k in ('brand', 'generic', 'manufacturer', 'version')} | {'sections': list(lab['sections'])}
            body = '\n'.join(c['text'] for c in chunks)
            stats[_store('label', lab['set_id'], f"https://dailymed.nlm.nih.gov/dailymed/lookup.cfm?setid={lab['set_id']}",
                         f"{lab['brand']} ({lab['generic']}) prescribing information", lab['effective'], app, meta,
                         {k: v for k, v in lab.items() if k != 'sections'}, body, chunks, path, family, run_id)] += 1
        log(f"  label: {p.get('brand')} ({app}): {len(recs)} label(s)")
    return stats


def ingest_family(text: str, log=print, pubmed_target=PUBMED_TARGET) -> dict:
    res = resolve(text, with_rxcui=False)
    if res['status'] not in ('EXACT', 'CONFIRMED'):
        raise IngestError(f"Cannot ingest: {text!r} resolved to {res['status']}. Resolve or confirm it first.")
    path, family = res['resolved']['path'], res['resolved']['canonical_generic']
    names = family_names(res)
    log(f"Ingesting {family} ({path}); names: {', '.join(names)}")
    return {'family': family,
            'pubmed': ingest_pubmed(names, path, family, log, target=pubmed_target),
            'path': path, 'clinicaltrials': ingest_trials(names, path, family, log),
            'labels': ingest_labels(res, path, family, log),
            'indications': _tag_indications(log)}


def _tag_indications(log):
    """Tag new documents with indications (soft indication filter); skipped until migration 005 is applied."""
    from . import indications, search
    if not search._has_indications():
        log('  indication tags: skipped (apply migrations/005_indications.sql)')
        return None
    return indications.tag_missing(log)
