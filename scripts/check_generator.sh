#!/usr/bin/env bash
# Uji ujung-ke-ujung generator modul (ADR 0021): buat modul contoh di salinan repo, lalu jalankan
# lint, mypy, migrasi, dan test atas hasilnya. Repo ini sendiri tidak berubah.
#   DATABASE_URL=postgresql://erp@localhost:5432/postgres scripts/check_generator.sh
set -euo pipefail
ROOT=$(cd "$(dirname "$0")/.." && pwd)
: "${DATABASE_URL:?isi dengan database PostgreSQL yang boleh membuat database baru}"
COPY=$(mktemp -d); trap 'rm -rf "$COPY"' EXIT
PY=${PYTHON:-$ROOT/backend/.venv/bin/python}
LOGS=${LOG_DIR:-$COPY/logs}; mkdir -p "$LOGS"
(cd "$ROOT" && git ls-files -z --cached --others --exclude-standard -- backend scripts infra packages/i18n docs api .github .agent requirements.txt vercel.json) |
  (cd "$ROOT" && tar --null -T - -cf -) | tar xf - -C "$COPY"
cd "$COPY/backend"
"$PY" ../scripts/new_module.py ../scripts/module_specs/demo.yaml | grep -v '^{'
"$PY" ../scripts/new_module.py --check
# Perilaku dokumen berbaris hasil generate (ADR 0024) diuji terhadap modul yang baru dibuat.
# Kait hitung ditulis tangan: kerangkanya sengaja gagal sampai diisi.
cp ../scripts/module_specs/demo_order_service.py app/modules/demo/order_service.py
cp ../scripts/module_specs/demo_lines_test.py tests/integration/test_demo_lines.py

database() { # nama → URL database baru yang kosong
  psql -q "$DATABASE_URL" -c "DROP DATABASE IF EXISTS $1 WITH (FORCE)" -c "CREATE DATABASE $1" >&2
  sed -E "s#/[^/?]+(\?|\$)#/$1\1#" <<<"$DATABASE_URL"
}
migrations() {
  local url; url=$(database erp_generator_mig)
  for step in "upgrade head" "check" "downgrade -1" "upgrade head"; do
    # shellcheck disable=SC2086
    DATABASE_URL_UNPOOLED=$url PYTHONPATH=. "$PY" -m alembic $step
  done
}
integration() {
  local url; url=$(database erp_generator)
  DATABASE_URL=$url "$PY" -m pytest -q -p no:cacheprovider \
    tests/integration/test_isolation.py tests/integration/test_demo_lines.py -k "demo or reference"
}
declare -A PIDS
run() { local name=$1; shift; "$@" >"$LOGS/$name.log" 2>&1 & PIDS[$name]=$!; }
run lint bash -c "'$PY' -m ruff check . ../scripts && '$PY' -m ruff format --check . ../scripts"
run types "$PY" -m mypy app
run i18n "$PY" ../scripts/check_i18n_keys.py
run migrations migrations
run integration integration
run unit "$PY" -m pytest -q -p no:cacheprovider tests --ignore=tests/integration
failed=0
for name in "${!PIDS[@]}"; do
  if wait "${PIDS[$name]}"; then echo "ok    $name: $(grep -v '^{' "$LOGS/$name.log" | tail -n1)"
  else failed=1; echo "GAGAL $name"; grep -vE '^\{.*"INFO"' "$LOGS/$name.log" | tail -n 40; fi
done
exit $failed
