"""Error penomoran (Problem Details; pesan id+en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import RecordError


class InvalidPattern(RecordError):
    """Pola/doc_type/kombinasi reset tidak valid. `reason` hanya untuk log/test (bukan respons)."""

    code = "numbering.invalid_pattern"
    status_code = 422

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class SeriesUnavailable(RecordError):
    """Tidak ada seri aktif untuk (company, doc_type, branch, device) yang diminta."""

    code = "numbering.series_unavailable"
    status_code = 422


class JournalSeriesMissing(SeriesUnavailable):
    """Posting jurnal tanpa seri `accounting.journal` aktif."""

    code = "accounting.series_missing"

    def __init__(self, doc_type: str) -> None:
        super().__init__(doc_type)
        self.details = {"doc_type": doc_type}


class SeriesExhausted(RecordError):
    """Terlalu banyak nomor berurutan sudah dipakai kode manual; pola perlu diganti."""

    code = "numbering.series_exhausted"
    status_code = 409


class NumberingContextInvalid(RecordError):
    """Cabang tidak ada / bukan milik company, atau pola butuh `{BRANCH}` tanpa cabang."""

    code = "numbering.context_invalid"
    status_code = 422


class SeriesExists(RecordError):
    """Seri untuk kombinasi (company, branch, doc_type, device) sudah ada."""

    code = "numbering.series_exists"
    status_code = 409


class PatternReused(RecordError):
    """Pola bisa menghasilkan nomor yang sama dengan seri lain di scope ini (ADR 0011 §2)."""

    code = "numbering.pattern_reused"
    status_code = 409


class SeriesBusy(RecordError):
    """Lock konfigurasi seri tak didapat (penerbitan nomor sedang berjalan); boleh diulang."""

    code = "numbering.series_busy"
    status_code = 409


class ResetPeriodLocked(RecordError):
    """`reset_period` tak boleh diubah setelah seri pernah menerbitkan nomor."""

    code = "numbering.reset_period_locked"
    status_code = 409
