#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
  echo "Usage: start_wangly_result_server.sh RUN_ROOT BEARER_TOKEN" >&2
  exit 2
fi

run_root=$1
token=$2
script_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
temporary=$(mktemp -d /tmp/sirui-result-https.XXXXXX)
trap 'rm -f -- "$temporary/certificate.pem" "$temporary/private-key.pem"; rmdir -- "$temporary"' EXIT

openssl req -x509 -newkey rsa:2048 -sha256 -nodes -days 1 \
  -subj '/CN=dataserver-2' \
  -addext 'subjectAltName=IP:192.168.209.22' \
  -keyout "$temporary/private-key.pem" \
  -out "$temporary/certificate.pem" \
  >/dev/null 2>&1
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
  --token "$token"
