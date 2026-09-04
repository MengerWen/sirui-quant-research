# wangly 计算结果单向汇入 wenjie

日期：2026-09-04

状态：已采用

## 决策

`wenjie` 是研究代码和持久结果的主入口，`wangly` 是独立计算资源。代码继续通过 GitHub 部署；`wangly` 的计算结果只在运行完成后，从内网单向汇入 `wenjie`。

每个可传输的运行目录必须先由 `scripts/result_transfer_contract.py publish` 封存：清单记录所有普通文件的相对路径、字节数和 SHA-256，并记录所有目录，以便检出空目录遗失。`_SUCCESS` 最后写入，表示源目录可供拉取。符号链接、设备、FIFO 和 socket 不得进入发布目录。

`wenjie` 使用 `scripts/pull_wangly_result.sh` 通过内网 `rsync` 拉取。传输支持 partial 文件和 append-verify 续传，不使用 `--delete`，不做双向合并。拉取后必须独立校验文件集合、目录集合、字节数和全量 SHA-256；全部一致时才最后写入 `_IMPORT_VERIFIED`。任何缺失、多出、内容变化或来源信息不符都失败关闭。

## 权限边界

`wenjie` 使用专用 Ed25519 密钥访问 `wangly`，不复用任何堡垒机密钥或密码。`wangly` 的 `authorized_keys` 将该密钥限制为仅来自 `192.168.209.21`，强制执行只读 `rrsync`，并关闭 shell、PTY 和端口转发。可读边界固定为 `/home/wangly/hdd-store/outputs/sirui/published`。主机密钥指纹在配置前从两台服务器独立取得并比对。

## 性能边界

传输阶段按大小和修改时间判断差异，不启用 `rsync --checksum`；完整性由发布和导入阶段各一次的 SHA-256 扫描保证。这避免在 s3fs 上因为重复校验而增加一轮完整读取。上游应尽量将依赖的计算阶段留在 `wangly` 连续执行，只汇入最终结果和必要证据。

## 不适用的情况

本方案不提供共享文件系统语义，不允许两端同时修改同一运行目录，也不用来同步正在计算的中间状态。数万个小文件的结果应先在计算程序中整理为 Parquet 分片或 tar 容器，否则 s3fs 元数据开销会主导总耗时。
