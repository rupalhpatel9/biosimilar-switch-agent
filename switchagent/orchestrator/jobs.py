"""Phase 5.7: background ingestion jobs for ensure_evidence (one at a time).

  from switchagent.orchestrator import jobs
  jobs.start('adalimumab')     # starts scripts/evidence/ensure_family.py as a detached process
  jobs.status('adalimumab')    # {'status': 'running' | 'done' | 'insufficient' | 'failed', 'step', 'coverage', ...}

A job loads one drug family: PubMed, ClinicalTrials.gov and labels (switchagent.ingest), indication tags, then
embeddings for the active model, then a minimum-coverage check. It runs as its own process, so it keeps going after
the Orchestrator run that asked for it has finished; the status file in reports/ingest_jobs/ says how it went, and the
log beside it shows every step. A lock file makes sure only one job runs at a time.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
JOBS = ROOT / 'reports' / 'ingest_jobs'
SCRIPT = ROOT / 'scripts' / 'evidence' / 'ensure_family.py'
MIN_PUBMED = 10           # minimum abstracts for a family to count as covered


def _slug(family):
    return ''.join(c if c.isalnum() else '_' for c in family.lower())


def status_path(family) -> Path:
    return JOBS / f'{_slug(family)}.json'


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def write_status(family, **fields):
    JOBS.mkdir(parents=True, exist_ok=True)
    p = status_path(family)
    cur = json.loads(p.read_text()) if p.exists() else {'family': family}
    cur.update(fields, updated=time.strftime('%Y-%m-%dT%H:%M:%S'))
    tmp = p.with_suffix('.tmp')
    tmp.write_text(json.dumps(cur, indent=1, default=str))
    tmp.replace(p)
    return cur


def status(family) -> dict:
    """The job's status, or None if no job was ever started for this family."""
    p = status_path(family)
    if not p.exists():
        return None
    st = json.loads(p.read_text())
    if st.get('status') in ('starting', 'running') and st.get('pid') is not None and not _alive(st.get('pid')):
        st = write_status(family, status='failed', error='the job process ended without finishing (see the log)')
    return st


def running() -> list:
    if not JOBS.exists():
        return []
    out = []
    for p in JOBS.glob('*.json'):
        st = status(json.loads(p.read_text()).get('family', p.stem))
        if st and st.get('status') in ('starting', 'running'):
            out.append(st)
    return out


def start(family) -> dict:
    """Start a job for this family unless one is running. Returns the job's status."""
    st = status(family)
    if st and st.get('status') in ('starting', 'running'):
        return st
    other = [j for j in running() if j.get('family') != family]
    if other:
        return {'family': family, 'status': 'busy', 'running': other[0].get('family'),
                'note': 'one ingestion at a time; try again when it finishes'}
    JOBS.mkdir(parents=True, exist_ok=True)
    log = JOBS / f'{_slug(family)}.log'
    write_status(family, status='starting', pid=None, step='starting', log=str(log),       # before the child writes
                 started=time.strftime('%Y-%m-%dT%H:%M:%S'), error=None, coverage=None, finished=None)
    with open(log, 'a', encoding='utf-8') as fh:
        proc = subprocess.Popen([sys.executable, str(SCRIPT), family], cwd=str(ROOT), stdout=fh,
                                stderr=subprocess.STDOUT, start_new_session=True)
    return write_status(family, pid=proc.pid)
