"""Phase 6.4 earliest-entry calculator on hand-computed cases (no database). Expected values were worked out by hand
from the rules in switchagent/calculator/entry.py before the tests were run."""
from datetime import date

from switchagent.calculator.entry import add_years, biologic_entry, small_molecule_entry

TODAY = date(2026, 11, 20)


def pat(no, exp, substance=False, product=False, use=None, ped=False, delist=False, prod='001'):
    return {'patent_no': no, 'expire_date': exp, 'drug_substance': substance, 'drug_product': product,
            'use_code': use, 'has_pediatric_ext': ped, 'delist_requested': delist, 'product_no': prod}


def exc(code, d):
    return {'exclusivity_code': code, 'exclusivity_date': d, 'product_no': '001'}


REF = {'brand': 'Brandex', 'nda': '123456', 'approval_date': date(2022, 5, 1), 'dosage_forms': ['TABLET;ORAL']}


def by_id(result):
    return {b['id']: b for b in result['barriers']}


# ---------------------------------------------------------------- case A: patents and exclusivities still running
def case_a():
    patents = [pat('1111111', date(2029, 3, 1), substance=True),
               pat('1111111', date(2029, 9, 1), substance=True, ped=True),        # *PED row: date already +6 months
               pat('2222222', date(2031, 6, 15), product=True),
               pat('3333333', date(2033, 1, 10), use='U-100'),
               pat('3333333', date(2033, 1, 10), use='U-200'),
               pat('4444444', date(2035, 1, 1), substance=True, delist=True),      # delisting requested: not counted
               pat('5555555', date(2020, 1, 1), substance=True)]                   # expired
    excl = [exc('NCE', date(2027, 5, 1)), exc('PED', date(2027, 11, 1)),          # PED extends NCE -> hard
            exc('I-900', date(2028, 2, 1)), exc('PC', date(2027, 12, 1)), exc('GAIN', date(2030, 1, 1))]
    return small_molecule_entry(REF, patents, excl, [], TODAY)


def test_a_status_and_range():
    r = case_a()
    assert r['status'] == 'blocked_until'
    assert r['estimate'] == {'earliest_possible': '2029-09-01', 'latest_listed': '2033-01-10',
                             'driver': 'drug-substance patent 1111111 (includes pediatric extension)'}
    assert 'may be avoidable' in r['summary']


def test_a_classification():
    b = by_id(case_a())
    assert b['1111111']['kind'] == 'blocks_all'
    assert b['2222222']['kind'] == 'design_around'
    assert b['3333333']['kind'] == 'carve_out' and 'U-100, U-200' in b['3333333']['label']
    assert b['NCE']['kind'] == 'blocks_all' and b['PED']['kind'] == 'blocks_all'
    assert b['I-900']['kind'] == 'carve_out'
    assert b['GAIN']['kind'] == 'unclassified'
    assert b['5555555']['expired'] is True
    assert '4444444' not in b and 'PC' not in b
    assert len(b) == 8


def test_a_caveats_and_first_generic():
    r = case_a()
    assert any('4444444' in c for c in r['caveats'])
    assert any('unclassified' in c for c in r['caveats'])
    assert any('180-day' in c for c in r['caveats'])
    assert r['first_generic_exclusivity'][0]['date'] == '2027-12-01'


# ---------------------------------------------------------------- case B: generics already on the market (Lipitor-like)
def test_b_generic_available():
    patents = [pat('5273995', date(2011, 6, 28), substance=True, ped=True)]
    gens = [
        {'anda': '077575', 'te_code': 'AB', 'approval_date': date(2011, 11, 30), 'product_type': 'RX',
         'dosage_form': 'TABLET', 'route': 'ORAL', 'marketed_since': date(2012, 1, 5)},
        {'anda': '090548', 'te_code': 'AB', 'approval_date': date(2012, 5, 29), 'product_type': 'RX',
         'dosage_form': 'TABLET', 'route': 'ORAL', 'marketed_since': date(2012, 6, 1)},
        {'anda': '091624', 'te_code': 'AB', 'approval_date': date(2010, 1, 1), 'product_type': 'DISCN',
         'dosage_form': 'TABLET', 'route': 'ORAL', 'marketed_since': None},              # discontinued
        {'anda': '999999', 'te_code': 'AB', 'approval_date': date(2009, 1, 1), 'product_type': 'RX',
         'dosage_form': 'SUSPENSION', 'route': 'ORAL', 'marketed_since': None},          # other dosage form
        {'anda': '888888', 'te_code': 'BX', 'approval_date': date(2008, 1, 1), 'product_type': 'RX',
         'dosage_form': 'TABLET', 'route': 'ORAL', 'marketed_since': None}]              # not A-rated
    r = small_molecule_entry({**REF, 'brand': 'Lipitor', 'nda': '020702'}, patents, [], gens, TODAY)
    assert r['status'] == 'generic_available'
    assert r['generics'] == {'a_rated_active_andas': 2, 'earliest_active_a_rated_approval': '2011-11-30',
                             'earliest_ndc_listing': '2012-01-05'}
    assert any('not a launch date' in c for c in r['caveats'])
    assert r['estimate']['latest_listed'] is None and r['estimate']['earliest_possible'] is None


