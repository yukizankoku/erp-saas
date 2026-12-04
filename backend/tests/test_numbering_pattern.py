"""Unit pola penomoran (ADR 0011): parser, validasi, kunci periode, render."""

from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.modules.numbering.errors import InvalidPattern
from app.modules.numbering.pattern import parse_pattern, period_key, render, validate_doc_type
from app.modules.numbering.schemas import SeriesCreate, SeriesUpdate

LOCAL = datetime(2026, 3, 9, 8, 0, tzinfo=ZoneInfo("Asia/Jakarta"))


def test_render_all_tokens() -> None:
    p = parse_pattern("{COMPANY}/INV/{BRANCH}/{YYYY}/{YY}/{MM}/{DD}/{SEQ:5}", "monthly")
    out = render(p, seq=42, local=LOCAL, branch="JKT", company="HQ")
    assert out == "HQ/INV/JKT/2026/26/03/09/00042"


def test_seq_without_width_and_overflow() -> None:
    p = parse_pattern("N-{SEQ}")
    assert render(p, seq=7, local=LOCAL, branch="", company="") == "N-7"
    p = parse_pattern("N-{SEQ:2}")
    assert render(p, seq=12345, local=LOCAL, branch="", company="") == "N-12345"


@pytest.mark.parametrize(
    ("pattern", "reset"),
    [
        ("", "never"),
        ("INV-{SEQ:5}-{SEQ:5}", "never"),  # dua SEQ
        ("INV-{YYYY}", "never"),  # tanpa SEQ
        ("INV-{FOO}-{SEQ:5}", "never"),  # token tak dikenal
        ("INV-{seq:5}", "never"),  # case-sensitive
        ("INV-{SEQ:0x}", "never"),
        ("INV-{SEQ:0}", "never"),
        ("INV-{SEQ:00}", "never"),
        ("{COMPANY}/{BRANCH}/" + "X" * 30 + "/{SEQ:5}", "never"),  # bisa > 64
        ("INV-{SEQ:19}", "never"),  # terlalu lebar
        ("INV-{SEQ:5", "never"),  # kurung tak seimbang
        ("INV-}{SEQ:5}", "never"),
        ("INV-{{SEQ:5}}", "never"),
        ("INV'--{SEQ:5}", "never"),  # karakter terlarang
        ("INV-{SEQ:5}", "yearly"),  # yearly tanpa tahun
        ("INV-{YYYY}-{SEQ:5}", "monthly"),  # monthly tanpa bulan
        ("INV-{MM}-{SEQ:5}", "monthly"),  # monthly tanpa tahun
        ("INV-{SEQ:5}", "weekly"),
        ("X" * 101 + "{SEQ}", "never"),
    ],
)
def test_invalid_patterns(pattern: str, reset: str) -> None:
    with pytest.raises(InvalidPattern):
        parse_pattern(pattern, reset)


def test_valid_reset_requirements() -> None:
    parse_pattern("INV/{YY}/{SEQ:4}", "yearly")
    parse_pattern("INV/{YY}{MM}/{SEQ:4}", "monthly")
    parse_pattern("INV/{SEQ:4}", "never")


def test_period_key() -> None:
    assert period_key("never", LOCAL) == "-"
    assert period_key("yearly", LOCAL) == "2026"
    assert period_key("monthly", LOCAL) == "2026-03"


def test_doc_type() -> None:
    assert validate_doc_type("sales.invoice") == "sales.invoice"
    for bad in ("", "Sales", "1abc", "a b", "a" * 65):
        with pytest.raises(InvalidPattern):
            validate_doc_type(bad)


def test_schema_rejects_invalid_pattern() -> None:
    with pytest.raises(ValidationError):
        SeriesCreate(company_id=uuid4(), doc_type="inv", pattern="INV-{FOO}")
    with pytest.raises(ValidationError):
        SeriesCreate(
            company_id=uuid4(), doc_type="inv", pattern="INV-{SEQ:4}", reset_period="yearly"
        )
    ok = SeriesCreate(
        company_id=uuid4(), doc_type="inv", pattern="INV-{YYYY}-{SEQ:4}", reset_period="yearly"
    )
    assert ok.gapless and ok.active
    with pytest.raises(ValidationError):
        SeriesUpdate(pattern=None)


def test_render_rejects_unsafe_codes_and_overlong_numbers() -> None:
    p = parse_pattern("{COMPANY}/{BRANCH}/{SEQ:3}")
    for bad in ("A/B", "A{B}", "A B", "A\u202eB", "A\nB", ""):
        with pytest.raises(InvalidPattern):
            render(p, seq=1, local=LOCAL, branch=bad, company="HQ")
    assert render(p, seq=1, local=LOCAL, branch="J-1.x_", company="HQ") == "HQ/J-1.x_/001"
    big = parse_pattern("N-{SEQ:3}")
    with pytest.raises(InvalidPattern):
        render(big, seq=10**70, local=LOCAL, branch="", company="")
