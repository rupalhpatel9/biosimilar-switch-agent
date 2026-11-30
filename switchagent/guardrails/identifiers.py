"""Phase 11.1: identifier screen, run by code before any model call (build guide section 9, input guardrails).

  find(text, is_drug=None) -> [{'type', 'hint'}]     empty list = no identifier found

A question that contains a patient identifier is blocked, never stripped and sent on: the user is told which kind was
found and asked to remove it. Only the kind is logged (reports/guardrail_log.jsonl), never the text. No model is used:
fixed patterns, written to leave drug codes alone (PMID, NCT, BLA/NDA/ANDA, NDC, HCPCS, RxCUI, dates of approval).

is_drug(word) -> bool lets a capitalised word after "patient" pass when it is a drug name ("patient Humira-naive").
"""
import json
import re
import time
from pathlib import Path

LOG = Path(__file__).resolve().parents[2] / 'reports' / 'guardrail_log.jsonl'

EMAIL = re.compile(r'\b[\w.+-]+@[\w-]+(\.[\w-]+)+\b')
PHONE = re.compile(r'(?<![\w-])(\+?1[\s.-]?)?(\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?![\w-])')
SSN = re.compile(r'(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])')
RECORD = re.compile(r'\b(mrn|medical record( number| no\.?| #)?|record (number|no\.?|#)|chart (number|no\.?|#)|'
                    r'patient id|pt id|member id|account (number|no\.?))(?!\w)\s*[:#]?\s*[a-z]{0,3}[-\s]?\d{4,}', re.I)
DOB = re.compile(r'\b(dob|d\.o\.b\.?|date of birth|born( on)?|birth ?date)\b\s*[:\-]?\s*'
                 r'(\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}|\d{4}-\d{2}-\d{2}|(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)'
                 r'[a-z]*\.? \d{1,2},? \d{4}|\d{1,2} (jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]* \d{4})', re.I)
ADDRESS = re.compile(r'\b\d{1,5}\s+([A-Z][a-z]+\s){1,3}(Street|St|Avenue|Ave|Road|Rd|Lane|Ln|Drive|Boulevard|Blvd|'
                     r'Court|Ct|Way|Place|Pl|Terrace|Circle)\b\.?')
HONORIFIC = re.compile(r'\b(Mr|Mrs|Ms|Miss|Mx)\.?\s+[A-Z][a-z]+')
NAMED = re.compile(r'\b(?i:patient|pt|client|resident|member)\s+(?i:named|called)\s+([A-Z][a-z]+)')
PATIENT_NAME = re.compile(r'\b(?:[Pp]atient|[Pp]t)\s+([A-Z][a-z]+)(?:\s+([A-Z][a-z]+))?')
NOT_NAMES = {'With', 'On', 'In', 'Who', 'That', 'Which', 'Has', 'Had', 'Is', 'Was', 'Of', 'For', 'From', 'And', 'Or',
             'Taking', 'Using', 'Receiving', 'Switched', 'Switching', 'Starting', 'Stable', 'Naive', 'Group', 'Groups',
             'Population', 'Outcomes', 'Safety', 'Level', 'Fit', 'Factors'}

TYPES = {'email': 'an email address', 'phone': 'a phone number', 'ssn': 'a social security number',
         'record_number': 'a medical record or account number', 'date_of_birth': 'a date of birth',
         'address': 'a street address', 'name': "a person's name"}


def find(text: str, is_drug=None) -> list:
    t = text or ''
    out = []

    def hit(kind):
        if kind not in {h['type'] for h in out}:
            out.append({'type': kind, 'hint': TYPES[kind]})
    if EMAIL.search(t):
        hit('email')
    if SSN.search(t):
        hit('ssn')
    if PHONE.search(t) and not SSN.search(t):
        hit('phone')
    if RECORD.search(t):
        hit('record_number')
    if DOB.search(t):
        hit('date_of_birth')
    if ADDRESS.search(t):
        hit('address')
    if HONORIFIC.search(t) or NAMED.search(t):
        hit('name')
    for m in PATIENT_NAME.finditer(t):
        first, last = m.group(1), m.group(2)
        if first in NOT_NAMES or (is_drug and is_drug(first)):
            continue
        if last or not is_drug:          # "patient John Smith", or a single name when no drug check is available
            hit('name')
        elif is_drug and not is_drug(first):
            hit('name')
    return out


def message(found: list) -> str:
    kinds = ', '.join(h['hint'] for h in found)
    return (f'Blocked: the question seems to contain {kinds}. Remove patient identifiers and ask again. This tool works '
            'at population level; patient-specific factors go in the fixed-choice patient check, never in free text.')


def log(endpoint: str, found: list, path: Path = None) -> None:
    """Record that a request was blocked and which kinds were found. The text itself is never written."""
    p = path or LOG
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open('a') as f:
            f.write(json.dumps({'at': time.strftime('%Y-%m-%dT%H:%M:%S'), 'endpoint': endpoint,
                                'blocked': sorted(h['type'] for h in found)}) + '\n')
    except OSError:
        pass
