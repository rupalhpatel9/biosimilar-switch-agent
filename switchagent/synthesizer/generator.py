"""Phase 8.3: the thought generator (Claude Sonnet 5.5) of the strategy tree (guide 5.2).

Levels (depth 3):
  1. Scope    — listed by code: switch_all | new_starts | defer (defer is a leaf)
  2. Product  — listed by code: the product score's top 4 (`to_strategy_tree`); the switching mode (pharmacy-level
                substitution where allowed, otherwise prescriber-led) is set by code from the FDA facts
  3. Conditions — proposed by the model: 2-3 condition sets per product node (timing, phasing, exclusions,
                monitoring, switch-back plan)

The model writes the rationale of every node and the level-3 conditions, citing only citable claim ids from the claim
pack. It never chooses a scope or product outside the code's lists, never sees patient factors, and never states a
price, a percentage or a saving (those come from the calculator claims, by id).

Code checks every answer; a failed check goes back to the model with the problem (at most MAX_RETRIES times), then the
node keeps a fallback text, no citations and the flag `generator_failed`, so the critic scores its evidence 0.
One call per level and parent group; cost and tokens are counted. The claim list is sent as a cached prompt block
(Anthropic prompt caching): every call after the first reads it at a tenth of the input price.
"""
import json
import re

from .claims import citable
from .product_score import products_of

MODEL = 'claude-sonnet-5-5'
MAX_RETRIES = 2
L3_PER_PARENT = (2, 3)
L3_GROUP = 1                       # level-3 parents per call (the 8.3 check: two parents per call ran past the limit)
MAX_TOKENS = 16000                 # output limit per call (thinking, if the model uses it, counts against it)
MAX_CITED = 8                      # citations per node: the most relevant, not every related claim
PARALLEL = True                    # independent calls at once (level-3 groups, the critic's two runs); tests turn it off
DIGEST_CHARS = 170
SCOPES = {
    'switch_all': 'Switch stable current patients and start new patients on the alternative, phased',
    'new_starts': 'Start new patients on the alternative; current patients opt in, phased',
    'defer': 'Defer: keep the reference product for now and revisit',
}
NO_FIGURES = re.compile(r'[$%€£]|\bpercent\b', re.I)
CLAIM_ID = re.compile(r'\bC\d+\b')

from ..guardrails.injection import DATA_NOT_INSTRUCTIONS  # noqa: E402

SYSTEM = """You are the thought generator of a Tree of Thought that drafts switch strategies for a hospital Pharmacy & \
Therapeutics committee (professional decision support, population level, not advice for one patient).

You receive a numbered list of CLAIMS (C1, C2, ...) that code and a verifier have already established, the drug, the \
products allowed in the tree, and the nodes to expand. Rules:
1. Use only the CLAIMS. Every rationale and condition set cites the claim ids it rests on in "cited_claims": the \
most relevant ones, at most 8. Never cite an id that is not in the list. If the claims do not support something, do \
not say it. Keep rationales short (the sentence counts given) and condition fields to one sentence each.
2. Never write a price, cost, saving, percentage or currency symbol: the dossier fills figures from the calculator \
claims. Refer to cost only in words ("larger benchmark saving", "costs more at the benchmark", see the cited claim).
3. Stay inside the options given: never add a product, a scope or a level. Do not recommend; describe the option and \
its trade-offs honestly, including weak evidence, conflicts, gaps and risks.
4. Level-3 conditions are practical and checkable: timing, phasing, exclusions (for example a prior failed switch, \
unstable disease, an indication with little evidence), monitoring, and a switch-back plan. Name only the parent's \
product. Respect the switching mode given by code (prescriber-led means no pharmacy-level substitution).
5. Answer with the JSON object only, in the schema given."""
SYSTEM += "\n" + DATA_NOT_INSTRUCTIONS          # Phase 11.3


def _parse(text):
    try:
        return json.loads(text)
    except Exception:  # noqa: BLE001 - tolerate text around the JSON object
        m = re.search(r'\{.*\}', text or '', re.S)
        try:
            return json.loads(m.group(0)) if m else None
        except Exception:  # noqa: BLE001
            return None


