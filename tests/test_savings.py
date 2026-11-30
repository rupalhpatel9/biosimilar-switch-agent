"""Phase 6.5 savings scenarios on hand-computed cases (no database). Expected values worked out by hand."""
import pytest

from switchagent.calculator.savings import (amount_from_description, amount_per_pricing_unit, load_defaults, name_and_role, part_b_amount,
                                            product_prices, scenarios, strength_label)


@pytest.mark.parametrize('args, want', [
    (('40', 'mg/.8mL', 'EA'), (40.0, 'mg')),          # one syringe holds 40 mg
    (('40', 'mg/.8mL', 'ML'), (50.0, 'mg')),          # 40 mg in 0.8 mL
    (('40', 'mg/.4mL', 'ML'), (100.0, 'mg')),
    (('100', '[iU]/mL', 'ML'), (100.0, 'unit')),      # U-100 insulin
    (('10', 'mg/1', 'EA'), (10.0, 'mg')),             # tablet
    (('10; 5', 'mg/1; mg/1', 'EA'), None),            # combination product
    (('10', 'mg/1', 'ML'), None),
    (('', 'mg/1', 'EA'), None),
])
def test_amount_per_pricing_unit(args, want):
    assert amount_per_pricing_unit(*args) == want


@pytest.mark.parametrize('desc, unit, want', [
    ('HUMIRA PEN 40 MG/0.8 ML', 'EA', (40.0, 'mg')),
    ("HUMIRA(CF) PEN CROHN'S-UC-HS STARTER 80 MG/0.8 ML", 'EA', (80.0, 'mg')),
    ('HADLIMA 40 MG/0.8 ML SYRINGE', 'ML', (50.0, 'mg')),
    ('LANTUS 100 UNIT/ML VIAL', 'ML', (100.0, 'unit')),
    ('INSULIN GLARGINE SOLOSTAR U300', 'ML', None),
    ('LIPITOR 10 MG TABLET', 'EA', (10.0, 'mg')),
    ('HUMIRA PEN 40 MG/0.8 ML', 'GM', None),
])
def test_amount_from_description(desc, unit, want):
    assert amount_from_description(desc, unit) == want


def test_kit_without_strength_uses_description():
    rows = [{'product': 'Humira', 'role': 'reference', 'price': 3367.50667, 'pricing_unit': 'EA', 'strength': None,
             'strength_unit': None, 'description': 'HUMIRA 40 MG/0.8 ML SYRINGE', 'ndc11': '1'}]
    out, skipped = product_prices(rows)
    assert out['Humira']['mid'] == pytest.approx(84.18766675) and skipped == []


def test_part_b_amount():
    assert part_b_amount('10 MG') == (10.0, 'mg')
    assert part_b_amount('50 UNITS') == (50.0, 'unit')
    assert part_b_amount('1 ML') is None


def test_strength_label():
    assert strength_label('10', 'mg/1') == '10 mg' and strength_label('2.5', 'mg/1') == '2.5 mg'


def test_prices_per_mg_across_units():
    rows = [{'product': 'Hadlima', 'role': 'alternative', 'price': 628.58, 'pricing_unit': 'ML',
             'strength': '40', 'strength_unit': 'mg/.8mL', 'ndc11': '1', 'source': 'nadac'},       # 628.58 / 50
            {'product': 'Simlandi', 'role': 'alternative', 'price': 498.55, 'pricing_unit': 'EA',
             'strength': '40', 'strength_unit': 'mg/.4mL', 'ndc11': '2', 'source': 'nadac'},       # 498.55 / 40
            {'product': 'Odd', 'role': 'alternative', 'price': 1.0, 'pricing_unit': 'GM',
             'strength': '40', 'strength_unit': 'mg/.4mL', 'ndc11': '3', 'source': 'nadac'}]
    out, skipped = product_prices(rows)
    assert out['Hadlima']['mid'] == pytest.approx(12.5716) and out['Hadlima']['unit'] == 'mg'
    assert out['Simlandi']['mid'] == pytest.approx(12.46375)
    assert skipped == [('3', 'drug amount per pricing unit unknown')]


def test_prices_part_b():
    rows = [{'product': 'Remicade', 'role': 'reference', 'price': 29.856, 'hcpcs_dosage': '10 MG', 'ndc11': 'a'},
            {'product': 'Remicade', 'role': 'reference', 'price': 29.856, 'hcpcs_dosage': '10 MG', 'ndc11': 'b'}]
    out, _ = product_prices(rows)
    assert out['Remicade']['mid'] == pytest.approx(2.9856) and out['Remicade']['n_ndcs'] == 2


