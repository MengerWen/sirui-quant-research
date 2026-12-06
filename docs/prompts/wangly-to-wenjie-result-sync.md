# wangly 结果汇入 wenjie 复用 Prompt

```markdown
请把 `wangly` 已完成的一个计算结果目录，按仓库既有的验证传输合同单向同步到 `wenjie`。必须做到传得快、文件传全、内容正确；本地电脑只负责协调，不中继结果字节。

我会提供：
- `RELATIVE_RUN=<PROJECT>/<RUN_ID>`
- `BUSINESS_REVISION=<产生该结果的完整 Git commit SHA>`

固定位置：
- 本地仓库：[存储规约的 Q2 主仓](../agents/storage-lifecycle.md#local-storage)
- `wangly` SSH：`sirui-server-wangly`
- 来源根：`/home/wangly/hdd-store/outputs/sirui/published`
- `wenjie` SSH：`sirui-server-wenjie`
- 目标根：`/home/wenjie/hdd-store/outputs/sirui/imported/wangly`
- 本地协调器：`scripts/transfer_wangly_result.py`

边界：
- 此流程仅适用于已批准的公司服务器内网直传；本机只协调。受控数据（含证券维度、原始行情/因子、逐股预测/持仓或缓存）出机回传本机或外部目的地须独立审批并服从出口监控，不以本流程绕开（无证券维度的组合级标量汇总与工程验收回执见根目录 AGENT.md 分级条款）。
- 只同步已完成、已停止写入的结果，不同步正在运行的中间状态。
- 不建立服务器间 SSH，不复制堡垒机密钥、GitHub deploy key、密码、数据库配置或其他凭据。
- 不经 GitHub 传计算结果；GitHub 只用于代码和 revision 身份。
- 不修改、commit 或 push 服务器 checkout。
- 不自动删除任何已验证结果。目标存在未验证残片时，先查明情况；只有确认它属于本次同一 `RELATIVE_RUN` 后，才可显式使用 `--restart-partial` 替换这个精确目标目录。
- 来源目录不得含符号链接、FIFO、socket、设备文件，封存后不得再修改。
- 大量小文件会被 s3fs 元数据操作拖慢；如果业务允许，先在来源 RUN_ROOT 内整理成较少的 Parquet 分片或普通 tar 工件，并把索引/说明一并纳入发布。不得为了加速而漏文件或降低校验范围。

执行：
1. 本地记录 HEAD、branch、`git status --short`，保留已有修改。确认本地已包含 `scripts/result_transfer_contract.py`、`scripts/transfer_wangly_result.py`，且两个 SSH 别名都能以 BatchMode 登录。
2. 在 `wangly` 检查任务已退出，确认来源精确为：
   `/home/wangly/hdd-store/outputs/sirui/published/$RELATIVE_RUN`
   并核对 result JSON、guard manifest、业务正确性证据和 `BUSINESS_REVISION`。如果目录仍在写入或 revision 不可证明，停止。
3. 若来源还没有 `_SUCCESS`，在 `wangly` 的 clean checkout 中封存：
   ```bash
   cd /home/wangly/src/sirui-quant-research
   source scripts/server-env.sh
   python scripts/result_transfer_contract.py publish \
     --run-root "/home/wangly/hdd-store/outputs/sirui/published/$RELATIVE_RUN" \
     --producer wangly \
     --producer-host dataserver-2 \
     --git-revision "$BUSINESS_REVISION" \
     --run-id "<RUN_ID>"
   ```
   `RUN_ID` 必须等于 `RELATIVE_RUN` 的最后一段。若已有 `_SUCCESS`，不要重发 publish；执行 verify 并确认 producer、host、revision、run-id 全部匹配。
4. 在本地原仓库运行：
   ```powershell
   python scripts/transfer_wangly_result.py "$env:RELATIVE_RUN" "$env:BUSINESS_REVISION"
   ```
   协调器应让 `wenjie` 经两台服务器的内网连接直接拉取单条 tar 流，校验证书 SPKI 和一次性 token；token 只通过 stdin 送给服务端及 curl 配置，不进入 argv 或日志。两端已部署的发送端脚本和本地协调器必须同一协议版本；不兼容即停止，不回退到明文 argv 或未经审批的本机中转。
5. 传输成功必须同时满足：
   - 来源发布合同重新全量验证通过；
   - 目标普通文件集合、目录集合、逐文件字节数和逐文件 SHA-256 与来源 manifest 完全一致；
   - producer=`wangly`、producer-host=`dataserver-2`、git revision=`BUSINESS_REVISION`、run-id 均匹配；
   - 目标最后生成 `_IMPORT_VERIFIED`；
   - 协调器状态为 `transferred_and_verified` 或经重新验证后的 `already_verified`。
6. 如果失败，保留日志并失败关闭。没有 `_IMPORT_VERIFIED` 就不得宣称同步成功。网络中断不支持按字节续传；检查精确残片后，用：
   ```powershell
   python scripts/transfer_wangly_result.py --restart-partial "$env:RELATIVE_RUN" "$env:BUSINESS_REVISION"
   ```
   只允许替换该精确的未验证目标目录。
7. 成功后再次在 `wenjie` 对目标执行只读 verify，不改来源、不删两端结果。除非我明确要求，不更新 `formal-results` 符号链接。

最终汇报：
- `RELATIVE_RUN` 和 `BUSINESS_REVISION`；
- 来源与目标绝对路径；
- 状态是新传输还是已存在且重新验证通过；
- 文件数、目录数、payload bytes、manifest SHA-256；
- 来源与目标全量验证结果及 `_IMPORT_VERIFIED` 路径；
- 内网 stream bytes、端到端秒数和实测 MiB/s；
- 是否发生重试、是否使用 `--restart-partial`；
- 未验证、未执行或需要人工决定的事项。
```
