"""Command-line interface: argument parsing, exit codes, stdout/stderr routing.

Report goes to stdout (or the --out file); diagnostics go to stderr. Exit:
0 = all matched, 1 = something unmatched, 2 = input/config error.
"""

import argparse
import json
import sys
from datetime import date

from . import InputError
from . import matching, parsing, report, store


def _parse_as_of(text):
    if text is None:
        return None
    return parsing.parse_date(text, 'iso')


def _emit(args, rep, aging):
    if getattr(args, 'json', False):
        text = json.dumps(rep, indent=2) + '\n'
    else:
        text = report.render_text(rep, aging=aging)
    out = getattr(args, 'out', None)
    if out:
        report.write_atomic(out, text)
    else:
        sys.stdout.write(text)


def _cmd_import(args):
    txn_records = parsing.parse_transactions(args.transactions, args.date_format)
    inv_records = parsing.parse_invoices(args.invoices, args.date_format)
    rate_records = parsing.parse_rates(args.rates) if args.rates else []
    db = store.connect()
    try:
        store.init(db)
        txn_ins, inv_ins, rate_ins = store.import_all(
            db, txn_records, inv_records, rate_records,
            fail_after=args.fail_after)
    finally:
        db.close()
    sys.stdout.write('inserted %d transactions, %d invoices, %d rates\n'
                     % (txn_ins, inv_ins, rate_ins))
    return 0


def _cmd_reconcile(args):
    db = store.connect()
    try:
        store.init(db)
        matching.reconcile(db)
        rep = report.build_matching_report(db)
    finally:
        db.close()
    _emit(args, rep, aging=False)
    return report.exit_code(rep)


def _cmd_report(args):
    db = store.connect()
    try:
        store.init(db)
        as_of = _parse_as_of(args.as_of)
        if as_of is None:
            as_of = date.today()   # the only place the clock is read
        rep = report.build_aging_report(db, as_of)
    finally:
        db.close()
    _emit(args, rep, aging=True)
    return report.exit_code(rep)


def build_parser():
    parser = argparse.ArgumentParser(prog='recon',
                                     description='payment reconciliation engine')
    sub = parser.add_subparsers(dest='command')

    p = sub.add_parser('import')
    p.add_argument('--transactions', required=True)
    p.add_argument('--invoices', required=True)
    p.add_argument('--date-format', choices=['iso', 'dmy'], default='iso')
    p.add_argument('--rates')
    p.add_argument('--fail-after', type=int, default=None, help=argparse.SUPPRESS)

    p = sub.add_parser('reconcile')
    p.add_argument('--as-of')
    p.add_argument('--json', action='store_true')

    p = sub.add_parser('report')
    p.add_argument('--as-of')
    p.add_argument('--json', action='store_true')
    p.add_argument('--out')

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv if argv is not None else sys.argv[1:])
    if args.command is None:
        build_parser().print_help(sys.stderr)
        return 2
    try:
        if args.command == 'import':
            return _cmd_import(args)
        if args.command == 'reconcile':
            return _cmd_reconcile(args)
        if args.command == 'report':
            return _cmd_report(args)
    except InputError as e:
        sys.stderr.write('recon: %s\n' % e.message)
        return 2
    except Exception as e:  # unexpected failure -> configuration/input error
        sys.stderr.write('recon: %s\n' % e)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
