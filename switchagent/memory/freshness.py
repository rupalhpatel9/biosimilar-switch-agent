"""Phase 10.1-10.2: freshness rules and "what changed since the last dossier". Code only, $0.

A dossier mixes two kinds of facts (build guide 4.3):
  - stable: verified study results (a published trial does not change). Reused directly; the evidence store and the
    stored extractions/verifications already hold them.
  - time-sensitive: FDA licensure and interchangeability, benchmark prices, NDC listings and entry timing, state
    substitution rules. Never taken from an old dossier: re-read from the tables on every run and every re-check.

A *snapshot* is the time-sensitive part of a dossier plus the ids of the verified studies it could draw on. Comparing
the snapshot of a stored dossier with one taken now says whether the stored dossier is still current.

  snapshot_from_dossier(d)                 from a stored dossier (back-filled dossiers have no study ids)
  snapshot_from_session(session, studies)  from a finished run (the run's code checks and calculators)
  snapshot_now(family, path, reference)    a code-only re-check: resolver, FDA checks, calculators, stored studies
  compare(old, new)                        -> list of changes
  review(dossier_row, now)                 -> age, changes and the recommendation (open the stored one or rebuild)
"""
from datetime import date, datetime, timezone

MAX_AGE_DAYS = 30            # author's decision 2026-11-21: older dossiers are suggested for a rebuild
PRICE_CHANGE = 0.05          # a benchmark price moving more than 5% counts as a change
STATE_RULE_MAX_DAYS = 180    # a state rule older than this is flagged for re-verification

RULES = [
    {'kind': 'study_field / study_design', 'class': 'stable', 'rule': 'reused from the stored extraction and verification'},
    {'kind': 'regulatory', 'class': 'time-sensitive', 'rule': 're-read from the latest loaded Purple / Orange Book'},
    {'kind': 'savings', 'class': 'time-sensitive', 'rule': 're-read from the latest loaded price file; >5% = change'},
    {'kind': 'availability / entry_timing', 'class': 'time-sensitive', 'rule': 're-read from the NDC Directory'},
    {'kind': 'state_rule', 'class': 'time-sensitive',
     'rule': f're-read from the approved state rules; older than {STATE_RULE_MAX_DAYS} days is flagged'},
]


def _n(t):
    return ''.join(ch for ch in str(t or '').lower() if ch.isalnum())


def _price(v):
    v = v.get('mid') if isinstance(v, dict) else v
    return round(float(v), 4) if isinstance(v, (int, float)) else None


def _rule(r):
    return {'substitution': r.get('substitution'), 'prescriber_can_block': r.get('prescriber_can_block'),
            'patient_can_refuse': r.get('patient_can_refuse'), 'notice_days': r.get('notice_days'),
            'as_of': str(r.get('as_of')) if r.get('as_of') else None}


def _snapshot(products, prices, price_as_of, price_source, rules, data_as_of, studies, studies_source):
    return {'products': products, 'prices': prices, 'price_as_of': price_as_of, 'price_source': price_source,
            'state_rules': rules, 'data_as_of': data_as_of or {}, 'studies': studies, 'studies_source': studies_source}


def snapshot_from_dossier(d: dict, studies=None) -> dict:
    """studies: verified study ids known when the dossier was made; None for back-filled dossiers (not recorded)."""
    drug = d.get('drug') or {}
    products = {a.get('brand') or a.get('generic_name'): {'active': bool(a.get('active')),
                                                         'interchangeable': bool(a.get('interchangeable'))}
                for a in drug.get('alternatives') or []}
    ct = d.get('cost_table') or []
    prices = {}
    for r in ct:
        prices[r['alternative']] = _price(r.get('alternative_price'))
        if r.get('reference_price') is not None:
            prices['_reference'] = _price(r.get('reference_price'))
    rules = {r['state']: _rule(r) for r in d.get('state_rules') or []}
    return _snapshot(products, prices, ct[0].get('as_of') if ct else None, ct[0].get('source') if ct else None,
                     rules, drug.get('data_as_of'), sorted(studies) if studies is not None else None,
                     'store' if studies is not None else 'not recorded')


def snapshot_from_session(session, studies) -> dict:
    """From a run's own code checks and calculators (session.plan, session._calc, session.resolved)."""
    plan, calc = session.plan or {}, getattr(session, '_calc', None) or {}
    products = {a.get('brand') or a.get('generic_name'): {'active': bool(a.get('active')),
                                                         'interchangeable': bool(a.get('interchangeable'))}
                for a in plan.get('alternatives') or []}
    sv = calc.get('savings_scenarios') or {}
    prices = {}
    for r in sv.get('results') or []:
        prices[r['alternative']] = _price(r.get('alternative_price'))
        prices['_reference'] = _price(r.get('reference_price'))
    rules = {r['state']: _rule(r) for r in (calc.get('state_rules') or {}).get('rules') or []}
    src = f"{sv.get('source')} ({sv.get('price_label') or 'benchmark'})" if sv.get('source') else None
    return _snapshot(products, prices, sv.get('as_of'), src, rules, (session.resolved or {}).get('data_as_of'),
                     sorted(studies or []), 'store')


def stored_study_ids(family) -> list:
    """Ids of every verified study of the family in the store (same pipeline config the Synthesizer reuses)."""
    from ..synthesizer import data as SD
    return sorted(SD.stored_studies(family, None))


