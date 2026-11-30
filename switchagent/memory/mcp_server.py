"""Phase 10.4: read-only MCP server over the dossier history (long-term memory). Standard input/output transport.

  .venv/bin/python -m switchagent.memory.mcp_server          # started by an MCP client, e.g. Claude Desktop

Tools (all read-only; population-level data only, so nothing patient-specific can be returned):
  dossier_history(family, reference=None, limit=10)   stored dossiers for a drug, newest first
  get_dossier(dossier_id)                             one stored dossier (recommendation, products, strategy, gaps)
  get_claims(dossier_id, kind=None)                   its cited claims with status, source, quote and date
  freshness(dossier_id)                               re-check its time-sensitive facts now, by code ($0)

Claude Desktop config (claude_desktop_config.json):
  "mcpServers": {"switch-dossier-memory": {"command": "<repo>/.venv/bin/python",
                 "args": ["-m", "switchagent.memory.mcp_server"], "cwd": "<repo>"}}
"""
import json

from . import history as H
from . import reuse as R

NAME = 'switch-dossier-memory'
SUMMARY_KEYS = ('schema', 'session_id', 'question', 'drug', 'recommendation', 'products', 'gaps', 'labels', 'memory')


def _clean(o):
    return json.loads(json.dumps(o, default=str))


def dossier_history(family: str, reference: str = None, limit: int = 10) -> list:
    """Stored dossiers for a drug family (e.g. "infliximab"), optionally one reference product, newest first."""
    rows = H.history(family.strip().lower(), reference, limit=max(1, min(int(limit), 50)))
    return _clean([{k: r.get(k) for k in ('dossier_id', 'created_at', 'reference', 'question', 'level', 'best_product',
                                          'source')} for r in rows])


def get_dossier(dossier_id: str, full: bool = False) -> dict:
    """One stored dossier. full=False returns the summary parts (recommendation, products, gaps); full=True adds the
    written sections, strategy tree, cost table, state rules and citations."""
    row = H.get(dossier_id)
    if row is None:
        return {'error': 'no stored dossier with this id'}
    d = row['dossier']
    out = d if full else {k: d.get(k) for k in SUMMARY_KEYS}
    return _clean(dict(out, stored_at=row['created_at'], source=row['source']))


def get_claims(dossier_id: str, kind: str = None) -> list:
    """Cited claims of a stored dossier; kind filters (regulatory, study_field, savings, state_rule, ...)."""
    return _clean(H.claims(dossier_id, kind))


def freshness(dossier_id: str) -> dict:
    """Re-check the stored dossier's time-sensitive facts (FDA status, prices, state rules, verified studies) against
    the tables now, by code only. Returns its age, what changed and whether to reuse it or rebuild."""
    return _clean(R.recheck(dossier_id))


TOOLS = (dossier_history, get_dossier, get_claims, freshness)


def build():
    """The MCP server with the four read-only tools. Works with the mcp SDK 2.x (MCPServer) and 1.x (FastMCP)."""
    try:
        from mcp.server.mcpserver import MCPServer as Server
    except ImportError:
        from mcp.server.fastmcp import FastMCP as Server
    server = Server(NAME)
    for fn in TOOLS:
        server.tool()(fn)
    return server


if __name__ == '__main__':
    build().run()
