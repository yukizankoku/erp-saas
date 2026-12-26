"""Parser/validator/renderer pola nomor (murni, tanpa I/O). ADR 0011 §2.

Token: `{BRANCH}` `{COMPANY}` `{YYYY}` `{YY}` `{MM}` `{DD}` dan tepat satu `{SEQ:n}` (n = lebar
zero-pad 1..18; `{SEQ}` = tanpa pad). Teks literal: huruf, angka, spasi, `/ _ . -`.
Reset yearly butuh `{YYYY}`/`{YY}`; monthly butuh `{YYYY}`/`{YY}` + `{MM}` (kalau tidak, dua
periode menghasilkan nomor dokumen yang sama).
"""

import re
import string
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime

from app.modules.numbering.errors import InvalidPattern

RESET_PERIODS = ("never", "yearly", "monthly")
MAX_PATTERN_LENGTH = 100
MAX_SEQ_WIDTH = 18
MAX_NUMBER_LENGTH = 64  # panjang nomor dokumen hasil render (kolom nomor dokumen ≤ 64)
MIN_SEQ_DIGITS_BUDGET = 9
_ORG_CODE = re.compile(r"[A-Za-z0-9_.\-]+")
NEVER_KEY = "-"
_DIGITS = frozenset(string.digits)
_ORG_CHARS = frozenset(string.ascii_letters + string.digits + "_.-")  # setara `_ORG_CODE`
_DATE_DIGITS = {"YYYY": 4, "YY": 2, "MM": 2, "DD": 2}

_TOKEN = re.compile(r"\{([^{}]*)\}")
_LITERAL = re.compile(r"[A-Za-z0-9 /_.\-]*")
_SEQ = re.compile(r"SEQ(?::([0-9]{1,2}))?")
_SIMPLE = frozenset({"BRANCH", "COMPANY", "YYYY", "YY", "MM", "DD"})
_DOC_TYPE = re.compile(r"[a-z][a-z0-9_.]{0,63}")


@dataclass(frozen=True, slots=True)
class ParsedPattern:
    # (literal, None) atau (None, nama token); SEQ disimpan terpisah.
    parts: tuple[tuple[str | None, str | None], ...]
    seq_width: int
    tokens: frozenset[str]


def validate_doc_type(value: str) -> str:
    if not _DOC_TYPE.fullmatch(value):
        raise InvalidPattern("doc_type must match [a-z][a-z0-9_.]{0,63}")
    return value


def parse_pattern(pattern: str, reset_period: str = "never") -> ParsedPattern:
    if reset_period not in RESET_PERIODS:
        raise InvalidPattern(f"unknown reset_period {reset_period!r}")
    if not pattern or len(pattern) > MAX_PATTERN_LENGTH:
        raise InvalidPattern(f"pattern must be 1..{MAX_PATTERN_LENGTH} characters")
    parts: list[tuple[str | None, str | None]] = []
    tokens: list[str] = []
    seq_width = 0
    pos = 0
    for m in _TOKEN.finditer(pattern):
        literal = pattern[pos : m.start()]
        if not _LITERAL.fullmatch(literal):
            raise InvalidPattern("pattern contains unsupported characters or unbalanced braces")
        if literal:
            parts.append((literal, None))
        body = m.group(1)
        seq = _SEQ.fullmatch(body)
        if seq is not None:
            width = int(seq.group(1)) if seq.group(1) is not None else 0
            if seq.group(1) is not None and not 1 <= width <= MAX_SEQ_WIDTH:
                raise InvalidPattern(f"SEQ width must be 1..{MAX_SEQ_WIDTH}")
            seq_width = width
            tokens.append("SEQ")
            parts.append((None, "SEQ"))
        elif body in _SIMPLE:
            tokens.append(body)
            parts.append((None, body))
        else:
            raise InvalidPattern(f"unknown token {{{body}}}")
        pos = m.end()
    tail = pattern[pos:]
    if not _LITERAL.fullmatch(tail):
        raise InvalidPattern("pattern contains unsupported characters or unbalanced braces")
    if tail:
        parts.append((tail, None))
    if tokens.count("SEQ") != 1:
        raise InvalidPattern("pattern must contain exactly one {SEQ:n} token")
    have = frozenset(tokens)
    has_year = "YYYY" in have or "YY" in have
    if reset_period == "yearly" and not has_year:
        raise InvalidPattern("yearly reset requires {YYYY} or {YY}")
    if reset_period == "monthly" and not (has_year and "MM" in have):
        raise InvalidPattern("monthly reset requires {YYYY} or {YY}, and {MM}")
    result = ParsedPattern(parts=tuple(parts), seq_width=seq_width, tokens=have)
    if _worst_case_length(result) > MAX_NUMBER_LENGTH:
        raise InvalidPattern(f"rendered number could exceed {MAX_NUMBER_LENGTH} characters")
    return result


