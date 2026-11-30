"""Phase 4.1: the Verifier's code checks. Deterministic, free and repeatable; they run before any model.

  from switchagent.verify.checks import check_claim
  result = check_claim(claim, source_text=abstract)            # study_field claims
  result = check_claim(reg_claim)                              # regulatory claims (reads the FDA tables)

Study-field claims
  - quote_found        the quote is in the abstract, word for word        fail -> NOT_FOUND
  - field_rules        the Extractor's own rules: numbers in the quote, switch shown, valid value
                                                                          fail -> UNSUPPORTED
  - product_names      product codes (anything with a digit, e.g. CT-P13, SB2, MYL-1501D) appear in the abstract,
                       and at least one distinctive word of a drug/product value does
                                                                          fail -> UNSUPPORTED
  - drug_family_match  the claimed drug family is one the document is filed under
                                                                          fail -> UNSUPPORTED
  Passing claims go to the model step (4.2) with flags it must weigh: negation words in the quote, a hedged or
  negative conclusion behind a PASS claim, positive wording behind a FAIL/INCONCLUSIVE claim. The code never
  decides meaning; it only rules out what can be ruled out mechanically.

Regulatory claims are decided here, fully, from the latest loaded Purple Book / Orange Book release (never from
text, never by a model). The result records the rows used and the release month (as_of): these facts change.
"""
import re

from ..extract import schema as S
from .claims import CheckResult, Check, Claim

# words that name the role of a product rather than the product itself
_GENERIC_WORDS = {'originator', 'reference', 'product', 'products', 'biosimilar', 'biosimilars', 'brand', 'branded',
                  'generic', 'the', 'and', 'or', 'of', 'to', 'from', 'with', 'its', 'innovator', 'original', 'drug',
                  'name', 'not', 'named', 'treatment', 'therapy', 'insulin', 'formulation'}
_TOKEN = re.compile(r'[A-Za-z0-9][A-Za-z0-9\-]*')
_NEGATION = re.compile(r"\b(not|no|never|neither|nor|without|failed|fail|lack|lacked|unable|cannot|can't|didn't|"
                       r"did not|was not|were not|none)\b", re.I)
_HEDGED_OR_NEGATIVE = re.compile(r'\b(lower|higher|worse|inferior|increased|decreased|reduced|loss|however|although|'
                                 r'but|slightly|more data|further (?:studies|research|data)|needed|uncertain|'
                                 r'limited|caution|underpowered|not powered)\b', re.I)
_POSITIVE = re.compile(r'\b(non-?inferior|noninferior|equivalen\w*|similar|comparable|no (?:significant )?difference|'
                       r'no negative impact|safe(?:ly)?|well tolerated)\b', re.I)
_NAME_FIELDS = ('drug_family', 'switch_from', 'switch_to')


def _low(t):
    return S.norm_ws(t or '').lower()


def _product_tokens(value: str):
    toks = _TOKEN.findall(str(value))
    coded = [t for t in toks if any(c.isdigit() for c in t) and len(t) >= 2]
    words = [t for t in toks if t.lower() not in _GENERIC_WORDS and len(t) >= 3 and t not in coded]
    return coded, words


