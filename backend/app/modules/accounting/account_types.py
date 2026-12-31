"""Kelompok jenis akun. Akun induk dan anaknya selalu satu kelompok, jadi jumlahnya bermakna."""

from typing import Literal

AccountClass = Literal["asset", "liability", "equity", "income", "expense"]

CLASS_OF: dict[str, AccountClass] = {
    "cash_bank": "asset",
    "receivable": "asset",
    "inventory": "asset",
    "other_current_asset": "asset",
    "fixed_asset": "asset",
    "other_asset": "asset",
    "payable": "liability",
    "other_current_liability": "liability",
    "long_term_liability": "liability",
    "equity": "equity",
    "revenue": "income",
    "other_income": "income",
    "cost_of_sales": "expense",
    "expense": "expense",
    "other_expense": "expense",
}
