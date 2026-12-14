#!/bin/sh
set -eu

ROOT=$(CDPATH= cd "$(dirname "$0")/.." && pwd)
OUT=${1:-"$ROOT/grantfence-mcp-demo-$(date +%Y%m%d-%H%M%S)"}
if [ -e "$OUT" ]; then
  printf 'Refusing to overwrite existing evidence directory: %s\n' "$OUT" >&2
  exit 2
fi
mkdir -m 700 "$OUT"
OUT=$(CDPATH= cd "$OUT" && pwd)
TMP=$(mktemp -d "${TMPDIR:-/tmp}/grantfence-installed-demo.XXXXXX")
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT HUP INT TERM

cd "$ROOT"
uv build --out-dir "$TMP/dist" >"$OUT/build.log" 2>&1
WHEEL=$(find "$TMP/dist" -maxdepth 1 -name 'grantfence-*.whl' -print -quit)
uv venv --python 3.12.14 "$TMP/venv" >>"$OUT/build.log" 2>&1
uv pip install --python "$TMP/venv/bin/python" "${WHEEL}[mcp]" >>"$OUT/build.log" 2>&1
cp "$ROOT/controlbench/m3_clean_install_demo.py" "$TMP/installed_mcp_demo.py"
(
  cd "$TMP"
  GRANTFENCE_DEMO_EVIDENCE_DIR="$OUT" PATH="$TMP/venv/bin:$PATH" \
    "$TMP/venv/bin/python" installed_mcp_demo.py
) >"$OUT/transcript.json"
printf 'PASS: installed-wheel MCP revoke demo completed. Evidence: %s\n' "$OUT"