def check_study_field(claim: Claim, source_text: str) -> CheckResult:
    r = CheckResult(claim_id=claim.claim_id)
    text = source_text or ''
    if not text.strip():
        r.checks.append(Check(name='source_text', ok=False, detail='no abstract text to check against'))
        r.status, r.reason = 'NOT_FOUND', 'No source text available for this claim.'
        return r
    q = (claim.quote or '').strip()
    found = bool(q) and S.quote_in(q, text)
    r.checks.append(Check(name='quote_found', ok=found, detail='' if found else
                          ('no quote given' if not q else 'quote not found word for word in the abstract')))
    if not found:
        r.status, r.reason = 'NOT_FOUND', 'The quote does not appear in the abstract.'
        return r
    probs = [p for p in S.check_field(claim.field, claim.value, q, text) if 'quote not found' not in p]
    r.checks.append(Check(name='field_rules', ok=not probs, detail='; '.join(probs)))
    if probs:
        r.status, r.reason = 'UNSUPPORTED', 'Fails the field rules: ' + '; '.join(probs)
        return r
    if claim.field in _NAME_FIELDS:
        coded, words = _product_tokens(claim.value)
        low = _low(text)
        missing = [c for c in coded if c.lower() not in low]
        has_word = not words or any(w.lower() in low for w in words)
        ok = not missing and has_word
        detail = ('product code(s) not in the abstract: ' + ', '.join(missing)) if missing else \
                 ('' if has_word else 'none of these words is in the abstract: ' + ', '.join(words))
        r.checks.append(Check(name='product_names', ok=ok, detail=detail))
        if not ok:
            r.status, r.reason = 'UNSUPPORTED', 'Names a product the abstract does not mention (' + detail + ').'
            return r
    if claim.field == 'drug_family' and claim.source.families:
        fams = [f.lower() for f in claim.source.families]
        v = str(claim.value).lower()
        ok = any(v == f or v in f or f in v for f in fams)
        r.checks.append(Check(name='drug_family_match', ok=ok,
                              detail='' if ok else f'document is filed under {", ".join(claim.source.families)}'))
        if not ok:
            r.status = 'UNSUPPORTED'
            r.reason = f'The claimed drug family "{claim.value}" is not one this document is filed under.'
            return r
    if _NEGATION.search(q):
        r.flags.append('negation_in_quote')
    if claim.field == 'outcome':
        if claim.value == 'PASS' and _HEDGED_OR_NEGATIVE.search(q):
            r.flags.append('pass_claim_but_quote_hedged_or_negative')
        if claim.value in ('FAIL', 'INCONCLUSIVE') and _POSITIVE.search(q) and not _HEDGED_OR_NEGATIVE.search(q):
            r.flags.append('negative_claim_but_quote_sounds_positive')
    r.needs_model = True
    r.reason = 'Passed the code checks; meaning is judged by the model step.'
    return r


# ---------------------------------------------------------------- regulatory claims (Purple Book / Orange Book)

_PB_ROWS = ("SELECT bla_number, product_number, proprietary_name, proper_name, license_type, is_interchangeable, "
            "marketing_status, licensure, ref_product_proper_name, ref_product_proprietary_name, "
            "interchangeable_approval_date FROM fda.latest_pb "
            "WHERE proprietary_name ~* %s OR lower(proper_name) = lower(%s)")
_PB_MONTH = "SELECT max(release_month) AS m FROM fda.ingest_release WHERE source = 'purple_book'"
_OB_MONTH = "SELECT max(release_month) AS m FROM fda.ingest_release WHERE source = 'orange_book'"
_OB_BRAND = ("SELECT DISTINCT ingredient FROM fda.latest_ob WHERE appl_type = 'N' "
             "AND (trade_name ~* %s OR lower(ingredient) = lower(%s))")
_OB_GENERICS = ("SELECT appl_no, product_no, trade_name, te_code, product_type FROM fda.latest_ob "
                "WHERE appl_type = 'A' AND ingredient = %s AND te_a_rated AND product_type = 'RX'")


def _word_rx(name):
    return r'(^|[^a-z0-9])' + re.escape(name.strip().lower()) + r'([^a-z0-9]|$)'


def _names(row):
    return {(row.get('proprietary_name') or '').lower(), (row.get('proper_name') or '').lower()}


def _ref_matches(row, obj):
    o = obj.strip().lower()
    refs = [(row.get('ref_product_proper_name') or '').lower(), (row.get('ref_product_proprietary_name') or '').lower()]
    return any(o == x or (x and re.search(_word_rx(o), x)) for x in refs)


def _month(query, sql):
    rows = query(sql, None)
    m = rows[0]['m'] if rows else None
    return str(m)[:7] if m else None


