# 深市82日冻结因子正式补算

## 剩余80日续算

新增80日已正式验收5日、14506股票日：7月3日及9月21日至24日。总索引`result-collection-r04.json`现为608日、344列；剩余75日、217455股票日进入A/B分层队列。`chunks-r01.json`将A的63日分为13组、B的12日分为3组，每组至多5个日期，首日资格与余下至多4日批量各自完成终验并扩展索引。A01首日7月7日已启动，实际计算代码继续固定08e9d370。

08e9d370完整普通日对照已通过，业务313.072473秒，样本SHA为`a31d1a4d869237c53b80ac9c5b5d03efddc334cfd48cfc500d8bf7884d422296`，凭证为新增控制根`execution-compatibility-r04.json`。300秒参考线未达到，仍按record_only记录。

7月3日2895股票日终验通过，完整pipeline 525.071457秒、4775.017257 CPU秒、平均9.094033核，峰值42750660608字节。连续四日11611股票日终验通过，完整pipeline 1201.350秒、14040.542 CPU秒、平均11.687303核，峰值41443909632字节；CPU重阶段实测接近16核。所有scope的swap、memory.max和OOM事件为0。两个worker池关闭后驻留分别5630193664和7653355520字节，后续采用相同的至多四日业务进程边界。上述四日周期包含填充、排空及签收，未把多日同时在途的局部区段当作完整吞吐。

四日实际续跑新增日期0、业务18.157066秒、9.806276 CPU秒、峰值570609664字节。25个控制对象SHA保持不变，20份面板签收引用保持不变，续跑后正式终验再次完整回读面板。新结果与续跑分别保留guard和进度；`pilot-bulk-resume-proof-r01.json`保留前后证据，未用续跑耗时代替新计算成本。资格验收SHA为`00cd1cb7f09670493136e41ece857e30107c8f102916314d2c0c19a9f533463d`，四日终验SHA为`5565486f15cf3bdf9dca8ab386db319ce379d4eb38c21c0b118d28a081bd9026`。

用户已授权完成剩余80日。新增控制根为`/home/wangly/.local/state/sirui/szse-incremental-completion-20261101-01a195fc`，当前实际计算版为GitHub已发布的`08e9d370bcebf7db8e9e7faa1eac774b1402dab3`，wangly main检出清洁。原暂停目录、603日集合、参数及82日输入保留；下文历史暂停记录属于续算起点。

执行配置为`因子/algobench/configs/szse_model328_resources_incremental_v1.json`。同一共享16核及80GiB账本，股票附加准入40GiB；最多两日在途，每两日关闭工作池。Python配对分片按实际候选计数启用，门槛一亿对，最多四个子进程，并使用完整买卖侧匹配；重股依次占用完整子进程阶段，普通股票继续通过公共账本派发。不启用原生数值后端。100GiB硬限、swap 0及交易日冻结保持不变。

定向检查91项通过；既有Python分片与启动检查58项通过、12项Linux专用检查在Windows跳过；正式阶段记录及嵌套科学审计CLI的8项检查通过。Linux公司环境121项通过；当前重股排队及分片实际进程路径另19项通过；资源身份绑定33项检查通过。日历子集、共享账本、两日在途、小批次回收及显式资源身份均有控制测试。

e961b89b执行版的真实环境及子进程继承验收通过，2026-03-19完整对照已通过2884行、344列的值、浮点位、NaN位置及完整科学审计验收。完整业务命令311.545612秒，guard活动311.884450秒，CPU3715.122969秒，平均11.911857核，峰值45503127552字节，swap、memory.max及OOM事件均为0。300秒参考线未达到，合同仍为record_only。新旧资源配置仅允许已列明的调度和Python分片执行字段变化，证书同时绑定两侧配置SHA，其他资源、算法及后端字段保持相等。凭证为新增控制根`execution-compatibility-r03.json`，科学审计证据SHA为`f9597179e71efea789a895743d208169170fdc6c4f59751ab0e15f5b5c4c0162`。

