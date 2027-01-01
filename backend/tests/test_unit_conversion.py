"""Konversi satuan (#421): pulang-pergi dalam 6 desimal tidak pernah mengubah jumlah."""

from collections.abc import Callable
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.framework.errors import RecordFieldInvalid
from app.modules.products.conversion import from_base, to_base

Convert = Callable[[Decimal, Decimal], Decimal]
PAIRS = [(to_base, from_base), (from_base, to_base)]
QUANTITIES = st.decimals(min_value=-(10**9), max_value=10**9, places=6)
# NUMERIC(20,10), selalu positif.
FACTORS = st.decimals(min_value=Decimal("0.0000000001"), max_value=10**6, places=10)
PACKS = st.decimals(min_value=1, max_value=10**4, places=10)


@pytest.mark.parametrize(("there", "back"), PAIRS)
@given(quantity=QUANTITIES, factor=FACTORS)
def test_a_conversion_is_either_exact_or_refused(
    there: Convert, back: Convert, quantity: Decimal, factor: Decimal
) -> None:
    try:
        result = there(quantity, factor)
    except RecordFieldInvalid as exc:
        assert exc.reason in {"products.quantity_not_exact", "products.quantity_out_of_range"}
        return
    assert result.as_tuple().exponent == -6
    assert back(result, factor) == quantity


@given(quantity=QUANTITIES, factor=PACKS)
def test_packs_of_one_or_more_always_reach_the_stock_unit(
    quantity: Decimal, factor: Decimal
) -> None:
    assert from_base(to_base(quantity, factor), factor) == quantity


@pytest.mark.parametrize(
    ("convert", "quantity", "factor", "expected"),
    [
        (to_base, "2", "12", "24"),
        (from_base, "30", "12", "2.5"),
        (to_base, "1500", "0.001", "1.5"),
        (from_base, "-6", "12", "-0.5"),
    ],
)
def test_ordinary_conversions(convert: Convert, quantity: str, factor: str, expected: str) -> None:
    assert convert(Decimal(quantity), Decimal(factor)) == Decimal(expected)


@pytest.mark.parametrize(
    ("convert", "quantity", "factor", "reason"),
    [
        (from_base, "1", "12", "not_exact"),  # 1/12 lusin tidak habis
        (to_base, "1", "0.3333333333", "not_exact"),
        (to_base, "0.0001", "0.001", "not_exact"),  # habis menjadi nol
        (to_base, "1.0000001", "12", "not_exact"),  # lebih dari 6 desimal
        (to_base, "99999999999999", "2", "out_of_range"),
        (from_base, "99999999999999", "0.5", "out_of_range"),
        (to_base, "NaN", "2", "out_of_range"),
        (to_base, "Infinity", "2", "out_of_range"),
    ],
)
def test_nothing_is_lost_silently(
    convert: Convert, quantity: str, factor: str, reason: str
) -> None:
    with pytest.raises(RecordFieldInvalid) as caught:
        convert(Decimal(quantity), Decimal(factor))
    assert caught.value.reason == f"products.quantity_{reason}"
