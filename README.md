# Sirui Quant Research

This private repository is the server-ready source of truth for the Sirui
Level-2 snapshot and factor research code. The legacy files in
`Quant_Research-Trading/26 Summer/❗思瑞投资` are retained only as historical
reference.

## Included projects

- `lv2_snapshot_workspace`: reconstruct full-depth snapshots from raw LV2 events.
- `因子/lowlat`: low-latency and strategic-run evidence.
- `因子/clusterlob`: order-flow clustering.
- `因子/factor_lab`: short-horizon factor evaluation.
- `因子/algobench`: unified algorithmic-footprint benchmark.

The dashboard, private keys, credentials, raw datasets, caches, and generated
outputs are intentionally excluded.

## Required path variables

Copy `.env.example` only as a reference. On the server, run:

```bash
source scripts/server-env.sh
```

This defines:

- `SIRUI_REPO_ROOT`
- `SIRUI_DATASET_ROOT`
- `SIRUI_OUTPUT_ROOT`

Keep the real `RQDATAC_CONF` in a permission-restricted file outside this
repository, for example `~/.config/sirui/secrets.sh` with mode `600`.

## Local verification

With the five projects installed in the active Python environment:

```bash
python -m pytest \
  lv2_snapshot_workspace/tests \
  因子/lowlat/tests \
  因子/clusterlob/tests \
  因子/factor_lab/tests \
  因子/algobench/tests \
  -m "not slow" -q
```

Generated files must be written below `SIRUI_OUTPUT_ROOT`, never into Git.