def _cost(model, tin, tout, cache_read=0, cache_write=0):
    """Input, output and prompt-cache tokens: cache reads at 0.1x and cache writes at 1.25x the input price."""
    from ..extract.pipeline import PRICE
    pin, pout = PRICE.get(model, (0.0, 0.0))
    return round(((tin or 0) + 0.1 * (cache_read or 0) + 1.25 * (cache_write or 0)) * pin / 1e6
                 + (tout or 0) * pout / 1e6, 5)


# ------------------------------------------------------------------ context built by code
def switching_mode(product, pack):
    """'pharmacy_substitution' when the product is interchangeable (or an AB-rated generic) and at least one loaded
    state permits substitution; otherwise 'prescriber_led'. Code decides; the model is told."""
    claims = citable(pack).values()
    rules = [c for c in claims if c['kind'] == 'state_rule']
    allowed = any((c.get('rule') or {}).get('substitution') in ('permitted', 'mandatory') for c in rules)
    if product.get('generic'):
        ok = any(c['kind'] == 'regulatory' and c.get('assertion') == 'ab_rated_generic' and c.get('holds') for c in claims)
    else:
        ok = any(c['kind'] == 'regulatory' and c.get('assertion') == 'interchangeable' and c.get('holds')
                 and (c.get('subject') or '').lower() == product['product'].lower() for c in claims)
    return 'pharmacy_substitution' if ok and allowed else 'prescriber_led'


def tree_context(pack, scores):
    """What the generator may use: the claim digest, the scopes, the tree's products with their mode and score."""
    by = {p['product']: p for p in products_of(pack)}
    prods = []
    for r in scores:
        if r.get('to_strategy_tree') and r['product'] in by:
            prods.append({'product': r['product'], 'score': r['score'], 'labels': r['labels'],
                          'tied_with': r.get('tied_with') or [], 'claim_ids': r['claim_ids'],
                          'mode': switching_mode(by[r['product']], pack), 'components': r.get('components'),
                          'saving_share': r.get('saving_share'), 'reasons': r.get('reasons'),
                          'credited_studies': r.get('credited_studies') or []})
    all_names = [p['product'] for p in products_of(pack)]
    return {'drug': pack['drug'], 'claims': citable(pack), 'products': prods, 'all_products': all_names,
            'gaps': pack.get('gaps') or []}


def digest(ctx, keep=None):
    """The claims as the model sees them: id, kind, status and a short text. keep: claim ids to put first."""
    lines = []
    for cid, c in ctx['claims'].items():
        if c['kind'] == 'label_fact':
            continue                                   # excipient detail is the screener's, not the strategy's
        t = c['text'] if len(c['text']) <= DIGEST_CHARS else c['text'][:DIGEST_CHARS - 1] + '…'
        q = f" [qualifier: {c['qualifier'][:100]}]" if c.get('qualifier') else ''
        lines.append(f"{cid} ({c['kind']}, {c['status']}): {t}{q}")
    return '\n'.join(lines)


def _drug_line(ctx):
    d = ctx['drug']
    return (f"Drug: {d.get('reference')} ({d.get('family')}, {d.get('path')}). Products in the tree, with the "
            f"product score (0-100, patient fit never included) and the switching mode set by code:\n"
            + '\n'.join(f"- {p['product']}: score {p['score']}, mode {p['mode']}"
                        + (f", labels {', '.join(p['labels'])}" if p['labels'] else '')
                        + (f", tied with {', '.join(p['tied_with'])}" if p['tied_with'] else '') for p in ctx['products'])
            + '\nGaps recorded in the run: ' + ('; '.join(f"{g['section']}: {g['reason'][:120]}" for g in ctx['gaps'])
                                               or 'none'))


