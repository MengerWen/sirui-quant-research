#!/usr/bin/env bash
set -euo pipefail

usage() {
  cat <<'EOF'
Usage: pull_wangly_result.sh RELATIVE_RUN [EXPECTED_GIT_REVISION]

Pull one sealed wangly result directory into wenjie's durable result store.
RELATIVE_RUN is relative to wangly's published root and may contain only
ASCII letters, digits, dots, underscores, hyphens, and forward slashes.
EOF
}

if [[ $# -lt 1 || $# -gt 2 ]]; then
  usage >&2
  exit 2
fi

relative_run=$1
expected_revision=${2:-}
if [[ ! "$relative_run" =~ ^[A-Za-z0-9][A-Za-z0-9._/-]*$ ]] ||
   [[ "/$relative_run/" == *"/../"* ]] ||
   [[ "/$relative_run/" == *"/./"* ]] ||
   [[ "$relative_run" == *"//"* ]] ||
   [[ "$relative_run" == */ ]]; then
  echo "Unsafe RELATIVE_RUN: $relative_run" >&2
  exit 2
fi

source_host=${SIRUI_RESULT_SOURCE_HOST:-192.168.209.22}
source_user=${SIRUI_RESULT_SOURCE_USER:-wangly}
source_key=${SIRUI_RESULT_SOURCE_KEY:-/home/wenjie/.ssh/sirui_wangly_results_ed25519}
known_hosts=${SIRUI_RESULT_KNOWN_HOSTS:-/home/wenjie/.ssh/known_hosts_sirui_results}
target_root=${SIRUI_RESULT_IMPORT_ROOT:-/home/wenjie/hdd-store/outputs/sirui/imported/wangly}
repo_root=${SIRUI_REPO_ROOT:-/home/wenjie/src/sirui-quant-research}
contract_script="$repo_root/scripts/result_transfer_contract.py"

for required_file in "$source_key" "$known_hosts" "$contract_script"; do
  if [[ ! -f "$required_file" ]]; then
    echo "Required file is missing: $required_file" >&2
    exit 1
  fi
done

mkdir -p -- "$target_root"
target_root=$(realpath -- "$target_root")
target="$target_root/$relative_run"
resolved_target=$(realpath -m -- "$target")
if [[ "$resolved_target" != "$target_root/"* ]]; then
  echo "Target escapes the import root: $resolved_target" >&2
  exit 2
fi
if [[ -L "$target" ]]; then
  echo "Target must not be a symbolic link: $target" >&2
  exit 1
fi

mkdir -p -- "$(dirname -- "$target")"
lock_path="${target}.pull.lock"
exec 9>"$lock_path"
if ! flock -n 9; then
  echo "Another pull is already using: $target" >&2
  exit 1
fi
mkdir -p -- "$target"

ssh_command="ssh -i $source_key -o BatchMode=yes -o IdentitiesOnly=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=$known_hosts -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no"

LC_ALL=C rsync \
  --recursive \
  --links \
  --times \
  --omit-dir-times \
  --partial \
  --append-verify \
  --safe-links \
  --no-specials \
  --no-devices \
  --human-readable \
  --info=progress2 \
  --stats \
  -e "$ssh_command" \
  "$source_user@$source_host:./$relative_run/" \
  "$target/"

verify_args=(
  verify
  --run-root "$target"
  --expected-producer wangly
  --expected-host dataserver-2
  --expected-run-id "$(basename -- "$relative_run")"
  --write-marker
)
if [[ -n "$expected_revision" ]]; then
  verify_args+=(--expected-revision "$expected_revision")
fi
python3 "$contract_script" "${verify_args[@]}"
