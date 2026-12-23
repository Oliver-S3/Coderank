"""CSV and date ingestion.

CSV robustness: UTF-8 BOM, CRLF or LF, trailing blank lines, quoted fields with
commas and escaped double-quotes, fields beginning with '=' or '+' kept as
literal text. Leading/trailing whitespace around a value is insignificant;
whitespace inside a quoted field is preserved (the reader returns the field
verbatim and we strip only outer whitespace).
"""

import csv
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

from . import InputError
from .money import parse_amount

TRANSACTION_COLS = 5      # id,date,amount,currency,description
INVOICE_COLS = 7          # id,issued,due,amount,currency,customer,memo
RATE_COLS = 3             # date,currency,rate_to_usd

_ISO_RE = re.compile(r'^\d{4}-\d{2}-\d{2}$')
_DMY_RE = re.compile(r'^\d{2}/\d{2}/\d{4}$')


def normalize_description(text):
    """Casefold plus internal-whitespace collapse."""
    return ' '.join(text.casefold().split())


def read_csv(path):
    """Read a CSV file robustly; return list of (line_no, [stripped cells]).

    Blank lines (including a trailing blank line) are skipped.
    """
    rows = []
    with open(path, 'r', encoding='utf-8-sig', newline='') as f:
        for line_no, row in enumerate(csv.reader(f), start=1):
            if not row or all(c is None or c.strip() == '' for c in row):
                continue
            rows.append((line_no, [c.strip() for c in row]))
    return rows


def parse_date(text, fmt):
    """Parse a calendar date. fmt is 'iso' (YYYY-MM-DD) or 'dmy' (DD/MM/YYYY).

    The format is never inferred from the data. Impossible dates raise
    InputError and are never coerced.
    """
    s = text.strip()
    if fmt == 'iso':
        if not _ISO_RE.match(s):
            raise InputError("invalid date %r (expected YYYY-MM-DD)" % text)
        try:
            return datetime.strptime(s, '%Y-%m-%d').date()
        except ValueError:
            raise InputError("impossible date %r" % text)
    if fmt == 'dmy':
        if not _DMY_RE.match(s):
            raise InputError("invalid date %r (expected DD/MM/YYYY)" % text)
        try:
            return datetime.strptime(s, '%d/%m/%Y').date()
        except ValueError:
            raise InputError("impossible date %r" % text)
    raise InputError("unknown date format %r" % fmt)


def _col_error(path, line_no, err):
    return InputError('%s: line %d: %s' % (path, line_no, err.message))


def parse_transactions(path, date_format):
    """Parse transactions.csv into validated records (header row skipped)."""
    records = []
    raw = read_csv(path)
    for line_no, cells in raw[1:]:
        if len(cells) != TRANSACTION_COLS:
            raise InputError('%s: line %d: expected %d columns, got %d'
                             % (path, line_no, TRANSACTION_COLS, len(cells)))
        ref_id, date_s, amount_s, currency, desc = cells
        try:
            d = parse_date(date_s, date_format)
        except InputError as e:
            raise _col_error(path, line_no, e)
        try:
            amount = parse_amount(amount_s)
        except InputError as e:
            raise _col_error(path, line_no, e)
        if not currency:
            raise InputError('%s: line %d: empty currency' % (path, line_no))
        records.append({
            'ref_id': ref_id,
            'date': d.isoformat(),
            'amount_minor': amount,
            'currency': currency,
            'description': normalize_description(desc),
        })
    return records


def parse_invoices(path, date_format):
    """Parse invoices.csv into validated records (header row skipped)."""
    records = []
    raw = read_csv(path)
    for line_no, cells in raw[1:]:
        if len(cells) != INVOICE_COLS:
            raise InputError('%s: line %d: expected %d columns, got %d'
                             % (path, line_no, INVOICE_COLS, len(cells)))
        ref_id, issued_s, due_s, amount_s, currency, customer, memo = cells
        try:
            issued = parse_date(issued_s, date_format)
            due = parse_date(due_s, date_format)
        except InputError as e:
            raise _col_error(path, line_no, e)
        try:
            amount = parse_amount(amount_s)
        except InputError as e:
            raise _col_error(path, line_no, e)
        if not currency:
            raise InputError('%s: line %d: empty currency' % (path, line_no))
        records.append({
            'ref_id': ref_id,
            'issued': issued.isoformat(),
            'due': due.isoformat(),
            'amount_minor': amount,
            'currency': currency,
            'customer': customer,
            'memo': memo,
        })
    return records


def parse_rates(path):
    """Parse rates.csv (date,currency,rate_to_usd). Dates are ISO (see README)."""
    records = []
    raw = read_csv(path)
    for line_no, cells in raw[1:]:
        if len(cells) != RATE_COLS:
            raise InputError('%s: line %d: expected %d columns, got %d'
                             % (path, line_no, RATE_COLS, len(cells)))
        date_s, currency, rate_s = cells
        try:
            d = parse_date(date_s, 'iso')
        except InputError as e:
            raise _col_error(path, line_no, e)
        if rate_s.startswith('='):
            raise InputError('%s: line %d: formula-like rate is not a number'
                             % (path, line_no))
        try:
            Decimal(rate_s)
        except InvalidOperation:
            raise InputError('%s: line %d: not a rate: %r' % (path, line_no, rate_s))
        if not currency:
            raise InputError('%s: line %d: empty currency' % (path, line_no))
        records.append({'date': d.isoformat(), 'currency': currency, 'rate': rate_s})
    return records

