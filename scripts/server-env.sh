#!/usr/bin/env bash

# Non-secret server settings. Source this file before running project commands.
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
export SIRUI_REPO_ROOT="${SIRUI_REPO_ROOT:-$(cd -- "${SCRIPT_DIR}/.." && pwd -P)}"
export SIRUI_DB_LOGIN_PATH="${SIRUI_DB_LOGIN_PATH:-l2}"
export SIRUI_DB_NAME="${SIRUI_DB_NAME:-l2}"
export SIRUI_L1_DB_NAME="${SIRUI_L1_DB_NAME:-l1}"
export SIRUI_OUTPUT_ROOT="${SIRUI_OUTPUT_ROOT:-${HOME}/hdd-store/outputs/sirui}"
# The server default is the user's writable hdd-store namespace.  Do not
# substitute protected host mounts here; storage placement is an operator policy.
export SIRUI_SCRATCH_ROOT="${SIRUI_SCRATCH_ROOT:-${HOME}/hdd-store/scratch/sirui}"
export SIRUI_DERIVED_SCRATCH_ROOT="${SIRUI_DERIVED_SCRATCH_ROOT:-${SIRUI_SCRATCH_ROOT}/formal-derived}"
export SIRUI_CPU_QUOTA="${SIRUI_CPU_QUOTA:-16}"
export SIRUI_EXTRACT_WORKERS="${SIRUI_EXTRACT_WORKERS:-2}"
export SIRUI_PARSER_THREADS_PER_STREAM="${SIRUI_PARSER_THREADS_PER_STREAM:-4}"
export SIRUI_MATERIALIZED_DAY_LIMIT="${SIRUI_MATERIALIZED_DAY_LIMIT:-2}"
export SIRUI_WORKER_INTERNAL_THREADS="${SIRUI_WORKER_INTERNAL_THREADS:-1}"
for setting in SIRUI_CPU_QUOTA SIRUI_PARSER_THREADS_PER_STREAM SIRUI_WORKER_INTERNAL_THREADS; do
  if [[ ! ${!setting} =~ ^[1-9][0-9]?$ ]]; then
    echo "Invalid CPU budget setting: $setting" >&2
    return 2
  fi
done
if [[ ! $SIRUI_EXTRACT_WORKERS =~ ^(0|[1-9][0-9]?)$ ]]; then
  echo "Invalid CPU budget setting: SIRUI_EXTRACT_WORKERS" >&2
  return 2
fi
export SIRUI_COMPUTE_WORKERS="${SIRUI_COMPUTE_WORKERS:-$(( (SIRUI_CPU_QUOTA - SIRUI_EXTRACT_WORKERS * SIRUI_PARSER_THREADS_PER_STREAM) / SIRUI_WORKER_INTERNAL_THREADS ))}"
if [[ ! $SIRUI_COMPUTE_WORKERS =~ ^[1-9][0-9]?$ ]] || (( SIRUI_CPU_QUOTA > 16 || SIRUI_EXTRACT_WORKERS * SIRUI_PARSER_THREADS_PER_STREAM + SIRUI_COMPUTE_WORKERS * SIRUI_WORKER_INTERNAL_THREADS > SIRUI_CPU_QUOTA )); then
  echo "CPU budget exceeded: extraction + parsing + compute must fit the account quota (16 cores)" >&2
  return 2
fi
export SIRUI_COMPUTE_QUEUE_DEPTH="${SIRUI_COMPUTE_QUEUE_DEPTH:-$((SIRUI_COMPUTE_WORKERS * 2))}"
export OMP_NUM_THREADS="$SIRUI_WORKER_INTERNAL_THREADS"
export OPENBLAS_NUM_THREADS="$SIRUI_WORKER_INTERNAL_THREADS"
export MKL_NUM_THREADS="$SIRUI_WORKER_INTERNAL_THREADS"
export NUMEXPR_NUM_THREADS="$SIRUI_WORKER_INTERNAL_THREADS"
export VECLIB_MAXIMUM_THREADS="$SIRUI_WORKER_INTERNAL_THREADS"
export BLIS_NUM_THREADS="$SIRUI_WORKER_INTERNAL_THREADS"
# Must equal this user's memory.high (the effective throttling line), not memory.max.
export SIRUI_MEM_QUOTA_GIB="${SIRUI_MEM_QUOTA_GIB:-120}"

# Keep package caches separate from research scratch data.
export PATH="${HOME}/.local/bin:${PATH}"
# sccache 仅在同一检出目录重复编译时命中（跨 /tmp/<user>-<task> 临时路径命中率为 0%），按需显式开启。
if [[ "${SIRUI_USE_SCCACHE:-0}" == "1" && -x "${HOME}/.local/bin/sccache" ]]; then
  export CMAKE_CXX_COMPILER_LAUNCHER="${CMAKE_CXX_COMPILER_LAUNCHER:-${HOME}/.local/bin/sccache}"
  export CMAKE_C_COMPILER_LAUNCHER="${CMAKE_C_COMPILER_LAUNCHER:-${HOME}/.local/bin/sccache}"
fi
export UV_CACHE_DIR="${UV_CACHE_DIR:-${HOME}/.cache/uv}"
export UV_LINK_MODE="${UV_LINK_MODE:-copy}"
export SIRUI_PIP_INDEX_URL="${SIRUI_PIP_INDEX_URL:-https://pypi.tuna.tsinghua.edu.cn/simple}"

# 继承的默认路径也必须复核。显式使用基础 Python 或外部环境的入口保持原有行为。
if [[ -z "${SIRUI_VENV+x}" || "${SIRUI_VENV}" == "/tmp/${HOME##*/}-sirui-server-environment/"*/venv ]]; then
  SIRUI_VENV="$(/usr/bin/python3.14 -I -B -S "${SCRIPT_DIR}/prepare_server_environment.py" --ensure)" || return $?
fi
export SIRUI_VENV
if [[ -n "${SIRUI_VENV}" && -f "${SIRUI_VENV}/bin/activate" ]]; then
  # shellcheck disable=SC1090
  source "${SIRUI_VENV}/bin/activate"
fi