# ------------------------------------------------------------------ schemas and prompts per level
def _schema(level):
    node = {'type': 'object', 'properties': {
        'parent': {'type': 'string'}, 'option': {'type': 'string'}, 'rationale': {'type': 'string'},
        'cited_claims': {'type': 'array', 'items': {'type': 'string'}}},
        'required': ['parent', 'option', 'rationale', 'cited_claims']}
    if level == 3:
        node['properties']['conditions'] = {'type': 'object', 'properties': {
            'timing': {'type': 'string'}, 'phasing': {'type': 'string'},
            'exclusions': {'type': 'array', 'items': {'type': 'string'}}, 'monitoring': {'type': 'string'},
            'switch_back': {'type': 'string'}}, 'required': ['timing', 'phasing', 'exclusions', 'monitoring',
                                                            'switch_back']}
        node['required'].append('conditions')
    return {'type': 'object', 'properties': {'children': {'type': 'array', 'items': node}}, 'required': ['children']}


def _task(level, parents, ctx):
    if level == 1:
        return ('Expand the ROOT into exactly these three level-1 options (option = the key): '
                + '; '.join(f'{k}: {v}' for k, v in SCOPES.items())
                + '. For each, write a rationale of 2-4 sentences on what speaks for and against it, citing claims. '
                  'Use parent "ROOT".')
    if level == 2:
        names = [p['product'] for p in ctx['products']]
        return ('Expand each level-1 node below into one child per product (option = the exact product name): '
                + ', '.join(names) + '.\n'
                + '\n'.join(f"- parent {p['node_id']}: {p['decision']}" for p in parents)
                + '\nFor each child, a rationale of 2-3 sentences on this product under this scope (evidence for this '
                  'product, regulatory status and switching mode, cost in words, gaps), citing claims.')
    lo, hi = L3_PER_PARENT
    return (f'Expand each level-2 node below into {lo}-{hi} distinct condition sets (option = a short name for the '
            'set, e.g. "phased by indication"). Each set has timing, phasing, exclusions, monitoring and switch_back, '
            'plus a rationale of 1-3 sentences, citing claims.\n'
            + '\n'.join(f"- parent {p['node_id']}: {p['decision']} (mode {p['mode']})" for p in parents))


# ------------------------------------------------------------------ checks
def _text_of(ch):
    parts = [ch.get('rationale') or '']
    for v in (ch.get('conditions') or {}).values():
        parts += v if isinstance(v, list) else [str(v)]
    return ' '.join(parts)


def check_children(level, parents, children, ctx):
    """Returns (accepted {parent: [child]}, problems [str]). Code, not the model, decides what is valid."""
    problems, accepted = [], {p['node_id']: [] for p in parents}
    pids = set(accepted)
    names = {n.lower(): n for n in ctx['all_products']}
    allowed = list(SCOPES) if level == 1 else [p['product'] for p in ctx['products']] if level == 2 else None
    for i, ch in enumerate(children if isinstance(children, list) else []):
        tag = f"child {i + 1} ({ch.get('parent')} / {ch.get('option')})"
        if ch.get('parent') not in pids:
            problems.append(f'{tag}: parent must be one of {sorted(pids)}')
            continue
        opt = (ch.get('option') or '').strip()
        if allowed is not None and opt not in allowed:
            problems.append(f'{tag}: option must be one of {allowed}')
            continue
        if any(c['option'] == opt for c in accepted[ch['parent']]):
            problems.append(f'{tag}: duplicate option')
            continue
        if not (ch.get('rationale') or '').strip():
            problems.append(f'{tag}: empty rationale')
            continue
        text = _text_of(ch)
        if NO_FIGURES.search(text):
            problems.append(f'{tag}: no prices, percentages or currency symbols; cite the calculator claim instead')
            continue
        if len(ch.get('cited_claims') or []) > MAX_CITED + 4:
            problems.append(f'{tag}: cite at most {MAX_CITED} claims (the most relevant)')
            continue
        cited = [c for c in ch.get('cited_claims') or [] if c in ctx['claims']]
        bad = [c for c in ch.get('cited_claims') or [] if c not in ctx['claims']]
        bad += [c for c in CLAIM_ID.findall(text) if c not in ctx['claims']]
        if bad:
            problems.append(f'{tag}: claim ids not in the list or not citable: {sorted(set(bad))}')
            continue
        if not cited:
            problems.append(f'{tag}: cite at least one claim id')
            continue
        if level == 3:
            parent = next(p for p in parents if p['node_id'] == ch['parent'])
            others = [n for k, n in names.items() if n != parent['product']
                      and re.search(r'(?<![A-Za-z0-9])' + re.escape(k) + r'(?![A-Za-z0-9])', text.lower())]
            if others:
                problems.append(f'{tag}: conditions may name only {parent["product"]}, not {others}')
                continue
            cond = ch.get('conditions') or {}
            if not all((cond.get(k) if k != 'exclusions' else True) for k in ('timing', 'phasing', 'monitoring',
                                                                              'switch_back')):
                problems.append(f'{tag}: timing, phasing, monitoring and switch_back must all be filled')
                continue
        accepted[ch['parent']].append({'option': opt, 'rationale': ch['rationale'].strip(),
                                       'cited_claims': sorted(set(cited), key=lambda x: int(x[1:])),
                                       **({'conditions': ch['conditions']} if level == 3 else {})})
    return accepted, problems


