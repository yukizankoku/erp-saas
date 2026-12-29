"""Tipe field kustom: validasi config definisi dan normalisasi nilai ke bentuk JSONB kanonik.

Bentuk kanonik (ADR 0014 §4) menjadi syarat filter `@>` yang diindeks GIN, jadi normalisasi
deterministik dan tanpa float. Fungsi di sini murni (tanpa I/O); pemeriksaan relasi/file (butuh DB)
ada di service. Nilai input tidak pernah dimasukkan ke pesan error.
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Context, Decimal, InvalidOperation
from typing import Any, Final
from uuid import UUID

from app.framework.custom_fields.errors import DefinitionInvalid

FIELD_TYPES: Final = (
    "text",
    "integer",
    "decimal",
    "money",
    "date",
    "datetime",
    "boolean",
    "choice",
    "multi_choice",
    "relation",
    "file",
)
FIELD_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}$")
OPTION_VALUE_RE = re.compile(r"^[a-z0-9_]{1,64}$")
CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
MAX_TEXT_LENGTH = 4000
DEFAULT_TEXT_LENGTH = 255
MAX_OPTIONS = 200
MAX_MULTI_VALUES = 50
MAX_SCALE = 6
DEFAULT_SCALE = 2
INT64_MIN, INT64_MAX = -(2**63), 2**63 - 1
MAX_DECIMAL_DIGITS = 30
_QUANTIZE = Context(prec=100)
MAX_LABEL_LENGTH = 120
LABEL_LANGUAGES = ("id", "en")


class ValueIssue(Exception):
    """Nilai ditolak; `code` salah satu `ITEM_CODES`."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True, slots=True)
class FieldSpec:
    """Definisi efektif (setelah override company) untuk satu key."""

    key: str
    field_type: str
    config: dict[str, Any]
    required: bool = False
    default_value: Any = None
    filterable: bool = False
    personal: bool = False
    label: dict[str, str] = field(default_factory=dict)
    help_text: dict[str, str] = field(default_factory=dict)
    tab: str | None = None
    section: str | None = None
    sort_order: int = 0
    visible_role_ids: frozenset[UUID] | None = None
    editable_role_ids: frozenset[UUID] | None = None
    company_id: UUID | None = None  # asal definisi (None = level tenant)
    definition_id: UUID | None = None


# ---------------------------------------------------------------- config definisi


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _bad(reason: str) -> DefinitionInvalid:
    return DefinitionInvalid(reason)


def validate_label(
    label: Any, *, required_id: bool, what: str, limit: int = MAX_LABEL_LENGTH
) -> dict[str, str]:
    if not isinstance(label, dict):
        raise _bad(f"{what} must be an object")
    out: dict[str, str] = {}
    for lang, text in label.items():
        if lang not in LABEL_LANGUAGES or not isinstance(text, str):
            raise _bad(f"{what} has invalid language or text")
        text = text.strip()
        if len(text) > limit:
            raise _bad(f"{what} is too long")
        if not is_storable(text):
            raise _bad(f"{what} has characters that cannot be stored")
        if text:
            out[lang] = text
    if required_id and "id" not in out:
        raise _bad(f"{what}.id is required")
    return out


def _scale(config: dict[str, Any], out: dict[str, Any]) -> int:
    scale = config.get("scale", DEFAULT_SCALE)
    if not _is_int(scale) or not 0 <= scale <= MAX_SCALE:
        raise _bad("scale must be 0..6")
    out["scale"] = scale
    return int(scale)


