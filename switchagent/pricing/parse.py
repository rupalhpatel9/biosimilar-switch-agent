"""Parsers for the Phase 6 pricing sources. Standard library only, so they can be tested without a database.

  CMS Part B payment limit file and ASP NDC-HCPCS crosswalk: the "section 508 version" CSVs. Each starts with
  title and note lines; the header row is found by its first cell ('HCPCS Code' / '_2026_CODE').
  NADAC: one CSV per year with weekly as-of dates; only rows from the latest as-of date are kept.
  FDA NDC Directory: ndctext.zip with tab-separated product.txt and package.txt.
"""
import csv
import io
import re
import zipfile
from datetime import date, datetime
from pathlib import Path

_MONTHS = ['january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october',
           'november', 'december']
_EFFECTIVE = re.compile(r'effective\s+([a-z]+)\s+(\d{1,2}),\s*(\d{4})\s+through\s+([a-z]+)\s+(\d{1,2}),\s*(\d{4})', re.I)
_APPL = re.compile(r'^(BLA|NDA|ANDA)\s*0*(\d{1,6})$')


# ---------------------------------------------------------------- codes
def ndc11(code):
    """'0002-0152-01' / '13533-0636-01' / '50090-799-01' / '65219061299' -> 11 digits; anything else -> None.

    Hyphenated NDCs are 10 digits in 4-4-2, 5-3-2 or 5-4-1 form; padding each segment to 5-4-2 gives the
    11-digit billing form used by CMS and NADAC.
    """
    code = (code or '').strip()
    if re.fullmatch(r'\d{11}', code):
        return code
    parts = code.split('-')
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    if tuple(map(len, parts)) == (5, 4, 2):          # already 11 digits (CMS prints NDCs this way)
        return ''.join(parts)
    if sum(map(len, parts)) != 10:
        return None
    a, b, c = parts
    if len(a) > 5 or len(b) > 4 or len(c) > 2:
        return None
    return a.zfill(5) + b.zfill(4) + c.zfill(2)


def application(text):
    """'BLA761024' -> ('BLA', '761024'); 'ANDA76477' -> ('ANDA', '076477'); other text -> (None, None)."""
    m = _APPL.match((text or '').strip().upper())
    return (m.group(1), m.group(2).zfill(6)) if m else (None, None)


def num(text):
    """'1,234.50' -> 1234.5; blank or not a number -> None."""
    text = (text or '').strip().replace(',', '').replace('$', '')
    try:
        return float(text) if text else None
    except ValueError:
        return None


def mdy(text):
    """'11/18/2026' -> date; otherwise None."""
    try:
        return datetime.strptime((text or '').strip(), '%m/%d/%Y').date()
    except ValueError:
        return None


def ymd(text):
    """'20240328' -> date; otherwise None."""
    try:
        return datetime.strptime((text or '').strip(), '%Y%m%d').date()
    except ValueError:
        return None


def nz(text):
    text = (text or '').strip()
    return text or None