def _worst_case_length(parsed: ParsedPattern) -> int:
    """Anggaran terburuk: kode org 16 (kolom 32, umumnya pendek; batas keras dicek saat render)
    dan SEQ minimal 9 digit."""
    widths = {"BRANCH": 16, "COMPANY": 16, "YYYY": 4, "YY": 2, "MM": 2, "DD": 2}
    widths["SEQ"] = max(parsed.seq_width, MIN_SEQ_DIGITS_BUDGET)
    return sum(len(lit) if lit is not None else widths[str(tok)] for lit, tok in parsed.parts)


def _positions(parsed: ParsedPattern) -> list[tuple[frozenset[str], bool]]:
    """Pola sebagai deret (himpunan karakter, boleh berulang)."""
    out: list[tuple[frozenset[str], bool]] = []
    for literal, token in parsed.parts:
        if literal is not None:
            out += [(frozenset(c), False) for c in literal]
        elif token == "SEQ":  # noqa: S105 - minimal `seq_width` digit, memanjang tanpa batas
            out += [(_DIGITS, False)] * (max(parsed.seq_width, 1) - 1) + [(_DIGITS, True)]
        elif token in _DATE_DIGITS:
            out += [(_DIGITS, False)] * _DATE_DIGITS[token]
        else:  # BRANCH/COMPANY: tiap kemunculan dianggap kode bebas (konservatif)
            out.append((_ORG_CHARS, True))
    return out


def patterns_overlap(a: str, b: str) -> bool:
    """Bisakah kedua pola merender string yang sama? (ADR 0011 §2)

    Sound, tidak presisi: tanggal dan kode org dilonggarkan, jadi boleh `True` berlebih tetapi
    tidak pernah `False` bila tabrakan mungkin. Penelusuran state gabungan, O(len(a) * len(b)).
    """
    left, right = _positions(parse_pattern(a)), _positions(parse_pattern(b))

    def moves(
        seq: list[tuple[frozenset[str], bool]], i: int
    ) -> Iterator[tuple[frozenset[str], int]]:
        if i < len(seq):
            yield seq[i][0], i + 1
        if i and seq[i - 1][1]:
            yield seq[i - 1][0], i

    seen = {(0, 0)}
    stack = [(0, 0)]
    while stack:
        i, j = stack.pop()
        if i == len(left) and j == len(right):
            return True
        for chars_a, next_i in moves(left, i):
            for chars_b, next_j in moves(right, j):
                if (next_i, next_j) not in seen and not chars_a.isdisjoint(chars_b):
                    seen.add((next_i, next_j))
                    stack.append((next_i, next_j))
    return False


def period_key(reset_period: str, local: datetime) -> str:
    """Kunci periode counter dari waktu LOKAL (zona company/cabang)."""
    if reset_period == "yearly":
        return f"{local.year:04d}"
    if reset_period == "monthly":
        return f"{local.year:04d}-{local.month:02d}"
    if reset_period == "never":
        return NEVER_KEY
    raise InvalidPattern(f"unknown reset_period {reset_period!r}")


def validate_codes(parsed: ParsedPattern, *, branch: str, company: str) -> None:
    """Kode org yang dirender hanya `[A-Za-z0-9_.-]` (tanpa `/`, `{}`, spasi, kontrol, bidi)."""
    for name, value in (("BRANCH", branch), ("COMPANY", company)):
        if name in parsed.tokens and not _ORG_CODE.fullmatch(value):
            raise InvalidPattern(f"{name} code has characters outside [A-Za-z0-9_.-]")


def render(parsed: ParsedPattern, *, seq: int, local: datetime, branch: str, company: str) -> str:
    validate_codes(parsed, branch=branch, company=company)
    values = {
        "YYYY": f"{local.year:04d}",
        "YY": f"{local.year % 100:02d}",
        "MM": f"{local.month:02d}",
        "DD": f"{local.day:02d}",
        "BRANCH": branch,
        "COMPANY": company,
        "SEQ": str(seq).zfill(parsed.seq_width),
    }
    out = "".join(lit if lit is not None else values[str(tok)] for lit, tok in parsed.parts)
    if len(out) > MAX_NUMBER_LENGTH:
        raise InvalidPattern(f"rendered number exceeds {MAX_NUMBER_LENGTH} characters")
    return out