def test_prices_per_tablet_by_strength():
    rows = [{'product': 'LIPITOR', 'role': 'reference', 'price': 13.38304, 'pricing_unit': 'EA', 'strength': '10',
             'strength_unit': 'mg/1', 'ndc11': '1'},
            {'product': 'generic', 'role': 'alternative', 'price': 0.018, 'pricing_unit': 'EA', 'strength': '10',
             'strength_unit': 'mg/1', 'ndc11': '2'},
            {'product': 'generic', 'role': 'alternative', 'price': 0.022, 'pricing_unit': 'EA', 'strength': '10',
             'strength_unit': 'mg/1', 'ndc11': '3'},
            {'product': 'generic', 'role': 'alternative', 'price': 0.07, 'pricing_unit': 'EA', 'strength': '80',
             'strength_unit': 'mg/1', 'ndc11': '4'}]
    out, _ = product_prices(rows, per='tablet')
    g10 = out[('generic', '10 mg')]
    assert (g10['low'], g10['mid'], g10['high']) == pytest.approx((0.018, 0.02, 0.022))
    assert out[('LIPITOR', '10 mg')]['mid'] == 13.38304 and ('generic', '80 mg') in out


PARAMS = {'patients': 100, 'conversion_rates': [0.5, 0.75, 0.9], 'contract_discounts': [0.0, 0.1, 0.2, 0.3],
          'switch_back': []}


def test_scenarios_saving():
    r = scenarios({'low': 80, 'mid': 84, 'high': 86}, {'low': 10, 'mid': 12.5, 'high': 15}, 1040, PARAMS)
    assert r['per_patient_year_at_benchmark'] == 74360.0                    # 1040 x (84 - 12.5)
    grid = {(g['conversion'], g['discount']): g['savings'] for g in r['grid']}
    assert len(grid) == 12
    assert grid[(0.5, 0.0)] == 3718000.0                                    # 100 x .5 x 1040 x 71.5
    assert grid[(0.9, 0.3)] == 7043400.0                                    # 100 x .9 x 1040 x (84 - 8.75)
    assert r['range'] == {'low': 3380000.0, 'high': 7394400.0}              # (80-15) at .5 ; (86-7) at .9
    assert r['discount_needed_to_break_even'] is None


def test_scenarios_alternative_costs_more_with_switch_back():
    p = {'patients': 100, 'conversion_rates': [0.5, 0.9], 'contract_discounts': [0.0, 0.2], 'switch_back': [0.1]}
    r = scenarios({'low': 3.0, 'mid': 3.0, 'high': 3.0}, {'low': 3.5, 'mid': 3.5, 'high': 3.5}, 2000, p)
    assert r['per_patient_year_at_benchmark'] == -1000.0
    assert r['discount_needed_to_break_even'] == 0.1429                     # 1 - 3 / 3.5
    grid = {(g['conversion'], g['discount']): g['savings'] for g in r['grid']}
    assert grid[(0.5, 0.0)] == -45000.0                                     # 100 x .5 x .9 x 2000 x -0.5
    assert grid[(0.9, 0.2)] == 32400.0                                      # 100 x .9 x .9 x 2000 x 0.2
    assert r['range'] == {'low': -81000.0, 'high': 32400.0}                 # loss grows with conversion


@pytest.mark.parametrize('row, want', [
    ({'appl_prefix': 'ANDA', 'appl_no': '1'}, ('generic', 'alternative')),
    ({'appl_prefix': 'NDA', 'appl_no': '020702', 'marketing_category': 'NDA AUTHORIZED GENERIC',
      'ob_trade_name': 'LIPITOR', 'proprietary_name': 'Atorvastatin calcium'}, ('generic', 'alternative')),
    ({'appl_prefix': 'NDA', 'appl_no': '020702', 'marketing_category': 'NDA', 'ob_trade_name': 'LIPITOR',
      'proprietary_name': 'Lipitor'}, ('LIPITOR', 'reference')),
    ({'appl_prefix': 'BLA', 'appl_no': '020563', 'pb_name': 'Humalog', 'proprietary_name': 'Insulin Lispro'},
     ('Humalog (unbranded insulin lispro)', 'other')),
    ({'appl_prefix': 'BLA', 'appl_no': '020563', 'pb_name': 'Humalog', 'proprietary_name': 'Humalog Mix75/25'},
     ('Humalog', 'reference')),
    ({'appl_prefix': 'BLA', 'appl_no': '761219', 'pb_name': 'Yuflyma', 'license_type': '351(k) Interchangeable',
      'proprietary_name': 'adalimumab-aaty', 'labeler': 'Celltrion USA, Inc.'},
     ('Yuflyma (unbranded adalimumab-aaty, Celltrion USA)', 'alternative')),
])
def test_name_and_role(row, want):
    ref_appl = '020702' if row['appl_prefix'] != 'BLA' else '020563'
    assert name_and_role(row, ref_appl) == want


def test_defaults_file_is_marked_unvalidated():
    d = load_defaults()
    assert d['status'].startswith('unvalidated') and 'D13' in d['status']
    assert d['conversion_rates'] == [0.5, 0.75, 0.9] and d['contract_discounts'] == [0.0, 0.1, 0.2, 0.3]
    assert set(d['annual_quantity_per_patient']) == {'infliximab', 'adalimumab', 'atorvastatin', 'insulin lispro',
                                                     'insulin glargine'}
