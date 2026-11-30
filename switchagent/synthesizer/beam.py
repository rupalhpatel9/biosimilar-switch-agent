"""Phase 8.5: the beam controller of the strategy tree (guide 5.2), on LangGraph.

  expand (generator) -> score (critic) -> prune and select (code) -> next level, until depth 3

- Beam width 3, depth 3; no new retrieval inside the tree (claims only).
- Pruning, by code: a hard failure (not a confirmed licensed alternative) at once; a weighted score below 2.5
  (MIN_SCORE), unless the critic's two runs disagree by more than 1 point (`critic_disagreement`): such a branch is
  kept and marked. Pruned nodes stay in the tree with their reason.
- Selection: best weighted score first. Ties (within TIE = 0.2): the lower-risk node (higher risk score) wins; still
  tied, both are kept and marked `tie`, and a tie at the beam's edge keeps the extra node (the committee sees both).
- Defer: when no switch branch at some level reaches 2.5, the tree stops and the outcome is DEFER with the reasons.
- Limits: MAX_SECONDS and MAX_COST_USD for the whole tree (generator + critic); when either is reached before a
  level, the tree stops with what is scored, records `stopped_time` or `stopped_budget`, and the outcome is
  INCOMPLETE (best node so far, shown as cut short) rather than SELECTED.
- Patient fit is not used here: the tree is population-level. "Best for this patient" is chosen by code in 8.6 from
  the kept nodes, excluding products the screener FLAGGED; the models never see patient factors.

The same three step functions run as a LangGraph StateGraph (`engine: langgraph`) or, where LangGraph is not
installed (offline tests), as a plain loop (`engine: loop`); the result says which ran.
"""
import time

from . import critic as K
from . import generator as G

WIDTH = 3
DEPTH = 3
MIN_SCORE = 2.5
TIE = 0.2
MAX_SECONDS = 150
MAX_COST_USD = 0.60


# ------------------------------------------------------------------ pruning and selection (pure code)
def _key(n):
    return (-(n.get('weighted') or 0), -(n.get('scores') or {}).get('risk', 0), n['node_id'])


def prune(nodes):
    """Mark hard failures and low scores; returns the survivors (scored nodes only; defer is handled apart)."""
    alive = []
    for n in nodes:
        if not n.get('scored'):
            continue
        if n.get('hard_fail'):
            n.update(status='pruned', reason=f"hard constraint: {n['hard_fail']}")
        elif n['weighted'] < MIN_SCORE and 'critic_disagreement' not in n.get('flags', []):
            n.update(status='pruned', reason=f"weighted score {n['weighted']} below {MIN_SCORE}")
        else:
            if n['weighted'] < MIN_SCORE:
                n['note'] = f"kept despite {n['weighted']} < {MIN_SCORE}: the critic's two runs disagree"
            alive.append(n)
    return alive


def select(alive, width=WIDTH):
    """Order the survivors, mark ties, keep the beam; returns the kept nodes."""
    ranked = sorted(alive, key=_key)
    for a, b in zip(ranked, ranked[1:]):
        if abs(a['weighted'] - b['weighted']) <= TIE:
            ra, rb = a['scores']['risk'], b['scores']['risk']
            if ra == rb:
                for x, y in ((a, b), (b, a)):
                    x.setdefault('tie_with', [])
                    if y['node_id'] not in x['tie_with']:
                        x['tie_with'].append(y['node_id'])
            else:
                hi, lo = (a, b) if ra > rb else (b, a)
                hi['tie_rule'] = f"within {TIE} of {lo['node_id']}; lower risk ranks first"
    ranked = _near_tie_order(ranked)
    kept = ranked[:width]
    if len(ranked) > width and ranked[width]['node_id'] in (ranked[width - 1].get('tie_with') or []):
        kept.append(ranked[width])
        ranked[width]['note'] = 'tie at the beam edge: kept'
    for i, n in enumerate(ranked):
        if n in kept:
            n.update(status='kept', rank=i + 1)
        else:
            n.update(status='pruned', rank=i + 1, reason=f'outside the beam (rank {i + 1} of {len(ranked)})')
    return kept


def _near_tie_order(ranked):
    """Within TIE of each other, the lower-risk node comes first (a stable bubble pass over neighbours)."""
    out = list(ranked)
    changed = True
    while changed:
        changed = False
        for i in range(len(out) - 1):
            a, b = out[i], out[i + 1]
            if abs(a['weighted'] - b['weighted']) <= TIE and b['scores']['risk'] > a['scores']['risk']:
                out[i], out[i + 1] = b, a
                changed = True
    return out


# ------------------------------------------------------------------ the three steps
def new_state(ctx, gen_backend, critic_backend, clock=time.monotonic):
    return {'ctx': ctx, 'digest': G.digest(ctx), 'gen': gen_backend, 'crit': critic_backend, 'clock': clock,
            't0': clock(), 'level': 0, 'frontier': [G.ROOT], 'tree': [], 'new': [],
            'gen_stats': G.new_stats(), 'crit_stats': K.new_stats(), 'stop': None, 'outcome': None, 'log': []}


def cost(state):
    return round(state['gen_stats']['cost_usd'] + state['crit_stats']['cost_usd'], 5)


