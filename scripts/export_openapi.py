#!/usr/bin/env python3
"""Tulis skema OpenAPI aplikasi FastAPI ke berkas JSON deterministik (tanpa server/DB).

Pakai: uv run --project backend python scripts/export_openapi.py <output.json>
"""

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Mengimpor app tidak membuka koneksi DB; nilai dummy hanya agar konfigurasi terbaca.
os.environ.setdefault("ENVIRONMENT", "test")
os.environ.setdefault("DATABASE_URL", "postgresql://erp:erp@localhost:5432/erp")


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: export_openapi.py <output.json>", file=sys.stderr)
        return 2
    sys.path.insert(0, str(ROOT / "backend"))
    from app.main import app

    out = Path(sys.argv[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(
        json.dumps(app.openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
