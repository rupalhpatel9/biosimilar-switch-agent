"""Phase 6.2 parsers: NDC and application codes, CMS header detection, NADAC latest-week selection, NDC Directory."""
import zipfile
from datetime import date

import pytest

from switchagent.pricing import parse


@pytest.mark.parametrize('raw, want', [
    ('0002-0152-01', '00002015201'),     # 4-4-2
    ('50090-799-01', '50090079901'),     # 5-3-2
    ('65219-0612-9', '65219061209'),     # 5-4-1
    ('13533-0636-01', '13533063601'),    # 5-4-2 (CMS)
    ('65219061299', '65219061299'),      # NADAC, already 11
    ('1234-5678-9', None),               # 9 digits
    ('ABCDE-1234-12', None),
    ('', None),
])
def test_ndc11(raw, want):
    assert parse.ndc11(raw) == want


@pytest.mark.parametrize('raw, want', [
    ('BLA761024', ('BLA', '761024')), ('BLA018780', ('BLA', '018780')), ('ANDA76477', ('ANDA', '076477')),
    ('NDA020702', ('NDA', '020702')), ('part341', (None, None)), ('', (None, None)),
])
def test_application(raw, want):
    assert parse.application(raw) == want


PL = '''Payment Allowance Limits for Medicare Part B Drugs,,,,
,,,,
"Effective October 1, 2026 through December 31, 2026",,,,
Note 1: something,,,,
HCPCS Code,Short Description,HCPCS Code Dosage,Payment Limit,Co-insurance Percentage,Vaccine AWP%,Vaccine Limit,Blood AWP%,Blood limit,Clotting Factor,Notes,,
J1745,Infliximab not biosimil 10mg,10 MG,29.856,20.000,,,,,,,,
Q5104,"Injection, renflexis",10 MG,25.649,20.000,,,,,,8% of reference add-on applied,,
,,,,,,,,,,,,
'''

XW = '''October 2026 ASP NDC - HCPCS Crosswalk for Medicare Part B Drugs,,,
"     Effective October 1, 2026 through December 31, 2026",,,
_2026_CODE,Short Description,LABELER NAME,NDC,Drug Name,HCPCS dosage,PKG SIZE,PKG QTY,BILLUNITS,BILLUNITSPKG
J1745,Infliximab not biosimil 10mg,"Janssen Biotech, Inc.",57894-0030-01,Remicade,10 MG,1,1,10,10
Q5104,"Injection, renflexis",Organon LLC,78206-0162-01,Renflexis,10 MG,1,1,10,10
'''


def test_payment_limits(tmp_path):
    p = tmp_path / 'pl.csv'
    p.write_text(PL, encoding='utf-8')
    got = parse.parse_payment_limits(p)
    assert got['period'] == (date(2026, 10, 1), date(2026, 12, 31))
    assert got['problems'] == []
    assert [r['hcpcs'] for r in got['rows']] == ['J1745', 'Q5104']
    assert got['rows'][0]['payment_limit'] == 29.856 and got['rows'][0]['coinsurance_pct'] == 20.0
    assert got['rows'][1]['notes'] == '8% of reference add-on applied'


def test_crosswalk(tmp_path):
    p = tmp_path / 'xw.csv'
    p.write_text(XW, encoding='utf-8')
    got = parse.parse_crosswalk(p)
    assert got['period'] == (date(2026, 10, 1), date(2026, 12, 31))
    assert got['rows'][0]['ndc11'] == '57894003001' and got['rows'][0]['bill_units_pkg'] == 10
    assert got['rows'][1]['labeler'] == 'Organon LLC'


def test_payment_limit_missing_header(tmp_path):
    p = tmp_path / 'bad.csv'
    p.write_text('Title\nCode,Desc\nJ1745,x\n', encoding='utf-8')
    with pytest.raises(ValueError):
        parse.parse_payment_limits(p)


