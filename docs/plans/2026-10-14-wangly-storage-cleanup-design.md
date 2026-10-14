# 2026-10-14 wangly 清理实施设计

用户已授权核实并清理上一轮指出的候选。范围固定为一个旧 IDE、两份失败热暂存，以及四份旧 model328 运行中可核实的重复大表；不启动 Doris、因子重算、训练、服务管理或其他任务清理。IT 已禁止的 systemctl、stty 及其间接调用不用于本轮；只使用本账户文件、对象接口和已有运行引用检查。

## 处理选择

采用逐文件恢复证明和精确白名单：保留两份基线，只删两份旧优化运行中与基线完整 SHA-256 相等的派生日桶 Parquet。整目录淘汰会丢失计时、面板与回执，不采用。只清 IDE 能降低系统盘占用，但不能处理已确认的对象和热暂存，因此三类分别验收。

## 开发前复用评核

| 既有入口 | 已核对的契约、调用与证据 | 决定 |
| --- | --- | --- |
| cleanup_calibration_storage.checked_stat / digest / verify_row | 绝对路径、逐级链接、当前 UID、同设备、大小和 mtime 加完整 SHA；现有边界测试覆盖变更和越界 | 直接复用本地文件校验 |
| cleanup_calibration_storage.no_references | 本账户 cmdline、cwd、exe、fd、maps；独立核对不可读登录/管理进程；已有打开文件子进程回归 | 直接复用；每次破坏性阶段前重查 |
| cleanup_calibration_storage.make_plan / apply_plan | 硬限定 10 月 10 日 structural-calibration；从哈希相同候选生成恢复索引并复查保留源 | 不扩大旧入口范围；复用算法和恢复索引合同，新增本轮固定范围入口 |
| cleanup_completed_calibration_hot.snapshot / dispositions / apply | 旧定参终态、固定 HOT_NAMES、源 tar 成员哈希；17 个 tmp 根和 9.637 GiB 的已验收清理记录 | 沿用先归档、完整回读、成员验证、再删热副本的流程；本轮失败运行没有旧定参终态，使用各自失败证据与无引用检查 |
| cleanup_sse_original_v2_hot.verify_order_batch / prune_order_copies | 对象 stat 前后比较、完整回读、本地 counterpart SHA、目标白名单，2 路 IO 并发 | 沿用对象前后身份与哈希证明；不调用 wenjie 专用范围 |
| prescreen_runtime.ObjectPublication | mc 上传、SHA 回读、fresh bounded stage；现有调用不提供条件 GET/DELETE，部分 mc 控制请求未设超时 | 本轮已有 boto3 运行时，以同一个 sirui-wangly 认证配置添加有界条件 GET/DELETE 适配；不新增认证或更改 endpoint |

真实元数据中 UID 为 1007，GID 为 1008；不能把 GID 猜成 UID。服务模型提供 DeleteObject.IfMatch。504 个可考虑删除的派生日桶共 3,825,407,878 字节；其余重复因子面板、清单、输入和 telemetry 保留。完整读取哈希后，实际数字可能降低。

## 资源、归档与执行

账户上的其他任务可能继续运行；对象哈希、本地 SHA 和已有 zstd 压缩均最多 2 路，单块 8 MiB，重阶段不重叠。所有阶段记录 CPU 秒、墙钟、吞吐和峰值 RSS。只在当前非早盘时间执行，不调用服务管理器；新任务不跨早盘窗口继续。

清理过程先将计划与恢复映射保存在系统盘小型任务证据目录，读取复核后删除对象副本，再把索引发布到 S3。对象写入失败不能隐瞒；保留 ext4 证据并传回 Git，仅在保留源和本地恢复映射已验证时执行去重。

两份热目录先逐文件 SHA；能从完整验证的现有 S3 基线恢复的 Parquet登记为保留来源，其余内容按 SHA 去重写入 tar.zst，另存 manifest、RESTORE 和 SHA。只有 S3 上传、全文件回读 SHA、全部归档成员检查、保留来源复核通过，才清热目录。S3 拒绝写入时保留原始热文件，移除本轮新建且无唯一内容的临时归档，避免增加占用。

IDE 只清 1.140.0 的固定路径，保留 1.141.1、1.141.0、在用 CLI 和所有用户状态。删除前双快照及逐文件校验，拒绝混入其他设备或未登记链接。服务器主检出有其他任务引用时，使用属于本任务的临时 detached 检出隔离清理代码，完成后核对无成果遗留再移除。

必要回归覆盖对象越界、保护基线、面板不入删除范围、SHA 不同、对象变更、保留来源改变、热树链接/跨设备和归档校验失败。代码按 main 提交推送；服务器干净且当前无业务引用时快进后运行。最终分别核对系统盘 quota -s、被删路径、S3 目标不存在、保留副本和恢复索引可读。
