# 撤单相位单日计算：30 秒验收

`2026-06-30` 完整合资格深市股票池的两次独立计算，guard wall time 分别为 **19.618963 秒、19.198149 秒**，均通过 `<=30.000` 秒门禁。每次覆盖 2,894 只股票、24 列因子。相对原验收的 52.249375 秒，两次实测耗时下降约 62%–63%。

业务 revision 为 `c0cd21bf2334a3e41af24e3e2fde81913c0a7602`，已推送至 `main`；wangly 通过 Git fast-forward 部署该 revision，验收后工作区 clean。报告与证据另行提交，不改变业务代码。2026H1 尚未执行。

## 最终实现

- 生命周期对满足完整性条件的数据使用整数数组归约：校验序号和订单唯一性、正数量、引用存在、提交先于后续事件、累计成交与撤单不超过提交数量，并检查整数溢出边界。无法证明满足条件的股票继续使用共用的标量订单回放。真实数据中 2,888 只走数组路径，6 只走标量路径。
- 类型和排序符合输入合同的数据直接构建相位所需的标准事件；其他输入使用通用标准化入口。
- MySQL 输出按 8 MiB Arrow 块流式解析，时间列直接解析为纳秒时间戳。只保留跨块的末尾股票，读齐一只即提交计算，使查询、解析和股票计算重叠执行。
- 14 个长期 worker，内部线程数 1，在途队列上限 28。流式调度按股票代码顺序提交；逐股结果汇总后仍按交易日原子提交。源数据 SHA-256 在读取过程中计算。
- 配置及结果验收记录 30 秒上限，验收采用完整 guard 时间。旧结果没有上限字段时保留原 60 秒兼容口径。

冻结的 24 列公式、`[09:30,09:35)` 窗口、开盘前上下文、SQL、股票池及缺失值语义保持一致。没有因子缓存复用或额外 JIT 预热。

## 正确性和回归

两次运行与原 52 秒基线均通过 `pandas.testing.assert_frame_equal(check_exact=True)`：全部有限因子值逐值相等，最大绝对差为 0，NaN 位置相同，原有 diagnostics 字段完全相同。每次得到 69,162 个有限值、294 个 NaN，没有全空因子列。

输入均为 28,772,925 行、2,236,398,916 字节；完整输入指纹、SQL 指纹、universe 和 registry 指纹与基线一致。输入 SHA-256 为 `22598e5b82dc04cab3b591091e1fdce467931d68e382505ac3f23db7802d7499`。

最终相关回归为 **121 passed，13 warnings，26.57 秒**，覆盖相位公式、生命周期和事件回放、流式分块与整表解析对照、乱序拒绝、输出分片、30 秒验收、兼容评价、notebook、registry 和服务器合同。警告来自常数/缺失值相关性测试，以及 parser 对照中的 None/NaN 表示。日志见 [local-tests.txt](2026-09-05-cancel-phase-30s-evidence/local-tests.txt)。

## 性能证据

| 业务 revision | Guard 秒 | 峰值内存 bytes | 30 秒验收 |
|---|---:|---:|---|
| `593bda4529899b1f8a037067caf8597c759134da` | 43.173601 | 12,256,051,200 | 未通过 |
| `c0cd21bf2334a3e41af24e3e2fde81913c0a7602`，第一次 | 19.618963 | 2,830,606,336 | 通过 |
| `c0cd21bf2334a3e41af24e3e2fde81913c0a7602`，复跑 | 19.198149 | 2,802,790,400 | 通过 |

两次 accepted run 均使用新的 output/scratch，重新读取全部源数据，无 OOM、swap 或 watchdog 终止。内存峰值约 2.61–2.64 GiB；CPU 累计使用分别为 118.438328、118.611425 秒，平均有效核数分别为 6.036931、6.178274。平均有效核数不是 CPU 瞬时峰值。

第一次 accepted run 的业务程序总耗时 17.040893 秒，guard 包装差额 2.578069 秒。流式读取全过程为 15.600042 秒，其中读取/解析调用累计 8.205572 秒、Arrow 转 DataFrame 累计 3.427773 秒。读取全过程包含调度等待，且与 worker 计算重叠，不能将各阶段相加替代端到端时间。

跨 revision 比较是观察性结果。数据库和操作系统缓存状态未受控，结论限于指定日期、完整股票池和本次服务器条件；尚未证明 H1 每个交易日或冷缓存条件均小于 30 秒。

运行默认参数：guard 内存 `100G`，用户 cgroup `memory.high=120 GiB`；watchdog 900 秒、30 秒检查间隔；一个只读 SQL，Arrow 单线程；独占临时热目录在退出时清理。这些是实施默认值，不代表用户逐项批准了资源参数。

## 文件位置与收尾

服务器父目录为 `/home/wangly/hdd-store/outputs/sirui/`，本次三个 RUN_ROOT 均完整保留：

```text
open5m-cancel-phase-30s-20260630-593bda452989-20260905T120102Z
open5m-cancel-phase-30s-20260630-c0cd21bf2334-20260905T121009Z
open5m-cancel-phase-30s-20260630-c0cd21bf2334-20260905T121118Z
```

每个目录包含 `panel/days/2026-06-30/` 下的 factors、diagnostics、manifest、telemetry 和 COMPLETE，以及 run manifest、launcher、日志、guard 记录、结果 JSON 和 `evidence/SHA256SUMS`。复跑目录还包含 `benchmark_comparison.json`。对应 scratch 位于 `/home/wangly/hdd-store/scratch/sirui/` 下的同名目录。

三个 launcher 已退出，临时热目录已清理，结果检查未发现 scratch orphan；所有证据均通过最终 SHA-256 校验，服务器无遗留业务重任务。原有 52 秒验收证据未修改。本地任务开始时已有修改和未跟踪文件的哈希保持一致，未纳入本次提交。

本地副本：[验收 JSON](2026-09-05-cancel-phase-30s-evidence/CANCEL_PHASE_BENCHMARK_RESULT.json)、[逐值与性能比较](2026-09-05-cancel-phase-30s-evidence/benchmark_comparison.json)、[guard 记录](2026-09-05-cancel-phase-30s-evidence/guard_manifest.json)、[校验清单](2026-09-05-cancel-phase-30s-evidence/SHA256SUMS)、[本地起点](2026-09-05-cancel-phase-30s-evidence/local-baseline.json)。校验清单中的路径相对于服务器复跑 RUN_ROOT，服务器原始证据为准。

本次完成单日性能优化。按原计划 Task 11，H1 真实运行仍需后续明确批准；未创建 H1 批准文件、启动 H1 任务或生成 H1 封存标记。
