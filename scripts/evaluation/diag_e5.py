"""Read-only check ($0): why the E5 dossier says Avtozma is prescriber-led while the Purple Book re-check says
interchangeable. Prints the stored dossier's alternatives, the regulatory and state-rule claims, and the Purple Book
rows for tocilizumab. Changes nothing."""
import json, sys
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from switchagent import db
from switchagent.memory import history as H

db.load_env()
for eid in ('E5', 'E4R'):
    sid = json.loads((ROOT / 'reports/phase12b/runs.json').read_text())[eid]['session_id']
    d = H.get(sid)['dossier']
    print(f'===== {eid}')
    print('alternatives:', [(a.get('brand'), a.get('interchangeable'), a.get('active')) for a in d['drug'].get('alternatives') or []])
    print('products:', [(p['product'], p.get('labels')) for p in d.get('products') or []])
    cit = d.get('citations') or []
    reg = [c for c in cit if c.get('kind') == 'regulatory']
    print('regulatory claims:', len(reg))
    for c in reg:
        print('  ', c.get('id'), c.get('status'), '|', (c.get('text') or '')[:110])
    st = [c for c in cit if c.get('kind') == 'state_rule']
    print('state-rule claims:', len(st), [c.get('text', '')[:60] for c in st[:5]])
    print('tree modes:', sorted({(n.get('product'), n.get('mode')) for n in d.get('strategy_tree') or [] if n.get('product')}))
    print('gaps:', [g if isinstance(g, str) else (g.get('section'), str(g.get('text') or g.get('message'))[:90]) for g in d.get('gaps') or []][:12])
print('===== Purple Book (latest), tocilizumab')
for r in db.query("SELECT * FROM fda.latest_pb WHERE lower(proper_name) LIKE 'tocilizumab%' ORDER BY 1"):
    keep = {k: v for k, v in r.items() if v not in (None, '') and any(w in k for w in ('name', 'interch', 'license', 'bla', 'market', 'strength', 'dosage', 'route', 'presentation'))}
    print(json.dumps(keep, default=str))