# ------------------------------------------------------------------ node building
def _node(level, parent, idx, decision, option, child, extra):
    return {'node_id': f"L{level}-{parent['node_id'].split('-', 1)[-1] + '.' if level > 1 else ''}{idx}",
            'parent': parent['node_id'], 'level': level, 'decision': decision, 'option': option,
            'rationale': child.get('rationale') if child else '', 'cited_claims': child.get('cited_claims', []) if child else [],
            'status': 'open', 'flags': [] if child else ['generator_failed'], **extra}


def build_children(level, parents, accepted, ctx):
    out = []
    for parent in parents:
        kids = {k['option']: k for k in accepted.get(parent['node_id'], [])}
        if level == 1:
            for i, key in enumerate(SCOPES, 1):
                out.append(_node(1, parent, i, SCOPES[key], key, kids.get(key),
                                 {'scope': key, 'leaf': key == 'defer'}))
        elif level == 2:
            for i, p in enumerate(ctx['products'], 1):
                mode = 'pharmacy-level substitution where state law allows' if p['mode'] == 'pharmacy_substitution' \
                    else 'prescriber-led switch'
                out.append(_node(2, parent, i, f"{parent['decision']} → {p['product']} ({mode})", p['product'],
                                 kids.get(p['product']), {'scope': parent['scope'], 'product': p['product'],
                                                          'mode': p['mode'], 'leaf': False}))
        else:
            got = list(kids.values()) or [None]
            for i, k in enumerate(got, 1):
                name = k['option'] if k else 'conditions not generated'
                out.append(_node(3, parent, i, f"{parent['decision']} → {name}", name, k,
                                 {'scope': parent['scope'], 'product': parent['product'], 'mode': parent['mode'],
                                  'conditions': (k or {}).get('conditions'), 'leaf': True}))
    return out


# ------------------------------------------------------------------ the call
def missing(level, parents, accepted, ctx):
    """Completeness, judged on everything accepted so far: every scope (level 1), every product (level 2),
    2-3 condition sets (level 3)."""
    out = []
    for p in parents:
        have = [k['option'] for k in accepted.get(p['node_id'], [])]
        if level in (1, 2):
            want = list(SCOPES) if level == 1 else [x['product'] for x in ctx['products']]
            lack = [o for o in want if o not in have]
            if lack:
                out.append(f"parent {p['node_id']}: missing options {lack}")
        elif len(have) < L3_PER_PARENT[0]:
            out.append(f"parent {p['node_id']}: needs {L3_PER_PARENT[0]}-{L3_PER_PARENT[1]} condition sets, "
                       f"has {len(have)} valid")
    return out


