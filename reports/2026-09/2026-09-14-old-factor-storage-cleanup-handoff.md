# 旧因子存储清理断点一交接

## 结论

历史清理已完成代码、Windows/Linux 回归、全量只读 inventory、真实日 canary 和后台启动。后台进程已脱离 Codex 会话，受 100G 内存上限、零 swap、`heavy_task` 账户锁和 600 秒 CPU 进展 watchdog 保护。

本会话按计划停在断点一。对象存储小对象探针仍返回 `XMinioAdminBucketQuotaExceeded`，因此所有新收据明确记为 `publication_pending`。后台清理不会自动启动原因子生产、标签、IC/Rank IC 或模型计算。

## 代码与部署

- 分支：`codex/raw-bank-daily-audit-retention`
- 最终本地与服务器部署提交：`47b554c153993ce4eaa78473304f4c38d1eabccb`
- 实现链：
  - `d6c4e0e528ac8b6d08908439ef30ebbb7390475c`：紧凑日提交、v1/v2 迁移、逐组件删除、恢复/验收/评价读取、单一宽表因子源、F40 只读清理规划入口。
  - `7e843743bd82275487c45e27bee61620b280e82b`：inventory 避免读取大遥测正文。
  - `fbf965ed21b5a445364d39342a31bebc72eeac0a`：分开“已验证范围”和“本次实际释放”计量。
  - `47b554c153993ce4eaa78473304f4c38d1eabccb`：机制研究表改为可加分层统计，支持旧 v2 原子再压缩。
- 服务器工作副本：`/home/wenjie/src/sirui-quant-research`，HEAD 为 `47b554c1`，部署后干净。
- 原生产冻结副本：`/home/wenjie/src/sirui-raw-bank-production-2c5cc452`，HEAD 仍为 `2c5cc452098ca51ebe758eaf2d7205392ae91419`，干净。

### 紧凑质量表合同

长期保留不再把逐股 × 因子 × 响应通道矩阵原样复制到 outbox：

- 版本比较值仍保留股票级列式表，用于状态、目的和语境版本评价。
- `mechanism_winners` 保留 `stock` 和 `year_stock` 维度，可继续计算胜出来源权重和集中度。
- 高基数响应、匹配和其他机制表预归并为总样本、年、月、交易所、板块、流动性以及 4 类当日条件分层的精确可加计数/总和。
- 四类订单分布使用独立的精确计数表；快速撤单不等式、覆盖、缺失语义和日提交身份仍单独保留。

真实日测量中，机制表由单日约 73 MB 降为约 2.8 MB；全部新质量表 6 日合计约 38 MiB。启动后 outbox 实测为 546,632,498 字节，其中还含 3 日待后台再压缩的旧 v2 表约 227 MiB。按实测外推，219 日本地待发布内容可保持在 2 GiB 硬限之内。

## 验证证据

### Windows

通过项目隔离入口一次选择 14 个相关测试文件，没有扩大到其他模型或全库重型测试：

```text
python scripts/run_windows_pytest.py --log reports/2026-09/2026-09-14-storage-policy-windows-compact-final.log --timeout 600 -- <14 个明确测试文件> -q --tb=short
```

结果：`158 passed, 1 skipped, 4 warnings in 52.39s`，wrapper 退出码 `0`。跳过项和 4 个 Pandas 弃用警告均与本次删除合同无关。机制表读取器另增加了可加计数无损往返测试。

### Linux

同一部署提交在线程限制、100G/0-swap guard 和 `heavy_task` 锁内运行同一选择集。

结果：`159 passed in 13.68s`，退出码 `0`。

证据：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/linux-compact-tests.log
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/guard-evidence/algobench/reports/guard/storage-compact-linux-47b554c1_20260914T045306Z_43f7e8cb080a467681aced61773f424c.json
```

## Inventory 与对象存储

清理前完整只读 inventory：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/retention-inventory-r02.json
SHA-256 ea9832dd7116a7830b2447849528a700e294d96683740357a8a293c980f8b731
```

当时 219 日中有 134 日待迁移、85 日保留完整明细；明细删除候选为 21,979 个文件、108,154,582,409 字节。每日的因子面板和 L2 可用性文件都记录了 SHA-256，不在删除清单内。

后台启动时的更新 inventory：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-inventory-r01.json
SHA-256 4982dea535a5f0a62df21b3a72ab9a3b0c13d5a46a256e39d54970bb041c501a
```

219 日状态为 `local_v2_committed=9`、`legacy_migration_required=131`、`details_ready=79`。剩余明细候选为 20,434 个文件、103,394,121,225 字节；长期遥测与因子块候选为 1,752 个文件、30,327,782,569 字节。后一类只会在新收据已成功发布后释放，当前不会因本地待发布状态被删除。

小对象“写入—回读—删除”探针在写入步骤失败，没有创建对象：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/storage-probe.json
status=failed
error_code=XMinioAdminBucketQuotaExceeded
object_created=false
```

S3FS 展示的容量没有被当作桶配额。本轮没有申请扩容、访问 MinIO 底层目录或清理其他账号的数据。

## 真实 canary

### 旧收据迁移与再压缩

`2024-01-02`、`2024-01-03`、`2024-01-04` 连续完成旧提交身份和保护文件核对、新 v2 表写入/fsync/回读、原子切换提交指针和保护文件再核对。这 3 日的订单明细早已合法释放，本轮没有伪装成重跑四类订单校验。实际删除的旧 `manifest.json.gz` 共 3 个、5,569,348 字节。