# ---------------------------------------------------------------- CMS
def read_text(path: Path) -> str:
    raw = Path(path).read_bytes()
    for enc in ('utf-8-sig', 'cp1252'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('latin-1')


def _rows_after_header(text, first_cell):
    """Title/note lines, then a header whose first cell is first_cell, then data. Returns (header, rows, preamble)."""
    rows = list(csv.reader(io.StringIO(text)))
    for i, r in enumerate(rows):
        if r and r[0].strip().lower() == first_cell.lower():
            header = [h.strip() for h in r]
            data = [x for x in rows[i + 1:] if x and any(c.strip() for c in x)]
            return header, data, rows[:i]
    raise ValueError(f'header row starting with {first_cell!r} not found')


def effective_period(preamble):
    """'Effective October 1, 2026 through December 31, 2026' anywhere in the title lines -> (start, end)."""
    for r in preamble:
        m = _EFFECTIVE.search(' '.join(r))
        if m:
            m1, d1, y1, m2, d2, y2 = m.groups()
            try:
                return (date(int(y1), _MONTHS.index(m1.lower()) + 1, int(d1)),
                        date(int(y2), _MONTHS.index(m2.lower()) + 1, int(d2)))
            except ValueError:
                return None
    return None


def parse_payment_limits(path):
    """Part B payment limit file -> {'period': (start, end), 'rows': [...], 'problems': [...]}"""
    header, data, pre = _rows_after_header(read_text(path), 'HCPCS Code')
    ix = {h: i for i, h in enumerate(header)}
    need = ['HCPCS Code', 'Short Description', 'HCPCS Code Dosage', 'Payment Limit', 'Co-insurance Percentage', 'Notes']
    missing = [c for c in need if c not in ix]
    if missing:
        raise ValueError(f'payment limit file is missing columns {missing}')
    get = lambda r, c: r[ix[c]] if ix[c] < len(r) else ''  # noqa: E731
    rows, problems, seen = [], [], set()
    for r in data:
        code = get(r, 'HCPCS Code').strip().upper()
        if not re.fullmatch(r'[A-Z0-9]\d{3}[A-Z0-9]', code):
            problems.append(f'bad HCPCS {code!r}')
            continue
        if code in seen:
            problems.append(f'duplicate HCPCS {code}')
            continue
        seen.add(code)
        rows.append({'hcpcs': code, 'short_desc': nz(get(r, 'Short Description')),
                     'hcpcs_dosage': nz(get(r, 'HCPCS Code Dosage')), 'payment_limit': num(get(r, 'Payment Limit')),
                     'coinsurance_pct': num(get(r, 'Co-insurance Percentage')), 'notes': nz(get(r, 'Notes'))})
    return {'period': effective_period(pre), 'rows': rows, 'problems': problems}


def parse_crosswalk(path):
    """ASP NDC-HCPCS crosswalk -> {'period', 'rows', 'problems'}. The code column is named '_<year>_CODE'."""
    text = read_text(path)
    rows_all = list(csv.reader(io.StringIO(text)))
    first = next((r[0].strip() for r in rows_all if r and re.fullmatch(r'_\d{4}_CODE', r[0].strip())), None)
    if not first:
        raise ValueError('crosswalk header (_YYYY_CODE) not found')
    header, data, pre = _rows_after_header(text, first)
    ix = {h.upper(): i for i, h in enumerate(header)}
    need = ['SHORT DESCRIPTION', 'LABELER NAME', 'NDC', 'DRUG NAME', 'HCPCS DOSAGE', 'PKG SIZE', 'PKG QTY',
            'BILLUNITS', 'BILLUNITSPKG']
    missing = [c for c in need if c not in ix]
    if missing:
        raise ValueError(f'crosswalk is missing columns {missing}')
    get = lambda r, c: r[ix[c]] if ix[c] < len(r) else ''  # noqa: E731
    rows, problems = [], []
    for r in data:
        code = r[0].strip().upper()
        n11 = ndc11(get(r, 'NDC'))
        if not re.fullmatch(r'[A-Z0-9]\d{3}[A-Z0-9]', code) or not n11:
            problems.append(f'bad row {code!r} {get(r, "NDC")!r}')
            continue
        rows.append({'hcpcs': code, 'short_desc': nz(get(r, 'SHORT DESCRIPTION')), 'labeler': nz(get(r, 'LABELER NAME')),
                     'ndc_raw': get(r, 'NDC').strip(), 'ndc11': n11, 'drug_name': nz(get(r, 'DRUG NAME')),
                     'hcpcs_dosage': nz(get(r, 'HCPCS DOSAGE')), 'pkg_size': num(get(r, 'PKG SIZE')),
                     'pkg_qty': num(get(r, 'PKG QTY')), 'bill_units': num(get(r, 'BILLUNITS')),
                     'bill_units_pkg': num(get(r, 'BILLUNITSPKG'))})
    return {'period': effective_period(pre), 'rows': rows, 'problems': problems}


# ---------------------------------------------------------------- NADAC
NADAC_COLS = ['NDC Description', 'NDC', 'NADAC Per Unit', 'Effective Date', 'Pricing Unit', 'Pharmacy Type Indicator',
              'OTC', 'Explanation Code', 'Classification for Rate Setting', 'Corresponding Generic Drug NADAC Per Unit',
              'Corresponding Generic Drug Effective Date', 'As of Date']


def _nadac_reader(path):
    f = open(path, newline='', encoding='utf-8-sig', errors='replace')
    reader = csv.DictReader(f)
    missing = [c for c in NADAC_COLS if c not in (reader.fieldnames or [])]
    if missing:
        f.close()
        raise ValueError(f'NADAC file is missing columns {missing}')
    return f, reader


def parse_nadac(path):
    """Two passes: find the latest 'As of Date', then keep that week's rows.

    Returns {'as_of', 'rows', 'problems', 'as_of_dates', 'ndcs_any_week', 'dropped_ndcs'}; dropped_ndcs counts NDCs
    priced in an earlier week of the file but absent from the latest week (they have no current rate)."""
    f, reader = _nadac_reader(path)
    with f:
        dates, ndcs_any = set(), set()
        for r in reader:
            d = mdy(r['As of Date'])
            if d:
                dates.add(d)
            ndcs_any.add(r['NDC'].strip().zfill(11))
    if not dates:
        raise ValueError('no As of Date values in the NADAC file')
    latest = max(dates)
    rows, problems, seen = [], [], set()
    f, reader = _nadac_reader(path)
    with f:
        for r in reader:
            if mdy(r['As of Date']) != latest:
                continue
            n = r['NDC'].strip().zfill(11)
            price = num(r['NADAC Per Unit'])
            if not re.fullmatch(r'\d{11}', n) or price is None:
                problems.append(f'bad row {r["NDC"]!r} {r["NADAC Per Unit"]!r}')
                continue
            if n in seen:
                problems.append(f'duplicate NDC {n} in the latest week')
                continue
            seen.add(n)
            rows.append({'ndc11': n, 'description': nz(r['NDC Description']), 'nadac_per_unit': price,
                         'pricing_unit': nz(r['Pricing Unit']), 'effective_date': mdy(r['Effective Date']),
                         'pharmacy_type': nz(r['Pharmacy Type Indicator']),
                         'otc': {'Y': True, 'N': False}.get(r['OTC'].strip().upper()),
                         'explanation_code': nz(r['Explanation Code']),
                         'classification': nz(r['Classification for Rate Setting']),
                         'generic_nadac_per_unit': num(r['Corresponding Generic Drug NADAC Per Unit']),
                         'generic_effective_date': mdy(r['Corresponding Generic Drug Effective Date']),
                         'as_of_date': latest})
    return {'as_of': latest, 'rows': rows, 'problems': problems, 'as_of_dates': len(dates),
            'ndcs_any_week': len(ndcs_any), 'dropped_ndcs': len(ndcs_any - seen)}


# ---------------------------------------------------------------- FDA NDC Directory
PRODUCT_COLS = ['PRODUCTID', 'PRODUCTNDC', 'PRODUCTTYPENAME', 'PROPRIETARYNAME', 'PROPRIETARYNAMESUFFIX',
                'NONPROPRIETARYNAME', 'DOSAGEFORMNAME', 'ROUTENAME', 'STARTMARKETINGDATE', 'ENDMARKETINGDATE',
                'MARKETINGCATEGORYNAME', 'APPLICATIONNUMBER', 'LABELERNAME', 'SUBSTANCENAME',
                'ACTIVE_NUMERATOR_STRENGTH', 'ACTIVE_INGRED_UNIT', 'NDC_EXCLUDE_FLAG']
PACKAGE_COLS = ['PRODUCTID', 'PRODUCTNDC', 'NDCPACKAGECODE', 'PACKAGEDESCRIPTION', 'STARTMARKETINGDATE',
                'ENDMARKETINGDATE', 'NDC_EXCLUDE_FLAG', 'SAMPLE_PACKAGE']


def _tsv(zf, name, need):
    raw = zf.read(name)
    try:
        text = raw.decode('utf-8-sig')
    except UnicodeDecodeError:
        text = raw.decode('cp1252', errors='replace')
    reader = csv.DictReader(io.StringIO(text), delimiter='\t', quoting=csv.QUOTE_NONE)
    missing = [c for c in need if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f'{name} is missing columns {missing}')
    return reader


def parse_ndc_directory(path):
    """ndctext.zip -> {'file_date', 'products', 'packages', 'problems'}."""
    with zipfile.ZipFile(path) as zf:
        names = {i.filename.lower(): i for i in zf.infolist()}
        if 'product.txt' not in names or 'package.txt' not in names:
            raise ValueError('ndctext.zip must contain product.txt and package.txt')
        file_date = date(*names['product.txt'].date_time[:3])
        products, packages, problems, pids = [], [], [], set()
        for r in _tsv(zf, names['product.txt'].filename, PRODUCT_COLS):
            pid = r['PRODUCTID'].strip()
            if not pid or pid in pids:
                problems.append(f'product id blank or duplicate {pid!r}')
                continue
            pids.add(pid)
            prefix, appl_no = application(r['APPLICATIONNUMBER'])
            products.append({'product_id': pid, 'product_ndc': r['PRODUCTNDC'].strip(),
                             'product_type': nz(r['PRODUCTTYPENAME']), 'proprietary_name': nz(r['PROPRIETARYNAME']),
                             'proprietary_suffix': nz(r['PROPRIETARYNAMESUFFIX']),
                             'nonproprietary_name': nz(r['NONPROPRIETARYNAME']), 'dosage_form': nz(r['DOSAGEFORMNAME']),
                             'route': nz(r['ROUTENAME']), 'start_marketing': ymd(r['STARTMARKETINGDATE']),
                             'end_marketing': ymd(r['ENDMARKETINGDATE']),
                             'marketing_category': nz(r['MARKETINGCATEGORYNAME']),
                             'application_number': nz(r['APPLICATIONNUMBER']), 'appl_prefix': prefix, 'appl_no': appl_no,
                             'labeler': nz(r['LABELERNAME']), 'substance': nz(r['SUBSTANCENAME']),
                             'strength': nz(r['ACTIVE_NUMERATOR_STRENGTH']), 'strength_unit': nz(r['ACTIVE_INGRED_UNIT']),
                             'exclude_flag': nz(r['NDC_EXCLUDE_FLAG'])})
        seen = set()
        for r in _tsv(zf, names['package.txt'].filename, PACKAGE_COLS):
            pid, code = r['PRODUCTID'].strip(), r['NDCPACKAGECODE'].strip()
            n11 = ndc11(code)
            if pid not in pids or not n11:
                problems.append(f'package {code!r}: unknown product or bad NDC')
                continue
            if (pid, code) in seen:
                problems.append(f'duplicate package {code}')
                continue
            seen.add((pid, code))
            packages.append({'product_id': pid, 'product_ndc': r['PRODUCTNDC'].strip(), 'package_ndc': code,
                             'ndc11': n11, 'description': nz(r['PACKAGEDESCRIPTION']),
                             'start_marketing': ymd(r['STARTMARKETINGDATE']), 'end_marketing': ymd(r['ENDMARKETINGDATE']),
                             'exclude_flag': nz(r['NDC_EXCLUDE_FLAG']),
                             'sample_package': {'Y': True, 'N': False}.get(r['SAMPLE_PACKAGE'].strip().upper())})
    return {'file_date': file_date, 'products': products, 'packages': packages, 'problems': problems}
