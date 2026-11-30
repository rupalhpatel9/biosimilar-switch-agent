#!/usr/bin/env bash
# Rebuild .venv on the newest installed Python (3.13 or later) that can install requirements.txt.
# Tries newest first and falls back if a package (usually torch) has no build for that version yet.
# The old .venv is kept as .venv-py39 until the new one passes its checks.
#   bash scripts/setup/rebuild_venv.sh            (or force one: PY=/path/to/python3.x bash scripts/setup/rebuild_venv.sh)
set -uo pipefail
cd "$(dirname "$0")/../.."

candidates=()
if [ -n "${PY:-}" ]; then candidates=("$PY"); else
  for v in 3.15 3.14 3.13; do
    for c in "python$v" "/opt/homebrew/bin/python$v" "/usr/local/bin/python$v" \
             "/Library/Frameworks/Python.framework/Versions/$v/bin/python$v"; do
      p="$(command -v "$c" 2>/dev/null)" && { candidates+=("$p"); break; }
    done
  done
  p="$(command -v python3 2>/dev/null)" && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 13))' && candidates+=("$p")
fi
if [ ${#candidates[@]} -eq 0 ]; then
  echo "No Python 3.13 or later found on PATH, in Homebrew, or in /Library/Frameworks."
  echo "Tell me where it is:  PY=/full/path/to/python3.x bash scripts/setup/rebuild_venv.sh"
  exit 1
fi
echo "== Python found: ${candidates[*]}"

if [ -d .venv ] && [ ! -d .venv-py39 ] && grep -q 'version = 3.9' .venv/pyvenv.cfg 2>/dev/null; then
  echo "== keeping old 3.9 environment as .venv-py39"
  mv .venv .venv-py39
fi

ok=""
for PYX in "${candidates[@]}"; do
  echo "== trying $PYX ($("$PYX" -c 'import sys, ssl; print(sys.version.split()[0], "|", ssl.OPENSSL_VERSION)'))"
  [ -d .venv ] && mv .venv ".venv-failed-$(date +%H%M%S)"
  "$PYX" -m venv .venv && .venv/bin/python -m pip install -q --upgrade pip && \
    .venv/bin/pip install -q -r requirements.txt && { ok="$PYX"; break; }
  echo "!! install failed on $PYX, trying the next version"
done
if [ -z "$ok" ]; then
  echo "Install failed on every Python found. The old environment is in .venv-py39: mv .venv-py39 .venv"
  exit 1
fi

set -e
echo "== checks"
.venv/bin/python - <<'PY'
import sys, ssl
assert sys.version_info >= (3, 13), sys.version
print('python', sys.version.split()[0], '|', ssl.OPENSSL_VERSION)
import sentence_transformers, torch, psycopg, transformers
print('sentence-transformers', sentence_transformers.__version__, '| torch', torch.__version__,
      '| transformers', transformers.__version__, '| psycopg', psycopg.__version__)
PY
.venv/bin/python -m unittest -q tests.test_ingest_parsers && echo "parser tests: pass"
.venv/bin/python scripts/evidence/verify_embeddings.py | tail -25
ls -d .venv-failed-* >/dev/null 2>&1 && echo "(failed attempts left in .venv-failed-*; safe to delete)"
echo
echo "== done. New .venv uses $ok. Old 3.9 environment kept in .venv-py39 (delete when happy: rm -rf .venv-py39)."
