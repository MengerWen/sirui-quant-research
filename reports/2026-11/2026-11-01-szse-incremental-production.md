# 深市82日冻结因子正式补算

截至2026-11-02 03:49（上海时间），82日增量已全部完成。此前签收的7月1、2日保留，本轮剩余80日新增231961股票日；与原601日合并后为**683日、344列、1957362股票日**，覆盖2024-01-02至2026-10-30，日期缺口为零。

## 正式成果

正式集合位于wangly：

`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-incremental-completion-20261101/result-collection-final.json`

文件SHA-256：`3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6`。[仓库副本](2026-11-01-szse-incremental-completion-evidence/result-collection-final.json)与原生对象逐字节一致。

集合引用37个已验收批次，面板仍在原签收目录；37份验收凭证已按原字节发布到同一前缀的`acceptances/`，集合读取不依赖本地验收文件。原601日、7月1日和7月2日均复用既有面板。原生进度重新核对后，全部37批的进度内容及SHA与各自签收一致。新增80日共34个正式计算进程，全部正常退出，四来源和合并面板、股票池、日月科学审计及对象库存均通过正式验收。

[最终原生核对](2026-11-01-szse-incremental-completion-evidence/final-native-audit-r01.json)核验原601日与82日输入的精确并集、唯一日期、列定义和全部股票日。冻结参数SHA为`5b608dd623287cce07666741b6d158230c8aa43b7323e48d77181dd6bc0c6aeb`；82日输入完成凭证SHA为`f153b282e06733b77a0fb3afa2429e62f462df3d7169b4bbc07d22a014d361f9`。本轮没有重新估参或重新准备输入。

[集合实际读取](2026-11-01-szse-incremental-completion-evidence/final-consumer-readback-r01.json)通过既有`load_collection`、`FactorCollection.read_day`从最终集合读取2026-10-30，得到2908股票日、344个因子，股票键无重复；列序、原生签收和有界数值检查通过。

## 续算瓶颈与复用实现

原派发预算与实际股票附加准入预算不一致，队首大任务被拒绝时无法及时回填小任务；重股进入worker后等待子进程，还会占住worker和预约。另有长生命周期主进程驻留增长，需要明确回收边界。

本轮沿用沪市普通股与重股分流的执行思路，复用深市既有公共能力：

- `SharedCompute`、`ResourceLedger`继续承担统一CPU和内存预约；`DailyScheduler.fill_pending`在父进程派发前限制大任务在途数，并沿用堆回填普通任务。等待重股不占worker或股票预约，异常、取消和提交失败释放许可。
- `bounded_day_collection`、`bounded_recovery_compute`保持80GiB来源账本与40GiB股票附加准入。输入行数乘每行预约字节推导父进程派发门槛，最多一只大任务在途；实际候选计数另行决定Python配对分片，最多四个子进程。计算使用既有完整匹配和数值函数。
- 每两日关闭worker池，每个批量业务进程至多四日。先行连续四日中，两个工作池关闭后的驻留分别为5630193664与7653355520字节，因此完整80日按有界进程分批，而非让一个主进程贯穿全期。
- `scientific_audits`复用`resolve_day_manifest`与已登记摘要迁移链读取正式成果；完整样本保留完整明细比较，已签收批次核对保留的逐股输入、因子遥测、响应赢家和整股SHA，同时维持候选、校准、标签边界及来源审计。
- `run_guarded_request.py`绑定请求、argv、实际版本、guard和退出记录；`verify_factor_incremental_bank.py`终验每批，`build_factor_result_collection.py`按不可变引用扩展索引。队列仅在终验及索引正常退出后推进。

资源配置为`因子/algobench/configs/szse_model328_resources_incremental_v1.json`。所有业务限wangly、16核、100GiB、swap 0，账户SQL并发2，保留交易日08:50–09:35冻结。日期A/B分层使用已签收L1笔数作派发代理，实际计算仍覆盖完整股票池；代理量不作为开盘图复杂度或工期上界。

## 正确性与恢复验收

08e9d370实际环境、导入路径和同环境子进程验收通过，见[环境凭证](2026-11-01-szse-incremental-completion-evidence/runtime-acceptance-r04.json)。2026-03-19完整2884股票日、344列对照通过逐值、有限浮点位、NaN位置及完整科学审计，业务313.072473秒，见[执行兼容凭证](2026-11-01-szse-incremental-completion-evidence/execution-compatibility-r04.json)。300秒参考线未达到，合同按record_only记录。

7月2日有界重股对照不计入新增80日。旧、新2895行及344列通过值、浮点位、NaN位置和正式保留科学身份核对，两侧各覆盖2890只可计算股票的四项逐股SHA，其余股票按既有不可用语义核验，见[重日对照](2026-11-01-szse-incremental-completion-evidence/heavy-equivalence-r02.json)。该次实际计算版e961b89b的重股数学函数及资源文件与08e9d370相同；后者新增父派发限制并通过真实调度器回归，未重复计算重日来替代证据。

父派发相关108项与后续42项Windows检查通过，摘要读取相关131项通过、8项平台检查跳过，另10项补充检查通过；公司Linux当前执行版121项通过。各检查范围有重叠，不合计为独立总数。

