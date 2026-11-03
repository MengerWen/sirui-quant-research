# 双账户存储清理实施计划

目标：执行 2026-11-03 存储评估中已获用户批准的清理，保留正式结果、原字节恢复及历史签收，分别核算 S3、ext4、tmpfs 的实际净变化。

实现沿用现有对象客户端、签收、压缩凭证、条件删除及 guard。先完成 r05/Z5 的既有结果对照，再让普通生产日志通过原字节压缩凭证继续读取；原库存、原 SHA 与科学定义不改写。代码在主工作目录 main 修改、定向检查、提交推送；服务器只运行已发布并核对的版本。当前其他任务修改 `scripts/verify_sse_admission_descriptors.py`，不纳入本任务。

技术：Python、MinIO 本账户 API、gzip、pandas/NumPy、既有持久控制与交易窗口保护。主会话实际运行记录为 gpt-6.1-sol / xhigh，不开子代理或模型辅助调用。

## 复用决定

| 入口 | 既有合同与本次使用 |
| --- | --- |
| `compare_factor_computation_panels.compare_overlap`、`aggregate_column_statistics` | 直接复用 Z5 的 344 列映射、逐位与缺失比较、特殊通道零边条件和 T1 消费列判定；只增加正式对象读取及批量归约入口 |
| `formal_model328_sources.source_panel_frame`、`formal_production_audit.validate_daily_audit` | 按签收 SHA 读取最终面板和权威日审计，不查询 Doris，不重算因子 |
| `cleanup_s3_retired_trials.client/filesystem_check/validate`、`Objects.head/hash/delete/request` | 复用账户、白名单、挂载身份、原生完整哈希和 If-Match 删除；不改权限、配额、策略 |
| `formal_large_artifact_retention.record/original_stream/publish_record` | 扩展固定 601 日普通日志的原字节压缩类型及 r05 明确输出类型；严格限制根、文件名、原生身份与处置状态 |
| `ObjectPublication.read_json/readback_sha256/stage_verified` | 在原路径读取有凭证的无损压缩来源，返回原内容及原 SHA；异常或篡改拒绝 |
| `formal_object_inventory.measure_registered_artifacts` | 日签收仍验证原接受身份；压缩后的物理来源另按原生 HEAD/删除账计量，不能把原登记字节当成压缩后的实际占用 |
| `retire_large_s3_artifacts.checked_references`、持久 put/回读及 prepared/removed 顺序 | 复用运行引用和原生客户端别名检查。独立对象采用有界并行、逐项凭证，避免每删一件重写整批清单的二次增长 |
| `local_artifact_archive.prepare/verify/restore`、已有精确文件清理入口 | 用于需保留的旧试验内容；独立临时环境和字节码只在有重建/停用证据且无引用时释放 |

## 范围与预算

- wangly 的固定 601 日根：`corrected344-v3-production-20261029T160636Z/factor-bank`，普通 scheduler JSONL 与四来源 telemetry JSON，原评估 15,341,116,320 B。零字节失败日志不值得迁移，继续保留；已有 gzip 遥测保护。
- r05 固定根：`corrected344-production-20261024T1547Z/factor-bank`，3,553 个面板与因子块、11,057,861,647 B。Z5 全规模共同签收日对照、回归门及诊断持久回读通过后才退役；原身份、日库存、指标、审计和日志保留。
- 临时材料：优先复查评估列出的 0.77 GB wangly 独立环境和字节码，再按原任务来源收尾两账户已结束的试验子范围；不扩大到共享环境、SDK、IDE、权威摘要、科学数值支持或行情源。
- 本地任务根：`D:/MG/_TaskRuntime/sirui/storage-cleanup-20261103-01a19d05`，测试与有界运维载荷预算 512 MiB，验收后释放可重建展开；报告/元数据 gzip 预算 32 MiB，2026-11-10 复查。
- 服务器持久控制：`/home/<账户>/.local/state/sirui/storage-cleanup-20261103-01a19d05`，每账户 256 MiB，保持个人 ext4 至少 1 GiB；热暂存 `/tmp/<账户>-storage-cleanup-20261103-01a19d05`，每账户 512 MiB。
- S3 本任务凭证根：`outputs/sirui/storage-cleanup/2026-11-03-production-storage/`。压缩正文位于原键加 `.gz`，每件完整回读与恢复原 SHA；迁移暂时新增上界按原选中字节保守核对，另预留 20 GB 波动/其他任务空间，准入失败即停止新增。
- Z5 只读旧新面板、冻结来源及已签收审计；按日流式归约，不保存逐单元差异，诊断上限 64 MiB。IO 工作线程最多 16，guard 最多 2 核/8 GiB、swap 0、nice 19；账户父 cgroup 的 16 核/128 GiB 硬限共同约束现有业务。实际核利用率、吞吐和端到端计时记录在结果。
- 对象迁移为 IO 重任务，先以完整 prepare/发布/回读/删除/回执小批量记录吞吐，再采用有界并行，账户总 CPU 不超过 16 核。交易日 08:50–09:35 由 guard 冻结，不在 scope 外启动重计算。

