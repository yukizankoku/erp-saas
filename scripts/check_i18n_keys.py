#!/usr/bin/env python3
"""Gagal (exit 1) bila kunci i18n ada di `id` tetapi tidak di `en`, atau sebaliknya.

Katalog web: packages/i18n/src/locales/{id,en}.json. Katalog error backend:
app.framework.errors._MESSAGES (jalankan dengan `uv run --project backend`).
"""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def diff_keys(id_keys: set[str], en_keys: set[str]) -> list[str]:
    return [f"missing in en: {k}" for k in sorted(id_keys - en_keys)] + [
        f"missing in id: {k}" for k in sorted(en_keys - id_keys)
    ]


def check_web(locales: Path) -> list[str]:
    id_cat = json.loads((locales / "id.json").read_text(encoding="utf-8"))
    en_cat = json.loads((locales / "en.json").read_text(encoding="utf-8"))
    return [f"web: {e}" for e in diff_keys(set(id_cat), set(en_cat))]


def check_backend(messages: dict[str, dict[str, object]]) -> list[str]:
    errors: list[str] = []
    for code, langs in messages.items():
        for lang in ("id", "en"):
            if lang not in langs:
                errors.append(f"backend {code}: missing in {lang}")
    return errors


def main() -> int:
    sys.path.insert(0, str(ROOT / "backend"))
    from app.framework.errors import _MESSAGES

    errors = check_web(ROOT / "packages/i18n/src/locales") + check_backend(_MESSAGES)
    for e in errors:
        print(e, file=sys.stderr)
    if errors:
        return 1
    print("i18n keys OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
