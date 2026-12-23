"""Text and JSON reporting, plus atomic file writes."""

import json
import os
import tempfile
from datetime import date

from .money import format_amount


def _load(db):
    txns = [dict(r) for r in db.execute(
        'SELECT ref_id, date, amount_minor, currency, description, status '
        'FROM transactions ORDER BY date, amount_minor, ref_id, id')]
    invs = [dict(r) for r in db.execute(
        'SELECT ref_id, issued, due, amount_minor, currency, customer, memo, '
        'matched FROM invoices ORDER BY ref_id, id')]
    return txns, invs


def _fmt_txn(t):
    return {'ref_id': t['ref_id'], 'date': t['date'],
            'amount': format_amount(t['amount_minor']), 'currency': t['currency'],
            'description': t['description']}


def _fmt_inv(i):
    return {'ref_id': i['ref_id'], 'issued': i['issued'], 'due': i['due'],
            'amount': format_amount(i['amount_minor']), 'currency': i['currency'],
            'customer': i['customer'], 'memo': i['memo']}


def _summary(db):
    txns, invs = _load(db)
    unmatched_txns = [t for t in txns if t['status'] == 'unmatched']
    unmatched_invs = [i for i in invs if i['matched'] == 0]
    return {
        'transactions_total': len(txns),
        'transactions_matched': len(txns) - len(unmatched_txns),
        'transactions_unmatched': len(unmatched_txns),
        'invoices_total': len(invs),
        'invoices_matched': len(invs) - len(unmatched_invs),
        'invoices_unmatched': len(unmatched_invs),
        'unmatched_transactions': [_fmt_txn(t) for t in unmatched_txns],
        'unmatched_invoices': [_fmt_inv(i) for i in unmatched_invs],
    }


def build_matching_report(db):
    """Report used by `reconcile` (no aging buckets)."""
    return _summary(db)


def aging_buckets(invs, as_of):
    """Bucket unmatched invoices by whole-day age from `due` to `as_of`.

    Buckets are 0-30, 31-60, 61-90, 90+ with the lower bound inclusive
    (30 -> 0-30, 31 -> 31-60, 90 -> 61-90, 91 -> 90+). Invoices not yet due
    (negative age) are omitted from the buckets.
    """
    buckets = {'0-30': [], '31-60': [], '61-90': [], '90+': []}
    for i in invs:
        if i['matched'] == 1:
            continue
        age = (as_of - date.fromisoformat(i['due'])).days
        if age < 0:
            continue
        if age <= 30:
            buckets['0-30'].append(i)
        elif age <= 60:
            buckets['31-60'].append(i)
        elif age <= 90:
            buckets['61-90'].append(i)
        else:
            buckets['90+'].append(i)
    return buckets


def build_aging_report(db, as_of):
    """Report used by `report`: unmatched invoices bucketed by age."""
    rep = _summary(db)
    rep['as_of'] = as_of.isoformat()
    rep['aging'] = {k: [_fmt_inv(i) for i in v]
                    for k, v in aging_buckets(_load(db)[1], as_of).items()}
    return rep


def render_text(rep, aging=False):
    lines = []
    if aging:
        lines.append('Aging report (as of %s)' % rep['as_of'])
    else:
        lines.append('Reconciliation report')
    lines.append('Transactions: %d total, %d matched, %d unmatched'
                 % (rep['transactions_total'], rep['transactions_matched'],
                    rep['transactions_unmatched']))
    lines.append('Invoices: %d total, %d matched, %d unmatched'
                 % (rep['invoices_total'], rep['invoices_matched'],
                    rep['invoices_unmatched']))
    lines.append('')
    lines.append('Unmatched transactions:')
    for t in rep['unmatched_transactions']:
        lines.append('  %s | %s | %s %s | %s'
                     % (t['ref_id'], t['date'], t['amount'], t['currency'],
                        t['description']))
    if not rep['unmatched_transactions']:
        lines.append('  (none)')
    lines.append('')
    if aging:
        lines.append('Unmatched invoices by age:')
        for key in ('0-30', '31-60', '61-90', '90+'):
            rows = rep['aging'][key]
            lines.append('  %s (%d):' % (key, len(rows)))
            for i in rows:
                lines.append('    %s | due %s | %s %s | %s | %s'
                             % (i['ref_id'], i['due'], i['amount'],
                                i['currency'], i['customer'], i['memo']))
    else:
        lines.append('Unmatched invoices:')
        for i in rep['unmatched_invoices']:
            lines.append('  %s | due %s | %s %s | %s | %s'
                         % (i['ref_id'], i['due'], i['amount'],
                            i['currency'], i['customer'], i['memo']))
        if not rep['unmatched_invoices']:
            lines.append('  (none)')
    return '\n'.join(lines) + '\n'


def exit_code(rep):
    """Exit 0 if every transaction matched; 1 if any is unmatched."""
    if rep['transactions_unmatched'] == 0 and rep['invoices_unmatched'] == 0:
        return 0
    return 1


def write_atomic(path, text):
    """Write text to path atomically via a temp file plus rename."""
    directory = os.path.dirname(os.path.abspath(path)) or '.'
    fd, tmp = tempfile.mkstemp(dir=directory, prefix='.recon_', suffix='.tmp')
    try:
        os.write(fd, text.encode('utf-8'))
    finally:
        os.close(fd)
    os.replace(tmp, path)
