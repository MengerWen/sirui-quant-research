# 沪市 P75 定参性能验收

在已认证原始热页、同源 Q_equity 缓存和预热 Numba 的条件下，最终版本对 2026-06-30 的 2,296 股完成两遍定参、四阶段 F40、持久发布、清理和完整回读。第一次完整命令 **172.326 秒**，独立复测 **172.818 秒**。原版本主命令加独立恢复为 **509.217 秒**。按两次中较慢的一次计算，耗时缩短 **66.1%**，约为原速度的 **2.95 倍**。完整计时采用 guard 的 `business_command_timing.active_wall_seconds`，从创建业务子进程前到退出，包含最后一份凭证的发布；脚本内部的主体或回读前计时不用于判定达标。

执行版本：`c56482f843cb2c7ff6e68b63cb807fa47491c525`。原版本：`db6cdd45572df9651a653e47c36f5a71a28084ff`。逐项 SHA、命令、资源、比较结果、准备成本和处置记录见[机器证据](2026-10-25-sse-p75-calibration-performance-evidence.json)。

## 范围与计时条件

本次沿用 public v5、340 源列、518 注册身份、八组结构参数。P75 是 13 个认证日期按事件数选择的 nearest-rank P75，日期为 2026-06-30，含 18,948,950 个原生事件；它不代表 601 日实际耗时的 P75。没有启动 601 日定参、正式因子计算或新增 Doris 查询。

原始输入共 279 页、337,673,795 字节。每次在计时内重新核对全部页 SHA、读取并解析，没有复用原版本的核统计或结构支持。原始页从已有认证来源恢复、首次编译均属于准备条件，未计入上述命令。原版本也是原始热页和 Numba 预热条件；**本版还复用按原始来源 SHA、日期、频道、排他截止及缓存 payload SHA 校验的 Q_equity 索引，首次构建索引的时间不在两次验收计时内。** 首次冷取数、冷编译及无 Q 缓存的运行没有获得三分钟签收。两次验收均重新计算全部支持，没有复用数值结果。

完整 FactorInput 只在 RAM 中存在；匿名 memfd 没有文件系统路径，guard 的 swap 上限和实际峰值均为 0。两遍在同一单日进程生命周期内交接 θ 无关输入，第二遍使用第一遍实际归约后的 θ。这个交接不能直接用于跨 601 日全期冻结，正式两遍仍须单独设计输入生命周期。

## 结果与资源

| 项目 | 第一次 r19 | 独立复测 r20 |
|---|---:|---:|
| 完整命令 / 秒 | 172.326 | 172.818 |
| 第一遍 / 秒 | 71.156 | 69.655 |
| 第一遍平均实际核数 | 15.912 | 15.915 |
| 第二遍 / 秒 | 56.196 | 56.845 |
| 第二遍平均实际核数 | 15.848 | 15.831 |
| 四阶段 F40 合计 / 秒 | 25.787 | 24.500 |
| 完整持久回读 / 秒 | 3.404 | 3.306 |
| 内存峰值 / GiB | 32.817 | 32.958 |
| 通过 / 排除 / 错误 | 2,296 / 0 / 0 | 2,296 / 0 / 0 |

资源上限为 16 核、100 GiB、swap 0，资源来自当次 cgroup。全部股票各自完成完整公开采集，双 λ42 各自归约；没有减少候选、抽样、近似分位数或放宽数量、价格、时间与因果门。共享服务器上的后续运行仍可能受 CPU 和对象服务负载影响，两次观测不构成任意负载下的耗时保证。

## 代码复用

函数级调用链、原实现性能和复用决定列在[实施计划](../../PLAN/2026-10-24-sse-p75-calibration-performance.md)。主要变化如下。

- 原生沪市状态机继续核对所有事件。认证流的盘口数值计算复用深市已有编译回放内核，保留沪市方向、未入簿主动单、双腿引用、数量守恒和截止语义。
- 公开订单入场、前后态序列与索引改为列式投影；Top5 使用同一整数缓冲批量生成 Python 列表，保留有效档数和 dtype；函数独占的表只做一次筛选和排序。
- 核支持和结构采集复用深市直接配对数组、2,048 撤单及百万边批次、原精确归约。核阶段不物化没有消费者的生命周期子记录。
- 沿用公共 16 worker 动态任务池、常驻对象冻结和股票边界 GC。第一遍把完整输入压缩到最大 16 GiB 的匿名内存，核参数冻结后封为只读，第二遍完整核对 payload SHA 后恢复，容量不足按股重新回放。两次均交接全部 2,296 股，F40 前关闭该内存。
- px/act 在同一事件源、生命周期和当前候选批次共享动作几何与 BBO 窗口特征；位置、订单、方向、动作轴和窗口几何不符时重算。动作缓冲上限 64 MiB，窗口缓冲上限 512 MiB；各变体的幅度、正计数、支持归约保持独立。
- F40 四阶段复用同一进程池，任务显式接收本阶段冻结参数；归档发布与 F40 重叠，发布进程存活时 F40 最多占 15 核。全部支持和事实仍经完整 GET、SHA 及语义恢复。
- 控制凭证从受限 ext4 暂存直接发布；成功回读后释放暂存，失败保留恢复副本并停止。最终完整凭证集中保存阶段计时、清理与恢复结果；删除前的持久计划及逐文件身份检查继续执行。

## 正确性与测试

