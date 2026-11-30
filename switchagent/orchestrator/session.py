"""Phase 5.1: session context for one Orchestrator run.

  from switchagent.orchestrator.session import Session, get_store
  s = Session.start('Is it safe to switch from Remicade to Inflectra?', store=get_store())
  s.add_step('action', tool='search_evidence', args={'query': '...'}, summary={'n': 5})
  if s.stop_reason(): ...

What is kept: the question, resolved drug, plan, every query tried, the evidence used (study -> extraction id and
verifier verdicts), dossier gaps, every step (thought, tool call, observation) with tokens and cost, and the limits.
It is written to Postgres (agent.session / agent.step, migration 008) after every step, so a crash still leaves an
audit trail. Without the tables (or the database) it falls back to memory and says so (`persisted` is False).

Patient factors (allergies, prior reactions, setting) are held in memory only for the life of the run and are never
written to the database, the step log or any file (build guide 4.3 and section 9).
"""
from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

STATUSES = ('running', 'done', 'needs_user', 'stopped_steps', 'stopped_budget', 'stopped_time', 'error')
STEP_KINDS = ('thought', 'action', 'observation', 'system')
# keys that would carry patient data; refused anywhere in what gets stored
PATIENT_KEYS = {'patient', 'patient_factors', 'patient_name', 'allergies', 'allergy', 'prior_reaction', 'mrn',
                'dob', 'date_of_birth'}
SUMMARY_MAX_CHARS = 4000


@dataclass
class Limits:
    max_steps: int = 12              # tool calls (actions) per run
    max_retries_per_action: int = 3  # the same tool with the same arguments
    max_cost_usd: float = 1.0        # estimated spend per run (Orchestrator + Extractor + Verifier)
    max_seconds: int = 240           # guide target: a dossier in under 4 minutes


@dataclass
class Step:
    step_no: int
    kind: str
    tool: str | None = None
    args: dict | None = None
    summary: dict | None = None
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0
    ms: int = 0
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec='seconds'))


def norm_query(q: str) -> str:
    """Lower case, punctuation (except - and .) to spaces, single spaces: 'CT-P13  switch!' -> 'ct-p13 switch'."""
    return ' '.join(re.sub(r'[^\w\s.\-]', ' ', (q or '').lower()).split())


def check_no_patient_data(obj, path='') -> None:
    """Raise ValueError if any dict key anywhere in obj looks like patient data."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in PATIENT_KEYS:
                raise ValueError(f'patient data must not be stored (key {path}{k!r})')
            check_no_patient_data(v, f'{path}{k}.')
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            check_no_patient_data(v, f'{path}{i}.')


def _trim(summary):
    if summary is None:
        return None
    text = json.dumps(summary, default=str)
    if len(text) <= SUMMARY_MAX_CHARS:
        return json.loads(text)
    return {'truncated': True, 'text': text[:SUMMARY_MAX_CHARS]}


class Session:
    def __init__(self, question: str, store=None, limits: Limits | None = None, models: dict | None = None,
                 patient_factors: dict | None = None, session_id: str | None = None, clock=time.monotonic):
        self.session_id = session_id or str(uuid.uuid4())
        self.question = question
        self.status = 'running'
        self.resolved: dict | None = None
        self.plan: dict | None = None
        self.tried_queries: list[dict] = []
        self.evidence: dict = {}
        self.gaps: list[dict] = []
        self.steps: list[Step] = []
        self.limits = limits or Limits()
        self.models = models or {}
        self.error: str | None = None
        self.totals = {'steps': 0, 'actions': 0, 'input_tokens': 0, 'output_tokens': 0, 'cost_usd': 0.0}
        self._retries: dict[str, int] = {}
        self._clock = clock
        self._t0 = clock()
        self.patient_factors = dict(patient_factors or {})   # memory only, never stored
        self._products = None                                # D1 product evidence (memory, Phase 8 product score)
        self._calc = None                                    # calculator results (memory; latest savings run)
        self._studies: dict = {}                             # extracted + verified study details (memory, 8.1)
        self.store = store if store is not None else MemoryStore()
        self.persisted = getattr(self.store, 'persistent', False)

    @classmethod
    def start(cls, question, store=None, **kw) -> 'Session':
        s = cls(question, store=store, **kw)
        s.save()
        return s

    # ---- recording --------------------------------------------------------------------------------------------
    def add_step(self, kind, tool=None, args=None, summary=None, input_tokens=0, output_tokens=0, cost_usd=0.0,
                 ms=0) -> Step:
        if kind not in STEP_KINDS:
            raise ValueError(f'unknown step kind {kind!r}')
        check_no_patient_data(args)
        check_no_patient_data(summary)
        step = Step(len(self.steps) + 1, kind, tool, args, _trim(summary), int(input_tokens or 0),
                    int(output_tokens or 0), round(float(cost_usd or 0), 5), int(ms or 0))
        self.steps.append(step)
        t = self.totals
        t['steps'] += 1
        t['actions'] += kind == 'action'
        t['input_tokens'] += step.input_tokens
        t['output_tokens'] += step.output_tokens
        t['cost_usd'] = round(t['cost_usd'] + step.cost_usd, 5)
        if kind == 'action':
            key = self._retry_key(tool, args)
            self._retries[key] = self._retries.get(key, 0) + 1
        self.store.save_step(self.session_id, asdict(step))
        self.save()
        return step

    def add_cost(self, input_tokens=0, output_tokens=0, cost_usd=0.0):
        """Spend that happens inside a tool (Extractor, Verifier) counts against the run's budget."""
        t = self.totals
        t['input_tokens'] += int(input_tokens or 0)
        t['output_tokens'] += int(output_tokens or 0)
        t['cost_usd'] = round(t['cost_usd'] + float(cost_usd or 0), 5)

    def record_query(self, query, tool='search_evidence', n_results=None, note=None):
        self.tried_queries.append({'query': query, 'normalized': norm_query(query), 'tool': tool,
                                   'n_results': n_results, 'note': note, 'after_step': len(self.steps)})

    def already_tried(self, query, tool='search_evidence') -> bool:
        n = norm_query(query)
        return any(q['normalized'] == n and q['tool'] == tool for q in self.tried_queries)

    def add_evidence(self, study_id, **info):
        check_no_patient_data(info)
        self.evidence.setdefault(study_id, {}).update(info)

    def add_gap(self, section, reason):
        if not any(g['section'] == section and g['reason'] == reason for g in self.gaps):
            self.gaps.append({'section': section, 'reason': reason})

    # ---- limits -----------------------------------------------------------------------------------------------
    @staticmethod
    def _retry_key(tool, args):
        return f'{tool}:{json.dumps(args or {}, sort_keys=True, default=str)}'

    def can_call(self, tool, args) -> bool:
        """False once the same tool with the same arguments has run max_retries_per_action times."""
        return self._retries.get(self._retry_key(tool, args), 0) < self.limits.max_retries_per_action

    def elapsed(self) -> float:
        return self._clock() - self._t0

    def stop_reason(self) -> str | None:
        """The status to stop with if a limit has been reached, else None."""
        if self.totals['actions'] >= self.limits.max_steps:
            return 'stopped_steps'
        if self.totals['cost_usd'] >= self.limits.max_cost_usd:
            return 'stopped_budget'
        if self.elapsed() >= self.limits.max_seconds:
            return 'stopped_time'
        return None

    def finish(self, status='done', error=None):
        if status not in STATUSES:
            raise ValueError(f'unknown status {status!r}')
        self.status, self.error = status, error
        self.save()

    # ---- storage ----------------------------------------------------------------------------------------------
    def to_row(self) -> dict:
        """What gets stored. Patient factors are left out by construction."""
        row = {'session_id': self.session_id, 'question': self.question, 'status': self.status,
               'resolved': self.resolved, 'plan': self.plan, 'tried_queries': self.tried_queries,
               'evidence': self.evidence, 'gaps': self.gaps, 'limits': asdict(self.limits),
               'totals': dict(self.totals, seconds=round(self.elapsed(), 1)), 'models': self.models,
               'error': self.error}
        check_no_patient_data(row)
        return row

    def save(self):
        self.store.save_session(self.to_row())