最终部署版本再压缩证据：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/recompact-migration-status-r04.json
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/guard-evidence/algobench/reports/guard/storage-recompact-migration-47b554c1-r04_20260914T045652Z_57716a29a86f449a8afe4dbcb92ceffd.json
```

### 完整四类订单审计与明细删除

最终部署提交下连续完成 3 个真实日：

| 日期 | 校验并删除文件 | 实际释放字节 | 因子面板 SHA-256 |
|---|---:|---:|---|
| 2024-07-29 | 257 | 767,145,612 | `315f47bc1f16a4147f8773399aa18b88fb2f796a65c94adc9ff68ad62ce9e7d6` |
| 2024-07-30 | 257 | 813,003,771 | `fc87d8df4f8afc31b48238e3c4a28d65dafeed96756caecce80d13f61cd8125e` |
| 2024-07-31 | 257 | 747,772,535 | `8df27e7cf11bdf5b06dcba866bfbfc3f4c80eece828e8057db1f75063b3f3f24` |

三日合计释放 771 个文件、2,327,921,918 字节。每日均完成因子面板身份核对、四类分桶和订单覆盖全量校验、精确计数归并、紧凑收据持久化与回读、逐组件删除，以及因子面板和 L2 可用性二次核对。

证据：

```text
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/detail-canary-47b554c1-status-r02.json
/home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/guard-evidence/algobench/reports/guard/storage-detail-canary-47b554c1-r02_20260914T050002Z_7ba03103e9dd4241b4e685a16a7a84a3.json
```

先前部署版本还完成 `2024-07-24`、`25`、`26` 三日，释放 771 个文件、2,426,969,918 字节。连同旧归档，本会话至断点一的可对账实际释放量为 1,545 个文件、4,760,461,184 字节。该数值不包含未删除的完整遥测和因子块，也没有用“已验证范围”冒充释放量。

## 后台清理交接

- 启动时间：2026-09-14 13:07:28（服务器本地时间）
- launcher/guard PID：`2790338`，启动后 `PPID=1`
- systemd scope：`guard-storage-cleanup-background-47b554c1-r01-709981c4.scope`
- invocation ID：`d2414253bbc647dfa538f64a97f44928`
- 运行提交：`47b554c153993ce4eaa78473304f4c38d1eabccb`
- 输出根：`/home/wenjie/hdd-store/outputs/sirui/old-factor-bank/history-2c5cc452-20240102-20260630-e8c16q24p1-m80k20-pub16-r02`
- 本地 outbox：`/home/wenjie/.cache/sirui-f40/history-recovery-20260913/audit-retention-outbox`
- 资源设置：100G memory max、swap 0、`heavy_task`、600 秒 watchdog、OMP/OpenBLAS/MKL/NUMEXPR 线程均为 1、日内验证 worker 为 4。

启动命令的业务部分为：

```text
scripts/retire_open5m_raw_bank_audits.py
  --run-root <上述输出根>
  --outbox-root <上述 outbox>
  --inventory-path <background-47b554c1-inventory-r01.json>
  --status-path <background-47b554c1-status-r01.json>
  --mode all --start 2024-01-02 --end 2024-11-28
  --object-publication-mount /home/wenjie/hdd-store
  --object-publication-prefix quota/wenjie
  --allow-pending-publication --release-long-term-artifacts --workers 4
```

关键路径：

```text
运行日志  /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-r01.log
启动日志  /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-launcher-r01.log
PID       /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-launcher-r01.pid
状态      /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-status-r01.json
inventory /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-inventory-r01.json
guard 指针 /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-guard-r01.path
锁        /home/wenjie/src/sirui-quant-research/.local-output/scratch/locks/heavy_task.lock
```

guard 指针及最终 guard manifest 只会在进程退出时提交；运行期间指针不存在不表示 guard 未生效。

有限监控的最后快照中，后台已记录 `2024-01-02`、`03`、`04` 三日恢复结果，已进入 `2024-01-05`。此时后台本轮计数是 3 日完成、216 日未完成（含当前日），本轮新释放为 0；前述 6 个完整明细 canary 的释放量在各自状态收据中单独对账。

## 用户手工检查

不需要频繁轮询。用户手工判断完成或中断时，新开 Codex 会话并先读本文档。可用：

```bash
ps -o pid,ppid,lstart,etime,stat,cmd -p 2790338
cat /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-status-r01.json
tail -n 100 /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-r01.log
cat /home/wenjie/.cache/sirui-f40/history-recovery-20260913/storage-cleanup-7e843743/background-47b554c1-guard-r01.path
du -sb /home/wenjie/.cache/sirui-f40/history-recovery-20260913/audit-retention-outbox
```

进程消失时，必须结合 guard manifest、退出码、最终状态和逐日收据；不能只根据旧 `running` 字段或 PID 不存在判定成功。

## 后续门禁

本文档是“后台已正常启动并交接”，不是“历史清理已完成”。下一会话必须执行计划任务 8：

1. 核对后台真实退出、guard 和 219 日最终状态。
2. 对账 131 日剩余迁移、79 日剩余完整审计删除、待发布和部分删除状态。
3. 以清理前 inventory 核对全部 219 日因子面板和 L2 可用性哈希。
4. 验证紧凑收据可支持恢复、最终验收和必要统计读取。
5. 重做小对象写入—回读—删除探针，待发布清零前不得通过清理后验收。

任务 8 验收通过前，不得执行任务 9。生产普通日/压力日完整验证、601 日原因子恢复和断点二属于人工清理后验收通过之后的阶段。当前 F40 缓存保持不变，只读清理计划入口已实现，本轮没有执行淘汰。
