"""Phase 8.4: the critic of the strategy tree (guide 5.2): rubric scores 0-5 per criterion, weighted.

  evidence support 30% (critic) · regulatory feasibility 20% (code) · projected savings 20% (code)
  · patient & operational risk 20% (critic; 5 = lowest, best-managed risk) · data gaps 10% (code; 5 = no gaps)

Code scores the criteria that rest on hard facts, from the product score and the claim pack ($0):
  regulatory  not a licensed alternative 0 (a hard failure, pruned by the beam controller); pharmacy-level
              substitution allowed (interchangeable or AB-rated, a loaded state permits it) 5; prescriber-led:
              new starts 4, switching current patients 3 (every switch needs a prescriber's order)
  savings     5 x min(1, saving share / 0.5) for switch_all; x 0.5 for new_starts (only new patients move at first);
              costs more at the benchmark or no price 0
  gaps        5, minus 2 for the product's "evidence gap", 2 for "cost gap", 2 for "regulatory gap", 1 when the run
              recorded a clinical-evidence gap; never below 0
Level-1 nodes (a scope, no product yet) take the best product in the tree for the code criteria: an upper bound.

The critic (Claude Haiku 5.5) scores evidence and risk for every node of one level in one call, citing claim ids:
a score above 0 needs a valid citation (evidence: at least one study claim), otherwise it is set to 0 and flagged
`uncited` (guide: a criterion scored without a cited verified claim scores 0). Invalid answers go back to the model
(at most MAX_RETRIES times); a node still unanswered gets 0 and the flag `critic_failed`.

Scored twice (guide: noisy critic): the second call lists the nodes in reverse order, because the model runs at
temperature 0 and an identical prompt would repeat itself; order effects are a real source of noise. The node's
weighted score is the mean of the two runs; runs more than 1 point apart flag `critic_disagreement` and the beam
controller keeps the branch. Defer (keep the reference) is not scored: it is the fallback the dossier reports when
no switch branch reaches the minimum score (8.5).
"""
from .generator import CLAIM_ID, _cost, _parse

MODEL = 'claude-haiku-5-5'
MAX_RETRIES = 2
WEIGHTS = {'evidence': 0.30, 'regulatory': 0.20, 'savings': 0.20, 'risk': 0.20, 'gaps': 0.10}
DISAGREE = 1.0
STUDY_KINDS = ('study_field', 'study_design')
SCOPE_SAVINGS = {'switch_all': 1.0, 'new_starts': 0.5}

from ..guardrails.injection import DATA_NOT_INSTRUCTIONS  # noqa: E402

SYSTEM = """You are the critic of a Tree of Thought that drafts switch strategies for a hospital Pharmacy & \
Therapeutics committee. You score each strategy node on two criteria, 0-5 (whole numbers), using only the numbered \
CLAIMS given. Other criteria (regulatory feasibility, savings, data gaps) are scored by code; do not score them.

evidence (support for this node's switch, for this product and scope):
  5 randomised switching evidence for this product, consistent no-negative-impact conclusions, relevant indications
  4 randomised or extension evidence for this product with minor qualifiers (partial verdicts, limited indications)
  3 some direct switching evidence for this product (one trial, or several observational studies) or strong class \
evidence
  2 mostly observational, indirect, or mixed conclusions
  1 only class-level or indirect evidence, or serious conflicts
  0 no supporting claim
risk (patient and operational risk of carrying the node out; 5 = lowest, best-managed risk):
  consider the switching mode (prescriber-led vs pharmacy substitution), how many patients move at once, \
conflicting or weak evidence, nocebo and discontinuation reports, risk signals, and how far the node's conditions \
(exclusions, phasing, monitoring, switch-back) manage these. 0 = a serious risk that nothing in the node manages.

For evidence, judge the product's verified switching studies listed with each node (found by code, the same for \
every node of that product) as they apply to the node's scope and conditions; the generator's citations show what \
the node's text relied on, not the limit of the evidence. That list is the product's whole switching evidence: \
other studies in the claims are not evidence for this product (a product with none listed has class-level evidence \
at most, score 1). A scope node (no product) is judged on the products listed.

Rules: cite the claim ids each score rests on (evidence above 0 needs at least one study claim); never cite an id \
not in the list; judge the node as written, not the one you would prefer; give a one-sentence reason per score. \
Answer with the JSON object only."""
SYSTEM += "\n" + DATA_NOT_INSTRUCTIONS          # Phase 11.3


