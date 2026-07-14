#!/usr/bin/env bash

# Non-secret server paths. Source this file before running project commands.
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-/home/wenjie/hdd-store/sirui-quant-research}"
export SIRUI_DATASET_ROOT="${SIRUI_DATASET_ROOT:-/home/wenjie/hdd-store/data/rql2_tick_20240102_20260622}"
export SIRUI_OUTPUT_ROOT="${SIRUI_OUTPUT_ROOT:-/home/wenjie/hdd-store/outputs/sirui}"

# Keep uv and its cache on hdd-store. S3FS does not reliably support clone or
# hard-link based installs, so force copy mode.
export PATH="/home/wenjie/hdd-store/bin:${PATH}"
export UV_CACHE_DIR="${UV_CACHE_DIR:-/home/wenjie/hdd-store/.cache/uv}"
export UV_LINK_MODE="${UV_LINK_MODE:-copy}"

SIRUI_VENV="${SIRUI_VENV:-/home/wenjie/hdd-store/.venvs/sirui}"
if [[ -f "${SIRUI_VENV}/bin/activate" ]]; then
  # shellcheck disable=SC1090
  source "${SIRUI_VENV}/bin/activate"
fi
