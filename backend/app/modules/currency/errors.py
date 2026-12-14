"""Error mata uang & kurs (pesan id+en di `app.framework.errors._MESSAGES`)."""

from app.framework.errors import RecordError


class RateNotFound(RecordError):
    """Tidak ada kurs berlaku (tanggal <= tanggal diminta) untuk pasangan & jenis kurs."""

    code = "currency.rate_not_found"
    status_code = 422


class InvalidRate(RecordError):
    """Kurs/pasangan/tipe tidak valid (<= 0, di luar rentang, dari = ke, jenis salah)."""

    code = "currency.invalid_rate"
    status_code = 422


class UnknownCurrency(RecordError):
    """Kode mata uang tidak dikenal atau nonaktif."""

    code = "currency.unknown"
    status_code = 422
