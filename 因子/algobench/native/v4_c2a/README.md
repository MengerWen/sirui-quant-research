# V4-C2a F3 修复版（仅 Dev）

本目录接管原任务临时版 `v4_c2a.cpp`。依赖来自已签收 D4b
（`f771e1bd8c48f949fbfd6b4d8225c84e64fc696b`）和 N2
（`3fefcd5a07cd4cb935c35127049878d197f3df3f`）；按原任务
`source-code-receipt.json` 重建并核对头文件 SHA-256，复用仓库的
`native/object_publication`，不复制发布层。原 r2 的临时目录不可作为本版工作根。

## 运行合同

- 物理输入边界仍截至 `2025-09-30`；训练标签以折首日为严格截断。
- 跨日计划退出日 `desired >= cutoff` 的行隔离，不能赋予亏损。已经到期但
  未成熟的跨日仓位、以及日内仓位使用折前最后有证据的跌停价及当时已知复权
  因子估值。无因果价格证据则失败，不静默删除已进入的仓位。
- V4-B 特征按目标和列名映射；门槛与实际过线因子见 `trial-design.json`。
  E3 当日早盘特征只有 E-clock 敏感性含义；不宣称实收时钟。
- P1-B 保留 ex20 支持量、正均值、移动块自举下界和子期门，同时要求 HAC(5)
  95% 下界严格大于零。修复前的折回执不可与本版混用。
- 原版 CPU LightGBM，单成员单线程、确定性和原归约顺序。全局分箱任务池最多
  16 worker，每个组独占 Dataset，组内成员仍串行。不同折共同使用任务池，
  不等齐相邻两折才释放后续工作。折窗口受保守内存估算及正式运行的 100 GB
  scope 硬上限约束。

## 本地验收

从仓库根目录配置（依赖路径由当前环境提供）：

```bash
cmake -S 因子/algobench/native/v4_c2a -B <task-build> \
  -DSIRUI_ARROW_ROOT=<arrow-sdk> -DV4_LIGHTGBM=<original-cpu-lib> \
  -DV4_LIGHTGBM_SHA256=<independently-verified-sha256>
cmake --build <task-build> --target v4c2a -j2
ctest --test-dir <task-build> -R v4_c2a --output-on-failure
<task-build>/v4c2a benchmark --benchmark-cores 16 --fold-window 3
```

`selftest`、`reuse-selftest`（专属 synthetic fixture 目录）及 `benchmark`
不访问真实数据源；不计研究试验。benchmark 逐位比较原版 C ABI 的原始成员
分数及原归约后的集成分数，而非仅比较统计量。

## 正式输入入口（本次未运行）

`fit --work-root <new-absolute-root> --members 25` 为正式 25 成员；
`--members 1` 或 `--members 2` 只从冻结的共同种子 20260918 按固定
tree_id 顺序选取成员。初筛回执标为 `screen_1_2`，不能签发联合臂。
`--fold-window 0` 表示自动内存准入，亦可显式选择 1–16。
本地宽矩阵对照尚未证明正式 25 成员的墙钟提速，所以自动模式对正式运行
保留固定两折调度，对初筛启用共享调度。`--shared-scheduler` 显式启用新调度
进行后续有界验收；`--legacy-scheduler` 显式选固定两折对照。

需要复用已签收的基准分数或模型时传入
`--reuse-manifest <manifest> --reuse-sha <accepted-manifest-sha256>`。
清单必须使用 `v4-c2a-accepted-baseline-v1`、`status: accepted`，并绑定
本次 `run-identity.json` 中同一科学身份 `science_identity`；每条
`entries` 记录必须包含如下内容：

- `arm`（E0_372 或 XDAY_344_T2_L4RESID）、`channel`、`first`、`last`、
  `stage`、有序 `features`、`status: accepted`；
- 原始 `fit` 回执，含训练/预测行数和按冻结顺序列出的 `members`，每个成员的
  id、tree、seed、iterations、updates 和 effective_parameters；
- `kind: predictions`：`artifact` 包含相对清单目录的 path、sha256、bytes，
  Parquet 使用 date、code、score；
- 或 `kind: models`：每个 fit 成员的 model 记录相对 path、sha256、bytes。

只有科学身份、折边界、特征顺序、冻结参数、成员数、校验和及预测池全部一致
才跳过拟合；已进入但被修复版删失合同改变的旧标签不能用旧 B0 替代。复用回执
明确记录 `reused_signed_baseline`、`reuse_kind`、`new_member_fits: 0`。
实际签收清单由已有基准验收方提供，程序不会自行替旧产物签收新科学身份。