## 执行步骤

1. 保存当前配额、挂载、代码 SHA、进程、签收来源、模型运行记录；检查既有 Z5 凭证及临时材料重建合同。只读盘点不作为删除授权清单。
2. 为 Z5 正式读取入口增加定向测试：列映射、T1 同值与异值、零边回归、缺失审计、错误 SHA 和完整共同日期覆盖。实施并通过检查后提交推送，在空闲 wangly 检出同步目标版本并运行对照。失败保留原 r05，其他清理继续。
3. 完成固定普通日志无损读取与签收身份映射。测试覆盖正常原字节、错误原 SHA、替代篡改、未知键/账户/状态拒绝、S3 错误不可当缺失、旧日库存和真实读取入口。通过后独立提交推送。
4. 生成绑定原库存和逐件原 SHA 的精确计划；压缩替代、处置凭证及计划先持久发布并完整回读。原文件存在时读取仍验证原文件，缺失时只有合格无损凭证可恢复；原身份不冒充当前原生对象存在。
5. 先验收完整代表小批次，再续跑剩余对象；每件保留 prepared/removed 状态，重复执行复用已验证成果。替代失效、引用不明、路径/属主变化、容量不足均停止对应批次。删除与准备、发布、业务启停分步。
6. Z5 通过且全部保留源有效后，退役 r05 精确输出集合；旧完整读取明确报告退役，不改写原科学验收或把丢失当通过。
7. 按重建/归档证据处理到期热材料，核对保留源和引用；环境、唯一失败现场或仍有消费者的部分保留并写明原因。
8. 删除后验证缺失、压缩原字节恢复、日签收与旧 runner 读取/续跑；按当前实际新增对象清单扣除全部正文、凭证、日志和最终回执，封存 S3 净变化，不使用滞后摘要冒充实际释放。
9. 收尾本机与服务器本任务暂存和维护检出，保留可回读来源、必要注册表与有界报告。必要代码检查、内容核对后分项提交推送，远端包含最终成果后交付；不做浏览器或桌面验收。

## 当前记录

2026-11-03 07:39，两账户无活动业务计算，生产检出均干净。wenjie 为 `bb6794c06ac0983892de380fa8055c0d81a1114f`，wangly 为 `829a43f32d896554c1ceefe36e49ed7b6c68bc3b`；后续同步与运行分别记录。两账户配额和无活动状态仅代表该次快照，删除前重新检查。

07:50 wangly 已有 16 worker 的 B4 标签准备，规范检出存在运行引用，因此保持该检出原版本，不合入或停止其业务。维护使用 `/tmp/wangly-storage-cleanup-20261103-01a19d05/repo` 的 detached sparse worktree，读取已发布的目标 SHA，检出 scripts、algobench、lowlat、clusterlob、factor_lab、snapshot、PLAN、docs 与依赖配置，计入 512 MiB 热预算。账户父 `cpu.max=1600000 100000`、`memory.max=137438953472`，当次 memory.current 约 23.79 GB；Z5 采用 2 核/8 GiB低优先级边界。正在运行的旧代码尚不具备新增压缩读取能力，相关日志删除须等消费者退出并完成读取版本核对；准备与 Z5 只读对照可独立进行。

08:04，Z5 以 `2758191516d1a9f67f0bba695d3c7778baf0f449` 完成 323 个共同日、919,528 股票日，其中零边回归覆盖 847,170 股票日。10 列在全部 323 日违反既定回归门，8,074,996 个单元不一致，NaN 位置不一致为 0；涉及 f44、f45、f66、f68、f70 的买卖两侧。业务墙钟 121.420 秒、CPU 183.161 秒。`COMPLETE.json` 的 SHA-256 为 `e557d5a3c60967a89c1af472d82b47d6ef2b530c3044985a5ff2b634bdd7ab55`。r05 退役条件未通过，保留全部 r05 原件、原库存和诊断，不在清理任务里修改科学定义或放宽门槛；普通日志无损迁移与有到期证据的临时材料继续执行。
