"""Turn source records into quotable chunks.

Rules (Week 3 design): abstracts stay whole; labels split by section heading; trials split by structured field.
A section longer than MAX_CHARS is split on paragraph, then sentence, boundaries, never mid-sentence.
chunk['text'] is exact source wording (only whitespace is normalized). chunk['context'] is a short header that is
added when embedding and is NOT part of the quotable text.
"""
import re

from .sources.http import sha256_text

MAX_CHARS = 3000


def _ws(text: str) -> str:
    """Collapse runs of spaces/tabs; keep paragraph breaks as single newlines."""
    lines = [re.sub(r'[ \t\r\f\v]+', ' ', ln).strip() for ln in (text or '').split('\n')]
    return '\n'.join(ln for ln in lines if ln)


def split_text(text: str, max_chars: int = MAX_CHARS) -> list:
    text = _ws(text)
    if len(text) <= max_chars:
        return [text] if text else []
    pieces = []
    for para in text.split('\n'):
        if len(para) <= max_chars:
            pieces.append(para)
        else:  # one huge paragraph: split on sentence boundaries
            pieces.extend(s for s in re.split(r'(?<=[.!?])\s+', para) if s)
    chunks, cur = [], ''
    for p in pieces:
        if cur and len(cur) + 1 + len(p) > max_chars:
            chunks.append(cur)
            cur = p
        else:
            cur = f'{cur}\n{p}' if cur else p
    if cur:
        chunks.append(cur)
    return chunks


def _mk(section: str, context: str, text: str) -> dict:
    return {'section': section, 'context': context, 'text': text, 'text_sha256': sha256_text(text),
            'token_estimate': max(1, len(text) // 4)}


def chunk_pubmed(a: dict) -> list:
    """One chunk: the whole abstract (empty list when PubMed has none)."""
    if not a['abstract'].strip():
        return []
    year = a['published_on'].year if a.get('published_on') else ''
    ctx = f"{a['title']} ({a['journal']}, {year})".strip()
    return [_mk('abstract', ctx, _ws(a['abstract']))]


def chunk_trial(t: dict) -> list:
    ctx = f"{t['nct_id']}: {t['brief_title'] or t['title']}"
    head = [f"Title: {t['title']}"]
    meta = [f"Status: {t['status']}" if t['status'] else '', f"Phase: {', '.join(t['phases'])}" if t['phases'] else '',
            f"Enrollment: {t['enrollment']}" if t['enrollment'] is not None else '',
            f"Sponsor: {t['sponsor']}" if t['sponsor'] else '',
            f"Conditions: {'; '.join(t['conditions'])}" if t['conditions'] else '',
            f"Interventions: {'; '.join(t['interventions'])}" if t['interventions'] else '']
    summary = '\n'.join(head + [m for m in meta if m] + ([t['brief_summary']] if t['brief_summary'] else []))
    chunks = [('summary', c) for c in split_text(summary)]
    chunks += [('description', c) for c in split_text(t['detailed_description'])]
    out_lines = []
    for label, items in (('Primary outcome', t['primary_outcomes']), ('Secondary outcome', t['secondary_outcomes'])):
        for o in items:
            line = f"{label}: {o['measure'] or ''}"
            if o.get('description'):
                line += f". {o['description']}"
            if o.get('time_frame'):
                line += f" (time frame: {o['time_frame']})"
            out_lines.append(line)
    chunks += [('outcomes', c) for c in split_text('\n'.join(out_lines))]
    return [_mk(sec, ctx, text) for sec, text in chunks]


def chunk_label(lab: dict) -> list:
    out = []
    for name, text in lab['sections'].items():
        ctx = f"{lab['brand']} ({lab['generic']}) label: {name.replace('_', ' ')}"
        out += [_mk(name, ctx, c) for c in split_text(text)]
    return out
