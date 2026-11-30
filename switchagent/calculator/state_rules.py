"""State substitution rules (Phase 6.3 data): only rows the author approved are ever returned."""

APPLIES = {'biologic': 'interchangeable_biologic', 'small_molecule': 'ab_rated_generic'}


def get_rules(applies_to=None, state=None):
    from switchagent import db
    sql = ('SELECT state, applies_to, substitution, prescriber_can_block, block_method, patient_notice, '
           'patient_can_refuse, prescriber_notice, notice_days, record_keeping, statute_citation, source_url, '
           "as_of, notes FROM policy.state_substitution WHERE status = 'approved'")
    params = []
    if applies_to:
        sql += ' AND applies_to = %s'
        params.append(applies_to)
    if state:
        sql += ' AND state = %s'
        params.append(state.strip().upper()[:2])
    return db.query(sql + ' ORDER BY state, applies_to', tuple(params))
