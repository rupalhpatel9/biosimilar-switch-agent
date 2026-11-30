"""Phase 8.7: the dossier writer (Claude Sonnet 5.5). Prose sections only; everything structured is built by code.

The writer gets the citable claims, the product scores, and the strategy tree's results (best overall, lowest risk,
sensitivity, recommendation level, pruned branches with reasons, gaps). It writes the dossier's prose sections, citing
claims as [C12]. It never types a figure: a price, cost, saving or percentage is written as a placeholder
{{C171.per_patient_year_at_benchmark}} naming a savings claim and one of its figures, and code fills it in. It never
sees patient factors (the patient-fit section is added by code afterwards).

Code checks: every section present and non-empty; every [Cn] and placeholder names a citable claim; placeholders use
an allowed figure of a savings claim; no currency symbol or percentage outside placeholders; no recommendation level
other than the one code decided. Failed sections go back (at most MAX_RETRIES); a section still failing is replaced
by a code-written stub that lists its claims and is flagged `writer_failed`.
"""
import re

from .generator import _cost, _parse

MODEL = 'claude-sonnet-5-5'
MAX_RETRIES = 2
MAX_TOKENS = 10000
SECTIONS = {
    'executive_summary': 'At most 120 words: the question, the recommendation level and why, the best overall strategy, '
                         'the main limits.',
    'regulatory_status': 'Licensure, interchangeability, switching mode, market entry and listing (FDA claims).',
    'product_comparison': 'How the products compare (product score components in words; evidence gaps vs risk signals).',
    'switch_strategy': 'The selected strategy and its conditions, the runner-up or tie, the lowest-risk strategy if '
                       'different, the sensitivity check, and what was pruned and why.',
    'clinical_evidence': 'The switching studies per product: design, outcome, qualifiers; conflicts shown, not averaged.',
    'cost_analysis': 'Benchmark costs and savings with placeholders, the price source and date, unvalidated defaults.',
    'state_rules': 'What the loaded state rules mean for this switch (or that they do not apply when prescriber-led).',
    'limitations': 'Gaps, unverified or partial claims, benchmark-only prices, what a pharmacist must check.',
}
FIGURES = ('per_patient_year_at_benchmark', 'reference_cost_per_patient_year', 'alternative_cost_per_patient_year',
           'range_low', 'range_high', 'break_even_discount', 'reference_price', 'alternative_price',
           'unit_saving_share')
PLACEHOLDER = re.compile(r'\{\{\s*(C\d+)\.([a-z_]+)\s*\}\}')
CITE = re.compile(r'\[(C\d+(?:\s*,\s*C\d+)*)\]')
RAW_FIGURE = re.compile(r'[$€£%]|\bpercent\b', re.I)
LEVELS = ('RECOMMEND', 'CONDITIONAL', 'DEFER')

from ..guardrails.injection import DATA_NOT_INSTRUCTIONS  # noqa: E402

SYSTEM = """You write the prose sections of a switch dossier for a hospital Pharmacy & Therapeutics committee \
(professional decision support, population level). Code has already decided the recommendation level, the selected \
strategy and every figure; you explain them clearly and honestly.

Rules:
1. Use only the CLAIMS and the TREE RESULT given. Cite claims inline as [C12] or [C3, C7]. Never cite an id not in the \
list. If something is not supported, say it is not established.
2. Never type a price, cost, saving or percentage. Write a placeholder instead: {{C171.per_patient_year_at_benchmark}} \
(a savings claim id and one of: per_patient_year_at_benchmark, reference_cost_per_patient_year, \
alternative_cost_per_patient_year, range_low, range_high, break_even_discount, reference_price, alternative_price, \
unit_saving_share; a claim without per-patient-year figures has only the price and unit_saving_share fields). \
Code fills it in. Other numbers (patients in a study, weeks, years) are fine when a claim states them.
3. State the recommendation level exactly as given (RECOMMEND, CONDITIONAL or DEFER); never use another level word.
4. Label every price as a benchmark with its source and date; say the savings defaults are unvalidated.
5. Show conflicts and gaps; do not average studies; an evidence gap is not a negative finding.
6. Plain, direct sentences. Answer with the JSON object only."""
SYSTEM += "\n" + DATA_NOT_INSTRUCTIONS          # Phase 11.3


