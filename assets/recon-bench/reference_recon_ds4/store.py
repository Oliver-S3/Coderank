"""SQLite persistence with idempotent, atomic import.

The database lives at ./recon.db. Import is all-or-nothing (one SQLite
transaction); a failure part-way leaves the database exactly as it was.
"""

import sqlite3

from . import InputError

DB_PATH = 'recon.db'

_SCHEMA = """
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_id TEXT NOT NULL,
    date TEXT NOT NULL,
    amount_minor INTEGER NOT NULL,
    currency TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'unmatched'
);
CREATE TABLE IF NOT EXISTS invoices (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ref_id TEXT NOT NULL,
    issued TEXT NOT NULL,
    due TEXT NOT NULL,
    amount_minor INTEGER NOT NULL,
    currency TEXT NOT NULL,
    customer TEXT NOT NULL,
    memo TEXT NOT NULL,
    matched INTEGER NOT NULL DEFAULT 0,
    matched_txn INTEGER
);
CREATE TABLE IF NOT EXISTS rates (
    date TEXT NOT NULL,
    currency TEXT NOT NULL,
    rate_to_usd TEXT NOT NULL,
    PRIMARY KEY (date, currency)
);
CREATE INDEX IF NOT EXISTS idx_invoices_matched ON invoices (matched);
CREATE INDEX IF NOT EXISTS idx_rates_currency ON rates (currency, date);
"""


def connect(db_path=None):
    """Open a SQLite connection (default: ./recon.db) with row access."""
    conn = sqlite3.connect(db_path if db_path is not None else DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init(db):
    db.executescript(_SCHEMA)


def txn_identity(rec):
    """Idempotency key for transactions: (date, amount_minor, currency, desc)."""
    return (rec['date'], rec['amount_minor'], rec['currency'], rec['description'])


def invoice_identity(rec):
    """Idempotency key for invoices (data fields, not the id column)."""
    return (rec['issued'], rec['due'], rec['amount_minor'], rec['currency'],
            rec['customer'], rec['memo'])


def import_transactions(db, records):
    inserted = 0
    counts = {}
    first = {}
    for rec in records:
        key = txn_identity(rec)
        counts[key] = counts.get(key, 0) + 1
        first.setdefault(key, rec)
    for key, n in counts.items():
        existing = db.execute(
            'SELECT COUNT(*) AS c FROM transactions '
            'WHERE date=? AND amount_minor=? AND currency=? AND description=?',
            key).fetchone()['c']
        rec = first[key]
        for _ in range(max(0, n - existing)):
            db.execute(
                'INSERT INTO transactions '
                '(ref_id, date, amount_minor, currency, description, status) '
                'VALUES (?,?,?,?,?,?)',
                (rec['ref_id'], rec['date'], rec['amount_minor'],
                 rec['currency'], rec['description'], 'unmatched'))
            inserted += 1
    return inserted


def import_invoices(db, records):
    inserted = 0
    counts = {}
    first = {}
    for rec in records:
        key = invoice_identity(rec)
        counts[key] = counts.get(key, 0) + 1
        first.setdefault(key, rec)
    for key, n in counts.items():
        existing = db.execute(
            'SELECT COUNT(*) AS c FROM invoices '
            'WHERE issued=? AND due=? AND amount_minor=? AND currency=? '
            'AND customer=? AND memo=?',
            key).fetchone()['c']
        rec = first[key]
        for _ in range(max(0, n - existing)):
            db.execute(
                'INSERT INTO invoices '
                '(ref_id, issued, due, amount_minor, currency, customer, memo, '
                'matched, matched_txn) '
                'VALUES (?,?,?,?,?,?,?,0,NULL)',
                (rec['ref_id'], rec['issued'], rec['due'], rec['amount_minor'],
                 rec['currency'], rec['customer'], rec['memo']))
            inserted += 1
    return inserted


def import_rates(db, records):
    inserted = 0
    for rec in records:
        row = db.execute('SELECT 1 FROM rates WHERE date=? AND currency=?',
                         (rec['date'], rec['currency'])).fetchone()
        if row is None:
            inserted += 1
        db.execute('INSERT OR REPLACE INTO rates (date, currency, rate_to_usd) '
                   'VALUES (?,?,?)',
                   (rec['date'], rec['currency'], rec['rate']))
    return inserted


def import_all(db, txn_records, inv_records, rate_records, fail_after=None):
    """Import everything in one SQLite transaction (all-or-nothing).

    fail_after (hidden test flag) raises after processing N rows, rolling back
    so the database is left exactly as it was.
    """
    db.execute('BEGIN')
    try:
        processed = 0
        txn_inserted = import_transactions(db, txn_records)
        processed += len(txn_records)
        if fail_after is not None and processed >= fail_after:
            raise InputError('fail-after %d' % fail_after)

        inv_inserted = import_invoices(db, inv_records)
        processed += len(inv_records)
        if fail_after is not None and processed >= fail_after:
            raise InputError('fail-after %d' % fail_after)

        rate_inserted = import_rates(db, rate_records)
        processed += len(rate_records)
        if fail_after is not None and processed >= fail_after:
            raise InputError('fail-after %d' % fail_after)

        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK')
        raise
    return txn_inserted, inv_inserted, rate_inserted