连续四日实际完成后，以相同范围执行正式`--resume`：新增日期0，业务18.157066秒，25个不可变控制对象SHA与20份面板签收引用保持不变，后续正式终验再次完整回读面板，见[实际续跑凭证](2026-11-01-szse-incremental-completion-evidence/pilot-bulk-resume-proof-r01.json)。这项验收覆盖已完成批次的幂等复用；本轮没有对生产进程做中途强杀恢复试验。控制包恢复另有实际还原证据，未将两者混称。

## 完整80日实测

[完整性能记录](2026-11-01-szse-incremental-completion-evidence/final-performance-r01.json)逐项保留34个新计算进程的guard、起止时间、业务边界、CPU及峰值，排除了对照、恢复复用与终验进程：

| 指标 | 实测 |
| --- | ---: |
| 新计算日期／股票日 | 80／231961 |
| 新计算业务活动墙钟合计 | 31364.956秒，约8小时43分 |
| 新计算CPU合计 | 302866.406秒 |
| 加权平均有效核数 | 9.656 |
| 最大scope峰值 | 50282225664字节，约46.83GiB |
| 首个新计算guard开始 | 2026-11-01 18:06:37，上海时间 |
| 最后新计算退出 | 2026-11-02 03:40:49，上海时间 |
| 上述完整自然历时 | 34451.751秒，约9小时34分 |

普通股可派发区间实测接近16核；单只重股的内部阶段仍会形成长尾，完整平均核数包括填充、排空和这些长尾。9月30日001246、10月13日301660均实际完成并签收，没有把局部高利用率或单日耗时外推成全期结果。实际工期高于早期约7小时工作点估计；全期按实测结束，不把L1分层或历史重日情景称为上界。全部正式批次的memory.max、OOM及swap事件为0。

四日先行批次完整业务1201.350秒、平均11.687核；重股有界对照完整日4576.379秒、平均2.331核，均另存真实边界。不能用18秒恢复复用成本替代新计算成本，也不累加重叠日级共享scope的CPU来估算全期CPU。

## 容量、恢复材料与收尾

全部683日正式结果留存44997199835字节，82日输入40661468字节。结束时账户原生摘要289282285063字节，硬配额500000000000字节；容量核对仍采用原固定基数410773425621字节及60GB成果、8GB临时、20GB故障包络，保守峰值498773425621字节，没有用较低摘要重置基数。

新增控制根为`/home/wangly/.local/state/sirui/szse-incremental-completion-20261101-01a195fc`。持久恢复目录为最终集合同前缀下的`completion-checkpoint-r01/`，包含`control.zip`、`control-manifest.json`、`receipt.json`和[恢复说明](2026-11-01-szse-incremental-completion-evidence/RESTORE.md)。

[恢复凭证](2026-11-01-szse-incremental-completion-evidence/completion-checkpoint-receipt-r01.json)记录36个控制根、1269文件、90156917源字节，ZIP为13252556字节，SHA为`d5a37b5dadcf4ca30825a8d222802b3df223ed8b22e9d14ba0dc1af820da3558`。包已从原生对象完整回读，核对全部成员，并实际恢复核对内容、相对路径及修改时间。包保存控制和证据，不含面板或安装包；冻结输入、参数、原601日凭证与原603日暂停包保留原位置，依赖按锁文件重建后须重新验收。

[恢复副本清理](2026-11-01-szse-incremental-completion-evidence/restore-cleanup-result-r01.json)已普通删除1272文件、104003118逻辑字节，无遗留目标；原控制与S3包继续保留。本地合成测试载荷两轮共删除953文件、4868387逻辑字节，测试日志及收据保留，见[首轮](2026-11-01-szse-incremental-completion-evidence/synthetic-cleanup-result-r01.json)和[后轮](2026-11-01-szse-incremental-completion-evidence/synthetic-cleanup-result-r02.json)。以上未测物理块回收量。

服务器有界热缓存合计168467087字节，用于已签收批次的审计、复用恢复路径和共享编译缓存；原控制用于后续增量衔接及签收审计。本地本轮任务目录仍保留28份小型日志、收据和清单，共252083字节。复查日为2026-11-09，不自动删除。没有本轮临时worktree，其他任务修改和产物均保留。

业务源码已在本地main提交并推送GitHub，wangly正式运行前已同步并核对08e9d370bcebf7db8e9e7faa1eac774b1402dab3；全部新计算使用该版本。结束时该服务器main清洁，本任务scope及冻结单元均已退出，见[完成状态](2026-11-01-szse-incremental-completion-evidence/completion-state-r01.json)。后续文档提交不改变实际执行身份。本次未更新、重启或控制wenjie沪市计算。

原601日验收SHA为`9ecf68a2210de4625ed1776dd4c17e10fc76d0c18c49bbdcbb4e6485ee7070e3`。此前7月1、2日共5789股票日及603日暂停起点的原凭证仍见[原603日索引](2026-11-01-szse-incremental-production-evidence/result-collection-r02.json)和[原暂停恢复凭证](2026-11-01-szse-incremental-production-evidence/pause-checkpoint-receipt-r01.json)。
