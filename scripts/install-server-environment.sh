#!/usr/bin/env bash
set -Eeuo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd -- "${SCRIPT_DIR}/.." && pwd -P)"
export SIRUI_VENV="${SIRUI_VENV:-${HOME}/hdd-store/.venvs/sirui}"
# shellcheck disable=SC1091
source "${SCRIPT_DIR}/server-env.sh"

PYTHON="${SIRUI_VENV}/bin/python"
REQUIREMENTS="${REPO_ROOT}/requirements/server-py314.lock"
INDEX_URL="${SIRUI_PIP_INDEX_URL}"
REVISION="$(git -C "${REPO_ROOT}" rev-parse HEAD)"
EVIDENCE_ROOT="${SIRUI_ENV_EVIDENCE_ROOT:-${SIRUI_OUTPUT_ROOT}/environment/shared-py314/${REVISION}}"
UV_BIN="${SIRUI_UV_BIN:-$(command -v uv || true)}"
if [[ -z "${UV_BIN}" && -x "${HOME}/hdd-store/bin/uv" ]]; then
  UV_BIN="${HOME}/hdd-store/bin/uv"
fi
if [[ -z "${UV_BIN}" ]]; then
  printf 'uv is required to build the shared server environment\n' >&2
  exit 2
fi

INSTALL_TMP="$(mktemp -d /tmp/sirui-env-install.XXXXXX)"
INSTALL_CACHE="${INSTALL_TMP}/uv-cache"
cleanup_install_tmp() {
  rm -rf -- "${INSTALL_TMP}"
}
trap cleanup_install_tmp EXIT

# uv downloads concurrently and UV_CONCURRENT_INSTALLS controls wheel unpack/install
# concurrency.  These defaults accelerate environment creation without consuming the
# research run's CPU/memory allocation; operators can override each value explicitly.
export UV_CONCURRENT_DOWNLOADS="${SIRUI_UV_CONCURRENT_DOWNLOADS:-8}"
export UV_CONCURRENT_BUILDS="${SIRUI_UV_CONCURRENT_BUILDS:-2}"
export UV_CONCURRENT_INSTALLS="${SIRUI_UV_CONCURRENT_INSTALLS:-4}"
export UV_HTTP_TIMEOUT="${SIRUI_UV_HTTP_TIMEOUT:-120}"
export UV_HTTP_RETRIES="${SIRUI_UV_HTTP_RETRIES:-3}"
export UV_LINK_MODE=copy

if [[ ! -x "${PYTHON}" ]]; then
  "${UV_BIN}" venv --seed \
    --python /usr/bin/python3.14 \
    --default-index "${INDEX_URL}" \
    --cache-dir "${INSTALL_CACHE}" \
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
"${PYTHON}" -m pip config --site set global.index-url "${INDEX_URL}"

"${UV_BIN}" pip install \
  --python "${PYTHON}" \
  --default-index "${INDEX_URL}" \
  --cache-dir "${INSTALL_CACHE}" \
  --only-binary=:all: \
  --requirement "${REQUIREMENTS}"

for project in \
  "${REPO_ROOT}/lv2_snapshot_workspace" \
  "${REPO_ROOT}/因子/lowlat" \
  "${REPO_ROOT}/因子/clusterlob" \
  "${REPO_ROOT}/因子/factor_lab" \
  "${REPO_ROOT}/因子/algobench"
do
  "${UV_BIN}" pip install \
    --python "${PYTHON}" \
    --default-index "${INDEX_URL}" \
    --cache-dir "${INSTALL_CACHE}" \
    --no-build-isolation \
    --no-deps \
    --editable "${project}"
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
  "${REPO_ROOT}/requirements/server-py314.lock" \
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