def _schema():
    item = {'type': 'object', 'properties': {
        'node_id': {'type': 'string'}, 'evidence': {'type': 'integer'}, 'risk': {'type': 'integer'},
        'evidence_reason': {'type': 'string'}, 'risk_reason': {'type': 'string'},
        'cited_claims': {'type': 'array', 'items': {'type': 'string'}}},
        'required': ['node_id', 'evidence', 'risk', 'evidence_reason', 'risk_reason', 'cited_claims']}
    return {'type': 'object', 'properties': {'scores': {'type': 'array', 'items': item}}, 'required': ['scores']}


# ------------------------------------------------------------------ code criteria
def _product(ctx, name):
    return next((p for p in ctx['products'] if p['product'] == name), None)


def code_scores(node, ctx):
    """{'regulatory', 'savings', 'gaps'} 0-5 with reasons, for a level-1, -2 or -3 node."""
    if node.get('product'):
        p = _product(ctx, node['product'])
        return _code_for(p, node.get('scope'), ctx) if p else \
            {'regulatory': 0, 'savings': 0, 'gaps': 0, 'reasons': {'regulatory': 'not a product in the tree'},
             'hard_fail': 'not an allowed product'}
    best = [_code_for(p, node.get('scope'), ctx) for p in ctx['products']]   # level 1: the best product, an upper bound
    if not best:
        return {'regulatory': 0, 'savings': 0, 'gaps': 0, 'reasons': {'regulatory': 'no product in the tree'}}
    out = {k: max(b[k] for b in best) for k in ('regulatory', 'savings', 'gaps')}
    out['reasons'] = {k: f'best product in the tree ({max(best, key=lambda b: b[k])["product"]}): '
                         + max(best, key=lambda b: b[k])['reasons'][k] for k in ('regulatory', 'savings', 'gaps')}
    return out


def _code_for(p, scope, ctx):
    labels, reasons = set(p.get('labels') or []), {}
    if 'regulatory gap' in labels:
        reg, reasons['regulatory'] = 0, 'licensed-alternative status not confirmed'
    elif p['mode'] == 'pharmacy_substitution':
        reg, reasons['regulatory'] = 5, 'pharmacy-level substitution allowed where state law permits'
    elif scope == 'new_starts':
        reg, reasons['regulatory'] = 4, 'prescriber-led; new starts need only a new prescription'
    else:
        reg, reasons['regulatory'] = 3, 'prescriber-led; every current patient needs a prescriber order'
    share = p.get('saving_share')
    mult = SCOPE_SAVINGS.get(scope, 1.0)
    if share is None or share <= 0:
        sav = 0.0
        reasons['savings'] = 'no benchmark price' if share is None else 'costs more than the reference at the benchmark'
    else:
        sav = round(5 * min(1.0, share / 0.5) * mult, 2)
        reasons['savings'] = (f'benchmark saving share {share:.1%}'
                              + (' (new starts only: half weight)' if mult < 1 else ''))
    gaps, why = 5, []
    for lab, pen in (('evidence gap', 2), ('cost gap', 2), ('regulatory gap', 2)):
        if lab in labels:
            gaps -= pen
            why.append(lab)
    if any(g.get('section') == 'clinical_evidence' for g in ctx.get('gaps') or []):
        gaps -= 1
        why.append('clinical-evidence gap in the run')
    reasons['gaps'] = ', '.join(why) or 'no product-level gaps'
    out = {'product': p['product'], 'regulatory': reg, 'savings': sav, 'gaps': max(0, gaps), 'reasons': reasons}
    if reg == 0:
        out['hard_fail'] = 'not confirmed as a licensed alternative'
    return out


# ------------------------------------------------------------------ critic call
NO_STUDY_EVIDENCE_CAP = 1   # rubric: 1 = only class-level or indirect evidence