def _schema():
    sec = {'type': 'object', 'properties': {'text': {'type': 'string'}}, 'required': ['text']}
    return {'type': 'object', 'properties': {'sections': {'type': 'object', 'properties': {k: sec for k in SECTIONS},
                                                          'required': list(SECTIONS)}}, 'required': ['sections']}


def money(x):
    return 'n/a' if x is None else (f'-${abs(x):,.0f}' if x < 0 else f'${x:,.0f}')


def figure(claim, field):
    f = claim.get('figures') or {}
    if field in ('range_low', 'range_high'):
        v = (f.get('range') or {}).get(field.split('_')[1])
        return money(v)
    v = f.get(field)
    if field == 'break_even_discount':
        return 'none (it costs less)' if v is None else f'{v:.1%}'
    if field in ('reference_price', 'alternative_price'):
        return 'n/a' if v is None else f'${v:,.4f} per unit'
    if field == 'unit_saving_share':
        return 'n/a' if v is None else (f'{v:.1%} less per unit' if v >= 0 else f'{-v:.1%} more per unit')
    return money(v)


def check_section(name, text, claims, level):
    """Returns a list of problems for one section (empty = valid)."""
    p = []
    if not (text or '').strip():
        return [f'{name}: empty']
    cited = {c.strip() for m in CITE.findall(text) for c in m.split(',')}
    bad = sorted(c for c in cited if c not in claims)
    if bad:
        p.append(f'{name}: claim ids not in the list: {bad}')
    for cid, field in PLACEHOLDER.findall(text):
        c = claims.get(cid)
        if not c or c['kind'] != 'savings':
            p.append(f'{name}: placeholder {{{{{cid}.{field}}}}} must name a savings claim')
        elif field not in FIGURES:
            p.append(f'{name}: placeholder field {field} is not one of {list(FIGURES)}')
    if RAW_FIGURE.search(PLACEHOLDER.sub('', text)):
        p.append(f'{name}: a currency symbol or percentage outside a placeholder; use a placeholder')
    others = [lv for lv in LEVELS if lv != level and re.search(rf'\b{lv}\b', text)]
    if others:
        p.append(f'{name}: the recommendation level is {level}; do not write {others}')
    if name == 'executive_summary':
        if not re.search(rf'\b{level}\b', text):
            p.append(f'executive_summary: state the recommendation level {level}')
        if len(text.split()) > 160:
            p.append('executive_summary: at most 120 words')
    if not cited and name not in ('limitations',):
        p.append(f'{name}: cite at least one claim')
    return p


def fill(text, claims):
    return PLACEHOLDER.sub(lambda m: figure(claims[m.group(1)], m.group(2)), text)


def _brief(tree_result, safety, scores):
    """The tree result as the writer sees it (code-made, compact)."""
    b = safety.get('best_overall') or {}
    lines = [f"Recommendation level (decided by code): {safety['recommendation_level']}"
             + (f" because: {'; '.join(safety['level_reasons'])}" if safety['level_reasons'] else ''),
             f"Tree outcome: {tree_result['outcome']} (width {tree_result['limits']['width']}, depth "
             f"{tree_result['limits']['depth']}, minimum score {tree_result['limits']['min_score']})"]
    if b:
        best = tree_result['best']
        lines += [f"Best overall: {b['node_id']} {b['decision']} (weighted {b['weighted']} of 5)",
                  f"  conditions: {best.get('conditions')}", f"  rationale: {best.get('rationale')}"]
        if b.get('tied_with'):
            lines.append(f"  tied with: {', '.join(b['tied_with'])}")
    if safety.get('lowest_risk'):
        lr = safety['lowest_risk']
        lines.append(f"Lowest-risk strategy (differs): {lr['node_id']} {lr['decision']} (risk {lr['risk']} of 5, "
                     f"weighted {lr['weighted']})")
    s = safety.get('sensitivity')
    if s:
        lines.append(f"Sensitivity (risk weighted 40%): winner {s['winner']} {s['winner_decision']}; "
                     + ('the ranking flips' if s['flips'] else 'the winner does not change'))
    lines.append('Nodes (status, weighted, reason):')
    for n in tree_result['tree']:
        lines.append(f"  {n['node_id']} {n.get('status')} {n.get('weighted')} {n.get('reason') or ''} | {n['decision']}")
    lines.append('Product scores (0-100; patient fit never included):')
    for r in scores:
        lines.append(f"  {r['product']}: {r['score']} {r['components']} labels {r['labels']}")
    return '\n'.join(lines)