7月2日有界重股对照已完成，实际任务为`corrected344-v3-production-20261101T080438Z`，计算版e961b89b，不计入新增80日。正式批次终验通过，凭证为新增控制根`heavy-comparison-final-acceptance.json`，文件SHA为`c48387b5910285af0677876d8c0c8ce5b89759400c6b91d87abc4c6f7d2ec37c`。完整日活动4573.320336秒，pipeline边界4576.379316秒、10667.014235 CPU秒、平均2.330885核，scope峰值51115450368字节，memory.max、OOM及swap均为0。001248单股4032.368秒，其中shared 3877.616秒、scorer 138.565秒；相同冻结日原单股4966.339秒。缓存与派发状态不同，不单独归因为某一个函数的收益。

旧批次与本轮的2895行、344列已通过值、有限浮点位、NaN位置及科学审计对照。正式生产已按生命周期合同摘要化遥测，两批各保留2890只可计算股票的输入、因子遥测、响应赢家及整股SHA；读取经原身份到当前摘要的迁移凭证校验，另核对完整股票覆盖、退役计数、候选、校准、标签边界与其他来源审计。完整样本继续比较完整明细。对照凭证为`heavy-equivalence-r02.json`，科学证据SHA为`b107cdbc78be5bbe994541995d9cd884d6ccaabf8c396b634ecfcdd37cb3401d`，未重新计算因子。

大任务等待在父进程派发前完成；门槛为已绑定配置的250000输入行乘每行20000字节，即5000000000字节，最多一只在途。该门槛只作派发代理，实际候选分片门槛不变。等待任务不占worker和股票预约，普通股票由既有堆回填；异常、取消和提交失败均释放许可。真实调度器的两重一轻输入先复现普通股票不能越过等待重股，修正后通过；相关108项及后续42项Windows检查通过，范围有重叠。摘要读取相关131项通过、8项平台检查跳过，补充10项通过；当前公司Linux 121项通过。当前08e9d370的环境及子进程继承验收通过，新的2026-03-19完整对照正在运行；连续驻留、真实恢复及剩余全期工期仍须分别验收。重股数学函数和资源文件与已通过的e961b89b对照相同，复用其科学证据，不重复整日重股计算。

本轮本地首批到期合成测试载荷已普通删除293个文件、3563387逻辑字节，日志和退出收据SHA保持不变，未测物理块回收量。后续父进程派发与摘要读取检查的合成载荷留待验收收尾；正式保留源为GitHub main、服务器签收结果及控制凭证。

2026-11-01本轮启动时读取wangly账户原生摘要284660586461字节，硬配额500000000000字节。个人系统盘配额10000000 KiB、当前6411028 KiB；系统盘与tmpfs分开计量。继续沿用原固定容量基数和共享60GB成果、8GB临时、20GB故障包络，不以当前较低账户摘要重置基数。实际解释器为`/tmp/wangly-sirui-server-environment/ca84a8498b019bf0/venv/bin/python`。正式阶段由已提交的`run_guarded_request.py`记录请求SHA、argv、实际版本和退出码；guard检查间隔30秒，现场逐阶段观察并保存实际采样时间。

`partition-r01.json`将80日精确划分为5日先行样本、A批63日和B批12日。L1全日成交笔数的90%分位95687413、最大单股成交笔数分位1417422，仅作派发代理；两个条件任一达到分位即进入B批。先行日期为7月3日及9月21日至24日，均作为正式成果保留。7月2日重日另作有界新路径对照，复用旧签收为参照，不重复计入新增覆盖。最终80日及所有股票日仍逐项签收；没有把代理量当作图规模或工期上界。

## 原暂停起点

本轮续算前曾按用户要求暂停。暂停前，2026-03-19完整对照样本正常结束并通过逐位及科学审计验收。新增正式结果已完成2026-07-01、2026-07-02，共2日、5789股票日；其余80日、231961股票日尚未计算。原601日与新增2日已进入603日集合。82日完整批次和683日最终集合尚未验收。