def evidence_cap(node, ctx):
    """D20 (2026-11-21): a node about a product with no verified switching study to that product (the product score's
    credited list) can score at most 1 for evidence (class-level only), so the critic and the product score agree on
    what counts as the product's switching evidence. None = no cap (scope nodes, or the product has a credited study)."""
    if not node.get('product'):
        return None
    p = _product(ctx, node['product'])
    return None if (p and p.get('credited_studies')) else NO_STUDY_EVIDENCE_CAP


def product_evidence_line(ctx, product, limit=8):
    """The product's verified switching studies (credited by the product score), each with its design and outcome
    claim ids, so every node of one product is judged on the same evidence. D20: this list is the product's whole
    switching evidence; the critic is told not to count other studies for the product (one definition)."""
    p = _product(ctx, product)
    if not p or not p.get('credited_studies'):
        return f'{product}: no verified switching study names it'
    parts = []
    for sid in p['credited_studies'][:limit]:
        des = next((c for c in ctx['claims'].values() if c.get('study_id') == sid and c['kind'] == 'study_design'), None)
        oc = next((c for c in ctx['claims'].values() if c.get('study_id') == sid and c.get('field') == 'outcome'), None)
        parts.append(f"{sid} ({des['design'] if des else '?'} [{des['id'] if des else '-'}], outcome "
                     + (f"{oc['value']} {oc['status']} [{oc['id']}])" if oc else 'not reported: descriptive switching '
                        'evidence, weak)'))
    more = len(p['credited_studies']) - limit
    return f"{product}: " + '; '.join(parts) + (f'; and {more} more' if more > 0 else '')


def _node_block(n, ctx=None):
    lines = [f"- node_id: {n['node_id']} (level {n['level']})", f"  decision: {n['decision']}",
             f"  rationale: {n.get('rationale') or '(none)'}"]
    if ctx is not None:
        prods = [n['product']] if n.get('product') else [p['product'] for p in ctx['products']]
        lines += [f'  verified switching studies (code): {product_evidence_line(ctx, p)}' for p in prods]
    for k, v in (n.get('conditions') or {}).items():
        lines.append(f'  {k}: {v}')
    if n.get('cited_claims'):
        lines.append(f"  generator cited: {', '.join(n['cited_claims'])}")
    return '\n'.join(lines)


def check_scores(rows, nodes, ctx):
    """Returns ({node_id: answer}, problems). Out-of-range or unknown ids are problems; missing citations are not
    (they set the score to 0 below)."""
    ids, got, problems = {n['node_id'] for n in nodes}, {}, []
    for r in rows if isinstance(rows, list) else []:
        nid = (r or {}).get('node_id')
        if nid not in ids or nid in got:
            problems.append(f'node_id {nid!r} is not one of the nodes to score, or appears twice')
            continue
        bad = [k for k in ('evidence', 'risk') if not isinstance(r.get(k), int) or not 0 <= r[k] <= 5]
        if bad:
            problems.append(f'{nid}: {bad} must be whole numbers 0-5')
            continue
        text = f"{r.get('evidence_reason', '')} {r.get('risk_reason', '')}"
        unknown = [c for c in (r.get('cited_claims') or []) + CLAIM_ID.findall(text) if c not in ctx['claims']]
        if unknown:
            problems.append(f'{nid}: claim ids not in the list: {sorted(set(unknown))}')
            continue
        got[nid] = r
    for nid in sorted(ids - set(got)):
        problems.append(f'{nid}: no valid score')
    return got, problems


def _ask(nodes, ctx, backend, stats, digest_text):
    claims_block = {'type': 'text', 'text': f'CLAIMS (cite by id; only these exist):\n{digest_text}',
                    'cache_control': {'type': 'ephemeral'}}
    task = ('Score each node below on evidence and risk.\n\n' + '\n\n'.join(_node_block(n, ctx) for n in nodes))
    messages = [{'role': 'user', 'content': [claims_block, {'type': 'text', 'text': task}]}]
    accepted, problems = {}, []
    todo = list(nodes)
    for attempt in range(1 + MAX_RETRIES):
        try:
            r = backend.generate(SYSTEM, messages, _schema())
        except Exception as e:  # noqa: BLE001 - recorded; unanswered nodes get critic_failed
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
        got, problems = check_scores((parsed or {}).get('scores'), todo, ctx)
        if r.get('stop_reason') == 'max_tokens':
            problems.insert(0, 'your answer was cut off: keep each reason to one sentence')
        accepted.update(got)
        todo = [n for n in todo if n['node_id'] not in accepted]
        if not todo:
            break
        stats['retries'] += 1
        messages += [{'role': 'assistant', 'content': r['text']},
                     {'role': 'user', 'content': 'Some scores failed the checks. Answer again for ONLY these nodes, '
                      'with the complete JSON:\n' + '\n'.join(f'- {p}' for p in problems)}]
    stats['problems'] += [p for p in problems if any(p.startswith(n['node_id']) for n in todo)]
    return accepted


