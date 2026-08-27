# Open5m 核尺度定标本地热路径设计

**目标：** 在不改变候选边、分层中位数、日期、源总体或资源配置的前提下，将固定基准日 `2025-04-02` 的完整总体端到端计算时间降至 180 秒以内。

## 1. 验收合同

性能验收只认相同日期、完整 point-in-time 深市普通 A 股源总体、相同 `2/16/32` 调度配置和 `100G` guard 下的成功封口结果。必须同时满足：

- guard 端到端 wall time 严格小于 180 秒；
- 业务命令退出码为 0，无 OOM、swap、watchdog 或完整性失败；
- 候选边身份、六个股票日中位数、各类计数和日期中位数与优化前完全一致；
- 读取窗口仍为 `[09:30,09:35)`，3.11 秒整数纳秒边界、`seq_both`、空 event gate 和 10% 数量门不变；
- 新旧 benchmark 只做同日同配置观察性比较，不表述为因果 A/B。

120 秒截断样本、少量股票 canary 和单函数微基准都不构成通过。

## 2. 存储拓扑

`/home/wenjie/hdd-store` 是 `fuse.s3fs`，只承载已完成的持久对象和审计证据。以下高频状态必须位于经文件系统类型校验的本地 hot root：

- worker `scheduler_progress.jsonl` 及其锁文件；
- 每股票日候选 fragment、summary 和 completion marker；
- 日级归并、归档与 SHA-256 计算所需的临时文件。

hot root 默认位于 `/tmp/sirui-open5m-kernel-calibration/<run-token>`。检测到 `fuse*`、`s3fs`、`nfs*`、`cifs`、`smb3` 或 `sshfs` 时 fail closed。hot root 必须与持久 output/scratch 互不包含。

## 3. 日级提交

worker 继续使用现有精确候选流，但股票级文件只写本地 hot root。每个交易日完成后，父进程执行一次有界提交：

1. 校验预期股票全部具有完成身份；
2. 将全日 stock-day summary 合并为一个 Parquet；
3. 将全日候选 fragment 按原始文件字节归入一个无压缩 tar，保留每股票候选边与 Parquet metadata；
4. 对本地归档和 summary 计算 SHA-256，再各自执行一次顺序持久写入；
5. 最后发布小型日级 completion receipt，receipt 出现前的大文件不被认定为完成日。

日级 summary 同时保存 `input_identity`、fragment 字节 SHA-256、候选逻辑 fingerprint、行数、六个中位数和计数。最终冻结器只读每日一个 summary，不再遍历数百万个股票级小文件。

## 4. 可恢复性

进程中断但本地 hot root 仍存在时，沿用现有股票级 marker 续跑；主机重启导致未提交日 hot root 消失时，只重算该交易日。已发布日通过日级 receipt 安全跳过，不重算已完成历史。

日级 receipt 绑定 revision、config hash、日期、source-universe identity、summary/archive 路径、字节数和 SHA-256。完成日只依赖不可变持久对象；未发布的中间对象不参与结果归约。

## 5. 验证与性能反馈环

本地先用合成股票日证明：

- hot root 解析、隔离和远程文件系统拒绝；
- legacy 股票级产物与日级 summary/archive 重建出的候选边、统计和身份完全一致；
- 中断前无 receipt 不会伪装完成，receipt 身份漂移立即失败；
- 最终冻结结果与旧 layout 完全一致。

服务器反馈环固定为同一基准日完整总体。每次优化必须新建独立 output/scratch root、保留上一轮结果，生成观察性 comparison JSON。若 wall time 不小于 180 秒，只根据新 profile 继续优化端到端最大阶段。
