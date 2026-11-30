"""Indications (diseases) for the soft indication filter (build guide section 6; approved soft, 2026-11-18).

- detect(text): indications named in a question. Abbreviations (RA, AS, CD, UC, IBD, T2DM ...) count here, matched
  case-sensitively, because questions are short and typed by pharmacists.
- tag_document(...): indications a document is about, from full disease names only (abbreviations in long text are
  too ambiguous: "AS", "CD" ...). Sources: title + abstract (PubMed), the conditions list + text (trials), and only
  the indications section of a label.
- related(q, d): same indication, or one is a parent of the other (IBD covers Crohn's and UC; diabetes covers type 1
  and type 2; inflammatory arthritis covers RA, axSpA and PsA).

The filter is SOFT: matching documents get a small ranking bonus; nothing is ever removed. Untagged documents and
multi-disease studies (NOR-SWITCH is tagged with all of its six diseases) are never penalized.
"""
import re

from . import db

# key: (label, parent or None, full-name patterns (case-insensitive), abbreviation patterns (case-sensitive))
LEXICON = {
    'ra':      ('rheumatoid arthritis', 'infl_arthritis', [r'rheumatoid arthritis'], [r'RA']),
    'axspa':   ('ankylosing spondylitis / axial spondyloarthritis', 'infl_arthritis',
                [r'ankylosing spondylitis', r'axial spondyloarthritis', r'spondyloarthritis', r'spondylarthritis',
                 r'spondyloarthropath\w*'], [r'AS', r'axSpA', r'SpA']),
    'psa':     ('psoriatic arthritis', 'infl_arthritis', [r'psoriatic arthritis'], [r'PsA']),
    'pso':     ('plaque psoriasis', None, [r'(?<!psoriatic )psoriasis'], [r'PsO']),
    'cd':      ("Crohn's disease", 'ibd', [r"crohn'?s?(?:'s)? disease", r'\bcrohn\b'], [r'CD']),
    'uc':      ('ulcerative colitis', 'ibd', [r'ulcerative colitis'], [r'UC']),
    'ibd':     ('inflammatory bowel disease', None, [r'inflammatory bowel diseases?'], [r'IBD']),
    'infl_arthritis': ('inflammatory arthritis', None,
                       [r'inflammatory arthritis', r'inflammatory rheumatic diseases?', r'rheumatic diseases?'], []),
    't1d':     ('type 1 diabetes', 'diabetes', [r'type 1 diabetes', r'type i diabetes'], [r'T1DM?']),
    't2d':     ('type 2 diabetes', 'diabetes', [r'type 2 diabetes', r'type ii diabetes'], [r'T2DM?']),
    'diabetes': ('diabetes mellitus', None, [r'diabetes mellitus', r'diabetes'], [r'DM']),
    # added 2026-11-19 with adalimumab (Phase 5.7): its other label indications
    'hs':      ('hidradenitis suppurativa', None, [r'hidradenitis suppurativa'], [r'HS']),
    'uveitis': ('uveitis', None, [r'(?:pan)?uveitis'], []),
    'jia':     ('juvenile idiopathic arthritis', 'infl_arthritis', [r'juvenile idiopathic arthritis'], [r'JIA']),
    'lipids':  ('hypercholesterolemia / dyslipidemia', None,
                [r'hypercholesterol(?:a)?emia', r'hyperlipid(?:a)?emia', r'dyslipid(?:a)?emia',
                 r'ldl[- ]cholesterol', r'low-density lipoprotein cholesterol'], [r'LDL-C']),
}
LABEL = {k: v[0] for k, v in LEXICON.items()}
PARENT = {k: v[1] for k, v in LEXICON.items()}
_FULL = {k: re.compile(r'(?<![a-z])(?:' + '|'.join(v[2]) + r')(?![a-z])', re.I) for k, v in LEXICON.items()}
_ABBR = {k: re.compile(r'(?<![A-Za-z0-9])(?:' + '|'.join(v[3]) + r')(?![A-Za-z0-9])') for k, v in LEXICON.items() if v[3]}


def _children(k):
    return {c for c, p in PARENT.items() if p == k}


def _drop_implied_parents(found: set) -> set:
    """'diabetes' found only because 'type 2 diabetes' is there: keep the specific one."""
    return {k for k in found if not (_children(k) & found)}


def detect(text: str) -> list:
    """Indication keys named in a question (full names or abbreviations)."""
    t = text or ''
    found = {k for k, rx in _FULL.items() if rx.search(t)}
    letters = [c for c in t if c.isalpha()]
    if not letters or sum(c.isupper() for c in letters) / len(letters) < 0.6:   # all-caps text: "AS SUCH" is not AS
        found |= {k for k, rx in _ABBR.items() if rx.search(t)}
    return sorted(_drop_implied_parents(found))


