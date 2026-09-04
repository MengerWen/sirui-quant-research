# wangly 到 wenjie 结果传输验收

日期：2026-09-04

结论：**通过**。`wangly` 已完成的结果可以通过一次性内网 HTTPS 端点快速汇入 `wenjie`；源端和目标端分别执行全量 SHA-256 闭环校验，只有文件、目录、字节数、内容和来源信息全部一致时，`wenjie` 才生成 `_IMPORT_VERIFIED`。

## 最终架构

1. `wangly` 将一次已完成、不再修改的运行放在 `/home/wangly/hdd-store/outputs/sirui/published/<project>/<run-id>`。
2. `result_transfer_contract.py publish` 生成 `TRANSFER_MANIFEST.json`，记录全部普通文件的相对路径、字节数和 SHA-256，以及全部目录；`_SUCCESS` 最后写入。
3. 本地 `transfer_wangly_result.py` 先要求 `wangly` 完整复核源目录，再启动一次性 HTTPS 端点。
4. `wenjie` 通过 `192.168.209.22` 内网直接下载 tar 流。本地只负责编排，不经过结果字节，也不落盘。
5. `wenjie` 重新扫描全部文件与目录，校验成功后写入 `_IMPORT_VERIFIED`。

## 真实 s3fs 验收

### 大文件

- 业务载荷：1 个 256 MiB 文件。
- 业务字节：268,435,456。
- tar 流字节：268,441,600。
- 源端出流：2.515 秒，101.779 MiB/s。
- `wenjie` 下载并写入 s3fs：5.532 秒，**46.279 MiB/s**。
- 完整本地命令耗时：17.3 秒，包含两端全量 SHA-256、两个堡垒机会话的固定延迟和 TLS 准备。
- 源端和目标端清单哈希均为 `ae767d6caa3d9502585a8ad8ab2c91312da22df9e4d9eed72602bc498db2f318`。
- 重复执行耗时 3.05 秒，返回 `already_verified`，没有重复传输数据。

按 46.279 MiB/s 机械外推，100 GiB 约需 36.9 分钟。这不是对任意时段、任意文件布局的性能承诺。

### 小文件

- canary 包含 1,002 个文件，覆盖嵌套目录、空目录、空文件和 Unicode/空格文件名；全部通过清单与哈希校验。
- 业务内容只有 16,014 字节，tar 流因元数据增至 1,157,120 字节，写入 `wenjie` s3fs 用时 83.54 秒。
- 结论：小文件数量是性能风险。长期结果应使用适量 Parquet 分片或先打包，不应持久化数万个零碎文件。

## 完整性与安全负向验收

- 目标文件被改写后，校验以 `SHA-256 mismatch` 失败，且 `_IMPORT_VERIFIED` 不存在。
- 缺文件、多文件、内容改写和 Git revision 不符的自动测试全部失败关闭。
- Linux 真实目录中的符号链接和 FIFO 均被发布器拒绝，且不生成 `_SUCCESS`。
- 没有 bearer token 的真实内网 HTTPS 请求返回 401；合法请求使用临时证书 SPKI pin 成功完成，端点随后退出。
- 公司堡垒机不允许服务器内嵌套 SSH 或修改 `authorized_keys`，因此实现不在服务器间共享密码、堡垒机私钥或 GitHub 密钥。

## 日常使用

在 `wangly` 计算完成后封存运行目录：

```bash
python3 /home/wangly/lib/sirui-result-transfer/current/scripts/result_transfer_contract.py publish \
  --run-root /home/wangly/hdd-store/outputs/sirui/published/<project>/<run-id> \
  --producer wangly \
  --producer-host dataserver-2 \
  --git-revision <business-git-revision>
```

在本地权威仓库中触发传输：

```powershell
python scripts/transfer_wangly_result.py <project>/<run-id> <business-git-revision>
```

通过后的结果位于：

```text
/home/wenjie/hdd-store/outputs/sirui/imported/wangly/<project>/<run-id>
```

只有存在 `_IMPORT_VERIFIED` 的目录才可用于后续研究。若传输中断，默认命令会拒绝覆盖未验证目录；检查后可显式加 `--restart-partial`，它只会删除该精确的导入目录并重传。大体积运行应先拆成不可变分片，以分片为重试单位。
