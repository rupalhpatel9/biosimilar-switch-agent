"""D1 (Phase 8.0): product-code synonyms for evidence about one product.

Abstracts usually name a biosimilar by its development code (SB2, CT-P13, ABP 501) or its EU brand, not its US brand,
so a brand-only search misses product-specific studies. This hand table maps each US brand to those other names; the
FDA proper name with its suffix (infliximab-abda) comes from the resolver data, not from here.

Codes and EU names were written from published literature and FDA/EMA naming (2026-11-20) for the demo families; a
wrong or missing entry can only make a product look less studied (a LOW_RELEVANCE flag), never add a wrong study,
because a study is credited to a product only when its own text names the product. Extend by hand when a family is
added.
"""
import re

SYNONYMS = {
    # infliximab
    'Inflectra': {'codes': ['CT-P13'], 'other_names': ['Remsima']},
    'Renflexis': {'codes': ['SB2'], 'other_names': ['Flixabi']},
    'Avsola': {'codes': ['ABP 710'], 'other_names': []},
    'Ixifi': {'codes': ['PF-06438179'], 'other_names': ['Zessly']},
    # adalimumab
    'Amjevita': {'codes': ['ABP 501'], 'other_names': ['Amgevita']},
    'Cyltezo': {'codes': ['BI 695501'], 'other_names': []},
    'Hyrimoz': {'codes': ['GP2017'], 'other_names': []},
    'Hadlima': {'codes': ['SB5'], 'other_names': ['Imraldi']},
    'Abrilada': {'codes': ['PF-06410293'], 'other_names': ['Amsparity']},
    'Hulio': {'codes': ['FKB327'], 'other_names': []},
    'Yusimry': {'codes': ['CHS-1420'], 'other_names': []},
    'Idacio': {'codes': ['MSB11022'], 'other_names': []},
    'Yuflyma': {'codes': ['CT-P17'], 'other_names': []},
    'Simlandi': {'codes': ['AVT02'], 'other_names': ['Hukyndra']},
    # insulin glargine
    'Semglee': {'codes': ['MYL-1501D'], 'other_names': []},
    # ustekinumab (D23, added 2026-11-21 after the Phase 12 held-out run; codes checked against FDA BMER reviews,
    # EMA EPARs and the manufacturers' approval announcements)
    'Wezlana': {'codes': ['ABP 654'], 'other_names': ['Wezenla']},
    'Selarsdi': {'codes': ['AVT04'], 'other_names': ['Uzpruvo']},
    'Pyzchiva': {'codes': ['SB17'], 'other_names': []},
    'Otulfi': {'codes': ['FYB202'], 'other_names': ['Fymskina']},
    'Imuldosa': {'codes': ['DMB-3115'], 'other_names': []},
    'Yesintek': {'codes': ['BMAB 1200'], 'other_names': []},
    'Steqeyma': {'codes': ['CT-P43'], 'other_names': []},
    'Starjemza': {'codes': ['BAT2206'], 'other_names': []},
    # tocilizumab (added 2026-11-21 BEFORE its evidence was loaded: the new held-out drug of the post-fix check)
    'Tofidence': {'codes': ['BAT1806', 'BIIB800'], 'other_names': []},
    'Tyenne': {'codes': ['MSB11456'], 'other_names': []},
    'Avtozma': {'codes': ['CT-P47'], 'other_names': []},
}

_BY_LOWER = {k.lower(): v for k, v in SYNONYMS.items()}
SUFFIX = re.compile(r'^[a-z]+(?:\s[a-z]+)?-[a-z]{4}$')


def missing(brands) -> list:
    """D23: brands with no entry in this table. Studies usually name a biosimilar by its development code, so a
    product listed here is shown as a gap in the dossier rather than silently getting no product-specific evidence."""
    return sorted({b for b in brands or [] if b and b.strip().lower() not in _BY_LOWER})


def names_for(brand: str, proper_name: str = None) -> list:
    """Every name that identifies one product in a study text: brand, codes, other brands, FDA proper name with its
    4-letter suffix (only when it has one: the reference product's plain name would match every study)."""
    entry = _BY_LOWER.get((brand or '').strip().lower()) or {}
    names = [brand] + entry.get('codes', []) + entry.get('other_names', [])
    if proper_name and SUFFIX.match(proper_name.strip().lower()):
        names.append(proper_name.strip().lower())
    out, seen = [], set()
    for n in names:
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    return out


def pattern(names: list) -> re.Pattern:
    """One case-insensitive pattern for a product's names. Spaces and hyphens inside a code are optional and
    interchangeable ('ABP 710', 'ABP-710', 'ABP710'); a name must not be part of a longer word or code
    ('SB2' does not match 'SB25', 'CT-P13' does not match 'CT-P131')."""
    parts = []
    for n in sorted(names, key=len, reverse=True):
        toks = [re.escape(t) for t in re.split(r'[\s\-]+', n.strip()) if t]
        parts.append(r'[\s\-]?'.join(toks))
    return re.compile(r'(?<![A-Za-z0-9])(?:' + '|'.join(parts) + r')(?![A-Za-z0-9])', re.IGNORECASE)


def mentions(text: str, names: list) -> list:
    """The names (as written in the text) that occur in text."""
    if not text or not names:
        return []
    return sorted({m.group(0) for m in pattern(names).finditer(text)})


def product_studies(docs: list, products: list) -> dict:
    """docs: [{'study_id', 'title', 'text', 'design', 'year'}] (PubMed abstracts of the family).
    products: [{'brand', 'proper_name'}]. Returns {brand: {'names', 'n_studies', 'studies': [{'study_id', 'design',
    'year', 'matched'}], 'flag'}}; flag 'LOW_RELEVANCE' when no abstract names the product."""
    out = {}
    for p in products:
        names = names_for(p['brand'], p.get('proper_name'))
        hits = []
        for d in docs:
            m = mentions(f"{d.get('title') or ''}\n{d.get('text') or ''}", names)
            if m:
                hits.append({'study_id': d['study_id'], 'design': d.get('design'), 'year': d.get('year'),
                             'matched': m})
        order = {'rct': 0, 'systematic': 1, 'trial': 2}
        hits.sort(key=lambda h: (order.get(h['design'], 3), -(int(h['year']) if str(h.get('year') or '').isdigit() else 0)))
        out[p['brand']] = {'names': names, 'n_studies': len(hits), 'studies': hits,
                           'flag': None if hits else 'LOW_RELEVANCE'}
    return out


def fetch_family_abstracts(family: str) -> list:
    """PubMed abstracts of one family from the evidence store (one row per document)."""
    from . import db, rerank
    rows = db.query('SELECT DISTINCT ON (s.doc_id) s.doc_id, s.source, s.external_id, s.title, s.text, s.published_on, '
                    's.metadata FROM evidence.chunk_search s WHERE s.source = %s AND EXISTS (SELECT 1 FROM '
                    'evidence.document_family f WHERE f.doc_id = s.doc_id AND f.family_key = %s) '
                    'ORDER BY s.doc_id, s.chunk_id', ('pubmed', family))
    return [{'study_id': f"PMID:{r['external_id']}", 'title': r['title'], 'text': r['text'],
             'design': rerank.design(dict(r)), 'year': str(r['published_on'] or '')[:4] or None} for r in rows]


def product_evidence(family: str, products: list) -> dict:
    """Real-data entry point (Deps.product_evidence)."""
    return product_studies(fetch_family_abstracts(family), products)
