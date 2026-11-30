"""Supabase Postgres access. One shared autocommit connection, reopened if it drops."""
import os
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_lock = threading.RLock()
_conn = None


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


def _open():
    import psycopg
    from psycopg.rows import dict_row
    load_env()
    url = os.environ.get('DATABASE_URL')
    if not url:
        raise RuntimeError('DATABASE_URL is empty. Add your Supabase connection string to .env')
    conn = psycopg.connect(url, autocommit=True, row_factory=dict_row, connect_timeout=15)
    conn.execute('SET statement_timeout = 20000')
    return conn


def run_in_tx(fn):
    """Run fn(conn) inside one transaction on the shared connection (all-or-nothing). Returns fn's result."""
    global _conn
    with _lock:
        if _conn is None or _conn.closed:
            _conn = _open()
        with _conn.transaction():
            return fn(_conn)


def query(sql: str, params=()):
    """Run a statement and return rows as dicts. Retries once on a dropped connection."""
    global _conn
    with _lock:
        for attempt in (1, 2):
            try:
                if _conn is None or _conn.closed:
                    _conn = _open()
                cur = _conn.execute(sql, params if params else None)   # no params: leave literal % alone
                return cur.fetchall() if cur.description else []
            except Exception as e:  # noqa: BLE001 - only reconnect on connection-level errors
                import psycopg
                if attempt == 1 and isinstance(e, (psycopg.OperationalError, psycopg.InterfaceError)):
                    _conn = None
                    continue
                raise
