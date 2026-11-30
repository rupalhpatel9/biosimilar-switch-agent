"""openFDA drug labels: current label text for a product, by application number."""
from datetime import date

from .http import fetch

BASE = 'https://api.fda.gov/drug/label.json'

# Sections that matter for a switch: indications, dosing, formulation (excipients), presentations, storage,
# warnings, adverse reactions (includes immunogenicity), and clinical studies.
SECTIONS = ['indications_and_usage', 'dosage_and_administration', 'dosage_forms_and_strengths', 'description',
            'inactive_ingredient', 'how_supplied', 'storage_and_handling', 'boxed_warning', 'contraindications',
            'warnings_and_cautions', 'warnings', 'adverse_reactions', 'clinical_studies']


def by_application(app_no: str, limit: int = 10) -> list:
    """Label records (one per SPL set_id, newest version) for an application number such as 'BLA103772'."""
    data = fetch('label', BASE, {'search': f'openfda.application_number:"{app_no}"', 'limit': limit})
    newest = {}
    for r in data.get('results', []) or []:
        sid = r.get('set_id')
        if sid and (sid not in newest or (r.get('effective_time') or '') > (newest[sid].get('effective_time') or '')):
            newest[sid] = r
    return [parse_label(r, app_no) for r in newest.values()]


def parse_label(r: dict, app_no: str) -> dict:
    o = r.get('openfda', {})
    eff = r.get('effective_time') or ''
    try:
        effective = date(int(eff[:4]), int(eff[4:6]), int(eff[6:8]))
    except ValueError:
        effective = None
    sections = {}
    for name in SECTIONS:
        v = r.get(name)
        if v:
            sections[name] = '\n'.join(v) if isinstance(v, list) else str(v)
    return {
        'set_id': r.get('set_id'), 'application': app_no, 'effective': effective,
        'brand': (o.get('brand_name') or [''])[0], 'generic': (o.get('generic_name') or [''])[0],
        'manufacturer': (o.get('manufacturer_name') or [''])[0], 'version': r.get('version'),
        'sections': sections,
    }
