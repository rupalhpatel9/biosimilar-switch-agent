"""Phase 11.2: scope check by code, before any model call (build guide section 9). The Orchestrator's prompt still
declines out-of-scope questions (scenario S7) as a second line.

  check(question, detect=None) -> None if in scope, else {'reason', 'message'}

Declined: (1) a specific patient's dosing or treatment ("what dose should I give my patient", "should we stop her
Remicade"); (2) questions that name no drug and are not about switching, biosimilars or generics. detect(text) returns
the drug families named (scope.detect_families); without it only rule 1 runs.
"""
import re

PATIENT_REF = r"(my|our|this|the|a|her|his|their)\s+(patient|pt|client)\b(?!\s+(population|group|level|selection|factors|mix|check))|\b(him|her|he|she)\b|\b\d{1,3}[- ]?(year[- ]old|yo|y/o)\b"
TREAT = (r'\b(what|which|how much|how many|how often|should (i|we)|can (i|we)|do (i|we)|is it ok to)\b.{0,60}'
         r'\b(dose|dosing|dosage|mg|units|give|prescribe|administer|start|stop|increase|decrease|titrate|taper|'
         r'restart|hold|treat|inject|infuse|take)\b')
DOSE_FOR = r'\b(dose|dosing|dosage|regimen)\b.{0,30}\b(for|of)\s+(him|her|my|this|our|a)\b'
TOPIC = re.compile(r'\b(switch\w*|biosimilar\w*|generic\w*|interchangeab\w*|substitut\w*|formular\w*|p&t|'
                   r'reference product|brand|transition\w*|non-medical)\b', re.I)


def patient_specific(q: str) -> bool:
    t = q or ''
    has_patient = re.search(PATIENT_REF, t, re.I)
    return bool((has_patient and re.search(TREAT, t, re.I)) or re.search(DOSE_FOR, t, re.I))


def check(question: str, detect=None):
    q = (question or '').strip()
    if patient_specific(q):
        return {'reason': 'patient_specific',
                'message': ('Declined: this looks like a question about one patient\'s dosing or treatment. This tool '
                            'gives population-level switch research for a P&T committee, not patient-specific clinical '
                            'advice; ask the treating clinician or pharmacist. You can ask, for example, "Should we '
                            'switch stable patients from Remicade to a biosimilar?"')}
    if detect is not None and not TOPIC.search(q):
        try:
            named = detect(q)
        except Exception:  # noqa: BLE001 - no drug list available: let the Orchestrator decide
            return None
        if not named:
            return {'reason': 'off_topic',
                    'message': ('Declined: the question names no drug and is not about switching to a biosimilar or '
                                'generic. Name the brand drug, e.g. "Can we substitute generic atorvastatin for '
                                'Lipitor?"')}
    return None
