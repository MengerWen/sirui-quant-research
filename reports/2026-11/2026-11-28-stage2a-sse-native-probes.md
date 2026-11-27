# 沪市 Stage 2-A 原生探针离线验收

三项探针通过 `sse340_page_probe opening-native-probes-v1` 显式启用。从本地 SHPAGES1 读一股、一个交易日的开盘前上下文和 09:30–09:35 数据，向标准输出写独立的版本化 Arrow IPC 包。原 340 列仍从 `opening-full` 读取。输入截点为 09:35，左闭右开。SHPAGES1 没有逐条接收时间，代表日输入需由上游先按实际到达截断。此次验收使用合成夹具，查询 Doris 次数为 0，公司服务器计算次数为 0。

## 统计口径

- **P3-A** 直接复用 `sse_order_ledger_aggressiveness_v1` 的首腿盘口、不同价档、腿数、成交股数及最远价。逐单表附首笔原生序号和可见 A 标记，股票表分买卖输出纯 T 和全部可见主动单。沿用线 A 的两档支持口径，L1 比值要求 D1 为正，两档比值另要求 D2 为正。高腿数阈值为至少 3 腿。截止点尾部的账本技术闭合保留为未观测闭合。
- **撤单让路** 在 `replay_opening` 的原生消息处理中读取撤单前同侧两档深度和已认证的主动成交腿。按 1、3、5 秒维护到期队列。每笔撤单取期限内首笔反向主动成交，严格越过撤档价时才计穿越。分母累积已成熟撤单的 `q_D/(D1+D2)`。截点尚未覆盖完整期限的撤单列为右删失，同钟跨频道无法判定先后时从严格风险集剔除。独立基线在每个固定 60 秒撤单相位内，将加权撤档价分布与首笔后继成交价分布独立配对，保留无后继的概率质量。同股频道输入沿用现有认证入口，跨频道歧义另用内核合成序列验证。
- **价格笼子** 只在连续竞价阶段已获确认时出表。以事件前对手最优、本方最优、最近成交、昨收依次取基准价。2026-07-06 切换版本标签，两版公式一致。主板按舍入前的 2% 和 10 tick 判定生效条款，科创按 2% 和最小一 tick 处理，价格按半入舍入到 0.01 元。09:30 边界的来源不明挂单不入池。限价证明来自同钟残量挂价越过全部初始成交价，或零成交新增的挂价可排除四类市价结果。只凭供应商的 `L` 标记无法证明原限价。对 `k=0,1,2` 比较入界 `0..k` 和等宽邻带 `k+1..2k+1` 的份额。有效基准价下的未知限价比例、缺基准价及已识别但超界的单量各自报告。

依据见 [沪市原生制度探针蓝图](../../PLAN/2026-11-27-v2-algo-order-factor-expansion-blueprint.md)、[交易规则](../../docs/trading-rules.md)、[原始委托规则](../2026-10/2026-10-14-sse-original-order-v2-rules.md)。

## 验收结果

| 检查 | GCC 12.2.0 | GCC 15.2.0 |
| --- | --- | --- |
| WSL ext4 Release，空 `PATH` 的 CTest | 13/13 | 13/13 |
| 独立构建基线 `3f10d92d9`，六组既有夹具 × 340 列 | 整包逐字节一致，1,866 个有限值 0 ULP、174 个缺失位置一致 | 整包逐字节一致，1,866 个有限值 0 ULP、174 个缺失位置一致 |
| 新探针 CLI、顺序执行、8 股并发执行 | IPC 逐字节一致 | IPC 逐字节一致 |
| 逐符号 `objdump` 审计 29 个受影响 C++ 目标对象，含头文件依赖 | 新增 ZMM 0 条，FMA/FMS 0 条 | 新增 ZMM 0 条，FMA/FMS 0 条 |
| `ldd -r` 审计 17 个 ELF | 0 个 `libpython`、缺库及未解析符号 | 0 个 `libpython`、缺库及未解析符号 |

两个 GCC 均用共享工具链 `/opt/sirui-dev`，开启 `-O3 -march=x86-64 -mtune=generic -fno-fast-math -ffp-contract=off`，关闭 IPO、LTO、PGO。六个主板探针包共 86,448 字节。专项覆盖买卖镜像、同频道同钟序号、跨频道同钟歧义、首笔成交、零成交、尾部删失、反放及单边换符号。两组科创夹具覆盖 2026-07-03 与 2026-07-06、守在买入上界的限价残量及截点未闭合的纯 T。

Windows 的 `scripts/run_windows_pytest.py` 通过 5/5 项，调用 WSL 原生 CLI 并在 Windows 回读 Arrow。测试覆盖 dry-run、本地包字段、坏昨收、无频道时钟、两版科创输出。验收日志在 `D:/MG/_TaskRuntime/sirui/active/stage2a-sse-probes/`。真机覆盖、真实包体积和上线耗时留待有独立输入签收的代表日测量。

源码变更包含 9 个 C++ 文件（新增 893 行，删除 20 行）和 1 个 Python 测试文件（新增 91 行）。探针计算及冒烟执行均使用原生入口，Python 用于 Windows 测试运行和 IPC 回读。

## 代表日冒烟

在配置了 `SSE340_BUILD_CONTRACT_FIXTURE=ON` 的 GNU/Linux Release 构建上执行。将 `BUILD` 指向自己的 ext4 构建目录。

```bash
env -i PATH= OPENBLAS_NUM_THREADS=1 "$BUILD/sse340_page_probe" opening-native-probes-v1 --dry-run
env -i PATH= OPENBLAS_NUM_THREADS=1 /usr/bin/ctest --test-dir "$BUILD" \
    -R '^sse340_stage2_native_probes$' --output-on-failure
```

已取得按到达时间截断的本地股票包后，可直接运行以下入口。`1000` 表示 10.00 元的昨收，需替换为同一股票日的已知参考值。没有昨收时可省略该参数。

```bash
env -i PATH= OPENBLAS_NUM_THREADS=1 "$BUILD/sse340_page_probe" opening-native-probes-v1 1000 \
    < stock.shpages > stock.native-probes.arrow
```
