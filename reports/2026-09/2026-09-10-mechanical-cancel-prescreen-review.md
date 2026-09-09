# 机械撤单预检：单日验收与全历史人工审核

日期：2026-09-10。**2026-06-30 完整单日为 25.736931 秒，正确性和 30 秒性能门槛均通过。已停止性能试算；2024—2026Q2 的 601 日计算尚未启动，等待人工批准。**

单日包已按仓库发布合同封存并逐文件验证。封存回执和最终本地提交记录见证据包的 `seal_receipt.json`、`local_delivery.json`。未跨账户同步至 wenjie。

## 1. 版本与输入

| 项目 | 身份 |
|---|---|
| 单日业务、本地代码及服务器 HEAD | `ade15bc9221f340ab3aaa7df1eed0b64892b334a` |
| Total 既有因子来源 | `e4f11f94037461d26be50554cebed2b7938f181c` |
| Buy/Sell 既有因子来源 | `63e21702470e4d088f44ec6e774bd3210b016744` |
| 配置 SHA-256 | `d022b28474b95de933bd94cafe61dccf6d550a54323a890fa177ed956c79b172` |
| 601 日期清单 SHA-256 | `5b7b857b111e9de1774f6cef99e2bf55686abe8e9bcd9d981178d4ef4dacb1e1` |
| 单日股票池 SHA-256 | `59fe0bf5dc09ff3df29bc4645789fec2e4a199ec22034cf214a7809074702d9a` |
| L2 内容 SHA-256 | `22598e5b82dc04cab3b591091e1fdce467931d68e382505ac3f23db7802d7499` |

服务器收尾核验为 exact revision、clean。本任务代码已 commit/push；审核文档另行提交，最终本地 HEAD 见 `local_delivery.json`，不自动前移服务器业务 checkout。初始快照包含 1,919 个未提交文件；本任务的目标计划更新了验收状态，其余 1,918 个文件逐文件哈希相同，无丢失。封存包保留先前快照核验，最终本地交接状态以 `local_delivery.json` 为准。

## 2. 正确性与覆盖

- 完整股票池 2,894 只，真实 L2 28,772,925 条、2,236,398,916 字节。因子表 8,682 行，市场表 2,894 行，误差表 2,760,876 行。
- 三方向各 24 列全部与正式基准核验，计数和缺失掩码精确一致；最大绝对误差 1.1102230246251565e-15。
- 九张业务表与首轮严格比较通过；整数、字符串、缺失掩码一致，浮点 atol/rtol 均保持 1e-12。未放宽容差。
- 独立参考覆盖 000725、002306：各检查 3 个复制索引×3 块长×3 方向，共 54 次显式完整订单复制比较；最大绝对误差 5.551115123125783e-16。各有 200 条事件的独立盘口复核。
- 块直方图和分母守恒、CKA/CKE 恒等关系、RV 复算、收益正负贡献拆解、共同名次样本及完整输出哈希均通过。
- 本地完整回归 115 项通过；最终缓存/缓冲修改另有 4 项针对性检查通过，具体命令与版本见 [验证摘要](2026-09-10-mechanical-cancel-prescreen-evidence/verification_summary.json)。

最终验收没有未通过项。历史全样本计算、跨期稳定性和模型真实历史拟合尚未验收。

## 3. 单日观察与研究边界

有效收益标签 2,881/2,894；5 只无 L2 源数据、5 只有源数据但没有符合年龄范围的撤单，其余 2,884 只有合格撤单。所有股票都保留在输出中。

满足 RV 有效相邻报价比例要求的股票为 1,693/2,894（58.5%）；有可计算主动成交量不平衡的股票为 2,878。控制 RV、价差和深度后的共同样本会缩小，需要在全历史阶段检查覆盖与选择效应。无法从本次输入得到的日开盘代理保持缺失。

| 方向 | 合格撤单事件 | 合格订单 | n<20 股票 | 20≤n<100 股票 | n≥100 股票 |
|---|---:|---:|---:|---:|---:|
| Total | 1,770,332 | 14,079,452 | 50 | 333 | 2,511 |
| Buy | 944,477 | 6,902,178 | 162 | 816 | 1,916 |
| Sell | 825,855 | 7,177,274 | 142 | 979 | 1,773 |

