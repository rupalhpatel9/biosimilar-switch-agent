#!/usr/bin/env bash
# Phase 2 embedding steps, in order. Stops at the first failure. Log: reports/embedding_phase_<time>.log
#   bash scripts/evidence/run_embedding_phase.sh
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p reports
LOG="reports/embedding_phase_$(date +%Y%m%d_%H%M).log"
exec > >(tee "$LOG") 2>&1

PY=.venv/bin/python
if [ ! -x "$PY" ]; then echo "== creating .venv"; python3 -m venv .venv; fi
echo "== step 2: install requirements (sentence-transformers, psycopg)"
.venv/bin/pip install -q -r requirements.txt

echo "== step 1a: dry run of migration 004 (rolls back)"
$PY scripts/setup/dry_run_migration_004.py | tee /tmp/dry004.txt
grep -q "DRY RUN OK" /tmp/dry004.txt || { echo "dry run failed, stopping"; exit 1; }

if $PY -c "
import sys; sys.path.insert(0,'.')
from switchagent import db
r=db.query(\"SELECT pg_get_functiondef('evidence.create_embedding_table(text,text,text,int)'::regprocedure) AS d\")
sys.exit(0 if 'part smallint' in r[0]['d'] else 1)"; then
  echo "== step 1b: migration 004 already applied, skipping"
else
  echo "== step 1b: apply migration 004"
  $PY scripts/setup/apply_sql.py migrations/004_embedding_parts.sql
fi

echo "== step 3: download PubMedBERT (first run ~438 MB) and embed pending chunks"
$PY scripts/evidence/embed_chunks.py

echo "== step 4: acceptance test"
$PY scripts/retrieval/acceptance_test.py

echo "== done. Log: $LOG"
