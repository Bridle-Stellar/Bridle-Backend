from decimal import Decimal

import pytest
from hypothesis import given, seed, settings
from hypothesis import strategies as st

from bridle_sdk import decimal_to_stroops, stroops_to_decimal

STROOPS_PER_XLM = 10_000_000
MAX_STROOPS = (1 << 127) - 1
PROPERTY_SETTINGS = settings(max_examples=100, deadline=None, database=None)


@seed(20261223)
@PROPERTY_SETTINGS
@given(
    whole=st.integers(min_value=1, max_value=10**12),
    fraction=st.integers(min_value=0, max_value=STROOPS_PER_XLM - 1),
)
def test_decimal_amount_round_trips_through_stroops(whole, fraction):
    amount = Decimal(f"{whole}.{fraction:07d}")
    stroops = decimal_to_stroops(amount)

    assert stroops == whole * STROOPS_PER_XLM + fraction
    assert stroops_to_decimal(stroops) == amount


@seed(20261223)
@PROPERTY_SETTINGS
@given(stroops=st.integers(min_value=1, max_value=MAX_STROOPS))
def test_stroops_round_trip_through_decimal(stroops):
    amount = stroops_to_decimal(stroops)

    assert decimal_to_stroops(amount) == stroops


@seed(20261223)
@PROPERTY_SETTINGS
@given(
    whole=st.integers(min_value=0, max_value=10**12),
    fraction=st.integers(min_value=0, max_value=9_999_999),
)
def test_rejects_amounts_with_sub_stroop_precision(whole, fraction):
    amount = f"{whole}.{fraction * 10 + 1:08d}"

    with pytest.raises(ValueError, match="finer than one stroop"):
        decimal_to_stroops(amount)


@seed(20261223)
@PROPERTY_SETTINGS
@given(amount=st.one_of(st.sampled_from(["", "not-a-number", "NaN", "Infinity", "-Infinity"]), st.integers(max_value=0).map(str)))
def test_rejects_invalid_or_non_positive_decimal_amounts(amount):
    with pytest.raises(ValueError):
        decimal_to_stroops(amount)


@pytest.mark.parametrize("amount", [True, 1.25, None])
def test_rejects_non_decimal_input_types(amount):
    with pytest.raises(TypeError):
        decimal_to_stroops(amount)


@seed(20261223)
@PROPERTY_SETTINGS
@given(stroops=st.integers(max_value=0))
def test_rejects_non_positive_stroops(stroops):
    with pytest.raises(ValueError):
        stroops_to_decimal(stroops)


@seed(20261223)
@PROPERTY_SETTINGS
@given(stroops=st.integers(min_value=MAX_STROOPS + 1, max_value=MAX_STROOPS + 10**9))
def test_rejects_stroops_above_signed_int128(stroops):
    whole, fraction = divmod(stroops, STROOPS_PER_XLM)
    amount = f"{whole}.{fraction:07d}"

    with pytest.raises(ValueError, match="signed int128"):
        decimal_to_stroops(amount)
    with pytest.raises(ValueError, match="signed int128"):
        stroops_to_decimal(stroops)


@pytest.mark.parametrize("stroops", [True, 1.25, "10000000"])
def test_rejects_non_integer_stroops(stroops):
    with pytest.raises(TypeError):
        stroops_to_decimal(stroops)
