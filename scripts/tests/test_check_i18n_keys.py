import importlib.util
import json
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "check_i18n_keys", Path(__file__).resolve().parents[1] / "check_i18n_keys.py"
)
assert _spec and _spec.loader
mod = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(mod)


def _write(d: Path, id_cat: dict[str, str], en_cat: dict[str, str]) -> None:
    (d / "id.json").write_text(json.dumps(id_cat))
    (d / "en.json").write_text(json.dumps(en_cat))


def test_web_catalogs_in_sync(tmp_path: Path) -> None:
    _write(tmp_path, {"a": "x"}, {"a": "y"})
    assert mod.check_web(tmp_path) == []


def test_web_detects_missing_both_directions(tmp_path: Path) -> None:
    _write(tmp_path, {"a": "x", "b": "x"}, {"a": "y", "c": "y"})
    errs = mod.check_web(tmp_path)
    assert "web: missing in en: b" in errs
    assert "web: missing in id: c" in errs


def test_backend_detects_missing_language() -> None:
    assert mod.check_backend({"x.y": {"id": ("a", "b")}}) == ["backend x.y: missing in en"]
    assert mod.check_backend({"x.y": {"id": 1, "en": 2}}) == []


def test_real_catalogs_pass() -> None:
    assert mod.main() == 0
