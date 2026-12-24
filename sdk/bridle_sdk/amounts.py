"""Exact conversions between XLM decimal amounts and integer stroops."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

STROOPS_PER_XLM = 10_000_000
_MAX_STROOPS = (1 << 127) - 1


def decimal_to_stroops(amount: Decimal | int | str) -> int:
    """Convert a positive decimal XLM amount to stroops without float rounding."""
    if isinstance(amount, bool) or not isinstance(amount, (Decimal, int, str)):
        raise TypeError("amount must be a Decimal, integer, or decimal string; floats are not accepted")
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(amount)
    except InvalidOperation as exc:
        raise ValueError("amount must be a valid finite decimal") from exc
    if not value.is_finite() or value <= 0:
        raise ValueError("amount must be finite and positive")

    sign, digits, exponent = value.as_tuple()
    if not isinstance(exponent, int):
        raise ValueError("amount must be a finite decimal")
    coefficient = int("".join(str(digit) for digit in digits))
    while coefficient % 10 == 0:
        coefficient //= 10
        exponent += 1

    shift = exponent + 7
    if shift < 0:
        decimal_places = -shift
        if decimal_places >= len(str(coefficient)):
            raise ValueError("amount has precision finer than one stroop")
        coefficient, remainder = divmod(coefficient, 10**decimal_places)
        if remainder:
            raise ValueError("amount has precision finer than one stroop")
    else:
        if len(str(coefficient)) + shift > len(str(_MAX_STROOPS)):
            raise ValueError("amount exceeds the signed int128 stroop range")
        coefficient *= 10**shift

    if sign or coefficient > _MAX_STROOPS:
        raise ValueError("amount exceeds the signed int128 stroop range")
    return coefficient


def stroops_to_decimal(stroops: int) -> Decimal:
    """Convert a positive stroop amount to an exact seven-place Decimal."""
    if isinstance(stroops, bool) or not isinstance(stroops, int):
        raise TypeError("stroops must be an integer; floats are not accepted")
    if not 0 < stroops <= _MAX_STROOPS:
        raise ValueError("stroops must be positive and within the signed int128 range")
    return Decimal((0, tuple(int(digit) for digit in str(stroops)), -7))
