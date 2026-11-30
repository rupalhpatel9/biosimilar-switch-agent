"""ClinicalTrials.gov API v2: search registered studies."""
from .http import fetch

BASE = 'https://clinicaltrials.gov/api/v2/studies'


def search(term: str, page_size: int = 40) -> list:
    """Parsed studies matching a free-text term (full study records)."""
    data = fetch('clinicaltrials', BASE, {'query.term': term, 'pageSize': page_size, 'format': 'json'})
    return [parse_study(s) for s in data.get('studies', [])]


def parse_study(s: dict) -> dict:
    p = s.get('protocolSection', {})
    ident, status = p.get('identificationModule', {}), p.get('statusModule', {})
    desc, design = p.get('descriptionModule', {}), p.get('designModule', {})
    arms, outcomes = p.get('armsInterventionsModule', {}), p.get('outcomesModule', {})
    return {
        'nct_id': ident.get('nctId'),
        'title': ident.get('officialTitle') or ident.get('briefTitle') or '',
        'brief_title': ident.get('briefTitle') or '',
        'status': status.get('overallStatus'),
        'start_date': (status.get('startDateStruct') or {}).get('date'),
        'completion_date': (status.get('completionDateStruct') or {}).get('date'),
        'sponsor': (p.get('sponsorCollaboratorsModule', {}).get('leadSponsor') or {}).get('name'),
        'study_type': design.get('studyType'),
        'phases': design.get('phases') or [],
        'enrollment': (design.get('enrollmentInfo') or {}).get('count'),
        'conditions': p.get('conditionsModule', {}).get('conditions') or [],
        'interventions': [i.get('name') for i in arms.get('interventions', []) if i.get('name')],
        'brief_summary': desc.get('briefSummary') or '',
        'detailed_description': desc.get('detailedDescription') or '',
        'primary_outcomes': [{'measure': o.get('measure'), 'description': o.get('description'), 'time_frame': o.get('timeFrame')}
                             for o in outcomes.get('primaryOutcomes', [])],
        'secondary_outcomes': [{'measure': o.get('measure'), 'description': o.get('description'), 'time_frame': o.get('timeFrame')}
                               for o in outcomes.get('secondaryOutcomes', [])],
    }
