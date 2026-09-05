#!/usr/bin/env bash
set -Eeuo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
python scripts/render_open5m_cancel_phase_launcher.py "$@"
