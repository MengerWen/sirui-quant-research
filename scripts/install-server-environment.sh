#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"
export SIRUI_VENV="${SIRUI_VENV:-${HOME}/.venvs/sirui}"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/server-env.sh"

PYTHON="${SIRUI_VENV}/bin/python"
REQUIREMENTS="${REPO_ROOT}/requirements/server-py314.in"
INDEX_URL="${SIRUI_PIP_INDEX_URL}"
REVISION="$(git -C "${REPO_ROOT}" rev-parse HEAD)"
EVIDENCE_ROOT="${SIRUI_ENV_EVIDENCE_ROOT:-${SIRUI_OUTPUT_ROOT}/environment/shared-py314/${REVISION}}"

if [[ ! -x "${PYTHON}" ]]; then
  UV_BIN="${SIRUI_UV_BIN:-$(command -v uv || true)}"
  if [[ -z "${UV_BIN}" && -x "${HOME}/hdd-store/bin/uv" ]]; then
    UV_BIN="${HOME}/hdd-store/bin/uv"
  fi
  if [[ -z "${UV_BIN}" ]]; then
    printf 'uv is required to bootstrap the shared server environment\n' >&2
    exit 2
  fi
  "${UV_BIN}" venv --seed \
    --python /usr/bin/python3.14 \
    --default-index "${INDEX_URL}" \
    --cache-dir "${UV_CACHE_DIR}" \
    "${SIRUI_VENV}"
fi
if [[ "$("${PYTHON}" -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")')" != "3.14" ]]; then
  printf 'shared server runtime must use CPython 3.14\n' >&2
  exit 2
fi
if [[ "${INDEX_URL}" != "https://pypi.tuna.tsinghua.edu.cn/simple" ]]; then
  printf 'only the approved Tsinghua PyPI mirror may be used: %s\n' "${INDEX_URL}" >&2
  exit 2
fi
if grep -R -n -E '^--(extra-)?index-url|download\.pytorch\.org|pypi\.org/simple' "${REPO_ROOT}/requirements"; then
  printf 'requirement files must not declare or bypass the approved package index\n' >&2
  exit 2
fi

mkdir -p "${EVIDENCE_ROOT}"
exec 9>"${SIRUI_VENV}/.project-environment-install.lock"
flock -x 9

unset PIP_EXTRA_INDEX_URL
export PIP_INDEX_URL="${INDEX_URL}"
export PIP_CONFIG_FILE="${SIRUI_VENV}/pip.conf"
export PIP_DISABLE_PIP_VERSION_CHECK=1
export PIP_NO_CACHE_DIR=1
"${PYTHON}" -m pip config --site set global.index-url "${INDEX_URL}"

"${PYTHON}" -m pip install \
  --index-url "${INDEX_URL}" \
  --no-cache-dir \
  --only-binary=:all: \
  --timeout 120 \
  --retries 3 \
  --requirement "${REQUIREMENTS}"

for project in \
  "${REPO_ROOT}/lv2_snapshot_workspace" \
  "${REPO_ROOT}/因子/lowlat" \
  "${REPO_ROOT}/因子/clusterlob" \
  "${REPO_ROOT}/因子/factor_lab" \
  "${REPO_ROOT}/因子/algobench"
do
  "${PYTHON}" -m pip install --no-build-isolation --no-deps --editable "${project}"
done

"${PYTHON}" -m pip check | tee "${EVIDENCE_ROOT}/PIP_CHECK.txt"
"${PYTHON}" -m pip freeze --exclude-editable > "${EVIDENCE_ROOT}/SERVER_ENVIRONMENT.lock"
"${PYTHON}" -m pip list --format=json > "${EVIDENCE_ROOT}/PIP_LIST.json"
"${PYTHON}" -m pip inspect > "${EVIDENCE_ROOT}/PIP_INSPECT.json"
"${PYTHON}" "${REPO_ROOT}/scripts/audit_server_environment.py" \
  --repo-root "${REPO_ROOT}" \
  --expected-index-url "${INDEX_URL}" \
  --output "${EVIDENCE_ROOT}/ENVIRONMENT_AUDIT.json"
sha256sum \
  "${REPO_ROOT}/requirements/server-py314.in" \
  "${REPO_ROOT}/requirements/server.in" \
  "${REPO_ROOT}/requirements/intraday-ml-py314.in" \
  "${EVIDENCE_ROOT}/PIP_CHECK.txt" \
  "${EVIDENCE_ROOT}/SERVER_ENVIRONMENT.lock" \
  "${EVIDENCE_ROOT}/PIP_LIST.json" \
  "${EVIDENCE_ROOT}/PIP_INSPECT.json" \
  "${EVIDENCE_ROOT}/ENVIRONMENT_AUDIT.json" \
  > "${EVIDENCE_ROOT}/SHA256SUMS"

printf 'shared server environment ready: %s\n' "${EVIDENCE_ROOT}"