def _validate_options(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw or len(raw) > MAX_OPTIONS:
        raise _bad("options must be a non-empty list of at most 200")
    seen: set[str] = set()
    options: list[dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"value", "label"}:
            raise _bad("invalid option")
        value = item.get("value")
        if not isinstance(value, str) or not OPTION_VALUE_RE.fullmatch(value) or value in seen:
            raise _bad("option value must be unique and match ^[a-z0-9_]{1,64}$")
        seen.add(value)
        options.append(
            {
                "value": value,
                "label": validate_label(item.get("label"), required_id=True, what="option label"),
            }
        )
    return options


def validate_config(field_type: str, config: Any) -> dict[str, Any]:
    """Validasi + normalisasi `config` definisi menurut tipe; kunci tak dikenal ditolak."""
    if field_type not in FIELD_TYPES:
        raise _bad("unknown field type")
    if not isinstance(config, dict):
        raise _bad("config must be an object")
    config = dict(config)
    out: dict[str, Any] = {}

    def take(name: str) -> Any:
        return config.pop(name, None)

    if field_type == "text":
        lo, hi = take("min_length"), take("max_length")
        lo = 0 if lo is None else lo
        hi = DEFAULT_TEXT_LENGTH if hi is None else hi
        if not (_is_int(lo) and _is_int(hi) and 0 <= lo <= hi <= MAX_TEXT_LENGTH and hi >= 1):
            raise _bad("invalid text length bounds")
        out.update(min_length=lo, max_length=hi)
    elif field_type == "integer":
        for name in ("min", "max"):
            v = take(name)
            if v is not None:
                if not _is_int(v) or not INT64_MIN <= v <= INT64_MAX:
                    raise _bad(f"{name} must be an integer")
                out[name] = v
        if "min" in out and "max" in out and out["min"] > out["max"]:
            raise _bad("min > max")
    elif field_type in ("decimal", "money"):
        scale = _scale({"scale": take("scale")} if "scale" in config else {}, out)
        for name in ("min", "max"):
            v = take(name)
            if v is not None:
                try:
                    out[name] = canonical_decimal(v, scale)
                except ValueIssue:
                    raise _bad(f"{name} is not a valid decimal for the scale") from None
        if "min" in out and "max" in out and Decimal(out["min"]) > Decimal(out["max"]):
            raise _bad("min > max")
        if field_type == "money":
            currency = take("currency")
            if currency is not None:
                if not isinstance(currency, str) or not CURRENCY_RE.fullmatch(currency):
                    raise _bad("currency must be a 3-letter ISO 4217 code")
                out["currency"] = currency
    elif field_type in ("date", "datetime"):
        for name in ("min", "max"):
            v = take(name)
            if v is not None:
                try:
                    out[name] = (parse_date if field_type == "date" else parse_datetime)(v)
                except ValueIssue:
                    raise _bad(f"{name} is not a valid {field_type}") from None
        if "min" in out and "max" in out and out["min"] > out["max"]:
            raise _bad("min > max")
    elif field_type in ("choice", "multi_choice"):
        out["options"] = _validate_options(take("options"))
    elif field_type == "relation":
        target = take("target_model")
        if not isinstance(target, str):
            raise _bad("target_model is required")
        out["target_model"] = target  # keberadaan di registry dicek service
    # boolean, file: tanpa config
    if config:
        raise _bad("unknown config keys")
    return out


def validate_default(spec: FieldSpec) -> Any:
    """Default diperlakukan sebagai input biasa (dinormalisasi); relation/file tak punya default."""
    if spec.default_value is None:
        return None
    if spec.field_type in ("relation", "file"):
        raise _bad("relation/file fields cannot have a default")
    try:
        return normalize_value(spec, spec.default_value)
    except ValueIssue:
        raise _bad("default value does not satisfy the field rules") from None


# ---------------------------------------------------------------- normalisasi nilai


def canonical_decimal(raw: Any, scale: int) -> str:
    """String desimal kanonik berskala tetap. Float/bool ditolak; digit berlebih = `scale`."""
    if isinstance(raw, bool) or not isinstance(raw, str | int | Decimal):
        raise ValueIssue("type")
    try:
        d = Decimal(raw.strip() if isinstance(raw, str) else raw)
    except (InvalidOperation, ValueError):
        raise ValueIssue("type") from None
    if not d.is_finite():
        raise ValueIssue("type")
    exponent = int(d.as_tuple().exponent)
    if len(d.as_tuple().digits) + max(exponent, 0) > MAX_DECIMAL_DIGITS or abs(exponent) > 40:
        raise ValueIssue("type")
    # Nol di belakang koma yang melebihi skala boleh (1.500 → 1.50), digit bermakna tidak.
    quantum = Decimal(1).scaleb(-scale)
    q = d.quantize(quantum, context=_QUANTIZE)  # presisi bawaan (28) < MAX_DECIMAL_DIGITS + skala
    if q != d:
        raise ValueIssue("scale")
    if q == 0:
        q = abs(q)  # tanpa "-0.00"
    return f"{q:.{scale}f}"


def parse_date(raw: Any) -> str:
    if isinstance(raw, datetime):
        raise ValueIssue("type")
    if isinstance(raw, date):
        return raw.isoformat()
    if not isinstance(raw, str) or len(raw) != 10:
        raise ValueIssue("type")
    try:
        return date.fromisoformat(raw).isoformat()
    except ValueError:
        raise ValueIssue("type") from None


def parse_datetime(raw: Any) -> str:
    """Input wajib ber-zona; disimpan UTC presisi detik `YYYY-MM-DDTHH:MM:SSZ`."""
    if isinstance(raw, datetime):
        dt = raw
    elif isinstance(raw, str) and len(raw) <= 40:
        try:
            dt = datetime.fromisoformat(raw)
        except ValueError:
            raise ValueIssue("type") from None
    else:
        raise ValueIssue("type")
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueIssue("type")
    try:
        utc = dt.astimezone(UTC)
    except OverflowError:  # tepi tahun 1/9999 dengan offset
        raise ValueIssue("type") from None
    # Bukan strftime: `%Y` tidak mengisi nol untuk tahun < 1000, jadi urutan teks (min/max) rusak.
    return utc.replace(microsecond=0, tzinfo=None).isoformat() + "Z"


def parse_uuid(raw: Any) -> str:
    if isinstance(raw, UUID):
        return str(raw)
    if not isinstance(raw, str) or len(raw) != 36:
        raise ValueIssue("type")
    try:
        return str(UUID(raw))
    except ValueError:
        raise ValueIssue("type") from None


def _check_range(value: Decimal | int | str, spec: FieldSpec) -> None:
    lo, hi = spec.config.get("min"), spec.config.get("max")
    if isinstance(value, str) and spec.field_type in ("decimal", "money"):
        cmp: Any = Decimal(value)
        lo = Decimal(lo) if lo is not None else None
        hi = Decimal(hi) if hi is not None else None
    else:
        cmp = value
    if lo is not None and cmp < lo:
        raise ValueIssue("min")
    if hi is not None and cmp > hi:
        raise ValueIssue("max")


def is_storable(value: str) -> bool:
    """False untuk NUL atau surrogate tak berpasangan: ditolak `jsonb`, jadi 500 bila lolos."""
    return "\x00" not in value and not any("\ud800" <= c <= "\udfff" for c in value)


def normalize_value(spec: FieldSpec, raw: Any, *, for_filter: bool = False) -> Any:
    """Nilai kanonik, atau `ValueIssue`. `for_filter` melewati batas/opsi."""
    t, cfg = spec.field_type, spec.config
    if t == "text":
        if not isinstance(raw, str):
            raise ValueIssue("type")
        text = raw.strip()
        if len(text) > MAX_TEXT_LENGTH:  # sebelum memindai isi
            raise ValueIssue("max_length")
        if not is_storable(text):
            raise ValueIssue("type")
        if not for_filter:
            if len(text) < cfg.get("min_length", 0):
                raise ValueIssue("min_length")
            if len(text) > cfg.get("max_length", DEFAULT_TEXT_LENGTH):
                raise ValueIssue("max_length")
        return text
    if t == "integer":
        if not _is_int(raw) or not INT64_MIN <= raw <= INT64_MAX:
            raise ValueIssue("type")
        if not for_filter:
            _check_range(raw, spec)
        return raw
    if t == "decimal":
        out = canonical_decimal(raw, cfg.get("scale", DEFAULT_SCALE))
        if not for_filter:
            _check_range(out, spec)
        return out
    if t == "money":
        if not isinstance(raw, dict) or set(raw) - {"amount", "currency"} or "amount" not in raw:
            raise ValueIssue("type")
        amount = canonical_decimal(raw["amount"], cfg.get("scale", DEFAULT_SCALE))
        fixed = cfg.get("currency")
        currency = raw.get("currency", fixed)
        if not isinstance(currency, str) or not CURRENCY_RE.fullmatch(currency):
            raise ValueIssue("currency")
        if fixed is not None and currency != fixed:
            raise ValueIssue("currency")
        if not for_filter:
            _check_range(amount, spec)
        return {"amount": amount, "currency": currency}
    if t in ("date", "datetime"):
        out = (parse_date if t == "date" else parse_datetime)(raw)
        if not for_filter:
            lo, hi = cfg.get("min"), cfg.get("max")
            if lo is not None and out < lo:
                raise ValueIssue("min")
            if hi is not None and out > hi:
                raise ValueIssue("max")
        return out
    if t == "boolean":
        if not isinstance(raw, bool):
            raise ValueIssue("type")
        return raw
    if t == "choice":
        if not isinstance(raw, str):
            raise ValueIssue("type")
        if (for_filter and len(raw) > 64) or (
            not for_filter and raw not in {o["value"] for o in cfg["options"]}
        ):
            raise ValueIssue("choice")
        return raw
    if t == "multi_choice":
        if not isinstance(raw, list) or len(raw) > MAX_MULTI_VALUES:
            raise ValueIssue("type")
        if not all(isinstance(v, str) for v in raw):
            raise ValueIssue("type")
        if not for_filter and not set(raw) <= {o["value"] for o in cfg["options"]}:
            raise ValueIssue("choice")
        return sorted(set(raw))
    if t in ("relation", "file"):
        return parse_uuid(raw)
    raise ValueIssue("type")  # pragma: no cover


def is_empty(value: Any) -> bool:
    """Dianggap 'tidak diisi' untuk `required` (boolean `false` dan angka 0 adalah nilai)."""
    return value is None or value == "" or value == []
