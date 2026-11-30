"""Offline tests for the Verifier's claim format (4.0) and code checks (4.1). No network, no database.

  .venv/bin/python -m unittest tests.test_verify_checks -v

Regulatory tests use a fake Purple/Orange Book (FAKE_PB / FAKE_OB below). Its rows are invented test data, not
real FDA statuses.
"""
import json
import re
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from switchagent.verify.checks import check_claim, check_study_field  # noqa: E402
from switchagent.verify.claims import Claim, Source, fields_to_claims, regulatory_claim  # noqa: E402

ABSTRACT = ('METHODS: Patients on stable treatment with infliximab originator were randomised in a 1:1 ratio to either '
            'continued infliximab originator or to switch to CT-P13 treatment. FINDINGS: 482 patients were enrolled '
            'and randomised. 408 were included in the per-protocol set. Disease worsening occurred in 26% of '
            'patients in the infliximab originator group and 30% in the CT-P13 group. Adverse events leading to '
            'discontinuation, nine [4%] vs eight [3%], respectively. INTERPRETATION: Switching from infliximab '
            'originator to CT-P13 was not inferior to continued treatment with infliximab originator. However, the '
            'study was not powered to show non-inferiority in individual diseases.')
SRC = Source(doc_id=1, chunk_id=1, study_id='PMID:1', families=['infliximab'])


def sf(field, value, quote, src=SRC):
    return Claim(claim_id=f'PMID:1:{field}', type='study_field', text='t', field=field, value=value, quote=quote,
                 source=src)


class ClaimFormat(unittest.TestCase):
    def test_fields_to_claims_skips_not_reported(self):
        fields = {'population_size': {'value': 482, 'quote': '482 patients were enrolled and randomised'},
                  'funding_source': {'value': 'not reported', 'quote': None},
                  'outcome': {'value': 'PASS', 'quote': 'x'}}
        claims = fields_to_claims('PMID:1', fields, SRC)
        self.assertEqual([c.field for c in claims], ['population_size', 'outcome'])
        self.assertIn('482 patients', claims[0].text)
        self.assertTrue(claims[1].text.startswith('The authors concluded'))

    def test_regulatory_claim_text(self):
        c = regulatory_claim('R1', 'Renflexis', 'interchangeable', 'Remicade')
        self.assertEqual(c.text, 'Renflexis is designated interchangeable with Remicade.')
        self.assertTrue(c.time_sensitive)
        with self.assertRaises(ValueError):
            regulatory_claim('R2', 'X', 'cheaper')


class StudyFieldChecks(unittest.TestCase):
    def test_true_claim_goes_to_model(self):
        r = check_study_field(sf('population_size', 482, '482 patients were enrolled and randomised'), ABSTRACT)
        self.assertIsNone(r.status)
        self.assertTrue(r.needs_model)

    def test_fake_quote_is_not_found(self):
        r = check_study_field(sf('population_size', 482, '482 patients completed the study'), ABSTRACT)
        self.assertEqual(r.status, 'NOT_FOUND')

    def test_planted_wrong_number(self):
        r = check_study_field(sf('population_size', 500, '482 patients were enrolled and randomised'), ABSTRACT)
        self.assertEqual(r.status, 'UNSUPPORTED')

    def test_planted_calculated_rate(self):      # 9 + 8 of 482 = 3.5%: not stated in the quote
        q = 'Adverse events leading to discontinuation, nine [4%] vs eight [3%], respectively'
        self.assertEqual(check_study_field(sf('discontinuation_rate', 3.5, q), ABSTRACT).status, 'UNSUPPORTED')
        self.assertTrue(check_study_field(sf('discontinuation_rate', 3.0, q), ABSTRACT).needs_model)

    def test_planted_wrong_product(self):
        q = 'to switch to CT-P13 treatment'
        self.assertEqual(check_study_field(sf('switch_to', 'SB2', q), ABSTRACT).status, 'UNSUPPORTED')
        self.assertTrue(check_study_field(sf('switch_to', 'CT-P13', q), ABSTRACT).needs_model)

    def test_switch_must_be_shown(self):
        r = check_study_field(sf('switch_to', 'CT-P13', '30% in the CT-P13 group'), ABSTRACT)
        self.assertEqual(r.status, 'UNSUPPORTED')

    def test_wrong_drug_family(self):
        r = check_study_field(sf('drug_family', 'adalimumab', 'infliximab originator'), ABSTRACT)
        self.assertEqual(r.status, 'UNSUPPORTED')

    def test_hedged_pass_is_flagged_for_the_model(self):
        q = ('Switching from infliximab originator to CT-P13 was not inferior to continued treatment with infliximab '
             'originator. However, the study was not powered to show non-inferiority in individual diseases.')
        r = check_study_field(sf('outcome', 'PASS', q), ABSTRACT)
        self.assertTrue(r.needs_model)
        self.assertIn('negation_in_quote', r.flags)
        self.assertIn('pass_claim_but_quote_hedged_or_negative', r.flags)

    def test_negative_claim_on_positive_quote_is_flagged(self):
        q = 'Switching from infliximab originator to CT-P13 was not inferior'
        r = check_study_field(sf('outcome', 'FAIL', q), ABSTRACT)
        self.assertTrue(r.needs_model)
        self.assertIn('negation_in_quote', r.flags)

    def test_no_source_text(self):
        self.assertEqual(check_study_field(sf('population_size', 482, '482'), '').status, 'NOT_FOUND')


