"""Template bagan akun: susunannya sah menurut aturan yang sama dengan akun buatan pengguna."""

from typing import get_args

import pytest

from app.modules.accounting.account_templates import TEMPLATES, TemplateKey
from app.modules.accounting.account_types import CLASS_OF
from app.modules.accounting.generated.models import Account
from app.modules.accounting.generated.schemas import AccountCreate


def test_every_account_type_has_a_class() -> None:
    kinds = AccountCreate.model_fields["account_type"].annotation
    assert set(get_args(kinds)) == set(CLASS_OF)


@pytest.mark.parametrize("key", get_args(TemplateKey))
def test_a_template_follows_the_account_rules(key: TemplateKey) -> None:
    lines = TEMPLATES[key]
    codes = [line.code for line in lines]
    assert len(set(codes)) == len(codes)
    groups = {}
    for line in lines:  # induk selalu mendahului isinya, jadi bisa dibuat berurutan
        if line.is_group:
            groups[line.code] = line
        else:
            assert line.parent is not None
            assert CLASS_OF[line.type] == CLASS_OF[groups[line.parent].type], line.code
        for name in (line.id, line.en):
            assert 0 < len(name) <= Account.__table__.c.name.type.length, line.code
    # Akun yang nanti dipetakan ke peran (piutang, utang, kas) ada di setiap template.
    assert {"cash_bank", "receivable", "payable", "equity", "revenue"} <= {x.type for x in lines}


def test_only_a_business_with_stock_gets_inventory_accounts() -> None:
    kinds = {key: {line.type for line in lines} for key, lines in TEMPLATES.items()}
    assert "inventory" not in kinds["service"]
    assert "inventory" in kinds["trade"] & kinds["manufacturing"]