def snapshot_now(family, path, reference, deps=None, studies=None) -> dict:
    """Re-check by code: the same resolver, FDA checks and calculators a run starts with, no model call ($0)."""
    from ..orchestrator import tools as T
    from ..orchestrator.session import MemoryStore, Session
    deps = deps or T.Deps.real()
    s = Session.start(f'Re-check of the stored dossier for {reference}', store=MemoryStore())
    obs = T.do_resolve_drug(s, deps, reference)
    if obs.get('status') not in ('EXACT', 'CONFIRMED') or (s.resolved or {}).get('family') != family:
        raise ValueError(f'{reference} no longer resolves to {family} ({obs.get("status")})')
    snap = snapshot_from_session(s, stored_study_ids(family) if studies is None else studies)
    snap['checked_at'] = datetime.now(timezone.utc).isoformat(timespec='seconds')
    snap['cost_usd'] = s.totals['cost_usd']            # code only: 0
    return snap


def compare(old: dict, new: dict) -> list:
    """Changes in time-sensitive facts and in the verified evidence, as [{'kind','what','old','new'}]."""
    ch = []
    add = lambda kind, what, o=None, n=None: ch.append({'kind': kind, 'what': what, 'old': o, 'new': n})  # noqa: E731
    op, np_ = old.get('products') or {}, new.get('products') or {}
    for p in sorted(set(np_) - set(op)):
        add('products', f'{p} is a new alternative', None, np_[p])
    for p in sorted(set(op) - set(np_)):
        add('products', f'{p} is no longer listed as an alternative', op[p], None)
    for p in sorted(set(op) & set(np_)):
        for k, label in (('interchangeable', 'interchangeability'), ('active', 'marketing status')):
            if op[p].get(k) != np_[p].get(k):
                add('regulatory', f'{p}: {label} changed', op[p].get(k), np_[p].get(k))
    oa, na = old.get('data_as_of') or {}, new.get('data_as_of') or {}
    for k in sorted(set(oa) | set(na)):
        if oa.get(k) != na.get(k) and oa.get(k) and na.get(k):
            add('data', f'{k.replace("_", " ").title()} release', oa.get(k), na.get(k))
    opr, npr = old.get('prices') or {}, new.get('prices') or {}
    for p in sorted(set(opr) | set(npr)):
        o, n = opr.get(p), npr.get(p)
        name = 'reference product' if p == '_reference' else p
        if o is None and n is not None:
            add('prices', f'{name} now has a benchmark price', None, n)
        elif o is not None and n is None:
            add('prices', f'{name} no longer has a benchmark price', o, None)
        elif o and n and abs(n - o) / o > PRICE_CHANGE:
            add('prices', f'{name} benchmark price changed by {(n - o) / o:+.1%}', o, n)
    if old.get('price_as_of') and new.get('price_as_of') and old['price_as_of'] != new['price_as_of']:
        add('data', 'price file', old['price_as_of'], new['price_as_of'])
    osr, nsr = old.get('state_rules') or {}, new.get('state_rules') or {}
    for st in sorted(set(osr) | set(nsr)):
        o, n = osr.get(st), nsr.get(st)
        if o is None or n is None:
            add('state_rules', f'{st} rule {"added" if o is None else "removed"}', o, n)
            continue
        diff = [k for k in ('substitution', 'prescriber_can_block', 'patient_can_refuse', 'notice_days') if o.get(k) != n.get(k)]
        if diff:
            add('state_rules', f'{st} rule changed ({", ".join(diff)})', {k: o.get(k) for k in diff},
                {k: n.get(k) for k in diff})
    if old.get('studies') is not None and new.get('studies') is not None:
        more = sorted(set(new['studies']) - set(old['studies']))
        if more:
            add('evidence', f'{len(more)} newly verified stud{"y" if len(more) == 1 else "ies"} in the store',
                None, more[:10])
    return ch


def notes(new: dict, today: date = None) -> list:
    """Freshness flags that are not changes (e.g. a state rule past its re-verification age)."""
    today = today or date.today()
    out = []
    for st, r in sorted((new.get('state_rules') or {}).items()):
        try:
            age = (today - date.fromisoformat(str(r.get('as_of'))[:10])).days
        except (TypeError, ValueError):
            continue
        if age > STATE_RULE_MAX_DAYS:
            out.append(f'{st} state rule is {age} days old (as of {r.get("as_of")}): re-verify against the practice act')
    return out


def age_days(created_at, now=None) -> int:
    if isinstance(created_at, str):
        created_at = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return max(0, ((now or datetime.now(timezone.utc)) - created_at).days)


def review(row: dict, now_snapshot: dict, now=None) -> dict:
    """row: a stored dossier row (created_at, snapshot). Says what changed and what to do."""
    age = age_days(row['created_at'], now)
    changes = compare(row['snapshot'], now_snapshot)
    material = [c for c in changes if c['kind'] != 'data']        # a new file release alone is not a change of fact
    reasons = []
    if age > MAX_AGE_DAYS:
        reasons.append(f'the stored dossier is {age} days old (more than {MAX_AGE_DAYS})')
    if material:
        reasons.append(f'{len(material)} change{"s" if len(material) > 1 else ""} since it was made')
    evidence_note = None
    if row['snapshot'].get('studies') is None:
        evidence_note = (f"verified studies were not recorded for this dossier; {len(now_snapshot.get('studies') or [])} "
                         'are in the store now')
    return {'dossier_id': str(row['dossier_id']), 'created_at': str(row['created_at']), 'age_days': age,
            'max_age_days': MAX_AGE_DAYS, 'stale': age > MAX_AGE_DAYS, 'changes': changes,
            'notes': notes(now_snapshot) + ([evidence_note] if evidence_note else []),
            'recommend': 'rebuild' if reasons else 'open', 'reasons': reasons,
            'checked_at': now_snapshot.get('checked_at'), 'cost_usd': now_snapshot.get('cost_usd', 0)}