class GoldSetPassesCodeChecks(unittest.TestCase):
    """Every reviewed gold answer is true by definition, so the code checks must never reject one."""

    def test_gold_v1(self):
        gold, abstracts = ROOT / 'docs' / 'gold' / 'gold_v1.jsonl', ROOT / 'docs' / 'gold' / 'abstracts.json'
        if not gold.exists():
            self.skipTest('gold_v1.jsonl not present')
        A = {a['study_id']: a for a in json.loads(abstracts.read_text())}
        rejected = []
        for line in gold.read_text().splitlines():
            g = json.loads(line)
            a = A[g['study_id']]
            src = Source(doc_id=a['doc_id'], chunk_id=a['chunk_id'], study_id=g['study_id'], families=a['families'] or [])
            for c in fields_to_claims(g['study_id'], g['fields'], src):
                r = check_study_field(c, a['chunk_text'])
                if r.status is not None:
                    rejected.append(f'{c.claim_id}: {r.status} {r.reason}')
        self.assertEqual(rejected, [])


# ---------------------------------------------------------------- regulatory, against a fake FDA table
FAKE_PB = [   # invented rows for tests only
    {'bla_number': '1', 'product_number': '001', 'proprietary_name': 'Refmab', 'proper_name': 'testmab',
     'license_type': '351(a)', 'is_interchangeable': False, 'marketing_status': 'Rx', 'licensure': 'Licensed',
     'ref_product_proper_name': None, 'ref_product_proprietary_name': None, 'interchangeable_approval_date': None},
    {'bla_number': '2', 'product_number': '001', 'proprietary_name': 'Simmab', 'proper_name': 'testmab-aaaa',
     'license_type': '351(k) Biosimilar', 'is_interchangeable': False, 'marketing_status': 'Rx',
     'licensure': 'Licensed', 'ref_product_proper_name': 'testmab', 'ref_product_proprietary_name': 'Refmab',
     'interchangeable_approval_date': None},
    {'bla_number': '3', 'product_number': '001', 'proprietary_name': 'Swapmab', 'proper_name': 'testmab-bbbb',
     'license_type': '351(k) Interchangeable', 'is_interchangeable': True, 'marketing_status': 'Rx',
     'licensure': 'Licensed', 'ref_product_proper_name': 'testmab', 'ref_product_proprietary_name': 'Refmab',
     'interchangeable_approval_date': '2025-01-01'},
    {'bla_number': '4', 'product_number': '001', 'proprietary_name': 'Mixmab', 'proper_name': 'testmab-cccc',
     'license_type': '351(k) Interchangeable', 'is_interchangeable': True, 'marketing_status': 'Rx',
     'licensure': 'Licensed', 'ref_product_proper_name': 'testmab', 'ref_product_proprietary_name': 'Refmab',
     'interchangeable_approval_date': '2025-01-01'},
    {'bla_number': '4', 'product_number': '002', 'proprietary_name': 'Mixmab', 'proper_name': 'testmab-cccc',
     'license_type': '351(k) Biosimilar', 'is_interchangeable': False, 'marketing_status': 'Rx',
     'licensure': 'Licensed', 'ref_product_proper_name': 'testmab', 'ref_product_proprietary_name': 'Refmab',
     'interchangeable_approval_date': None},
    {'bla_number': '5', 'product_number': '001', 'proprietary_name': 'Othermab', 'proper_name': 'othermab-dddd',
     'license_type': '351(k) Biosimilar', 'is_interchangeable': False, 'marketing_status': 'Disc',
     'licensure': 'Licensed', 'ref_product_proper_name': 'othermab', 'ref_product_proprietary_name': 'Otherref',
     'interchangeable_approval_date': None},
]
FAKE_OB = [   # invented rows for tests only
    {'appl_type': 'N', 'trade_name': 'Brandstat', 'ingredient': 'TESTSTATIN CALCIUM'},
    {'appl_type': 'A', 'trade_name': 'TESTSTATIN CALCIUM', 'ingredient': 'TESTSTATIN CALCIUM', 'te_code': 'AB',
     'product_type': 'RX', 'appl_no': '9', 'product_no': '001'},
    {'appl_type': 'N', 'trade_name': 'Lonestat', 'ingredient': 'LONESTATIN'},
]


