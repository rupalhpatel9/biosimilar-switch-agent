"""Phase 4.0: the claim format the Verifier checks (build guide section 8, "Verified claim").

A claim is one statement plus where it came from. Two kinds so far:
  study_field  one extracted field as a plain sentence ("482 patients were included ..."), with its quote and the
               abstract it came from. Made by fields_to_claims() from an Extractor result or a stored extraction.
  regulatory   a statement about a product's FDA status ("Renflexis is interchangeable with Remicade"), checked
               against the loaded Purple Book / Orange Book, never against text. Made by regulatory_claim().
(label claims for the Patient-Fit Screener come in Phase 7.)

Statuses (categorical on purpose: model decimals are uncalibrated and invite averaging):
  VERIFIED      the source states it
  PARTIAL       the source supports part of it (e.g. some presentations interchangeable, others not)
  UNSUPPORTED   the source does not support it (wrong number, wrong product, quote does not say it)
  CONTRADICTED  the source says the opposite
  NOT_FOUND     no source to check against (quote not in the abstract, product not in the FDA data)

The Verifier only grades claims. It never changes a value: a disagreement is shown for review, not "fixed".
"""
from typing import Any, List, Optional

from pydantic import BaseModel, Field

from ..extract import schema as S

STATUSES = ['VERIFIED', 'PARTIAL', 'UNSUPPORTED', 'CONTRADICTED', 'NOT_FOUND']
CLAIM_TYPES = ['study_field', 'regulatory']
REG_ASSERTIONS = {
    'interchangeable': 'is designated interchangeable',
    'biosimilar_of': 'is a licensed biosimilar of',
    'licensed': 'is currently licensed (not revoked) by FDA',
    'ab_rated_generic': 'has an AB-rated (therapeutically equivalent) generic',
}


class Source(BaseModel):
    kind: str = 'abstract'                  # abstract | purple_book | orange_book
    doc_id: Optional[int] = None
    chunk_id: Optional[int] = None
    study_id: Optional[str] = None          # e.g. PMID:28502609
    url: Optional[str] = None
    families: List[str] = Field(default_factory=list)   # drug families the document belongs to


class Claim(BaseModel):
    claim_id: str
    type: str                               # study_field | regulatory
    text: str                               # the statement, in plain words
    source: Source
    field: Optional[str] = None             # study_field: which schema field
    value: Any = None                       # study_field: the extracted value (typed); regulatory: the assertion key
    quote: Optional[str] = None             # study_field: the Extractor's quote
    subject: Optional[str] = None           # regulatory: the product named in the claim
    reference: Optional[str] = None         # regulatory: the reference product, where the assertion has one
    # (not named 'object': on Python 3.14+ a field called 'object' shadows the builtin in the class's type hints)
    extraction_id: Optional[int] = None
    time_sensitive: bool = False            # regulatory facts change; published results do not


class Check(BaseModel):
    name: str
    ok: bool
    detail: str = ''


class CheckResult(BaseModel):
    """Outcome of the code checks (4.1). status is set when the code alone decides; otherwise needs_model=True and
    the model step (4.2) decides, seeing the flags."""
    claim_id: str
    stage: str = 'code'
    status: Optional[str] = None
    needs_model: bool = False
    checks: List[Check] = Field(default_factory=list)
    flags: List[str] = Field(default_factory=list)
    reason: str = ''
    evidence: Optional[dict] = None         # regulatory: the FDA rows the decision rests on
    as_of: Optional[str] = None             # regulatory: the Purple/Orange Book release month used


_DESIGN = {'RCT': 'a randomised controlled trial', 'extension': 'an open-label extension of a randomised trial',
           'observational': 'an observational study', 'registry': 'a registry analysis',
           'systematic_review': 'a systematic review', 'other': 'another design (e.g. a post hoc or subgroup analysis)'}
_OUTCOME = {'PASS': 'The authors concluded that switching had no negative impact (non-inferior, equivalent or similar '
                    'outcomes), with nothing in their conclusion against it.',
            'FAIL': 'The authors concluded that switching was worse.',
            'INCONCLUSIVE': 'The authors\' conclusion about the switch was mixed or not definitive.'}


def _ind_labels(keys):
    try:
        from ..indications import LABEL
    except Exception:  # noqa: BLE001 - labels are cosmetic; fall back to keys
        LABEL = {}
    return ', '.join(LABEL.get(k, k) for k in keys)


def field_sentence(field: str, value) -> str:
    """The claim a field makes, as a sentence a reader (or a model) can check against the quote."""
    if field == 'drug_family':
        return f'The study is about {value}.'
    if field == 'switch_from':
        return f'Patients were switched from {value}.'
    if field == 'switch_to':
        return f'Patients were switched to {value}.'
    if field == 'indications':
        return f'The study included patients with {_ind_labels(value)}.'
    if field == 'design':
        return f'The study is {_DESIGN.get(value, value)}.'
    if field == 'population_size':
        return f'{value} patients were randomised or enrolled in the switching comparison.'
    if field == 'duration_weeks':
        return f'The study period was about {value:g} weeks.'
    if field == 'primary_endpoint':
        return f'The primary endpoint was {value}.'
    if field == 'outcome':
        return _OUTCOME.get(value, f'The outcome was {value}.')
    if field == 'discontinuation_rate':
        return f'{value:g}% of the switched patients discontinued.'
    if field == 'funding_source':
        return f'The study was funded by {value}.'
    return f'{field}: {value}'


def fields_to_claims(study_id: str, fields: dict, source: Source, extraction_id: int = None,
                     field_status: dict = None) -> List[Claim]:
    """One claim per reported field. 'not reported' fields make no claim (there is nothing to verify), and fields
    that failed the Extractor's checks are already 'not reported'."""
    out = []
    for f in S.FIELDS:
        fv = (fields or {}).get(f) or {}
        try:
            v = S.parse_value(f, fv.get('value'))
        except ValueError:
            v = fv.get('value')
        if v == S.NR or v is None:
            continue
        out.append(Claim(claim_id=f'{study_id}:{f}', type='study_field', text=field_sentence(f, v), field=f, value=v,
                         quote=fv.get('quote'), source=source, extraction_id=extraction_id))
    return out


def regulatory_claim(claim_id: str, subject: str, assertion: str, obj: str = None) -> Claim:
    if assertion not in REG_ASSERTIONS:
        raise ValueError(f'unknown assertion {assertion!r}; choose from {sorted(REG_ASSERTIONS)}')
    text = f'{subject} {REG_ASSERTIONS[assertion]}' + (f' {obj}' if obj else '') + '.'
    if assertion == 'interchangeable' and obj:
        text = f'{subject} is designated interchangeable with {obj}.'
    kind = 'orange_book' if assertion == 'ab_rated_generic' else 'purple_book'
    return Claim(claim_id=claim_id, type='regulatory', text=text, value=assertion, subject=subject, reference=obj,
                 source=Source(kind=kind), time_sensitive=True)
