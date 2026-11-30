"""Phase 5.0 check: LangChain on this Python, Claude through LangChain with a tool call, and the session tables.

  .venv/bin/python scripts/setup/check_langchain.py

Costs well under $0.01 (two short Claude calls). Never prints keys. Model: ORCHESTRATOR_MODEL in .env
(default claude-sonnet-5-5).
"""
import os
import sys
import time
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent.db import load_env  # noqa: E402

load_env()
ok = True
print(f'Python {sys.version.split()[0]}')

# 1. packages
for p in ('langchain', 'langchain-core', 'langchain-anthropic', 'langgraph', 'anthropic', 'pydantic'):
    try:
        print(f'  {p:20s} {version(p)}')
    except Exception:  # noqa: BLE001
        print(f'  {p:20s} MISSING  ->  .venv/bin/pip install -r requirements.txt')
        ok = False
if not ok:
    raise SystemExit('FAIL: packages missing')

from langchain_anthropic import ChatAnthropic  # noqa: E402
from langchain_core.messages import HumanMessage, ToolMessage  # noqa: E402
from langchain_core.tools import tool  # noqa: E402


@tool
def resolve_drug(name: str) -> str:
    """Resolve a typed drug name to its canonical generic name."""
    return {'remicade': 'infliximab'}.get(name.strip().lower(), 'unknown')


# 2. Claude through LangChain
model = os.environ.get('ORCHESTRATOR_MODEL', 'claude-sonnet-5-5')
if not os.environ.get('ANTHROPIC_API_KEY'):
    raise SystemExit('FAIL: ANTHROPIC_API_KEY is not set in .env')
llm = ChatAnthropic(model=model, max_tokens=300, timeout=60, max_retries=1)   # no temperature: Sonnet 5.5 refuses it
t = time.time()
try:
    r = llm.invoke('Reply with the single word OK.')
    print(f'  hello ({model}): {r.content!r}  {time.time() - t:.1f}s  tokens {r.usage_metadata}')
except Exception as e:  # noqa: BLE001
    raise SystemExit(f'FAIL: Claude call through LangChain: {type(e).__name__}: {e}')

# 3. tool calling (the model chooses the tool; forced tool choice is refused by Sonnet 5.5)
q = HumanMessage('Use the resolve_drug tool to find the generic name of Remicade, then answer in one short sentence.')
bound = llm.bind_tools([resolve_drug])
first = bound.invoke([q])
calls = first.tool_calls
if not calls or calls[0]['name'] != 'resolve_drug':
    raise SystemExit(f'FAIL: no tool call (got {first.content!r})')
out = resolve_drug.invoke(calls[0]['args'])
final = bound.invoke([q, first, ToolMessage(out, tool_call_id=calls[0]['id'])])
text = final.content if isinstance(final.content, str) else ' '.join(
    b.get('text', '') for b in final.content if isinstance(b, dict))
print(f'  tool call: resolve_drug({calls[0]["args"]}) -> {out!r}; answer: {text.strip()[:120]!r}')
if 'infliximab' not in text.lower():
    ok = False
    print('  !! the answer does not use the tool result')

# 4. session tables (migration 008)
try:
    from switchagent.orchestrator.session import PgStore
    ready = PgStore().table_ready()
    print('  session tables (migration 008):', 'present' if ready else
          'MISSING -> .venv/bin/python scripts/setup/apply_sql.py migrations/008_agent_session.sql')
    ok = ok and ready
except Exception as e:  # noqa: BLE001
    print(f'  session tables: database not reachable ({type(e).__name__})')
    ok = False

print('PASS' if ok else 'FAIL')
sys.exit(0 if ok else 1)
