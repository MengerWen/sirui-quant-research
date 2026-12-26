# 深市早盘 D 分数与名册核验

## 复用评核与边界

- 复用 `flow.DAYS/DECISION`、`sources.PINS`、`ledger.sha/require` 及 `gate.publish`。后者以硬链接发布，重入只接受完全相同的回执。控制文件以交接摘要和代码固定的 11 个 SHA256 为准。仅在 wangly 的 guard 内读取单日日片和纯四日 JSON，无行情及母件读取。
- `272c84657:scores.day_slice` 的 `get` 合并了原投影缺行和显式空分。独立入口 `projection_audit.compare` 保留字典键存在性，再核对值和资格。非有限数字、重复键、错日、摘要错配立即停止。JSON null 无法继续区分母件中的 NaN 和数据库空值。
- 对照 `305adb265:sim.cpp::ranks`、`f7f26e8c2:eligibility.picks/digests`，按正权重成分池内有限分数降序、同分代码升序独立排序，核 W11 全序列。前 2% 和前 5% 均向上取整。各数组按紧凑 JSON 求摘要，兼容字段 order_sha256 使用无末尾换行的 LF 分隔前 5%。使用 W13 签收的活跃成分顺序摘要与累计因子全正结论，要求权重、前收均正。禁止将错期代码的分数转给另一代码。
- 单进程逐日处理。原件总量小于 5 MiB。保留原机匿名 `receipt.json` 和两次 guard 到主控验收。该入口只核四日评分映射，不能认证历史发布时刻、全期原账或收益。

## 复验

本机合成与崩溃重入测试使用 `python -B -m unittest research.t0_index_alpha.base.test_projection_audit -v`。
在有效租约内从 `/tmp/wangly-t0ia-base-w12/repo` 执行，先核验环境、锁与检出，设定独立的 `SIRUI_GUARD_RUNTIME_ROOT`。对 gate 和 resume 分别指定新的 guard 文件，保持同一 receipt。

```bash
root=/tmp/wangly-t0ia-base-w12
python -B scripts/run_guarded.py --repo-root "$PWD" --name t0ia-base-w12 \
  --cpu-quota 1600% --memory-max 100G --memory-swap-max 0 \
  --manifest-out "$root/$phase.guard.json" --log "$root/$phase.log" \
  -- timeout 90s "$SIRUI_VENV/bin/python" -B -m research.t0_index_alpha.base.projection_audit
```
