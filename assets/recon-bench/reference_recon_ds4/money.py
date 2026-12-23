"""Money: integer minor-unit amounts, half-up rounding, pro-rata allocation.

All monetary values are integer minor units (one hundredth of a unit). Binary
floating point never enters a value that reaches output; parsing, rounding and
conversion go through the :mod:`decimal` module.
"""

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from . import InputError

_CENT = Decimal('0.01')
_UNIT = Decimal('1')


def parse_amount(text):
    """Parse a decimal string into integer minor units.

    Rounding is half-up, away from zero (2.345 -> 235 minor units,
    -2.345 -> -235 minor units). A field beginning with '=' is CSV-injection
    text and is never interpreted as a number.
    """
    s = text.strip()
    if not s:
        raise InputError("empty amount")
    if s.startswith('='):
        raise InputError("formula-like value is not a number: %r" % text)
    try:
        d = Decimal(s).quantize(_CENT, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        raise InputError("not a number: %r" % text)
    return int(d * 100)


def format_amount(units):
    """Format integer minor units as a 2-decimal string (10000 -> '100.00')."""
    sign = '-' if units < 0 else ''
    u = abs(units)
    return '%s%d.%02d' % (sign, u // 100, u % 100)


def convert_amount(units, rate_text):
    """Convert minor units by a decimal rate; round half-up away from zero."""
    rate = Decimal(rate_text)
    return int((Decimal(units) * rate).quantize(_UNIT, rounding=ROUND_HALF_UP))


def allocate(total_units, items):
    """Allocate total_units across items pro rata.

    items is an iterable of (invoice_ref_id, weight_units). Returns allocated
    units in item order. Allocations sum exactly to total_units. Leftover minor
    units are given one each to the largest allocations, ties broken by lowest
    invoice id (lexicographic). A negative leftover (rounding overshoot) is
    taken one each from the smallest allocations, ties by lowest id.
    """
    items = list(items)  # (ref_id, weight_units)
    total_weight = sum(w for _, w in items)
    if total_weight == 0:
        raise InputError("allocation with zero total weight")
    allocs = []
    for _ref, w in items:
        share = (Decimal(w) / Decimal(total_weight)) * Decimal(total_units)
        allocs.append(int(share.quantize(_UNIT, rounding=ROUND_HALF_UP)))
    remainder = total_units - sum(allocs)
    n = len(allocs)
    if remainder > 0:
        order = sorted(range(n), key=lambda i: (-allocs[i], items[i][0]))
        for i in order:
            if remainder <= 0:
                break
            allocs[i] += 1
            remainder -= 1
    elif remainder < 0:
        order = sorted(range(n), key=lambda i: (allocs[i], items[i][0]))
        for i in order:
            if remainder >= 0:
                break
            allocs[i] -= 1
            remainder += 1
    return allocs
