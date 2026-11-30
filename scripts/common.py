"""Shared helpers for the Orange Book / Purple Book scripts. Standard library only, except psycopg in connect()."""
import hashlib
import os
import re
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

_MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July',
           'August', 'September', 'October', 'November', 'December']
MONTH_NUM = {m: i for i, m in enumerate(_MONTHS, 1)}
_MON3 = {m[:3]: i for i, m in enumerate(_MONTHS, 1)}


def load_env(path: Path = ROOT / '.env') -> None:
    """Minimal .env reader. Existing environment variables win. Never prints values."""
    if not path.exists():
        return
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        value = value.strip().strip('"').strip("'")
        if value and key.strip() not in os.environ:
            os.environ[key.strip()] = value


def connect():
    """Open a Postgres connection from DATABASE_URL (Supabase direct or session-pooler string)."""
    load_env()
    url = os.environ.get('DATABASE_URL')
    if not url:
        raise SystemExit('DATABASE_URL is empty. Add your Supabase connection string to .env')
    try:
        import psycopg
    except ImportError:
        raise SystemExit('psycopg is not installed. Run: pip install -r requirements.txt')
    return psycopg.connect(url)


_DATE_RE = re.compile(r'^([A-Za-z]+)\s+(\d{1,2}),\s*(\d{4})$')
_SHORT_RE = re.compile(r'^(\d{1,2})-([A-Za-z]{3})-(\d{2})$')  # spreadsheet-saved files: '14-Jun-30'


def parse_date(text: str, pivot_yy: int = None):
    """'Apr 12, 2023' / 'August 14, 2023' -> date. Anything else (blank, 'Date TBD', ...) -> None.

    Some Purple Book files were saved through a spreadsheet and carry '14-Jun-30'. For those, a
    two-digit year yy <= pivot_yy becomes 20yy, otherwise 19yy. Pass pivot_yy to enable this:
      - approval / licensure dates: today's two-digit year (nothing is approved in the future)
      - exclusivity expirations:    50 (they run into the 2030s; orphan exclusivity began in 1983)
    """
    text = (text or '').strip()
    m = _DATE_RE.match(text)
    if m:
        name, day, year = m.groups()
    else:
        m = _SHORT_RE.match(text) if pivot_yy is not None else None
        if not m:
            return None
        day, name, yy = m.groups()
        year = (2000 if int(yy) <= pivot_yy else 1900) + int(yy)
    month = _MON3.get(name[:3].title())
    if not month:
        return None
    try:
        return date(int(year), month, int(day))
    except ValueError:
        return None


def nz(text):
    """Strip; blank -> None."""
    text = (text or '').strip()
    return text or None


def sha256_of(paths) -> str:
    h = hashlib.sha256()
    for p in paths:
        h.update(Path(p).read_bytes())
    return h.hexdigest()


def find_release(cur, source: str, month: date, sha: str):
    """Existing ingest_release row for this month or this exact content, if any."""
    cur.execute(
        'SELECT release_id, release_month, file_sha256 FROM fda.ingest_release '
        'WHERE source = %s AND (release_month = %s OR file_sha256 = %s)',
        (source, month, sha))
    return cur.fetchone()


def copy_rows(cur, table: str, columns: list, rows) -> int:
    """Bulk-load tuples with COPY. Returns the row count."""
    n = 0
    with cur.copy(f'COPY {table} ({", ".join(columns)}) FROM STDIN') as cp:
        for row in rows:
            cp.write_row(row)
            n += 1
    return n


def refresh_drug_names(conn) -> None:
    """Keep the resolver's name table in step with newly loaded releases (no-op if the migration isn't applied)."""
    if conn.execute("SELECT to_regclass('fda.drug_names')").fetchone()[0]:
        conn.execute('REFRESH MATERIALIZED VIEW fda.drug_names')
        print('Refreshed fda.drug_names')
