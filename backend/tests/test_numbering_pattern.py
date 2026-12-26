"""Unit pola penomoran (ADR 0011): parser, validasi, kunci periode, render."""

import random
import time
from datetime import datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.modules.numbering.errors import InvalidPattern
from app.modules.numbering.pattern import (
    parse_pattern,
    patterns_overlap,
    period_key,
    render,
    validate_doc_type,
)
from app.modules.numbering.schemas import PreviewRequest, SeriesCreate, SeriesUpdate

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


def test_schema_forbids_unknown_fields_and_null() -> None:
    ok = SeriesCreate(company_id=uuid4(), doc_type="inv", pattern="INV-{SEQ:4}")
    assert ok.gapless and ok.active
    with pytest.raises(ValidationError):
        SeriesUpdate(pattern=None)
    for model, data in (
        (SeriesCreate, {"company_id": uuid4(), "doc_type": "inv", "pattern": "{SEQ}"}),
        (SeriesUpdate, {}),
        (PreviewRequest, {"company_id": uuid4(), "pattern": "{SEQ}"}),
    ):
        with pytest.raises(ValidationError, match="extra_forbidden"):
            model.model_validate({**data, "doc_typ": "x"})


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        ("INV/{SEQ:4}", "INV/{SEQ:4}", True),
        ("INV/{SEQ:4}", "INV/{SEQ:6}", True),  # seq 10000+ memanjang
        ("INV/{SEQ:4}", "FKT/{SEQ:4}", False),
        ("INV/{SEQ}", "INV-{SEQ}", False),
        ("{SEQ}", "1{SEQ}", True),
        ("INV/{SEQ}", "INV/{SEQ}A", False),
        ("INV/{YYYY}/{SEQ}", "INV/2026/{SEQ}", True),
        ("INV/{YYYY}/{SEQ}", "INV/{YY}/{SEQ}", False),
        ("INV/{YY}{MM}{SEQ:3}", "INV/{SEQ:7}", True),
        ("{COMPANY}/INV/{SEQ}", "{COMPANY}/FKT/{SEQ}", False),
        ("{COMPANY}/{SEQ}", "HQ/{SEQ}", True),
        ("{BRANCH}-{SEQ}", "{COMPANY}-{SEQ}", True),
        ("{COMPANY}/{SEQ}", "INV/{COMPANY}/{SEQ}", False),  # kode tak mungkin memuat "/"
    ],
)
def test_patterns_overlap(a: str, b: str, expected: bool) -> None:
    assert patterns_overlap(a, b) is expected
    assert patterns_overlap(b, a) is expected


def test_patterns_overlap_never_misses_a_collision() -> None:
    """Acak berbenih: dua render yang sama ⇒ `patterns_overlap` wajib True."""
    rnd = random.Random(183)  # noqa: S311
    pieces = ["A", "1", "0", "-", "20", "{YY}", "{YYYY}", "{MM}", "{DD}", "{BRANCH}", "{COMPANY}"]
    local = [datetime(2001, 1, 1), datetime(2026, 10, 11)]
    codes = ["A", "1", "A-1", "01", "20"]

    def pattern() -> str:
        head, tail = (rnd.choices(pieces, k=rnd.randint(0, 2)) for _ in range(2))
        return "".join([*head, rnd.choice(["{SEQ}", "{SEQ:1}", "{SEQ:3}"]), *tail])

    def samples(p: str) -> set[str]:
        parsed = parse_pattern(p)
        return {
            render(parsed, seq=seq, local=at, branch=rnd.choice(codes), company=rnd.choice(codes))
            for seq in (1, 2, 10, 11, 100, 2026)
            for at in local
        }

    collisions = 0
    for _ in range(3000):
        a, b = pattern(), pattern()
        try:
            shared = samples(a) & samples(b)
        except InvalidPattern:  # hasil melebihi anggaran panjang
            continue
        if shared:
            collisions += 1
            assert patterns_overlap(a, b), (a, b, shared)
    assert collisions > 100


def test_patterns_overlap_is_fast_at_max_length() -> None:
    a = "A" * 45 + "{SEQ:18}"
    b = "A" * 46 + "{SEQ}"
    started = time.perf_counter()
    for _ in range(100):
        assert patterns_overlap(a, b) is False
        assert patterns_overlap(a, a) is True
    assert time.perf_counter() - started < 5


def test_render_rejects_unsafe_codes_and_overlong_numbers() -> None:
    p = parse_pattern("{COMPANY}/{BRANCH}/{SEQ:3}")
    for bad in ("A/B", "A{B}", "A B", "A\u202eB", "A\nB", ""):
        with pytest.raises(InvalidPattern):
            render(p, seq=1, local=LOCAL, branch=bad, company="HQ")
    assert render(p, seq=1, local=LOCAL, branch="J-1.x_", company="HQ") == "HQ/J-1.x_/001"
    big = parse_pattern("N-{SEQ:3}")
    with pytest.raises(InvalidPattern):
        render(big, seq=10**70, local=LOCAL, branch="", company="")