两次最终运行均逐股与原版本比较 `code/status/kernel`、全部 `support_identity`、px/act `variant_identity`，以及全局尺度、四阶段 F40 分位数和事实归档 SHA。支持身份同时绑定观察数、唯一值数、值字节及权重字节。上述比较全部严格相等，原始来源与 scope 也相同。

每次在原始页和加工热副本清理后，从持久对象完整恢复并核对 41,328 个支持数组、2,296 份 F40 文件，检查数组库存、值与权重 SHA、表 schema、行数、报价单位和完整归档 SHA。F40 归档与原版本同为 `f86ce9cca84f397d203f6d2a9521df098aa7b89e242225ccbd57fba1f79944ff`。θ_mkt 仍由本包 θ_bbo 派生，均为 5.7707801635558535，不是独立第六项观测。

最终数值改动的 Linux 定向回归 **202 项通过**，包含原生/数值前后态、宽整数、生命周期直接配对、双变体跨批次支持、资格不重合、缓存容量、变更权重拒绝、发布失败恢复及删除前计划失败保护。匿名内存及交接路径另有 Linux 回归通过；各批存在重叠，不累加成独立测试总数。

另保留一次扩大共享回归的历史对照：当时的候选版本出现 19 个失败，同环境下与已发布 `59b9c163` 的失败节点集合相同。这份对照不代表最终版本的整套共享回归通过。原始输出保存在[候选日志](2026-10-25-sse-p75-performance-evidence/2026-10-25-shared-engine-candidate.txt)和[基线日志](2026-10-25-sse-p75-performance-evidence/2026-10-25-shared-engine-baseline.txt)，原文件 SHA 和全部失败节点列入机器证据。这一限制与两次真实全股数值对照分别记录。

## 保留与运行

结果目录 `/home/wenjie/hdd-store/outputs/sirui/sse-calibration-speed-20261025/` 保留 r19/r20 的完整主体与逐股结果、已验收小样本及审计凭证。18 次已无恢复用途的试跑主体按 SHA、属主、路径、运行引用和持久删除计划逐文件退役，累计逻辑删除 4,915,452,446 字节；原始基线保持可读。退役入口明确返回 `STOP_MATERIALS_RETIRED`，不会把已退役试跑签成恢复成功。

清理后的本任务持久主体约 511.73 MiB，诊断约 51.89 MiB，分别低于 2 GiB 与 64 MiB 上限。早期重复逐股诊断曾超过初始预算，已退役并改为单一 summary 来源，最终库存重新核对通过；保留各次真实计时和清理凭证。逻辑删除量不等于对象服务的物理释放量。清理后、文档同步前的账户 ext4 实测占用 6,670,636 KiB，限额 10,000,000 KiB，余量约 3.18 GiB；控制目录约 2.43 MiB，发布暂存为 0。未取得可靠 S3 剩余配额，本次有界写入不构成全期存储准入。

原始热页、逐股加工事实、压缩支持热副本、解包文件、剖析事实和调度权重文件均已清理。仅保留复跑所需的 32.36 MiB Q 索引热副本及约 9.29 MiB 编译缓存，复查日为 2026-10-31。Q 索引的唯一规范副本位于结果目录 `verified-equity-clock-cache/manifest.json`，12 个文件均完整发布并回读 SHA 验收，绑定原始来源、日期、频道与截止；它不包含原始逐笔行或完整 FactorInput。热缓存丢失时先恢复并核验这些索引、恢复认证热页并预热编译，再使用同一计时边界。

已验收的数值版本由本地 main 提交、推送至 GitHub，再同步到 wenjie 的 `/home/wenjie/src/sirui-quant-research` 后执行。报告与证据另行提交。本次未同步 wangly，也未停止或改动该账户的运行任务。主会话配置与原始执行记录均为 `gpt-6.1-sol / xhigh`，未启动子代理或辅助模型。

复跑使用上述已验证准备条件及一个新的结果目录。核心业务命令如下，外层仍由 `run_guarded.py` 设置 16 核、100G、swap 0 和任务锁；准备原始热页须沿用已认证恢复入口及来源核验。

```bash
source scripts/server-env.sh
export PYTHONPATH="$PWD/scripts:$PWD/因子/algobench/src:$PWD/lv2_snapshot_workspace/src:$PWD/因子/lowlat/src"
export NUMBA_CACHE_DIR=/tmp/wenjie-sse-calibration-speed-numba
export SIRUI_GUARD_RUNTIME_ROOT=/home/wenjie/.local/state/sirui/sse-calibration-speed/guard-runtime

/usr/bin/python3.14 scripts/run_guarded.py --name sse-p75-replay \
  --memory-max 100G --cpu-quota 1600% --lock-name heavy_task \
  --watchdog-timeout 1200 --watchdog-cpu-progress \
  --manifest-out /home/wenjie/.local/state/sirui/sse-calibration-speed/p75-new-guard.path \
  --log /home/wenjie/.local/state/sirui/sse-calibration-speed/p75-new.log -- \
  python scripts/verify_sse_calibration_pilot.py --mode p75 \
  --expected-revision "$(git rev-parse HEAD)" \
  --resume-hot --verify-persistent --anonymous-public-input \
  --worker-gc stock_boundary \
  --clock-cache /tmp/wenjie-sse-calibration-speed-profile/clocks \
  --root /home/wenjie/hdd-store/outputs/sirui/sse-calibration-speed-20261025/p75-new \
  --hot /tmp/wenjie-sse-calibration-speed-profile
```

报告后的纯文档提交不改变此次实际执行 SHA。任何后续版本的性能和科学结果均以其独立运行记录为准。
