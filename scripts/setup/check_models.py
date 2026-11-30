"""Phase 0 / 3.0 check: Claude and the local Ollama models answer, and Ollama returns schema-constrained JSON.

  .venv/bin/python scripts/setup/check_models.py
Reads ANTHROPIC_API_KEY, CLAUDE_MODEL, OLLAMA_HOST from .env. Never prints keys. Read-only (no database).
Writes reports/check_models_<date>.txt
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db  # noqa: E402

db.load_env()
CANDIDATES = ['qwen3.5:9b', 'gemma4:12b']
ACTIVE = os.environ.get('EXTRACTOR_MODEL', 'qwen3.5:9b')
if ACTIVE not in CANDIDATES:
    CANDIDATES.insert(0, ACTIVE)
HOST = os.environ.get('OLLAMA_HOST', 'http://127.0.0.1:11434').rstrip('/')
CLAUDE_MODEL = os.environ.get('CLAUDE_MODEL', 'claude-sonnet-5-5')
out, ok_all = [], True
# A tiny extraction task with a schema, to prove constrained JSON works end to end.
TEXT = 'RESULTS: 482 patients were enrolled and randomised (241 to infliximab originator, 241 to CT-P13 group).'
SCHEMA = {'type': 'object', 'additionalProperties': False, 'required': ['population_size', 'quote'],
          'properties': {'population_size': {'type': 'integer'}, 'quote': {'type': 'string'}}}
PROMPT = ('From the text, give the number of patients randomised and copy the exact words that state it.\n'
          f'Return JSON only.\nTEXT: {TEXT}')
SCHEMA_HINT = '\nJSON schema: ' + json.dumps(SCHEMA)


def p(line=''):
    print(line)
    out.append(line)


def http(method, url, body=None, timeout=300):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body else None,
                                 headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:   # keep the server's own reason, e.g. {"error": "..."}
        raise RuntimeError(f'HTTP {e.code} {e.reason} from {url}: {e.read()[:400].decode(errors="replace")}') from None


def judge(raw: str) -> str:
    try:
        d = json.loads(raw[raw.find('{'):raw.rfind('}') + 1] if '{' in raw else raw)
    except ValueError:
        return f'FAIL: not JSON: {raw[:80]!r}'
    good = d.get('population_size') == 482 and d.get('quote', '') in TEXT and '482' in d.get('quote', '')
    return 'PASS' if good else f'CHECK: {d}'


p(f'== Model check {date.today()}')
# ---------------- Claude
p('\n-- Claude')
if not os.environ.get('ANTHROPIC_API_KEY'):
    p('  SKIPPED: ANTHROPIC_API_KEY is empty in .env (only needed from Phase 3 step 3.7, the Claude comparison)')
else:
    try:
        import anthropic
        t0 = time.time()
        msg = anthropic.Anthropic().messages.create(
            model=CLAUDE_MODEL, max_tokens=200,
            messages=[{'role': 'user', 'content': PROMPT + '\nReply with only a JSON object with keys population_size and quote.'}])
        raw = ''.join(b.text for b in msg.content if getattr(b, 'type', '') == 'text').strip().strip('`').removeprefix('json').strip()
        verdict = judge(raw)
        p(f'  {CLAUDE_MODEL}: {verdict} ({time.time() - t0:.1f}s; tokens in/out {msg.usage.input_tokens}/{msg.usage.output_tokens})')
        ok_all &= verdict == 'PASS'
    except Exception as e:  # noqa: BLE001
        p(f'  FAIL: {type(e).__name__}: {str(e)[:200]}')
        ok_all = False
# ---------------- Ollama
p(f'\n-- Ollama at {HOST}')
try:
    ver = http('GET', f'{HOST}/api/version')['version']
    tags = {m['name']: m for m in http('GET', f'{HOST}/api/tags').get('models', [])}
    p(f'  server version {ver}; models installed: {", ".join(sorted(tags)) or "none"}')
    for name in CANDIDATES:
        if name not in tags:
            if name == ACTIVE:
                p(f'  {name}: NOT PULLED, and it is EXTRACTOR_MODEL in .env (run: ollama pull {name})')
                ok_all = False
            else:
                p(f'  {name}: SKIPPED (not pulled; optional candidate)')
            continue
        size = tags[name].get('size', 0) / 1e9
        t0 = time.time()
        r, mode, errs = None, None, []
        for mode, fmt, prompt in (('schema', SCHEMA, PROMPT), ('json', 'json', PROMPT + SCHEMA_HINT),
                                  ('prompt', None, PROMPT + SCHEMA_HINT)):
            body = {'model': name, 'stream': False, 'options': {'temperature': 0}, 'think': False,
                    'messages': [{'role': 'user', 'content': prompt}]}
            if fmt:
                body['format'] = fmt
            try:
                r = http('POST', f'{HOST}/api/chat', body)
                break
            except RuntimeError as e:
                errs.append(f'{mode}: {e}')
        for e in errs:
            p(f'  {name}: mode {e}')
        if r is None:
            p(f'  {name}: FAIL: no output mode worked')
            ok_all = False
            continue
        verdict = judge(r['message']['content'])
        load = r.get('load_duration', 0) / 1e9
        p(f'  {name} ({size:.1f} GB), output mode {mode}: {verdict} ({time.time() - t0:.1f}s, of which model load {load:.1f}s)')
        ok_all &= verdict == 'PASS'
except urllib.error.URLError as e:
    p(f'  FAIL: cannot reach Ollama ({e.reason}). Is the Ollama app running, or "ollama serve" in a Terminal?')
    ok_all = False

p(f"\n{'ALL CHECKS PASSED' if ok_all else 'SOME CHECKS DID NOT PASS (see above)'}")
rep = ROOT / 'reports' / f'check_models_{date.today()}.txt'
rep.write_text('\n'.join(out) + '\n', encoding='utf-8')
print('Saved', rep)
