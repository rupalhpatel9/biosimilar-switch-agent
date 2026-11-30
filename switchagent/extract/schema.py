"""Study-record schema v1 (build guide section 8; docs/gold/README.md) and the checks shared by the Extractor and
the gold-set tooling, so the rules cannot drift apart.

Every field is {value, quote}. "not reported" has no quote. A reported value needs a quote copied word for word from
the abstract (whitespace differences ignored). population_size's number must appear in its quote.
"""
import re
from typing import Optional, Union

from pydantic import BaseModel

SCHEMA_VERSION = 'v1'
NR = 'not reported'
FIELDS = ['drug_family', 'switch_from', 'switch_to', 'indications', 'design', 'population_size', 'duration_weeks',
          'primary_endpoint', 'outcome', 'discontinuation_rate', 'funding_source']
ENUMS = {'design': ['RCT', 'extension', 'observational', 'registry', 'systematic_review', 'other'],
         'outcome': ['PASS', 'FAIL', 'INCONCLUSIVE']}
IND_KEYS = ['ra', 'axspa', 'psa', 'pso', 'cd', 'uc', 'ibd', 'infl_arthritis', 't1d', 't2d', 'diabetes', 'lipids']
NUMERIC = {'population_size': int, 'duration_weeks': float, 'discontinuation_rate': float}
TEXT_FIELDS = ['drug_family', 'switch_from', 'switch_to', 'primary_endpoint', 'funding_source']

# What each field means: used in the prompt and in docs/gold/README.md.
FIELD_RULES = {
    'drug_family': 'The molecule studied, lower case (e.g. infliximab, insulin glargine, atorvastatin).',
    'switch_from': 'The product patients switched FROM, as written (e.g. "originator infliximab", "Remicade"). '
                   'not reported if the study compares products head to head without switching anyone (patients '
                   'randomised to product A "versus" product B is NOT a switch). The quote must show the switch '
                   '(e.g. "switched", "transitioned", "converted", "from X to Y").',
    'switch_to': 'The product patients switched TO (e.g. "CT-P13"). not reported if the abstract does not name it or '
                 'nobody switched. The quote must show the switch, as for switch_from.',
    'indications': 'Diseases of the patients studied, as comma-separated keys from: ' + ', '.join(IND_KEYS) +
                   ' (ra rheumatoid arthritis; axspa ankylosing spondylitis/axial spondyloarthritis; psa psoriatic arthritis; '
                   'pso plaque psoriasis; cd Crohn\'s disease; uc ulcerative colitis; ibd only if Crohn\'s/UC are not separated; '
                   't1d/t2d type 1/2 diabetes; lipids hypercholesterolemia/dyslipidemia).',
    'design': 'One of: RCT, extension (open-label continuation of an RCT), observational, registry (analysis of a '
              'national or disease registry), systematic_review, other.',
    'population_size': 'Integer: patients randomised or enrolled in the switching comparison (all arms together) if the '
                       'abstract states one total, otherwise the switched group. Never a per-protocol, safety or other '
                       'analysis subset; never the number invited, screened, eligible or completing an earlier phase '
                       '(in "174 of 210 ... were enrolled" the answer is 174); never a sum you work out yourself. '
                       'The quote must contain the number.',
    'duration_weeks': 'Number: the study period as the abstract states it (e.g. "52 weeks", "1-year results", '
                      '"up to week 102"), converted to weeks (months x 4.345, years x 52.18, days / 7). Not treatment '
                      'exposure, number of infusions, or a difference you calculate between two time points. '
                      'The quote must contain the number you converted.',
    'primary_endpoint': 'The primary endpoint as written. not reported if the abstract does not call anything primary.',
    'outcome': 'PASS only when the authors conclude the switch was non-inferior or equivalent, or had no negative '
               'impact, with nothing in the conclusion against it. INCONCLUSIVE when findings are mixed (one '
               'outcome similar, another worse), when "no significant difference" is reported '
               'without a formal non-inferiority/equivalence test, or when the authors say more data are needed. '
               'FAIL = switching was worse. Quote the conclusion sentence that decides it.',
    'discontinuation_rate': 'Number (%): discontinuation rate of the SWITCHED group as a stated percentage. When groups '
                            'are reported as "A vs B", work out which figure belongs to the switched group. If only '
                            'retention is given, 100 minus it. Only a rate the abstract calls discontinuation, '
                            'withdrawal, dropout or retention counts; nocebo, switch-back or response rates are NOT '
                            'discontinuation. Never calculate a rate from counts '
                            '(e.g. 33 of 244): if no percentage is stated, not reported. The quote must contain the '
                            'percentage.',
    'funding_source': 'Who funded the study. Usually not stated in abstracts: then not reported.',
}

_WS = re.compile(r'\s+')
_NUM = re.compile(r'-?\d+(?:\.\d+)?')
_NUMBER_WORDS = re.compile(r'\b(one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|forty|'
                           r'fifty|sixty|seventy|eighty|ninety|hundred|thousand)\b', re.I)


def norm_ws(text: str) -> str:
    return _WS.sub(' ', text or '').strip()


def quote_in(quote: str, text: str) -> bool:
    """Word-for-word match, ignoring whitespace differences."""
    q = norm_ws(quote)
    return bool(q) and q in norm_ws(text)


