"""Setiap kolom yang merujuk role punya pemeriksa pemakaian (#271): tanpa itu `delete_role` akan
menghapus role yang masih dipakai tanpa galat. Rujukan di dalam JSONB tidak terdeteksi di sini."""

from app.core.db import Base
from app.framework.errors import _MESSAGES, RoleInUse
from app.main import create_app
from app.modules.iam.role_usage import registered_role_usages

# (tabel, kolom) -> jenis pemakaian. Kolom baru: daftarkan pemeriksanya (`iam.role_usage`) dulu.
REFERENCES = {
    ("iam_membership_roles", "role_id"): "member",  # diperiksa `delete_role` sendiri
    ("approval_flow_levels", "approver_role_id"): "approval",
    ("custom_field_definitions", "visible_role_ids"): "custom_field",
    ("custom_field_definitions", "editable_role_ids"): "custom_field",
}


def test_every_column_that_refers_to_a_role_is_checked_before_delete() -> None:
    create_app()
    found = {
        (table.name, column.name)
        for table in Base.metadata.tables.values()
        for column in table.columns
        if "role_id" in column.name
        or any(fk.target_fullname == "iam_roles.id" for fk in column.foreign_keys)
    }
    assert found == set(REFERENCES)
    kinds = set(REFERENCES.values())
    assert registered_role_usages() == kinds - {"member"}
    for kind in kinds:
        assert set(_MESSAGES[f"{RoleInUse.item_message_prefix}{kind}"]) == {"id", "en"}
