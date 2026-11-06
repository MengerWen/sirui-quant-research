# 第 20 轮整合说明

A、B 和 C 已提交并推送。D、E 停在 wenjie 启动前。个人系统盘余量连续低于 1 GiB，`round18-a/` 的签收输入也未完成逐文件 SHA 核对。两道速度门均未运行，本轮没有新增签收列。 [4a 启动前核对](2026-11-06-batch4a-acceptance.md) [4c 启动前核对](2026-11-06-batch4c-acceptance.md)

| 工作项 | Git SHA | 交付 |
|---|---|---|
| A | `7aa7ee7549d8a665c474087bd1086f9d8bec238f` | 第 20 轮 PLAN、第 19 轮审核意见 |
| B | `5c22cdfd0cbd221c78cdf56402fd09fd506471ae` | 4a 9 个变体和 9 个共享市场列，两市各 9 个广播别名。4c 5 个变体，两市各 5 列。INSTABILITY 补充冻结 5 个原 ID，两市各 5 列 |
| C 方案 | `17653da8cdd38db2b6057183f82d8415f0cbdf42` | 函数级复用、运行和容量方案 |
| C 代码 | `7ee9e2f1a6429b833cc946a1279416044ca1c93b` | 生产入口、归约、验收与本机测试 |
| D | `90a889176f481d5e6080f77af1846553f3282d88` | 4a 启动前核对 |
| E | `e5fe17df3fe1e1b6d0fd48a2b046a7cb729591b9` | 4c 启动前核对 |

## INSTABILITY 版本关系

补充合同仅定义 I1–I4 下的五个同 ID、同列名变体。生产通过后应使用独立 RUN_ID，引用补充注册表，并从 81 个热身日开始按新规则重建历史分母和标准化。本轮只完成冻结与实现。模型线的现有签收输入仍是第 3a 批原面板 `fc-batch3a-20261105-r01/runs/full-r15-r02/values/`，最终验收凭证在 `full-r15-r03`。没有新的 INSTABILITY 数值供模型线使用。 [补充注册表](../../../PLAN/factor_preregister_candidates_batch3a_round19_v1.yaml) [第 3a 批原验收](2026-11-05-batch3a-acceptance-r3.md)

已从第 3a 批最终签收 JSON 回读内嵌的 R15 时钟图，重序列化 SHA-256 为 `38de3ac2d808c9f6dd09c57cef91168545f99a4fb1a006758203719aa1bddae5`。第 18 轮 B 传入的 `B-clock-map.json` 是旧版。GAP 入口区分可证实的陈旧盘口与允许窗口内无新帧，并将到达时钟无法证实的来源单列。实际缺失率、输入覆盖和各列验收仍待生产。 [第 3a 批时钟凭证](2026-11-05-batch3a-acceptance-r3.json)

## 本机验收与留存

Windows 隔离 runner 的最终一轮覆盖第 20 轮新测试、第 19 轮核对入口及第 3a 批回归，40 项通过，pytest 用时 21.50 秒，外层用时 22.88 秒，退出 0。Pandas 3.0.5 报告 19 条关于 `set_index(verify_integrity=…)` 的弃用提示。pytest 日志原 SHA-256 为 `b9f9e66f1b1be60ed2548631a91a55bccd6522f0f555768e072673371f212519`。本机验收边界是合成数据、签收元数据和恢复行为，服务器吞吐和全期正确性仍未验证。

本机测试目录 `D:/MG/_TaskRuntime/sirui/fc-round20-01a1aab8` 无运行引用，路径和链接检查通过。已移除 45 个文件，共 664,802 逻辑字节，复核目录已不存在。复跑入口和测试由 C 代码提交保留，未新增归档。服务器只有只读准入检查，未创建本轮热目录、运行检出和日量对象。

族目录当前共 64 族，computed 34、reviewed 18、in_model 8、idea 2、parked 1、rejected 1。本轮没有满足更新族文件和 OVERVIEW 的验收条件。

## 15:16 个人系统盘清理和接收凭证

用户于 2026-11-06 授权清理三个指定旧版 VS Code 远程服务端。wenjie 在删除前分别核对绝对路径、属主、文件系统、嵌套挂载、目录清单及进程引用（`exe`、`cwd`、`maps`、打开文件）。三个目标与个人主目录同在设备 2178，仍占 `lru.json` 末三位。逐项重查身份后，在本文件系统内删除并用 `quota -w` 核对。

| 路径 | 结果 | 删除前分配字节 | 实测配额释放字节 | 复核北京时间 |
|---|---|---:|---:|---|
| `/home/wenjie/.vscode-server/cli/servers/Stable-e646868227c3e3a9e3f24277c8c7220be42c0be7` | 已删，复查不存在 | 672,120,832 | 672,120,832 | 15:15:35 |
| `/home/wenjie/.vscode-server/cli/servers/Stable-2c33b50b16c472efe58357d1d2a8a5414bc23fbf` | 已删，复查不存在 | 672,108,544 | 672,108,544 | 15:15:40 |
| `/home/wenjie/.vscode-server/cli/servers/Stable-261c84cb1eddf11235f9e2c921425e9663fbe556` | 已删，复查不存在 | 672,104,448 | 672,104,448 | 15:15:44 |

个人系统盘的配额使用量从 9,052,988 降至 7,083,912 KiB，实际释放 **2,016,333,824 字节**，余 **2,986,074,112 字节**（2.781 GiB）。15:16:14 复核三个目标均不存在。当前版、回退版、`extensions/`、`data/` 和三个 `code-` 程序的设备、inode 与属主一致，`lru.json` SHA-256 仍为 `002d6ca7ad957016d0c5c08e936dcfc800971ef225950a5d02328a81b21e5a59`。

15:01:03 的目录检查发生在会话一传输结束之前。续跑核对已回读完成凭证 `/home/wenjie/hdd-store/scratch/sirui/factor-candidates/round18-a/batch1b-transfer-receipt-143-r04.json`，SHA-256 为 `df858debf8a06086fe4c089330154d20b1f621cc37356269a84db1d2c18da5db`。凭证的 143 项包含 114 份原样文件和 29 日投影。D、E 对原样文件按源路径和 SHA 匹配凭证并重核副本，文件名仅作定位线索。 [会话一签收说明](2026-11-06-round18-integration.md)
