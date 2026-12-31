"""Bagan akun siap pakai (ACC-01): dagang, jasa, manufaktur. Titik awal yang bebas diubah.

Isinya WAJIB diperiksa akuntan sebelum rilis pertama (ADR 0023, Konsekuensi). Setelah terpasang,
akun menjadi data perusahaan: perubahan di berkas ini tidak mengubah tenant yang sudah memakainya.
"""

from dataclasses import dataclass
from typing import Literal

TemplateKey = Literal["trade", "service", "manufacturing"]


@dataclass(frozen=True, slots=True)
class Line:
    code: str
    id: str
    en: str
    type: str
    parent: str | None = None  # None = akun kelompok paling atas

    @property
    def is_group(self) -> bool:
        return self.parent is None


def _group(code: str, id: str, en: str, type: str, *lines: tuple[str, str, str, str]) -> list[Line]:
    """Satu akun kelompok dan isinya; tiap isi = (kode, nama id, nama en, jenis)."""
    return [Line(code, id, en, type), *(Line(*line, parent=code) for line in lines)]


_CA, _CL = "other_current_asset", "other_current_liability"
_RECEIVED = (
    "2190",
    "Barang diterima belum ditagih",
    "Goods received not invoiced",
    _CL,
)
_SALES = (
    ("4100", "Penjualan", "Sales", "revenue"),
    ("4200", "Retur penjualan", "Sales returns", "revenue"),
    ("4300", "Potongan penjualan", "Sales discounts", "revenue"),
)
_STOCK_LOSS = ("5900", "Selisih persediaan", "Inventory differences", "cost_of_sales")


def _chart(
    stock: tuple[tuple[str, str, str, str], ...],
    revenue: tuple[tuple[str, str, str, str], ...],
    costs: list[Line],
) -> tuple[Line, ...]:
    return tuple(
        _group(
            "1100", "Aset lancar", "Current assets", _CA,
            ("1110", "Kas", "Cash", "cash_bank"),
            ("1120", "Bank", "Bank", "cash_bank"),
            ("1130", "Piutang usaha", "Trade receivables", "receivable"),
            ("1140", "Piutang lain", "Other receivables", _CA),
            *stock,
            ("1160", "Uang muka pembelian", "Advances to suppliers", _CA),
            ("1170", "Beban dibayar di muka", "Prepaid expenses", _CA),
            ("1180", "PPN masukan", "Input VAT", _CA),
            ("1190", "Pajak penghasilan dibayar di muka", "Prepaid income tax", _CA),
        )
        + _group(
            "1500", "Aset tetap", "Fixed assets", "fixed_asset",
            ("1510", "Tanah", "Land", "fixed_asset"),
            ("1520", "Bangunan", "Buildings", "fixed_asset"),
            ("1530", "Kendaraan", "Vehicles", "fixed_asset"),
            ("1540", "Peralatan", "Equipment", "fixed_asset"),
            ("1590", "Akumulasi penyusutan", "Accumulated depreciation", "fixed_asset"),
        )
        + _group(
            "2100", "Liabilitas jangka pendek", "Current liabilities", _CL,
            ("2110", "Utang usaha", "Trade payables", "payable"),
            ("2120", "Utang lain", "Other payables", _CL),
            ("2130", "Uang muka pelanggan", "Customer deposits", _CL),
            ("2140", "PPN keluaran", "Output VAT", _CL),
            ("2150", "Utang pajak penghasilan", "Income tax payable", _CL),
            ("2160", "Utang PPh potong pungut", "Withholding tax payable", _CL),
            ("2170", "Utang gaji", "Salaries payable", _CL),
            ("2180", "Beban yang masih harus dibayar", "Accrued expenses", _CL),
            *((_RECEIVED,) if stock else ()),
        )
        + _group(
            "2500", "Liabilitas jangka panjang", "Long-term liabilities", "long_term_liability",
            ("2510", "Utang bank jangka panjang", "Long-term bank loans", "long_term_liability"),
        )
        + _group(
            "3000", "Ekuitas", "Equity", "equity",
            ("3100", "Modal disetor", "Paid-in capital", "equity"),
            ("3200", "Laba ditahan", "Retained earnings", "equity"),
            ("3300", "Dividen dan pengambilan pemilik", "Dividends and drawings", "equity"),
        )
        + _group("4000", "Pendapatan", "Revenue", "revenue", *revenue)
        + costs
        + _group(
            "6000", "Beban usaha", "Operating expenses", "expense",
            ("6100", "Beban gaji", "Salaries", "expense"),
            ("6200", "Beban sewa", "Rent", "expense"),
            ("6300", "Beban listrik, air, dan internet", "Utilities and internet", "expense"),
            ("6400", "Beban perlengkapan kantor", "Office supplies", "expense"),
            ("6500", "Beban transportasi", "Transportation", "expense"),
            ("6600", "Beban pemasaran", "Marketing", "expense"),
            ("6700", "Beban penyusutan", "Depreciation", "expense"),
            ("6900", "Beban umum lain", "Other general expenses", "expense"),
        )
        + _group(
            "7000", "Pendapatan lain", "Other income", "other_income",
            ("7100", "Pendapatan bunga", "Interest income", "other_income"),
            ("7200", "Laba selisih kurs", "Foreign exchange gains", "other_income"),
        )
        + _group(
            "8000", "Beban lain", "Other expenses", "other_expense",
            ("8100", "Beban bunga", "Interest expense", "other_expense"),
            ("8200", "Beban administrasi bank", "Bank charges", "other_expense"),
            ("8300", "Rugi selisih kurs", "Foreign exchange losses", "other_expense"),
            ("8900", "Beban pajak penghasilan", "Income tax expense", "other_expense"),
        )
    )  # fmt: skip


TEMPLATES: dict[TemplateKey, tuple[Line, ...]] = {
    "trade": _chart(
        (("1150", "Persediaan barang dagang", "Merchandise inventory", "inventory"),),
        _SALES,
        _group(
            "5000", "Beban pokok penjualan", "Cost of sales", "cost_of_sales",
            ("5100", "Beban pokok penjualan barang", "Cost of goods sold", "cost_of_sales"),
            _STOCK_LOSS,
        ),
    ),
    "service": _chart(
        (),
        (
            ("4100", "Pendapatan jasa", "Service revenue", "revenue"),
            ("4300", "Potongan pendapatan", "Revenue discounts", "revenue"),
        ),
        _group(
            "5000", "Beban pokok pendapatan", "Cost of services", "cost_of_sales",
            ("5100", "Beban langsung jasa", "Direct service costs", "cost_of_sales"),
        ),
    ),
    "manufacturing": _chart(
        (
            ("1151", "Persediaan bahan baku", "Raw materials", "inventory"),
            ("1152", "Persediaan barang dalam proses", "Work in progress", "inventory"),
            ("1153", "Persediaan barang jadi", "Finished goods", "inventory"),
        ),
        _SALES,
        _group(
            "5000", "Beban pokok penjualan", "Cost of sales", "cost_of_sales",
            ("5100", "Beban pokok penjualan barang", "Cost of goods sold", "cost_of_sales"),
            ("5200", "Beban tenaga kerja langsung", "Direct labor", "cost_of_sales"),
            ("5300", "Beban overhead pabrik", "Factory overhead", "cost_of_sales"),
            _STOCK_LOSS,
        ),
    ),
}  # fmt: skip