def step_expand(state):
    lim = _limit(state)
    if lim:
        state['stop'] = lim
        state['new'] = []
        return state
    state['level'] += 1
    t = state['clock']()
    state['new'] = G.expand(state['level'], state['frontier'], state['ctx'], state['gen'], state['gen_stats'])
    state['tree'] += state['new']
    state['log'].append({'agent': 'Thought generator', 'level': state['level'], 'from': 'Beam controller',
                         'to': 'Critic', 'nodes': len(state['new']), 'seconds': round(state['clock']() - t, 1)})
    return state


def step_score(state):
    if not state['new']:
        return state
    t = state['clock']()
    K.score_level(state['new'], state['ctx'], state['crit'], state['digest'], state['crit_stats'])
    state['log'].append({'agent': 'Critic', 'level': state['level'], 'from': 'Thought generator',
                         'to': 'Beam controller', 'scored': sum(1 for n in state['new'] if n.get('scored')),
                         'seconds': round(state['clock']() - t, 1)})
    return state


def step_prune(state):
    new = state['new']
    for n in new:
        if n.get('scope') == 'defer':
            n.update(status='fallback', reason='defer is reported as the fallback, not expanded')
    kept = select(prune(new)) if new else []
    state['log'].append({'agent': 'Beam controller', 'level': state['level'], 'kept': [n['node_id'] for n in kept],
                         'pruned': [n['node_id'] for n in new if n.get('status') == 'pruned']})
    if new and not kept and not state['stop']:
        state['outcome'] = 'DEFER'
        state['defer_reasons'] = [f"{n['node_id']} {n['decision']}: {n.get('reason')}" for n in new
                                  if n.get('status') == 'pruned']
    state['frontier'] = kept
    return state


def _limit(state):
    if state['clock']() - state['t0'] >= MAX_SECONDS:
        return 'stopped_time'
    if cost(state) >= MAX_COST_USD:
        return 'stopped_budget'
    return None


def _go_on(state):
    return bool(state['frontier']) and state['level'] < DEPTH and not state['stop'] and not state['outcome']


# ------------------------------------------------------------------ engines
def build_graph():
    """The LangGraph StateGraph: expand -> score -> prune -> (expand | end)."""
    from typing import Any, TypedDict

    from langgraph.graph import END, StateGraph

    class S(TypedDict):
        s: Any

    g = StateGraph(S)
    g.add_node('expand', lambda x: {'s': step_expand(x['s'])})
    g.add_node('score', lambda x: {'s': step_score(x['s'])})
    g.add_node('prune', lambda x: {'s': step_prune(x['s'])})
    g.set_entry_point('expand')
    g.add_edge('expand', 'score')
    g.add_edge('score', 'prune')
    g.add_conditional_edges('prune', lambda x: 'expand' if _go_on(x['s']) else 'end', {'expand': 'expand', 'end': END})
    return g.compile()


class _LiveLog(list):
    """The tree's log; each entry is also passed to on_log as it is written, so the UI sees hand-offs live."""
    def __init__(self, on_log):
        super().__init__()
        self.on_log = on_log

    def append(self, entry):
        super().append(entry)
        try:
            self.on_log(entry)
        except Exception:  # noqa: BLE001 - logging never stops the tree
            pass


def run_tree(ctx, gen_backend, critic_backend, clock=time.monotonic, engine='auto', on_log=None):
    """Run the whole tree. Returns {'outcome', 'best', 'tree', 'engine', 'stop', 'stats', 'log', ...}.
    on_log(entry), if given, is called for each log entry as it is written."""
    state = new_state(ctx, gen_backend, critic_backend, clock)
    if on_log:
        state['log'] = _LiveLog(on_log)
    used = 'loop'
    if engine in ('auto', 'langgraph'):
        try:
            graph = build_graph()
            used = 'langgraph'
        except ImportError:
            if engine == 'langgraph':
                raise
    if used == 'langgraph':
        state = graph.invoke({'s': state}, config={'recursion_limit': 4 * DEPTH + 4})['s']
    else:
        state = step_prune(step_score(step_expand(state)))
        while _go_on(state):
            state = step_prune(step_score(step_expand(state)))
    return finish(state, used)


def finish(state, engine):
    tree = state['tree']
    leaves = [n for n in tree if n.get('status') == 'kept' and n['level'] == state['level']]
    best = _near_tie_order(sorted(leaves, key=_key))[0] if leaves else None
    complete = state['level'] == DEPTH and not state['stop']
    outcome = state['outcome'] or ('SELECTED' if best and complete else 'INCOMPLETE' if best else 'DEFER')
    if best:
        best['status'] = 'selected'
        for nid in best.get('tie_with') or []:
            other = next(n for n in tree if n['node_id'] == nid)
            other['note'] = 'tied with the selected node: both go to the committee'
    reasons = state.get('defer_reasons') or ([] if best else ['no branch reached the end of the tree'
                                                              + (f" ({state['stop']})" if state['stop'] else '')])
    return {'outcome': outcome, 'best': best, 'tied_with_best': (best or {}).get('tie_with') or [],
            'defer_reasons': reasons if outcome == 'DEFER' else [], 'tree': tree, 'engine': engine,
            'stop': state['stop'], 'depth_reached': state['level'], 'seconds': round(state['clock']() - state['t0'], 1),
            'cost_usd': cost(state), 'stats': {'generator': state['gen_stats'], 'critic': state['crit_stats']},
            'log': state['log'], 'limits': {'width': WIDTH, 'depth': DEPTH, 'min_score': MIN_SCORE, 'tie': TIE,
                                            'max_seconds': MAX_SECONDS, 'max_cost_usd': MAX_COST_USD}}
