"""Permission modul plans (ADR 0008 §3, ADR 0020 §9). Diimpor oleh `app/modules/registry.py`."""

from app.core.iam.registry import registry

PLAN_VIEW = "core.plan.view"

registry.register_menu("core", "plan", actions=("view",), label_key="core.plan")
