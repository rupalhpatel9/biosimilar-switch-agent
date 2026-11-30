"""Phase 8.1 real-data inputs for the claim pack ($0, evidence store only)."""
from ..extract.design import resolve_design

MAX_STORED = 400


def stored_studies(family: str, study_ids: list = None) -> dict:
    """study_ids None: every stored study of the family (small molecules: every switching study is about "the
    generic"). Earlier extractions and verifications of these studies, made with the pipeline's own schema, prompt, backend
    and model (the same rows the pipeline would reuse), as {study_id: detail} in the claim pack's study format.
    Studies never extracted, or extracted but not verified, are left out."""
    from .. import db, rerank
    from ..extract import schema as S
    from ..extract.backends import get_backend
    from ..extract.extractor import PROMPT_VERSION as EXTRACT_PROMPT
    from ..verify.judge import PROMPT_VERSION as VERIFY_PROMPT, get_verifier_backend
    pmids = None if study_ids is None else sorted({str(s).replace('PMID:', '') for s in study_ids})[:MAX_STORED]
    if pmids == []:
        return {}
    eb, vb = get_backend(), get_verifier_backend()
    rows = db.query(
        "SELECT DISTINCT ON (e.doc_id) e.extraction_id, e.doc_id, e.fields, d.external_id, d.source, d.title, d.url, "
        "d.published_on, d.metadata FROM evidence.extraction e JOIN evidence.document d USING (doc_id) "
        "WHERE d.source = 'pubmed' AND (%s::text[] IS NULL OR d.external_id = ANY(%s)) "
        "AND e.schema_version = %s AND e.prompt_version = %s "
        "AND e.backend = %s AND e.model = %s AND EXISTS (SELECT 1 FROM evidence.document_family f "
        "WHERE f.doc_id = e.doc_id AND f.family_key = %s) ORDER BY e.doc_id, e.created_at DESC",
        (pmids, pmids, S.SCHEMA_VERSION, EXTRACT_PROMPT, eb.name, eb.model, family))
    if not rows:
        return {}
    ver = {}
    for v in db.query("SELECT DISTINCT ON (extraction_id, field) extraction_id, field, status, reason "
                      "FROM evidence.verification WHERE extraction_id = ANY(%s) AND prompt_version = %s "
                      "AND backend = %s AND model = %s ORDER BY extraction_id, field, created_at DESC",
                      ([r['extraction_id'] for r in rows], VERIFY_PROMPT, vb.name, vb.model)):
        ver.setdefault(v['extraction_id'], {})[v['field']] = v
    out = {}
    for r in rows:
        vs = ver.get(r['extraction_id'])
        if not vs:
            continue
        fields = {}
        for f, fv in (r['fields'] or {}).items():
            val = fv.get('value') if isinstance(fv, dict) else fv
            if val in (None, 'not reported'):
                continue
            v = vs.get(f) or {}
            fields[f] = {'value': val, 'quote': fv.get('quote') if isinstance(fv, dict) else None,
                         'status': v.get('status'), 'reason': v.get('reason')}
        tag = rerank.design({'source': r['source'], 'metadata': r['metadata']})
        dv = vs.get('design') or {}
        des = resolve_design((fields.get('design') or {}).get('value'), dv.get('status'), tag, dv.get('reason'))
        out[f"PMID:{r['external_id']}"] = {'study_id': f"PMID:{r['external_id']}", 'title': r['title'],
                                           'url': r['url'], 'published_on': str(r['published_on'] or '')[:10] or None,
                                           'origin': 'stored', 'fields': fields, 'design': des}
    return out


def product_study_ids(products: dict) -> list:
    """Every study naming a product (D1). All are looked up: only those already extracted and verified come back,
    and a cap per product would drop older key trials (the 8.1 check lost NOR-SWITCH behind newer SC CT-P13 RCTs)."""
    ids = []
    for v in (products or {}).values():
        ids += [h['study_id'] for h in (v.get('studies') or [])]
    return sorted(set(ids))