def parse_value(field: str, value):
    """Normalize a raw value (string from a model, or JSON from the gold set) to its typed form, or raise ValueError."""
    if value is None or (isinstance(value, str) and value.strip().lower() in ('', NR)):
        return NR
    if field == 'indications':
        keys = value if isinstance(value, list) else [v.strip() for v in str(value).replace(';', ',').split(',')]
        keys = sorted({k.strip().lower() for k in keys if k.strip()})
        bad = [k for k in keys if k not in IND_KEYS]
        if bad or not keys:
            raise ValueError(f'indication keys must be from {IND_KEYS}; got {keys}')
        return keys
    if field in NUMERIC:
        m = _NUM.search(str(value).replace(',', ''))     # '52 weeks', '~12.8%', 'about 480' -> first number
        if not m:
            raise ValueError(f'{value!r} is not a number')
        v = float(m.group())
        return int(round(v)) if NUMERIC[field] is int else v
    if field in ENUMS:
        v = str(value).strip()
        match = {e.lower(): e for e in ENUMS[field]}.get(v.lower())
        if not match:
            raise ValueError(f'{value!r} not in {ENUMS[field]}')
        return match
    return str(value).strip()


def check_field(field: str, value, quote, text: str) -> list:
    """Problems with one field (empty list = OK). value may be raw or typed."""
    try:
        v = parse_value(field, value)
    except ValueError as e:
        return [str(e)]
    q = (quote or '').strip()
    if v == NR:
        return []
    probs = []
    if not q:
        probs.append('reported value needs a quote')
    elif not quote_in(q, text):
        probs.append('quote not found word for word in the abstract')
    elif field == 'population_size' and str(v) not in q.replace(',', '') and not _NUMBER_WORDS.search(q):
        probs.append(f'the number {v} is not in the quote')
    elif field in ('switch_from', 'switch_to') and not _SWITCH_WORDS.search(q):
        probs.append('the quote does not show patients being switched (e.g. "switched", "transitioned", "converted", '
                     '"from X to Y"); if patients were only randomised to one product versus another, not reported')
    elif field == 'duration_weeks' and not _duration_in_quote(v, q):
        probs.append(f'{v} weeks is not a number in the quote, or that number converted from days, months or years; '
                     'give the study period as stated, without calculating differences')
    elif field == 'discontinuation_rate' and not _rate_in_quote(v, q):
        probs.append(f'{v}% is not stated in the quote (nor 100 minus a stated retention); do not calculate rates '
                     'from counts - use not reported if no percentage is stated')
    return probs


_SWITCH_WORDS = re.compile(r'switch|transition|conver[st]|chang|replac|substitut|interchang|swap|\bfrom\b.+\bto\b',
                           re.I)

_WORD_NUM = {'one': 1, 'two': 2, 'three': 3, 'four': 4, 'five': 5, 'six': 6, 'seven': 7, 'eight': 8, 'nine': 9,
             'ten': 10, 'eleven': 11, 'twelve': 12, 'eighteen': 18, 'twenty-four': 24, 'twenty four': 24}


def _quote_numbers(q: str) -> list:
    nums = [abs(float(m)) for m in _NUM.findall(q.replace(',', ''))]      # abs: '62-102' gives 62 and -102
    low = q.lower()
    nums += [float(n) for w, n in _WORD_NUM.items() if re.search(rf'\b{w}\b', low)]
    return nums


def _duration_in_quote(v: float, q: str) -> bool:
    """The weeks value is a number in the quote, as weeks or converted from days/months/years (2% or 0.5 wk slack)."""
    for n in _quote_numbers(q):
        for w in (n, n / 7, n * 4.345, n * 52.18):
            if abs(w - v) <= max(0.5, 0.02 * w):
                return True
    return False


def _rate_in_quote(v: float, q: str) -> bool:
    """The % is stated in the quote, or is 100 minus a stated retention."""
    return any(abs(n - v) <= 0.05 or abs(100 - n - v) <= 0.05 for n in _quote_numbers(q))


class FieldValue(BaseModel):
    value: Union[str, int, float, list]
    quote: Optional[str] = None


class StudyRecord(BaseModel):
    """A validated extraction: typed values, quotes, and a status per field."""
    study_id: str
    schema_version: str = SCHEMA_VERSION
    fields: dict            # field -> FieldValue
    status: dict            # field -> ok | not_reported | retried_ok | failed_validation


def llm_json_schema(fields: list = None) -> dict:
    """The JSON schema the model must fill. Values are strings (numbers too) so one schema works on every backend
    (Ollama grammar, OpenAI strict mode, Claude tool input); parse_value() types them afterwards."""
    fields = fields or FIELDS
    props = {}
    for f in fields:
        val = {'type': 'string'}
        if f in ENUMS:
            val = {'type': 'string', 'enum': ENUMS[f] + [NR]}
        props[f] = {'type': 'object', 'additionalProperties': False, 'required': ['value', 'quote'],
                    'properties': {'value': val, 'quote': {'type': 'string'}}}
    return {'type': 'object', 'additionalProperties': False, 'required': list(fields), 'properties': props}