NADAC = '''NDC Description,NDC,NADAC Per Unit,Effective Date,Pricing Unit,Pharmacy Type Indicator,OTC,Explanation Code,Classification for Rate Setting,Corresponding Generic Drug NADAC Per Unit,Corresponding Generic Drug Effective Date,As of Date
HUMIRA 40 MG/0.8 ML SYRINGE,74379902,3300.00000,10/01/2026,EA,C/I,N,"1, 5",B,,,11/11/2026
HUMIRA 40 MG/0.8 ML SYRINGE,74379902,3367.50667,11/04/2026,EA,C/I,N,"1, 5",B,,,11/18/2026
LIPITOR 10 MG TABLET,58151015577,13.38304,11/04/2026,EA,C/I,N,1,B,0.01800,11/04/2026,11/18/2026
OLD DRUG 5 MG,11111111111,1.00000,01/01/2026,EA,C/I,N,1,G,,,01/07/2026
'''


def test_nadac_keeps_latest_week(tmp_path):
    p = tmp_path / 'nadac.csv'
    p.write_text(NADAC, encoding='utf-8')
    got = parse.parse_nadac(p)
    assert got['as_of'] == date(2026, 11, 18)
    assert {r['ndc11'] for r in got['rows']} == {'00074379902', '58151015577'}   # leading zeros restored
    humira = next(r for r in got['rows'] if r['ndc11'] == '00074379902')
    assert humira['nadac_per_unit'] == 3367.50667 and humira['otc'] is False
    lipitor = next(r for r in got['rows'] if r['ndc11'] == '58151015577')
    assert lipitor['generic_nadac_per_unit'] == 0.018
    assert got['dropped_ndcs'] == 1 and got['as_of_dates'] == 3


PRODUCT = ('PRODUCTID\tPRODUCTNDC\tPRODUCTTYPENAME\tPROPRIETARYNAME\tPROPRIETARYNAMESUFFIX\tNONPROPRIETARYNAME\t'
           'DOSAGEFORMNAME\tROUTENAME\tSTARTMARKETINGDATE\tENDMARKETINGDATE\tMARKETINGCATEGORYNAME\tAPPLICATIONNUMBER\t'
           'LABELERNAME\tSUBSTANCENAME\tACTIVE_NUMERATOR_STRENGTH\tACTIVE_INGRED_UNIT\tPHARM_CLASSES\tDEASCHEDULE\t'
           'NDC_EXCLUDE_FLAG\tLISTING_RECORD_CERTIFIED_THROUGH\n'
           '55513-399_x\t55513-399\tHUMAN PRESCRIPTION DRUG\tAMJEVITA\t\tadalimumab-atto\tINJECTION, SOLUTION\t'
           'SUBCUTANEOUS\t20230131\t\tBLA\tBLA761024\tAmgen Inc\tADALIMUMAB\t40\tmg/.8mL\t\t\tN\t20271231\n')
PACKAGE = ('PRODUCTID\tPRODUCTNDC\tNDCPACKAGECODE\tPACKAGEDESCRIPTION\tSTARTMARKETINGDATE\tENDMARKETINGDATE\t'
           'NDC_EXCLUDE_FLAG\tSAMPLE_PACKAGE\n'
           '55513-399_x\t55513-399\t55513-399-01\t1 SYRINGE in 1 CARTON\t20230131\t\tN\tN\n'
           'ghost\t9999-999\t9999-999-99\torphan package\t20230131\t\tN\tN\n')


def test_ndc_directory(tmp_path):
    z = tmp_path / 'ndctext.zip'
    with zipfile.ZipFile(z, 'w') as zf:
        zf.writestr('product.txt', PRODUCT)
        zf.writestr('package.txt', PACKAGE)
    got = parse.parse_ndc_directory(z)
    assert got['products'][0]['appl_prefix'] == 'BLA' and got['products'][0]['appl_no'] == '761024'
    assert got['products'][0]['start_marketing'] == date(2023, 1, 31)
    assert [p['ndc11'] for p in got['packages']] == ['55513039901']
    assert len(got['problems']) == 1   # the package whose product is not listed