def fake_query(sql, params):
    if 'ingest_release' in sql:
        return [{'m': '2026-10-01'}]
    if 'latest_pb' in sql:
        rx, name = params
        return [r for r in FAKE_PB if re.search(rx, (r['proprietary_name'] or '').lower())
                or (r['proper_name'] or '').lower() == name.lower()]
    if 'latest_ob' in sql and "appl_type = 'N'" in sql:
        rx, name = params
        return [{'ingredient': r['ingredient']} for r in FAKE_OB if r['appl_type'] == 'N'
                and (re.search(rx, r['trade_name'].lower()) or r['ingredient'].lower() == name.lower())]
    if 'latest_ob' in sql and "appl_type = 'A'" in sql:
        return [r for r in FAKE_OB if r['appl_type'] == 'A' and r['ingredient'] == params[0]
                and r['te_code'].startswith('A') and r['product_type'] == 'RX']
    raise AssertionError('unexpected SQL: ' + sql)


def reg(subject, assertion, obj=None):
    return check_claim(regulatory_claim('R', subject, assertion, obj), query=fake_query)


class RegulatoryChecks(unittest.TestCase):
    def test_planted_false_interchangeability(self):       # the Phase 4 "done when" case
        r = reg('Simmab', 'interchangeable', 'Refmab')
        self.assertEqual(r.status, 'CONTRADICTED')
        self.assertEqual(r.as_of, '2026-10')
        self.assertFalse(r.needs_model)

    def test_true_interchangeability(self):
        self.assertEqual(reg('Swapmab', 'interchangeable', 'Refmab').status, 'VERIFIED')
        self.assertEqual(reg('testmab-bbbb', 'interchangeable').status, 'VERIFIED')   # by proper name

    def test_mixed_presentations_is_partial(self):
        self.assertEqual(reg('Mixmab', 'interchangeable').status, 'PARTIAL')

    def test_reference_product_is_not_interchangeable(self):
        self.assertEqual(reg('Refmab', 'interchangeable').status, 'CONTRADICTED')

    def test_wrong_reference(self):
        r = reg('Othermab', 'biosimilar_of', 'Refmab')
        self.assertEqual(r.status, 'CONTRADICTED')
        self.assertIn('othermab', r.reason)

    def test_biosimilar_of(self):
        self.assertEqual(reg('Simmab', 'biosimilar_of', 'Refmab').status, 'VERIFIED')
        self.assertEqual(reg('Simmab', 'biosimilar_of', 'testmab').status, 'VERIFIED')

    def test_unknown_product(self):
        self.assertEqual(reg('Nosuchmab', 'interchangeable').status, 'NOT_FOUND')

    def test_licensed_but_discontinued(self):
        self.assertEqual(reg('Othermab', 'licensed').status, 'PARTIAL')
        self.assertEqual(reg('Simmab', 'licensed').status, 'VERIFIED')

    def test_no_partial_word_match(self):              # 'Refmab' must not match inside another name
        self.assertEqual(reg('mab', 'interchangeable').status, 'NOT_FOUND')

    def test_ab_rated_generic(self):
        self.assertEqual(reg('Brandstat', 'ab_rated_generic').status, 'VERIFIED')
        self.assertEqual(reg('Lonestat', 'ab_rated_generic').status, 'CONTRADICTED')
        self.assertEqual(reg('Nostat', 'ab_rated_generic').status, 'NOT_FOUND')


if __name__ == '__main__':
    unittest.main()