2026-11-01 15:18（上海时间）现场核对：本任务无活动scope、无遗留交易冻结定时器；wangly检出为干净main `0000bdcf16d6620c6611e2bc455bcecbab7abd2a`。用户要求更改和优化后再续算，本次没有启动7月3日或其他后续日期。

## 已签收的正式结果

| 日期 | 股票日 | 单日活动墙钟（秒） | CPU秒 | scope峰值字节 |
| --- | ---: | ---: | ---: | ---: |
| 2026-07-01 | 2894 | 454.351917 | 4874.017526 | 42319339520 |
| 2026-07-02 | 2895 | 5046.478034 | 10529.387390 | 64824287232 |

两日均为344列，四来源及合并面板、完整股票覆盖、日月科学审计、对象库存、正常退出和资源门通过。运行采用100G、swap 0、1600% CPU guard，保留交易日冻结机制；memory.max、OOM和swap事件均为0。表中为单日活动边界，不包含此前环境、对照及后续验收开销，不能作为全任务自然历时。

两日实际执行检出均为d11aa614；7月2日另绑定已发布890409d1恢复helper及其文件SHA。正式凭证分别为[pilot-qualification-final-acceptance.json](2026-11-01-szse-incremental-production-evidence/pilot-qualification-final-acceptance.json)和[continuous-qualification-final-acceptance.json](2026-11-01-szse-incremental-production-evidence/continuous-qualification-final-acceptance.json)。暂停收尾再次核对两批原生进度SHA，与正式凭证一致。

7月2日股票001248构成长尾：输入907521行，候选关系119422544对、146批，单股4966.339秒，其中日志shared阶段4817.343秒、scorer阶段133.810秒。shared包含候选及响应等共同路径，不能全部归于单个BBO函数。长尾区间约1.01有效核；此前有待派发股票时另观测到准入预算不一致造成的低利用率，两者应分别评估。后续优化需保留完整数值、浮点位和审计合同。

## 原增量执行版的验收范围

锁定业务及报价依赖、实际导入、签收L1 Parquet及同环境子进程验收已通过，凭证为[runtime-acceptance-r01.json](2026-11-01-szse-incremental-production-evidence/runtime-acceptance-r01.json)。未重新估参或重新准备82日输入。

原同日样本实际执行版85548244，父批次版afb6f96d；入口绑定父预检中的真实样本路径、SHA和已有控制衔接，保留各自身份。完整业务源码改变后分别取得兼容凭证：

| 目标执行版 | 整日样本 | 完整命令秒 | CPU秒 | 峰值字节 | 数值及科学审计 |
| --- | --- | ---: | ---: | ---: | --- |
| d11aa614 | 2026-03-19，2884股票日 | 365.908510 | 4073.269927 | 43121143808 | 344列全部一致 |
| 0000bdcf | 同日、同股票、同冻结参数及资源 | 313.563213 | 3679.066530 | 45217304576 | 344列全部一致 |

当前[兼容凭证](2026-11-01-szse-incremental-production-evidence/execution-compatibility-r03.json)核对全部值、浮点位、NaN位置及原科学审计。验收复用benchmark.accept、compare_complete_days和certify_comparison；嵌套审计字段采用scientific_audits已提供的frame_exactness_identity回调，未删字段。实际调用见[验收记录](2026-11-01-szse-incremental-production-evidence/compat-accept-compare-launch-r03.json)。

两轮均未达到300秒参考线，正式合同采用record_only。缓存状态不同，不能据这两轮耗时归因调度提速幅度。新版本40GiB附加准入下的新增首日、连续驻留、吞吐和实际恢复仍未验收；完整对照通过不替代这些工程关口。

已发布的入口行为包括：current_selection绑定真实原样本及父版衔接；raw_resume_arguments传递签收生产范围；SharedCompute和DailyScheduler按实际附加准入上限回填任务。相关30项版本衔接、33项恢复参数及24项调度检查已通过，测试范围有重叠，不合计为独立总数。

## 结果位置与暂停断点

账户为wangly。主控制目录：

`/home/wangly/.local/state/sirui/szse-incremental-production-20261101`