def write(ctx, digest_text, tree_result, safety, scores, backend, stats):
    claims = ctx['claims']
    level = safety['recommendation_level']
    claims_block = {'type': 'text', 'text': f'CLAIMS (cite by id; only these exist):\n{digest_text}',
                    'cache_control': {'type': 'ephemeral'}}
    task = ('TREE RESULT (code):\n' + _brief(tree_result, safety, scores) + '\n\nWrite these sections:\n'
            + '\n'.join(f'- {k}: {v}' for k, v in SECTIONS.items()))
    messages = [{'role': 'user', 'content': [claims_block, {'type': 'text', 'text': task}]}]
    done, problems = {}, {}
    for attempt in range(1 + MAX_RETRIES):
        try:
            r = backend.generate(SYSTEM, messages, _schema())
        except Exception as e:  # noqa: BLE001
            stats['errors'].append(f'{type(e).__name__}: {str(e)[:200]}')
            break
        stats['calls'] += 1
        for k in ('input_tokens', 'output_tokens', 'cache_read_tokens'):
            stats[k] += r.get(k) or 0
        stats['cost_usd'] = round(stats['cost_usd'] + _cost(getattr(backend, 'model', MODEL), r.get('input_tokens'),
                                                            r.get('output_tokens'), r.get('cache_read_tokens'),
                                                            r.get('cache_write_tokens')), 5)
        secs = ((_parse(r['text']) or {}).get('sections') or {})
        problems = {}
        for name in SECTIONS:
            if name in done:
                continue
            text = (secs.get(name) or {}).get('text') if isinstance(secs.get(name), dict) else secs.get(name)
            pr = check_section(name, text or '', claims, level)
            if pr:
                problems[name] = pr
            else:
                done[name] = text.strip()
        if r.get('stop_reason') == 'max_tokens':
            stats['errors'].append('writer answer cut off at the output limit')
        if not problems or attempt == MAX_RETRIES:
            break
        stats['retries'] += 1
        messages += [{'role': 'assistant', 'content': r['text']},
                     {'role': 'user', 'content': 'Some sections failed the checks. Rewrite ONLY these sections and '
                      'answer with the JSON (other sections may be left out):\n'
                      + '\n'.join(f'- {x}' for pr in problems.values() for x in pr)}]
    stats['problems'] += [x for pr in problems.values() for x in pr]
    out = {}
    for name in SECTIONS:
        if name in done:
            out[name] = {'text': fill(done[name], claims), 'cited_claims': _cited(done[name]), 'flags': []}
        else:
            out[name] = {'text': f'This section could not be written by the model ({"; ".join(problems.get(name, ["no answer"]))}). '
                                 'See the structured tables and the cited claims.', 'cited_claims': [],
                         'flags': ['writer_failed']}
    return out


def _cited(text):
    ids = {c.strip() for m in CITE.findall(text) for c in m.split(',')} | {c for c, _ in PLACEHOLDER.findall(text)}
    return sorted(ids, key=lambda x: int(x[1:]))


def get_writer_backend():
    from ..extract.backends import get_backend
    b = get_backend('anthropic', MODEL)
    b.max_tokens = MAX_TOKENS
    return b
