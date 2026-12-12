#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
cd "$repo_root"
uv sync --locked --extra dev --extra mcp
uv run --locked python controlbench/m3_clean_install_demo.py