# ---------------------------------------------------------------- case C and D
def test_c_only_carve_outs_left():
    r = small_molecule_entry(REF, [pat('7777777', date(2030, 4, 1), use='U-5'),
                                   pat('6666666', date(2025, 1, 1), substance=True)], [], [], TODAY)
    assert r['status'] == 'possible_with_carve_outs'
    assert r['estimate']['earliest_possible'] == '2026-11-20' and r['estimate']['latest_listed'] == '2030-04-01'


def test_d_nothing_listed():
    r = small_molecule_entry(REF, [], [], [], TODAY)
    assert r['status'] == 'no_listed_barrier' and r['barriers'] == []


def test_ped_takes_kind_of_term_it_extends():
    r = small_molecule_entry(REF, [pat('8888888', date(2030, 1, 1), product=True)],
                             [exc('PED', date(2030, 7, 1))], [], TODAY)
    assert by_id(r)['PED']['kind'] == 'design_around'
    r = small_molecule_entry(REF, [], [exc('PED', date(2030, 7, 1))], [], TODAY)
    assert by_id(r)['PED']['kind'] == 'unclassified'


# ---------------------------------------------------------------- biologics
ALT = {'license_type': '351(k) Biosimilar', 'is_interchangeable': False, 'approval_date': date(2016, 9, 23),
       'first_interchangeable_excl_exp': None, 'active': True, 'marketed_since': None}


def test_e_humira_like_on_market():
    ref = {'brand': 'Humira', 'bla': '125057', 'approval_date': date(2002, 12, 31),
           'first_licensure_date': date(2002, 12, 31), 'ref_product_excl_exp': None, 'orphan_excl_exp': None,
           'patent_list_provided': True}
    alts = [{**ALT, 'brand': 'A', 'bla': '1', 'is_interchangeable': True, 'marketed_since': date(2023, 1, 31),
             'first_interchangeable_excl_exp': date(2023, 12, 1)},
            {**ALT, 'brand': 'B', 'bla': '2', 'marketed_since': date(2023, 7, 1)},
            {**ALT, 'brand': 'C', 'bla': '3'},
            {**ALT, 'brand': 'D', 'bla': '4', 'active': False}]
    r = biologic_entry(ref, alts, TODAY)
    assert r['status'] == 'biosimilar_on_market'
    assert r['biosimilars']['licensed_active'] == 3 and r['biosimilars']['interchangeable_active'] == 1
    assert [x['product'] for x in r['biosimilars']['listed_in_ndc_directory']] == ['A', 'B']
    assert any('not a launch date' in c for c in r['caveats'])
    assert r['biosimilars']['not_listed'] == ['C']
    b = r['barriers'][0]
    assert b['date'] == '2014-12-31' and b['expired'] is True and 'computed' in b['label']
    assert r['estimate']['filing_allowed_from'] == '2006-12-31'
    assert r['first_interchangeable_exclusivity'] == []
    assert any('computed' in c for c in r['caveats']) and any('patent list' in c for c in r['caveats'])


def test_f_new_biologic_blocked():
    ref = {'brand': 'Newmab', 'bla': '761999', 'approval_date': date(2020, 5, 1),
           'first_licensure_date': date(2020, 5, 1), 'ref_product_excl_exp': date(2032, 5, 1),
           'orphan_excl_exp': date(2027, 5, 1), 'patent_list_provided': False}
    r = biologic_entry(ref, [], TODAY, follow_ons=['Followmab'])
    assert r['status'] == 'blocked_until'
    assert r['other_351a_products'] == ['Followmab'] and any('Followmab' in c for c in r['caveats'])
    assert r['estimate'] == {'earliest_possible': '2032-05-01', 'latest_listed': '2032-05-01',
                             'driver': '12-year reference product exclusivity (Purple Book)',
                             'filing_allowed_from': '2024-05-01'}
    assert {b['id']: b['kind'] for b in r['barriers']} == {'BPCIA-12': 'blocks_all', 'ODE': 'carve_out'}


def test_g_licensed_not_marketed_with_interchangeable_exclusivity():
    ref = {'brand': 'Refmab', 'bla': '125000', 'approval_date': date(2010, 1, 1),
           'first_licensure_date': date(2010, 1, 1), 'ref_product_excl_exp': date(2022, 1, 1),
           'orphan_excl_exp': None, 'patent_list_provided': True}
    alts = [{**ALT, 'brand': 'Firstsim', 'bla': '9', 'is_interchangeable': True,
             'first_interchangeable_excl_exp': date(2027, 3, 1)}]
    r = biologic_entry(ref, alts, TODAY)
    assert r['status'] == 'licensed_not_confirmed_marketed'
    assert r['first_interchangeable_exclusivity'] == [{'product': 'Firstsim', 'date': '2027-03-01'}]
    assert any('Firstsim to 2027-03-01' in c for c in r['caveats'])


def test_add_years_leap_day():
    assert add_years(date(2020, 2, 29), 12) == date(2032, 2, 29)
    assert add_years(date(2020, 2, 29), 1) == date(2021, 2, 28)