- 7月1日结果：`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-v3-production-20261101T050855Z/factor-bank`。
- 7月2日结果：`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-v3-production-20261101T053448Z/factor-bank`。
- 603日集合：主控制目录`result-collection-r02.json`，SHA `e1e9919948c988ab88148fcd4c22bb7b4fa891d0b2978cc0c9dc77f2aa651ff0`；[仓库副本](2026-11-01-szse-incremental-production-evidence/result-collection-r02.json)。集合引用原面板，不复制数据。
- 暂停状态：主控制目录`pause-state-r01.json`，含完整80日缺口及所有验收引用；[仓库副本](2026-11-01-szse-incremental-production-evidence/pause-state-r01.json)。

持久恢复包目录：

`/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/szse-incremental-production-20261101/pause-checkpoint-r01`

该目录保留control.zip、runtime.zip及各自manifest、独立result-collection.json和receipt.json。控制包包含146个文件、5909372源字节，ZIP为1094333字节；依赖清单包包含2个文件、4442源字节。两包均已从S3完整回读、核对全部成员，并实际恢复验证内容、相对路径及修改时间。[恢复凭证](2026-11-01-szse-incremental-production-evidence/pause-checkpoint-receipt-r01.json)及[控制清单](2026-11-01-szse-incremental-production-evidence/pause-checkpoint-control-manifest-r01.json)保留逐字节一致的仓库副本。

恢复复用已发布scripts/local_artifact_archive.py。取回ZIP及manifest后，在本地清单副本中将archive定位到取回的ZIP，再用restore恢复至新目录；payload保留原控制根及相对路径，不直接覆盖现场。runtime.zip仅保存依赖层身份清单，不包含安装包；临时依赖缓存若丢失，须按锁文件重建并重新验收，不能只恢复清单就认定环境有效。当前原控制目录和依赖缓存均保留。

## 续算关口与保留范围

续算前先核对用户优化后的实际执行身份。科学依赖或执行源码改变时，按适用合同补齐完整对照；不能把0000bdcf凭证用于其他源码。新执行版最早未签收日为7月3日。已有分层计划使用7月3日资格及9月21日至24日连续样本，各实际生产阶段连续；日期已绑定输入凭证，但尚未启动。

新增首日、连续运行、真实恢复、容量及全期工期关口通过后，才进入其余日期。全日num_trades只是分层代理，不能约束开盘图复杂度；全期工期须计入7月2日长尾、发布回读、恢复及交易窗口，当前未验收。没有把单日成功或短测试当作全期稳定。

容量沿用原固定基数410773425621字节、60GB成果包络、8GB临时及20GB故障余量，启动时保守峰值498773425621字节低于500GB硬配额。原601日结果39493160895字节，82日输入40661468字节继续保留。暂停包为元数据，纳入原临时预算；新增运行前须重新核对账户状态。

原601日验收SHA `9ecf68a2210de4625ed1776dd4c17e10fc76d0c18c49bbdcbb4e6485ee7070e3`，82日输入SHA `f153b282e06733b77a0fb3afa2429e62f462df3d7169b4bbc07d22a014d361f9`。本次未覆盖这些内容。wenjie只读核对仍为293be7f8，沪市原scope活动；本次未更新、重启或控制其任务。

## 临时材料收尾

本地任务目录为D:/MG/_TaskRuntime/sirui/szse-incremental-production-20261101。两轮普通清理累计删除46个无引用合成测试文件、478986逻辑字节。服务器暂停包恢复验证后，另普通删除154个暂存及恢复副本、8165004逻辑字节，S3包和原控制目录均保留；未测物理块回收量。实际状态见[最终核对](2026-11-01-szse-incremental-production-evidence/pause-final-state-r01.json)。

本地小型日志、SHA转移收据和证据工作副本用于交付核对；服务器环境缓存、编译缓存、对照样本及控制记录用于后续优化、兼容核对与恢复，暂停期间保留，复查日期2026-11-09，不因到期自动删除。没有本轮临时worktree。早前未完成fetch的两个临时pack仍待独立核对归属和引用，未按文件名删除。其他任务修改及产物未处理。
