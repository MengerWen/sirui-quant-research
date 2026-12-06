#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 1 && $# -ne 3 ]]; then
  echo "Usage: start_wangly_result_server.sh RUN_ROOT [--direction wangly-to-wenjie|wenjie-to-wangly] (token on stdin)" >&2
  exit 2
fi

run_root=$1
direction=${3:-wangly-to-wenjie}
if [[ $# -eq 3 && $2 != --direction ]]; then exit 2; fi
case "$direction" in
  wangly-to-wenjie) bind=192.168.209.22; expected_client=192.168.209.21 ;;
  wenjie-to-wangly) bind=192.168.209.21; expected_client=192.168.209.22 ;;
  *) echo "Unknown direction" >&2; exit 2 ;;
esac
script_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
temporary=$(mktemp -d /tmp/sirui-result-https.XXXXXX)
trap 'rm -f -- "$temporary/certificate.pem" "$temporary/private-key.pem"; rmdir -- "$temporary"' EXIT

openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 1 \
  -subj "/CN=$(hostname)" \
  -addext "subjectAltName=IP:$bind" \
  -keyout "$temporary/private-key.pem" \
  -out "$temporary/certificate.pem" \
  </dev/null >/dev/null 2>&1
chmod 600 "$temporary/private-key.pem"

spki_pin=$(
  openssl x509 -in "$temporary/certificate.pem" -pubkey -noout |
    openssl pkey -pubin -outform DER 2>/dev/null |
    openssl dgst -sha256 -binary |
    openssl base64 -A
)

python3 "$script_root/serve_wangly_result.py" \
  --run-root "$run_root" \
  --certificate "$temporary/certificate.pem" \
  --private-key "$temporary/private-key.pem" \
  --spki-pin "sha256//$spki_pin" \
  --token-stdin \
  --bind "$bind" --expected-client "$expected_client"
