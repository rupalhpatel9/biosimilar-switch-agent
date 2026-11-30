"""Label facts for the Patient-Fit Screener (Phase 7.1): code rules, no model. Standard library only.

facts_from_text(section, text) finds every sentence about a screened factor and gives it a signal:
  EXPLICIT_FREE   the label says the product (or a part of it) is free of the factor ("not made with natural rubber
                  latex", "latex-free", "does not contain polysorbate 80")
  MENTIONED       the label says the factor is present or warns about it ("the needle cover contains dry natural
                  rubber", polysorbate 80 in the ingredient list)
A sentence that says both (free and present) counts as both. Quotes are exact substrings of the label text.

product_signals(facts, has_label) turns one product's facts into one signal per factor:
  MIXED           some statements say free, others present (e.g. latex-free pen, latex in the syringe cap)
  MENTIONED / EXPLICIT_FREE   only that kind of statement
  NOT_MENTIONED   a label is loaded but says nothing (absence is not proof)
  UNKNOWN         no label loaded for the product
"""
import re

RULES_VERSION = 'r1'
FACTORS = ('latex', 'polysorbate_80', 'polysorbate_20', 'sorbitol')

_NR = r'(?:dry\s+)?natural\s+rubber(?:\s*\(?\s*(?:latex|a\s+derivative\s+of\s+latex)\s*\)?)?'
FREE_RULES = {
    'latex': [
        ('latex.not_made_with', rf'\bnot\s+(?:be\s+)?(?:made|manufactured)\s+(?:with|from|of|using)\s+(?:{_NR}|latex)'),
        ('latex.not_contain', rf'\b(?:does|do|is|are|did)\s+not\s+contain\s+(?:{_NR}|latex)'),
        ('latex.free_word', r'\blatex[\s-]free\b|\bfree\s+(?:of|from)\s+(?:dry\s+)?(?:natural\s+rubber|latex)'),
        ('latex.without', rf'\bwithout\s+(?:{_NR}|latex)'),
        ('latex.no_component', r'\bno\s+(?:component|part)s?\b[^.;]*\b(?:natural\s+rubber|latex)'),
    ],
    'polysorbate_80': [('ps80.free', r'\bpolysorbate[\s-]*(?:80[\s-]*)?free\b|\b(?:does|do|is|are)\s+not\s+contain\s+'
                                     r'polysorbate(?:\s*80)?\b(?!\s*20)')],
    'polysorbate_20': [('ps20.free', r'\bpolysorbate[\s-]*(?:20[\s-]*)?free\b|\b(?:does|do|is|are)\s+not\s+contain\s+'
                                     r'polysorbate(?:\s*20)?\b(?!\s*80)')],
    'sorbitol': [('sorbitol.free', r'\bsorbitol[\s-]free\b|\b(?:does|do|is|are)\s+not\s+contain\s+sorbitol\b')],
}
MENTION_RULES = {
    'latex': [('latex.natural_rubber', r'\bnatural\s+rubber\b'), ('latex.word', r'\blatex\b')],
    'polysorbate_80': [('ps80.word', r'\bpolysorbate\s*80\b')],
    'polysorbate_20': [('ps20.word', r'\bpolysorbate\s*20\b')],
    'sorbitol': [('sorbitol.word', r'\bsorbitol\b')],
}
_FREE = {f: [(i, re.compile(p, re.I)) for i, p in r] for f, r in FREE_RULES.items()}
_MENTION = {f: [(i, re.compile(p, re.I)) for i, p in r] for f, r in MENTION_RULES.items()}
_SENTENCE = re.compile(r'(?:[^.;\n]|\.(?=\S))+(?:[.;]|(?=\n)|$)')   # '.' ends a sentence only before a space


def sentences(text):
    """(start, end) spans of sentences/clauses: split on '. ', ';' and line breaks, not on decimal points ('0.8 mL').
    Abbreviations like 'e.g. ' may split a sentence, which only shortens the quote."""
    for m in _SENTENCE.finditer(text or ''):
        s, e = m.span()
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e > s:
            yield s, e


QUOTE_MAX = 300


def _quote(text, s, e, m):
    """The sentence text[s:e]; if longer than QUOTE_MAX, a window around the match m (offsets inside the sentence),
    cut at spaces. Always an exact substring of text."""
    if e - s <= QUOTE_MAX:
        return text[s:e]
    a = max(s, s + m.start() - 140)
    b = min(e, s + m.end() + 140)
    if a > s:
        sp = text.find(' ', a, s + m.start())
        a = sp + 1 if sp != -1 else a
    if b < e:
        sp = text.rfind(' ', s + m.end(), b)
        b = sp if sp != -1 else b
    return text[a:b]


def facts_from_text(section, text):
    """All facts in one label chunk: [{factor, signal, section, quote, rule_id}]."""
    out = []
    for s, e in sentences(text):
        sent = text[s:e]
        for f in FACTORS:
            free = next(((i, m) for i, rx in _FREE[f] for m in [rx.search(sent)] if m), None)
            if free:
                out.append({'factor': f, 'signal': 'EXPLICIT_FREE', 'section': section,
                            'quote': _quote(text, s, e, free[1]), 'rule_id': free[0]})
            # A mention counts unless it lies inside the free statement itself.
            mention = None
            for i, rx in _MENTION[f]:
                for m in rx.finditer(sent):
                    if free and not (m.end() <= free[1].start() or m.start() >= free[1].end()):
                        continue
                    mention = (i, m)
                    break
                if mention:
                    break
            if mention:
                out.append({'factor': f, 'signal': 'MENTIONED', 'section': section,
                            'quote': _quote(text, s, e, mention[1]), 'rule_id': mention[0]})
    return out


def product_signals(facts, has_label):
    """{factor: {'signal', 'quotes': [...]}} for one product (facts from all its labels)."""
    out = {}
    for f in FACTORS:
        fs = [x for x in facts if x['factor'] == f]
        kinds = {x['signal'] for x in fs}
        if kinds == {'EXPLICIT_FREE', 'MENTIONED'}:
            sig = 'MIXED'
        elif kinds:
            sig = kinds.pop()
        else:
            sig = 'NOT_MENTIONED' if has_label else 'UNKNOWN'
        quotes = []
        for x in fs:
            q = {'signal': x['signal'], 'section': x['section'], 'quote': x['quote']}
            if q not in quotes:
                quotes.append(q)
        out[f] = {'signal': sig, 'quotes': quotes[:4]}
    return out
