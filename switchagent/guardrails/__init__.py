"""Phase 11 guardrails: identifier screen, scope check, injected-instruction screen, escalations, sign-off gate.

  screen_question(q, endpoint, detect=None) -> None, or {'error', 'blocked'|'declined', 'message'} to return at once
"""
from . import identifiers, scope_check


def screen_question(question: str, endpoint: str = 'run', detect=None, is_drug=None):
    found = identifiers.find(question, is_drug=is_drug)
    if found:
        identifiers.log(endpoint, found)
        return {'error': identifiers.message(found), 'blocked': [h['type'] for h in found],
                'message': identifiers.message(found)}
    out = scope_check.check(question, detect=detect)
    if out:
        return {'error': out['message'], 'declined': out['reason'], 'message': out['message']}
    return None


def drug_checks():
    """(detect, is_drug) backed by the FDA name list; (None, None) when the database is unavailable."""
    try:
        from .. import scope
        scope.detect_families('Remicade')            # probe: the name list needs the database
        return scope.detect_families, (lambda w: bool(scope.detect_families(w)))
    except Exception:  # noqa: BLE001
        return None, None
