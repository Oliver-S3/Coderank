"""The matching engine.

Transactions are processed in ascending (date, amount_minor, ref_id, id)
order. For each positive transaction: a single open invoice, else a subset of
2-4 open invoices, else unmatched. Negative transactions are refunds that
reverse a previously matched transaction.
"""

import itertools
from datetime import date, timedelta

from . import InputError
from .money import convert_amount

WINDOW = timedelta(days=3)


def _rate(db, currency, when):
    """Most recent rate on or before `when` (date); None for USD."""
    if currency == 'USD':
        return None
    row = db.execute(
        'SELECT rate_to_usd FROM rates '
        'WHERE currency=? AND date<=? ORDER BY date DESC LIMIT 1',
        (currency, when.isoformat())).fetchone()
    if row is None:
        raise InputError('missing rate for %s on or before %s'
                         % (currency, when.isoformat()))
    return row['rate_to_usd']


def to_usd(db, amount_minor, currency, when):
    """Convert minor units to USD at the rate effective on `when`."""
    rate = _rate(db, currency, when)
    if rate is None:
        return amount_minor
    return convert_amount(amount_minor, rate)


def _load(db):
    txns = [dict(r) for r in db.execute(
        'SELECT id, ref_id, date, amount_minor, currency, description, status '
        'FROM transactions ORDER BY date, amount_minor, ref_id, id')]
    invoices = [dict(r) for r in db.execute(
        'SELECT id, ref_id, issued, due, amount_minor, currency, customer, '
        'memo, matched, matched_txn FROM invoices')]
    return txns, invoices


def reconcile(db):
    txns, invoices = _load(db)
    status = {t['id']: t['status'] for t in txns}

    def set_status(tid, value):
        status[tid] = value

    for txn in txns:
        if txn['amount_minor'] < 0:
            _handle_refund(txn, txns, invoices, status)
        else:
            _handle_match(db, txn, invoices, status)

    # Persist all changes in one transaction.
    db.execute('BEGIN')
    try:
        for tid, value in status.items():
            db.execute('UPDATE transactions SET status=? WHERE id=?',
                       (value, tid))
        for inv in invoices:
            db.execute('UPDATE invoices SET matched=?, matched_txn=? '
                       'WHERE id=?',
                       (inv['matched'], inv['matched_txn'], inv['id']))
        db.execute('COMMIT')
    except BaseException:
        db.execute('ROLLBACK')
        raise


def _handle_match(db, txn, invoices, status):
    # Re-running reconcile must not degrade already-matched transactions.
    if txn['status'] == 'matched':
        if any(i['matched'] == 1 and i['matched_txn'] == txn['id']
               for i in invoices):
            return
    txn_date = date.fromisoformat(txn['date'])
    open_invs = [i for i in invoices if i['matched'] == 0]

    # a. single open invoice within +/-3 days whose converted amount matches
    best = None
    for inv in open_invs:
        issued = date.fromisoformat(inv['issued'])
        if abs(issued - txn_date) > WINDOW:
            continue
        inv_usd = to_usd(db, inv['amount_minor'], inv['currency'], issued)
        txn_usd = to_usd(db, txn['amount_minor'], txn['currency'], issued)
        if inv_usd == txn_usd:
            key = (abs(issued - txn_date), inv['ref_id'])
            if best is None or key < best[0]:
                best = (key, inv)
    if best is not None:
        inv = best[1]
        inv['matched'] = 1
        inv['matched_txn'] = txn['id']
        status[txn['id']] = 'matched'
        return

    # b. subset of 2-4 open invoices within the same window summing to the txn
    window_invs = [i for i in open_invs
                   if abs(date.fromisoformat(i['issued']) - txn_date) <= WINDOW]
    if len(window_invs) >= 2:
        for size in (2, 3, 4):
            if size > len(window_invs):
                continue
            candidates = []
            for subset in itertools.combinations(window_invs, size):
                anchor = min(date.fromisoformat(i['issued']) for i in subset)
                txn_usd = to_usd(db, txn['amount_minor'], txn['currency'], anchor)
                total = sum(to_usd(db, i['amount_minor'], i['currency'],
                                   date.fromisoformat(i['issued']))
                            for i in subset)
                if total != txn_usd:
                    continue
                day_diff = timedelta(0)
                for i in subset:
                    day_diff += abs(date.fromisoformat(i['issued']) - txn_date)
                ids = tuple(sorted(i['ref_id'] for i in subset))
                candidates.append((day_diff, ids, subset))
            if candidates:
                _day_diff, _ids, subset = min(candidates)
                for inv in subset:
                    inv['matched'] = 1
                    inv['matched_txn'] = txn['id']
                status[txn['id']] = 'matched'
                return

    # c. unmatched
    status[txn['id']] = 'unmatched'


def _handle_refund(txn, txns, invoices, status):
    """Reverse the most recently matched transaction with the same abs amount,
    same currency and identical (normalized) description."""
    target = None
    for t2 in reversed(txns):
        if t2['id'] == txn['id']:
            continue
        if (status[t2['id']] == 'matched'
                and abs(t2['amount_minor']) == abs(txn['amount_minor'])
                and t2['currency'] == txn['currency']
                and t2['description'] == txn['description']):
            target = t2
            break
    if target is None:
        status[txn['id']] = 'unmatched'
        return
    for inv in invoices:
        if inv['matched_txn'] == target['id']:
            inv['matched'] = 0
            inv['matched_txn'] = None
    status[target['id']] = 'reversed'
    status[txn['id']] = 'refund'
