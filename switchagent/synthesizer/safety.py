"""Phase 8.6: safety outputs of the strategy tree (guide 5.2, 5.4, section 9), by code ($0).

- Best overall: the beam controller's selected node (ties reported).
- Lowest-risk strategy: the kept final-level node with the highest risk score (5 = lowest risk), reported whenever it
  is not the best overall.
- Sensitivity check: every kept final-level node re-weighted with risk at 40% (the other criteria scaled down in
  proportion); reports whether the winner changes.
- Recommendation level: DEFER when the tree deferred; otherwise capped at CONDITIONAL when the switch is prescriber-led
  for a biologic (interchangeability not designated), when the best product carries a risk signal (a credited study
  reported FAIL), or when the tree was cut short (INCOMPLETE); otherwise RECOMMEND. Defined before the final check.
  D24 (2026-11-21, after the Phase 12 held-out run): a biologic is also capped at CONDITIONAL when the best product has
  no credited switching study of its own (class-level evidence only), as the X5 expectation required.
- Best for this patient (only when the screener ran): the best kept node whose product the screener did not FLAG;
  if every kept node is flagged, the best-scoring product that is not flagged, marked "not expanded in the tree". A
  FLAGGED product is never the recommendation for this patient. A call-out states what is gained and traded off when
  it differs from the best overall. Patient fit never changes any score.
"""
from .critic import WEIGHTS, weighted

SENSITIVITY_RISK = 0.40


def sensitivity_weights(risk=SENSITIVITY_RISK):
    rest = 1 - WEIGHTS['risk']
    scale = (1 - risk) / rest
    return {k: (risk if k == 'risk' else round(w * scale, 4)) for k, w in WEIGHTS.items()}


def final_nodes(tree_result):
    lvl = tree_result.get('depth_reached')
    return [n for n in tree_result['tree'] if n['level'] == lvl and n.get('status') in ('kept', 'selected')]


def lowest_risk(nodes):
    return max(nodes, key=lambda n: (n['scores']['risk'], n['weighted'], n['node_id'])) if nodes else None


def sensitivity(nodes, best):
    w = sensitivity_weights()
    rescored = sorted(((weighted(n['scores'], w), n) for n in nodes), key=lambda x: (-x[0], x[1]['node_id']))
    if not rescored:
        return None
    top_w, top = rescored[0]
    return {'weights': w, 'winner': top['node_id'], 'winner_decision': top['decision'], 'winner_score': top_w,
            'flips': bool(best) and top['node_id'] != best['node_id'],
            'ranking': [{'node_id': n['node_id'], 'score': s} for s, n in rescored]}


def recommendation_level(tree_result, ctx):
    if tree_result['outcome'] == 'DEFER' or not tree_result.get('best'):
        return 'DEFER', ['no switch strategy reached the minimum score'] + tree_result.get('defer_reasons', [])
    best = tree_result['best']
    reasons = []
    prod = next((p for p in ctx['products'] if p['product'] == best.get('product')), None)
    if tree_result['outcome'] == 'INCOMPLETE':
        reasons.append(f"the strategy tree was cut short ({tree_result.get('stop')})")
    if prod and ctx['drug'].get('path') == 'biologic' and prod.get('mode') != 'pharmacy_substitution':
        reasons.append(f"{prod['product']} is not designated interchangeable: the switch is prescriber-led")
    if prod and 'risk signal' in (prod.get('labels') or []):
        reasons.append(f"a credited study of {prod['product']} reported a negative switching outcome")
    if prod and ctx['drug'].get('path') == 'biologic' and not prod.get('credited_studies'):   # D24
        reasons.append(f"no verified switching study of {prod['product']} itself: the switching evidence is "
                       "class-level only")
    return ('CONDITIONAL', reasons) if reasons else ('RECOMMEND', [])


def _screen_name(product, ctx):
    return 'generic' if ctx['drug'].get('path') == 'small_molecule' else product


def best_for_patient(tree_result, ctx, screen):
    """screen: the Phase 7 screener result ({'screened', 'products': {name: {'status'}}}) or None."""
    if not screen or not screen.get('screened'):
        return None
    fit = {k: v.get('status') for k, v in (screen.get('products') or {}).items()}
    status = lambda p: fit.get(_screen_name(p, ctx), 'UNKNOWN')  # noqa: E731
    best = tree_result.get('best')
    kept = sorted(final_nodes(tree_result), key=lambda n: (-n['weighted'], n['node_id']))
    flagged = sorted({n.get('product') for n in tree_result['tree'] if n.get('product') and status(n['product']) == 'FLAGGED'})
    # The best overall comes first when it is not FLAGGED (the beam's tie rule chose it); then the other kept nodes.
    if best and best.get('product') and status(best['product']) != 'FLAGGED':
        kept = [best] + [n for n in kept if n['node_id'] != best['node_id']]
    pick = next((n for n in kept if n.get('product') and status(n['product']) != 'FLAGGED'), None)
    out = {'fit': {p['product']: status(p['product']) for p in ctx['products']}, 'never_for_this_patient': flagged}
    if pick:
        out.update(node_id=pick['node_id'], decision=pick['decision'], product=pick['product'],
                   fit_status=status(pick['product']), in_tree=True)
    else:
        prod = next((p for p in sorted(ctx['products'], key=lambda p: -p['score']) if status(p['product']) != 'FLAGGED'),
                    None)
        if not prod:
            return dict(out, product=None, note='every product in the comparison is FLAGGED for this patient')
        out.update(node_id=None, decision=None, product=prod['product'], fit_status=status(prod['product']),
                   in_tree=False, note='not expanded in the tree: every kept strategy uses a FLAGGED product')
    same = best and out.get('node_id') == best['node_id']
    out['callout'] = None if same else _callout(best, out, status, ctx)
    return out


def _callout(best, pick, status, ctx):
    if not best:
        return None
    bp = best.get('product')
    gained = f"{pick['product']} ({pick['fit_status']} for this patient) instead of {bp} ({status(bp)})"
    sc = {p['product']: p['score'] for p in ctx['products']}
    traded = (f"product score {sc.get(pick['product'])} against {sc.get(bp)}" if pick['product'] != bp
              else 'same product, different strategy')
    return {'safest_for_this_patient': pick['product'], 'gained': gained, 'traded_off': traded}


def safety_outputs(tree_result, ctx, screen=None):
    nodes = final_nodes(tree_result)
    best = tree_result.get('best')
    low = lowest_risk(nodes)
    level, why = recommendation_level(tree_result, ctx)
    return {'best_overall': best and {'node_id': best['node_id'], 'decision': best['decision'],
                                      'product': best.get('product'), 'scope': best.get('scope'),
                                      'weighted': best['weighted'], 'tied_with': tree_result.get('tied_with_best')},
            'lowest_risk': (None if not low or (best and low['node_id'] == best['node_id']) else
                            {'node_id': low['node_id'], 'decision': low['decision'], 'risk': low['scores']['risk'],
                             'weighted': low['weighted']}),
            'sensitivity': sensitivity(nodes, best),
            'recommendation_level': level, 'level_reasons': why,
            'best_for_patient': best_for_patient(tree_result, ctx, screen),
            'population_only': not (screen and screen.get('screened'))}
