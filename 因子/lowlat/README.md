# lowlat

Independent Hasbrouck-Saar low-latency trace detection package for A-share Level-2 order-flow events.

This package is detection-oriented. It reconstructs candidate pseudo-runs / pseudo-agents from order, trade, and cancel events, and does not compute IC, RankIC, grouped returns, or alpha backtests.

Main commands:

```bash
python -m lowlat.cli evidence --code 000001 --date 2024-01-02 --save
python -m lowlat.cli stability --code 000001 --dates 2024-01-02,2024-01-03,2024-01-04 --save
python -m lowlat.cli aggregate --save
```

Outputs are written under `$SIRUI_OUTPUT_ROOT/lowlat/code=<code>/date=<date>/`.