Total 撤单年龄事件加权占比：1—3 秒 39.89%，3—6 秒 36.83%，6—10 秒 23.28%。这只描述本日观察年龄域，不证明固定峰位置、误差驱动收缩或方向交互有跨期收益增量。全部锚点面积/高度、峰形、时段变化、支持度和中间收益组已保留，未按单日收益挑选因子。

机械撤单是 L2 可观察的行为特征，不代表识别了算法账户。股票内订单块抽样不完整覆盖跨股票共同市场时钟冲击。单日不能回答“加入控制后幅度关系是否仍在”“方向不对称是否跨年稳定”“哪个构造值得正式采用”；这些结论必须等 601 日诊断和日期等权/HAC 汇总。本轮没有新增正式因子、收缩规则或交易策略。

## 4. 性能、资源与适用条件

完整业务 25.736931 s；源与逐股计算 14.741910 s；日级诊断/持久化 8.894673 s。guard 总 wall 26.561875 s，launcher 27.803182 s；输入身份审计另计 2.935921 s，独立正确性与对照另计 31.690144 s。

guard 峰值 8,336,322,560 bytes（7.764 GiB），上限 100G，账户 memory.high 120 GiB。swap=0，OOM/high/max 计数增量均为 0，业务和 sentinel 退出码均为 0。CPU 平均 9.0146 核，throttling 的观测上界为 0；CPU 预算为配置并行度约束，并非设置了 16 核 cgroup CPUQuota。scope 已 inactive，launcher/业务/worker 无活动进程；scratch 和源 spool 为空。

本次使用已有本地 CPython/Numba 缓存，字节码运行前 1,290 文件；没有复用 L2 查询结果或业务结果。同版本首次建立缓存为 55.333070 s，因此不声称冷启动也达标。Numba `files_before=0` 是顶层计数，递归缓存终态有 4 文件。依赖环境仍为固定 s3fs venv，OS/数据库缓存未清空。完整版本表、最终实现和子计时限制见 [性能报告](2026-09-10-mechanical-cancel-prescreen-performance.md)。

601×25.736931 s≈15467.896 s（4.297 小时）只是机械外推；若每个交易日恰好 30 s，则为 18,030 s（5 小时 30 秒）。两者均不包含日期差异、源等待、冷缓存、跨日汇总和封存，不承诺总耗时。

## 5. 实际参数及待批准内容

[版本化 YAML](../../PLAN/factor_preregister_mechanical_cancel_prescreen_v1.yaml) 保留实际使用的全部默认值，`defaults_human_approved=false`。本次单日执行来自用户明确授权；这不构成全历史参数的人工批准记录。

实际值包括：块长 5/10/20 秒、每种 128 次、种子 20260909；年龄 [1,10) 秒、10 ms 网格；整数/半整数锚点，半宽 20/50 ms、背景距 50—100 ms；提交层 [0,145)/[145,290)/[290,300) 秒、短块按实际宽度分层；1 秒报价网格与 TTL、RV 有效相邻对比例至少 0.8；五组、状态三组、单元最少 30；95% 区间与共同有效名次样本；HAC 滞后 1/5/10；全历史模型 X、S、X+S、X+S+S×D，折点仅取训练期。

[全历史批准模板](2026-09-10-mechanical-cancel-prescreen-evidence/2026-09-10-history-approval.template.json) 绑定业务 revision、配置哈希、601 日期、完整逐日股票池来源、源封存身份、14 worker/队列 28/100G/120 GiB 和结果目录。模板保持 `approved=false`，没有填写批准人或伪造用户原话。

## 6. 全历史命令（仅供审核，未执行）

计划结果目录：`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-ade15bc9221f-20260910`，尚未创建。批准后使用 `ade15bc9221f340ab3aaa7df1eed0b64892b334a` 的干净 checkout。批准记录独立保存为 `/home/wangly/hdd-store/outputs/sirui/approvals/mechanical-cancel-ade15bc9221f.json`，不能修改封存的单日目录。