class MemoryStore:
    """For tests, and the fallback when migration 008 is not applied."""
    persistent = False

    def __init__(self):
        self.sessions, self.steps = {}, {}

    def save_session(self, row):
        self.sessions[row['session_id']] = json.loads(json.dumps(row, default=str))

    def save_step(self, session_id, step):
        self.steps.setdefault(session_id, []).append(json.loads(json.dumps(step, default=str)))

    def load(self, session_id):
        row = self.sessions.get(session_id)
        return None if row is None else dict(row, steps=list(self.steps.get(session_id, [])))


_JSON_COLS = ('resolved', 'plan', 'tried_queries', 'evidence', 'gaps', 'limits', 'totals', 'models')


class PgStore:
    """agent.session / agent.step in Supabase (migration 008)."""
    persistent = True

    def __init__(self, db=None):
        if db is None:
            from .. import db as _db
            db = _db
        self.db = db

    def table_ready(self) -> bool:
        return bool(self.db.query("SELECT to_regclass('agent.step') AS t")[0]['t'])

    def save_session(self, row):
        cols = ['session_id', 'question', 'status', *_JSON_COLS, 'error']
        vals = [row['session_id'], row['question'], row['status'],
                *[json.dumps(row[c], default=str) for c in _JSON_COLS], row['error']]
        ph = ['%s', '%s', '%s', *['%s::jsonb'] * len(_JSON_COLS), '%s']
        upd = ', '.join(f'{c} = EXCLUDED.{c}' for c in cols[2:])
        self.db.query(f'INSERT INTO agent.session ({", ".join(cols)}) VALUES ({", ".join(ph)}) '
                      f'ON CONFLICT (session_id) DO UPDATE SET {upd}, updated_at = now() RETURNING 1', vals)

    def save_step(self, session_id, step):
        self.db.query('INSERT INTO agent.step (session_id, step_no, kind, tool, args, summary, input_tokens, '
                      'output_tokens, cost_usd, ms, at) VALUES (%s,%s,%s,%s,%s::jsonb,%s::jsonb,%s,%s,%s,%s,%s) '
                      'ON CONFLICT (session_id, step_no) DO NOTHING RETURNING 1',
                      (session_id, step['step_no'], step['kind'], step['tool'],
                       json.dumps(step['args'], default=str), json.dumps(step['summary'], default=str),
                       step['input_tokens'], step['output_tokens'], step['cost_usd'], step['ms'], step['at']))

    def load(self, session_id):
        rows = self.db.query('SELECT * FROM agent.session WHERE session_id = %s', (session_id,))
        if not rows:
            return None
        steps = self.db.query('SELECT * FROM agent.step WHERE session_id = %s ORDER BY step_no', (session_id,))
        return dict(rows[0], steps=[dict(s) for s in steps])


def get_store():
    """PgStore when the database and migration 008 are there, otherwise MemoryStore (persisted = False)."""
    try:
        s = PgStore()
        if s.table_ready():
            return s
    except Exception:  # noqa: BLE001 - no database: run in memory, the session says so
        pass
    return MemoryStore()