def check_regulatory(claim: Claim, query=None) -> CheckResult:
    if query is None:
        from .. import db
        query = db.query
    r = CheckResult(claim_id=claim.claim_id, stage='code')
    a, subj, obj = claim.value, claim.subject or '', claim.reference
    if a == 'ab_rated_generic':
        r.as_of = _month(query, _OB_MONTH)
        brands = query(_OB_BRAND, (_word_rx(subj), subj))
        if not brands:
            r.status, r.reason = 'NOT_FOUND', f'"{subj}" is not an NDA product in the loaded Orange Book.'
            return r
        ing = brands[0]['ingredient']
        gens = query(_OB_GENERICS, (ing,))
        r.evidence = {'ingredient': ing, 'ab_rated_generics': [dict(g) for g in gens[:10]], 'count': len(gens)}
        r.checks.append(Check(name='orange_book_lookup', ok=True, detail=f'{len(gens)} A-rated Rx ANDA product(s)'))
        r.status = 'VERIFIED' if gens else 'CONTRADICTED'
        r.reason = (f'{len(gens)} A-rated prescription generic(s) of {ing} are listed.' if gens else
                    f'No A-rated prescription generic of {ing} is listed.')
        return r

    r.as_of = _month(query, _PB_MONTH)
    rows = [dict(x) for x in query(_PB_ROWS, (_word_rx(subj), subj))]
    if a != 'licensed':     # a revoked licence says nothing about current interchangeability or biosimilarity
        rows = [x for x in rows if 'revoked' not in (x.get('licensure') or '').lower()]
    r.checks.append(Check(name='purple_book_lookup', ok=bool(rows), detail=f'{len(rows)} row(s) for "{subj}"'))
    if not rows:
        r.status, r.reason = 'NOT_FOUND', f'"{subj}" is not in the loaded Purple Book.'
        return r
    keep = ('bla_number', 'product_number', 'proprietary_name', 'proper_name', 'license_type', 'marketing_status',
            'licensure', 'ref_product_proper_name', 'interchangeable_approval_date')
    r.evidence = {'rows': [{k: (str(x[k]) if x.get(k) is not None else None) for k in keep} for x in rows[:20]],
                  'count': len(rows)}

    if a == 'licensed':
        lic = [x for x in rows if (x.get('licensure') or '') == 'Licensed']
        active = [x for x in lic if not (x.get('marketing_status') or '').lower().startswith('disc')]
        if active:
            r.status, r.reason = 'VERIFIED', f'Licensed and marketed ({len(active)} presentation(s)).'
        elif lic:
            r.status, r.reason = 'PARTIAL', 'Licensed, but every listed presentation is discontinued.'
        else:
            r.status, r.reason = 'CONTRADICTED', 'No presentation is currently licensed (revoked).'
        return r

    k_rows = [x for x in rows if (x.get('license_type') or '').startswith('351(k)')]
    if obj:
        wrong_ref = [x for x in k_rows if not _ref_matches(x, obj)]
        k_rows = [x for x in k_rows if _ref_matches(x, obj)]
        if not k_rows:
            what = (f'a biosimilar of {wrong_ref[0].get("ref_product_proper_name")}' if wrong_ref else
                    'a reference (351(a)) product, not a biosimilar')
            r.checks.append(Check(name='reference_product', ok=False, detail=what))
            r.status, r.reason = 'CONTRADICTED', f'{subj} is {what}, not of {obj}.'
            return r
    if a == 'biosimilar_of':
        r.status = 'VERIFIED' if k_rows else 'CONTRADICTED'
        r.reason = (f'{subj} is licensed under 351(k) with reference {k_rows[0].get("ref_product_proper_name")}.'
                    if k_rows else f'{subj} is not licensed as a biosimilar (351(k)).')
        return r
    if a == 'interchangeable':
        if not k_rows:
            r.status, r.reason = 'CONTRADICTED', f'{subj} is not a biosimilar, so it cannot be designated interchangeable.'
            return r
        inter = [x for x in k_rows if x.get('is_interchangeable')]
        if len(inter) == len(k_rows):
            r.status, r.reason = 'VERIFIED', f'All {len(k_rows)} listed presentation(s) are 351(k) Interchangeable.'
        elif inter:
            r.status = 'PARTIAL'
            r.reason = f'{len(inter)} of {len(k_rows)} listed presentations are interchangeable; the others are not.'
        else:
            r.status, r.reason = 'CONTRADICTED', f'{subj} is a biosimilar but not designated interchangeable.'
        return r
    r.status, r.reason = 'NOT_FOUND', f'Unknown assertion {a!r}.'
    return r


def check_claim(claim: Claim, source_text: str = None, query=None) -> CheckResult:
    if claim.type == 'regulatory':
        return check_regulatory(claim, query=query)
    return check_study_field(claim, source_text)


def load_source_text(chunk_id: int) -> str:
    from .. import db
    rows = db.query('SELECT text FROM evidence.chunk WHERE chunk_id = %s', (chunk_id,))
    return rows[0]['text'] if rows else ''