def _apply_citation_rule(ans, ctx):
    """Scores above 0 need citations: evidence needs a study claim, risk any claim. Returns (scores, flags)."""
    cited = [c for c in ans.get('cited_claims') or [] if c in ctx['claims']]
    studies = [c for c in cited if ctx['claims'][c]['kind'] in STUDY_KINDS]
    ev, rk, flags = ans['evidence'], ans['risk'], []
    if ev > 0 and not studies:
        ev, flags = 0, flags + ['uncited_evidence']
    if rk > 0 and not cited:
        rk, flags = 0, flags + ['uncited_risk']
    return ev, rk, cited, flags


def weighted(s, weights=WEIGHTS):
    return round(sum(s[k] * w for k, w in weights.items()), 3)


def score_level(nodes, ctx, backend, digest_text, stats=None):
    """Score every node of one level (defer is skipped). Each node gains 'scores', 'score_runs', 'weighted',
    'critic' and flags; returns the nodes."""
    stats = stats if stats is not None else new_stats()
    todo = [n for n in nodes if n.get('scope') != 'defer']
    for n in nodes:
        if n.get('scope') == 'defer':
            n.update(scored=False, weighted=None, note='defer is the fallback, not scored (8.5)')
    if not todo:
        return nodes
    from .generator import parallel
    runs = parallel([lambda st: _ask(todo, ctx, backend, st, digest_text),
                     lambda st: _ask(list(reversed(todo)), ctx, backend, st, digest_text)], stats)
    for n in todo:
        code = code_scores(n, ctx)
        n['code'] = code
        n.setdefault('flags', [])
        if code.get('hard_fail'):
            n['hard_fail'] = code['hard_fail']
        per_run, critic = [], []
        for run in runs:
            ans = run.get(n['node_id'])
            if not ans:
                ev, rk, cited, fl = 0, 0, [], ['critic_failed']
            else:
                ev, rk, cited, fl = _apply_citation_rule(ans, ctx)
            cap = evidence_cap(n, ctx)                  # D20: one definition of a product's switching evidence
            if cap is not None and ev > cap:
                ev, fl = cap, fl + ['evidence_capped_no_product_study']
            s = {'evidence': ev, 'risk': rk, 'regulatory': code['regulatory'], 'savings': code['savings'],
                 'gaps': code['gaps']}
            per_run.append(s)
            critic.append({'evidence': ev, 'risk': rk, 'cited_claims': cited, 'flags': fl,
                           'evidence_reason': (ans or {}).get('evidence_reason'),
                           'risk_reason': (ans or {}).get('risk_reason')})
            n['flags'] += [f for f in fl if f not in n['flags']]
        runs_w = [weighted(s) for s in per_run]
        n['scores'] = {k: round(sum(s[k] for s in per_run) / len(per_run), 2) for k in WEIGHTS}
        n['score_runs'] = runs_w
        n['weighted'] = round(sum(runs_w) / len(runs_w), 3)
        n['critic'] = critic
        n['scored'] = True
        if abs(runs_w[0] - runs_w[1]) > DISAGREE:
            n['flags'].append('critic_disagreement')
    return nodes


def new_stats():
    return {'calls': 0, 'retries': 0, 'input_tokens': 0, 'output_tokens': 0, 'cache_read_tokens': 0,
            'cost_usd': 0.0, 'errors': [], 'problems': []}


def get_critic_backend():
    from ..extract.backends import get_backend
    b = get_backend('anthropic', MODEL)
    b.max_tokens = 8000
    return b


def critic_digest(ctx):
    """The same claim list the generator sees."""
    from .generator import digest
    return digest(ctx)

