"""Ikon setiap modul yang punya menu digambar oleh web; tanpa ini menu memakai ikon cadangan."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_every_manifest_icon_is_drawn_by_the_web() -> None:
    drawn = set(
        re.findall(
            r'^  "?([a-z][a-z-]*)"?: "M', (ROOT / "web/src/shell/icons.tsx").read_text(), re.M
        )
    )
    used = {
        name
        for path in (ROOT / "backend/app/modules").glob("**/manifest.py")
        if "MenuItem(" in (source := path.read_text("utf-8"))
        for name in re.findall(r'icon="([^"]+)"', source)
    }
    assert len(used) > 5
    assert used <= drawn