```bash
source scripts/server-env.sh
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMBA_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
export JE_ARROW_MALLOC_CONF=background_thread:false
export NUMBA_CACHE_DIR=/tmp/sirui-mechanical-cancel-numba-py314
export PYTHONPYCACHEPREFIX=/tmp/sirui-mechanical-pycache-py314
# 人工批准后才创建本次 RUN_ROOT、SCRATCH 和 HOT，并归档持久 launcher。
RUN_ROOT=/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/history-20240102-20260630-ade15bc9221f-20260910
SCRATCH=/home/wangly/hdd-store/scratch/sirui/mechanical-cancel-prescreen/history-20240102-20260630-ade15bc9221f-20260910
APPROVAL=/home/wangly/hdd-store/outputs/sirui/approvals/mechanical-cancel-ade15bc9221f.json
# 以下路径创建和执行只在明确批准、预检通过后进行。
HOT=$(mktemp -d /tmp/sirui-mechanical-cancel-history-XXXXXXXX)
export TMPDIR="$HOT/tmp" SIRUI_GUARD_RUNTIME_ROOT="$HOT/guard-runtime"
mkdir -p "$RUN_ROOT" "$SCRATCH" "$TMPDIR"
# 将本命令归档为 RUN_ROOT/launcher.sh，并以 nohup 启动、保存 PID。
python scripts/run_cancel_phase_prescreen.py --audit-only --date 2026-06-30 \
  --expected-revision ade15bc9221f340ab3aaa7df1eed0b64892b334a --output "$RUN_ROOT/output" \
  --scratch "$SCRATCH" --progress-hot-path "$HOT/progress.json" --input-audit "$RUN_ROOT/input_identities.json"
python scripts/run_guarded.py --name history-20240102-20260630-ade15bc9221f-20260910 --memory-max 100G \
  --manifest-out "$RUN_ROOT/guard_manifest.path" --log "$RUN_ROOT/formal.log" --lock-name heavy_task \
  --watchdog-timeout 900 --watchdog-check-interval 30 --watchdog-path "$HOT/progress.json" --watchdog-cpu-progress \
  -- python scripts/run_cancel_phase_prescreen.py --mode history \
  --expected-revision ade15bc9221f340ab3aaa7df1eed0b64892b334a --output "$RUN_ROOT/output" --scratch "$SCRATCH" \
  --progress-hot-path "$HOT/progress.json" --input-audit "$RUN_ROOT/input_identities.json" --approval "$APPROVAL"
```

启动前仍需核验批准记录、exact revision/clean、冲突任务、固定环境/数据库、100G 与账户 120 GiB；批准后按仓库约定以持久 launcher 启动。全历史入口、训练期变换和 HAC 接口已实现并有本地测试，但 601 日真实运行、完整历史终态验收、覆盖图与研究取舍报告仍属于批准后的工作。

## 7. 路径与交接

- 单日 RUN_ROOT：`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/day-20260630-ade15bc9-r15-20260909T195759Z`。
- 日包：`/home/wangly/hdd-store/outputs/sirui/published/mechanical-cancel-prescreen/day-20260630-ade15bc9-r15-20260909T195759Z/output/day=2026-06-30/`，含因子、误差、年龄块、峰形、市场状态、标签、收益诊断、支持度及描述符相关表，附 `completion.json` 和参考样例。
- 日志/验收：RUN_ROOT 下 `launcher.sh`、`launcher.log`、`formal.log`、`guard_manifest.json`、`timing.json`、`profile.json`、`correctness.json`、`iteration_comparison.json`、`PRESCREEN_RESULT.json`、`terminal_review.json`。
- scratch：`/home/wangly/hdd-store/scratch/sirui/mechanical-cancel-prescreen/day-20260630-ade15bc9-r15-20260909T195759Z`；热目录：`/tmp/sirui-mechanical-cancel-day-20260630-ade15bc9-r15-20260909T195759Z-2KJQomZR`，其中 `progress.json` 已归档终态；本轮共享数组与热日包留存并登记归属，源 spool 无残留。
- 封存证据：RUN_ROOT 下 `evidence/SHA256SUMS`、`RUN_SEAL.json`、`TRANSFER_MANIFEST.json`、`_SUCCESS`；正式入口为同 RUN_ID 的 `formal-results` 符号链接。
- 本地审核证据：[证据目录](2026-09-10-mechanical-cancel-prescreen-evidence/verification_summary.json)。旧轮次独立保留，不作为本轮业务缓存。

本次没有全历史任务、排队、定时监控或跨账户同步。下一步是人工审核本单日包及绑定的全历史配置；取得明确批准后再推进 601 日计算。