def from_text(text: str) -> set:
    """Indication keys from full disease names in long text (no abbreviations)."""
    t = text or ''
    return _drop_implied_parents({k for k, rx in _FULL.items() if rx.search(t)})


def related(q: str, d: str) -> bool:
    return q == d or PARENT.get(q) == d or PARENT.get(d) == q


def matches(question_inds: list, doc_inds) -> bool:
    return any(related(q, d) for q in question_inds for d in (doc_inds or []))


# ------------------------------------------------------------------ document tagging
def tag_document(source: str, title: str, texts: list, metadata: dict = None) -> dict:
    """{indication: tag source} for one document."""
    tags = {}
    if source == 'label':
        body = ' '.join(t for s, t in texts if s == 'indications_and_usage')
        for k in from_text(body):
            tags[k] = 'label_indications'
        return tags
    if source == 'clinicaltrials':
        for k in from_text(' ; '.join((metadata or {}).get('conditions') or [])):
            tags[k] = 'trial_conditions'
    for k in from_text(title or ''):
        tags.setdefault(k, 'title')
    for k in from_text(' '.join(t for _, t in texts)):
        tags.setdefault(k, 'text')
    return tags


def tag_missing(log=print, retag: bool = False) -> dict:
    """Tag every document that has no indication rows yet (or all, with retag). Safe to re-run."""
    where = '' if retag else ('WHERE NOT EXISTS (SELECT 1 FROM evidence.document_indication i WHERE i.doc_id = d.doc_id) '
                              'AND NOT EXISTS (SELECT 1 FROM evidence.document_indication_checked k WHERE k.doc_id = d.doc_id)')
    docs = db.query(f'SELECT d.doc_id, d.source, d.title, d.metadata FROM evidence.document d {where} ORDER BY d.doc_id')
    if not docs:
        log('  indication tags: nothing to tag')
        return {'documents': 0, 'tagged': 0, 'tags': 0}
    chunks = {}
    for r in db.query('SELECT doc_id, section, text FROM evidence.chunk WHERE doc_id = ANY(%s) ORDER BY doc_id, chunk_index',
                      ([d['doc_id'] for d in docs],)):
        chunks.setdefault(r['doc_id'], []).append((r['section'], r['text']))
    rows, tagged = [], 0
    for d in docs:
        t = tag_document(d['source'], d['title'], chunks.get(d['doc_id'], []), d['metadata'])
        tagged += bool(t)
        rows += [(d['doc_id'], k, src) for k, src in t.items()]

    def tx(conn):
        with conn.cursor() as cur:
            if retag:
                cur.execute('DELETE FROM evidence.document_indication WHERE doc_id = ANY(%s)', ([d['doc_id'] for d in docs],))
            cur.executemany('INSERT INTO evidence.document_indication (doc_id, indication, source) VALUES (%s, %s, %s) '
                            'ON CONFLICT DO NOTHING', rows)
            cur.executemany('INSERT INTO evidence.document_indication_checked (doc_id) VALUES (%s) ON CONFLICT DO NOTHING',
                            [(d['doc_id'],) for d in docs])
    db.run_in_tx(tx)
    log(f'  indication tags: {len(docs)} documents checked, {tagged} tagged, {len(rows)} tags')
    return {'documents': len(docs), 'tagged': tagged, 'tags': len(rows)}


def vocabulary() -> list:
    """The master list for the UI dropdown: every indication the system can detect and tag."""
    return [{'key': k, 'label': v[0], 'parent': v[1]} for k, v in LEXICON.items()]


def for_family(family: str) -> dict:
    """Indications relevant to one drug family, from the evidence store (needs migration 005):
    approved = tagged from the indications section of the family's FDA labels; studied = other tags on its documents."""
    rows = db.query('SELECT i.indication, i.source, count(DISTINCT i.doc_id) AS n FROM evidence.document_indication i '
                    'JOIN evidence.document_family f USING (doc_id) WHERE f.family_key = %s GROUP BY 1, 2', (family,))
    docs = {}
    approved = set()
    for r in rows:
        docs[r['indication']] = docs.get(r['indication'], 0) + r['n']
        if r['source'] == 'label_indications':
            approved.add(r['indication'])
    item = lambda k: {'key': k, 'label': LABEL.get(k, k), 'documents': docs.get(k, 0)}  # noqa: E731
    return {'family': family,
            'approved': sorted((item(k) for k in approved if k in LABEL), key=lambda x: -x['documents']),
            'studied': sorted((item(k) for k in docs if k not in approved and k in LABEL), key=lambda x: -x['documents'])}


def parse_keys(text: str) -> list:
    """'cd, uc' -> ['cd', 'uc']; unknown keys are dropped."""
    return sorted({k.strip() for k in (text or '').split(',') if k.strip() in LEXICON})


def conflicts(selected: list, detected: list) -> bool:
    """True when the question names indications and none of them is related to any selected one."""
    return bool(selected and detected and not any(related(s, d) for s in selected for d in detected))