def _ask(level, parents, ctx, backend, stats):
    claims_block = {'type': 'text', 'text': f"CLAIMS (cite by id; only these exist):\n{digest(ctx)}\n\n{_drug_line(ctx)}",
                    'cache_control': {'type': 'ephemeral'}}       # identical in every call of the run: cached
    messages = [{'role': 'user', 'content': [claims_block, {'type': 'text', 'text':
                                                            f"TASK (level {level}): {_task(level, parents, ctx)}"}]}]
    accepted, problems = {p['node_id']: [] for p in parents}, []
    for attempt in range(1 + MAX_RETRIES):
        try:
            r = backend.generate(SYSTEM, messages, _schema(level))
        except Exception as e:  # noqa: BLE001 - recorded; nodes fall back below
            stats['errors'].append(f'{type(e).__name__}: {str(e)[:200]}')
            break
        stats['calls'] += 1
        stats['input_tokens'] += r.get('input_tokens') or 0
        stats['output_tokens'] += r.get('output_tokens') or 0
        stats['cache_read_tokens'] += r.get('cache_read_tokens') or 0
        stats['cost_usd'] = round(stats['cost_usd'] + _cost(getattr(backend, 'model', MODEL), r.get('input_tokens'),
                                                            r.get('output_tokens'), r.get('cache_read_tokens'),
                                                            r.get('cache_write_tokens')), 5)
        parsed = _parse(r['text'])
        got, child_problems = check_children(level, parents, (parsed or {}).get('children'), ctx)
        if r.get('stop_reason') == 'max_tokens':
            stats['errors'].append(f'level {level}: answer cut off at the output limit')
            child_problems.insert(0, 'your answer was cut off at the output limit: write shorter rationales and '
                                     f'condition fields, and cite at most {MAX_CITED} claims per node')
        elif parsed is None or not isinstance(parsed.get('children'), list):
            child_problems.insert(0, 'the answer was not a JSON object with a "children" list')
        for pid, kids in got.items():                        # valid answers are kept across attempts
            have = {k['option'] for k in accepted[pid]}
            accepted[pid] += [k for k in kids if k['option'] not in have]
            accepted[pid] = accepted[pid][:L3_PER_PARENT[1]] if level == 3 else accepted[pid]
        gaps = missing(level, parents, accepted, ctx)
        problems = gaps + (child_problems if gaps else [])    # rejected extras do not matter once complete
        if not gaps:
            break
        stats['retries'] += 1
        messages += [{'role': 'assistant', 'content': r['text']},
                     {'role': 'user', 'content': 'Some answers failed the checks. Fix ONLY these and answer with the '
                      'complete JSON again:\n' + '\n'.join(f'- {p}' for p in problems)}]
    stats['problems'] += problems
    return accepted


def expand(level, parents, ctx, backend, stats=None):
    """Children of the given parents at this level. Level 1 takes [ROOT]; level 2 skips defer parents (leaves)."""
    stats = stats if stats is not None else new_stats()
    parents = [p for p in parents if not p.get('leaf')]
    if not parents:
        return []
    groups = [parents] if level < 3 else [parents[i:i + L3_GROUP] for i in range(0, len(parents), L3_GROUP)]
    results = parallel([lambda st, g=g: _ask(level, g, ctx, backend, st) for g in groups], stats)
    out = []
    for g, accepted in zip(groups, results):
        out += build_children(level, g, accepted, ctx)
    return out


def merge_stats(into, part):
    for k, v in part.items():
        if isinstance(v, list):
            into[k] = into.get(k, []) + v
        else:
            into[k] = round(into.get(k, 0) + v, 5)
    return into


def parallel(jobs, stats, workers=4):
    """Run independent model calls at once (the level-3 groups; the critic's two runs). Each job is called with its
    own stats dict, merged afterwards in order, so counts and cost stay exact. Results come back in the jobs' order."""
    from concurrent.futures import ThreadPoolExecutor
    parts = [new_stats() for _ in jobs]
    if len(jobs) == 1 or not PARALLEL:
        out = [j(st) for j, st in zip(jobs, parts)]
    else:
        with ThreadPoolExecutor(max_workers=min(workers, len(jobs))) as ex:
            out = [f.result() for f in [ex.submit(j, st) for j, st in zip(jobs, parts)]]
    for st in parts:
        merge_stats(stats, st)
    return out


def new_stats():
    return {'calls': 0, 'retries': 0, 'input_tokens': 0, 'output_tokens': 0, 'cache_read_tokens': 0,
            'cost_usd': 0.0, 'errors': [], 'problems': []}


ROOT = {'node_id': 'L0-0', 'level': 0, 'decision': 'Root', 'leaf': False}


def get_generator_backend():
    from ..extract.backends import get_backend
    b = get_backend('anthropic', MODEL)
    b.max_tokens = MAX_TOKENS
    return b
