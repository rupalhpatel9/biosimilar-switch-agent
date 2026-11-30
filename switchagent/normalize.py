"""Input cleaning for drug names. norm_name() must match fda.norm_name() in migrations/002_resolver.sql."""
import re

_MARKS = re.compile(r'[®™©]')
_SPACES = re.compile(r'\s+')
# '100 mg', '0.5ml', '40 mg/0.8 ml', '5 mg/kg', '50%'
_STRENGTH = re.compile(r'\b\d+(?:\.\d+)?\s*(?:mg|mcg|ug|g|ml|iu|units?|meq)(?:\s*/\s*(?:\d+(?:\.\d+)?\s*)?(?:ml|kg|l|hr))?\b|\b\d+(?:\.\d+)?\s*%')
_FORM_WORDS = re.compile(r'\b(tablets?|capsules?|injection|injectable|solution|suspension|infusion|pens?|syringes?|vials?|oral|iv|sc|er|xr|dr)\b')
_SUFFIX = re.compile(r'-[a-z]{4}$')


def norm_name(text: str) -> str:
    return _SPACES.sub(' ', _MARKS.sub('', (text or '').lower())).strip()


def clean_query(raw: str) -> str:
    """Normalize, then drop strengths and dosage-form words so 'Remicade 100 mg vial' becomes 'remicade'.

    If stripping would leave nothing (the user typed only a form word), keep the normalized text.
    """
    base = norm_name(raw)
    stripped = _STRENGTH.sub(' ', base)
    stripped = _FORM_WORDS.sub(' ', stripped)
    stripped = re.sub(r'[^\w\s\-;/.]', ' ', stripped)
    stripped = _SPACES.sub(' ', stripped).strip(' -/;.')
    return stripped or base


def has_biosimilar_suffix(generic: str) -> bool:
    """'infliximab-dyyb' -> True. Informational only; family membership uses FDA reference-product links."""
    return bool(_SUFFIX.search(norm_name(generic)))
