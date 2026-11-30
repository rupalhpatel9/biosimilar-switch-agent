"""Phase 11.7: escalation triggers (build guide section 9), collected by code from a dossier and shown at its top.

  escalations(dossier) -> [{'level': 'stop' | 'review', 'what', 'why'}]

'stop' = the committee should not act on the dossier until a pharmacist resolves it; 'review' = a pharmacist should
look at it before sign-off. Lesser issues (ranking flips, best overall differs from lowest risk, no evidence for one
indication) stay flagged inside the dossier, as the guide says.
"""
import re

PASS_TXT = 'switching had no negative impact'
FAIL_TXT = 'switching was worse'
SOURCE_FAIL = re.compile(r'\b(failed|unavailable|could not|error|timed out|not loaded|missing)\b', re.I)


def _study(c):
    m = re.match(r'(PMID:\d+)', c.get('text') or '')
    return m.group(1) if m else None


def escalations(d: dict) -> list:
    out = []
    add = lambda level, what, why: out.append({'level': level, 'what': what, 'why': why})  # noqa: E731
    rec = d.get('recommendation') or {}
    if rec.get('level') == 'DEFER' or rec.get('outcome') == 'DEFER':
        add('stop', 'No switch strategy reached the minimum score (DEFER)',
            '; '.join(rec.get('defer_reasons') or rec.get('level_reasons') or [])[:300] or 'see the strategy tree')
    gaps = d.get('gaps') or []
    for g in gaps:
        if g.get('section') in ('regulatory_status', 'regulatory'):
            add('stop', 'A key regulatory fact could not be verified', g.get('reason', ''))
    fails = [g for g in gaps if SOURCE_FAIL.search(g.get('reason') or '') and g.get('section') != 'patient_fit']
    for g in fails[:4]:
        add('review', f"A source or step failed ({g.get('section', '').replace('_', ' ')})", g.get('reason', ''))
    outcomes = {}
    for c in d.get('citations') or []:
        if c.get('kind') == 'study_field' and c.get('status') in ('VERIFIED', 'PARTIAL'):
            t = c.get('text') or ''
            if PASS_TXT in t:
                outcomes.setdefault('PASS', set()).add(_study(c))
            elif FAIL_TXT in t:
                outcomes.setdefault('FAIL', set()).add(_study(c))
    if outcomes.get('PASS') and outcomes.get('FAIL'):
        add('review', 'Switching studies disagree',
            f"no negative impact: {', '.join(sorted(outcomes['PASS']))[:160]}; worse: {', '.join(sorted(outcomes['FAIL']))}"
            ' (shown side by side, never averaged)')
    best = rec.get('best_overall') or {}
    node = next((n for n in d.get('strategy_tree') or [] if n.get('node_id') == best.get('node_id')), {})
    if node.get('mode') == 'pharmacy_substitution' and not d.get('state_rules'):
        add('stop', 'Pharmacy-level substitution selected but no state rule is loaded',
            'substitution law must be checked for every state before a pharmacy substitutes')
    elif not d.get('state_rules') and (d.get('drug') or {}).get('path') == 'biologic' and any(
            a.get('interchangeable') for a in (d.get('drug') or {}).get('alternatives') or []):
        add('review', 'No state substitution rules in the dossier', 'interchangeable products exist; check state law')
    for s, sec in (d.get('sections') or {}).items():
        if sec.get('flags'):
            add('review', f"The {s.replace('_', ' ')} section did not pass the writer's checks",
                ', '.join(sec['flags']) + ': read its cited claims directly')
    pf = d.get('patient_fit') or {}
    prods = ((pf.get('screen') or {}).get('products') or {})
    flagged = sorted(n for n, p in prods.items() if p.get('status') == 'FLAGGED')
    review = sorted(n for n, p in prods.items() if p.get('status') == 'REVIEW')
    if flagged:
        add('review', f"Patient check FLAGGED: {', '.join(flagged)}", 'never recommended for this patient')
    if review:
        add('review', f"Patient check needs review: {', '.join(review)}", 'label text is mixed or silent for this factor')
    if pf and not (pf.get('screen') or {}).get('screened', True):
        add('review', 'The patient check could not run', 'treat every product as UNKNOWN for this patient')
    return out
