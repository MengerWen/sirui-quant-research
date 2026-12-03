# wangly 计算任务复用 Prompt

```markdown
请在本地仓库修改、测试、commit、push，并通过 SSH 在 `wangly` 服务器部署已推送的精确 revision、执行真实数据任务。

固定路径：
- 本地仓库：[存储规约的 Q2 主仓](../agents/storage-lifecycle.md#local-storage)
- SSH：`sirui-server-wangly`
- 服务器 checkout：`/home/wangly/src/sirui-quant-research`
- Python 环境：`/home/wangly/hdd-store/.venvs/sirui`
- output root：`/home/wangly/hdd-store/outputs/sirui`
- scratch root：`/home/wangly/hdd-store/scratch/sirui`
- 正式结果入口：`/home/wangly/hdd-store/outputs/sirui/formal-results`
- 可同步结果根目录：`/home/wangly/hdd-store/outputs/sirui/published`

约束：
- 所有代码修改、commit、push 只在本地原仓库完成。
- 可以创建额外本地 worktree；如需创建，完成任务后合并进 `main` 并清除 worktree。
- 服务器 checkout 只用于 fetch/pull、环境校验和运行；不修改、不 commit、不 push。
- `wangly` 的 GitHub deploy key 只有读取权限；不得改成可写，也不得把堡垒机密钥、密码或其他账户凭据复制到服务器。
- 不自动 reset、clean、stash 或删除已有修改。
- `formal-results` 只放易读符号链接，不直接写计算结果。
- 需要稍后汇入 `wenjie` 的最终结果，放在 `published/<PROJECT>/<RUN_ID>` 下；运行结束并封存后不再修改。
- `wangly` 没有 `wenjie` 的历史源码归档；不要假设、复制或使用 `/home/wenjie/...` 路径。

执行前：
1. 记录本地 HEAD、branch、`git status --short`；保留已有无关修改。
2. 本地修改完成后 commit、push，并记录精确 `EXPECTED_REVISION`。
3. 服务器先检查：
   ```bash
   cd /home/wangly/src/sirui-quant-research
   git ls-remote --exit-code origin refs/heads/main
   git status --short
   ```
4. GitHub 认证失败或服务器 checkout 不 clean 时立即停止；不要用 scp、bundle、reset 或手工复制代码绕过。
5. 部署：
   ```bash
   git fetch --prune origin
   git switch main
   git pull --ff-only origin main
   test "$(git rev-parse HEAD)" = "<EXPECTED_REVISION>"
   test -z "$(git status --porcelain=v1)"
   ```
6. 加载并核对环境：
   ```bash
   source scripts/server-env.sh
   test "$SIRUI_VENV" = "/home/wangly/hdd-store/.venvs/sirui"
   test "$SIRUI_OUTPUT_ROOT" = "/home/wangly/hdd-store/outputs/sirui"
   test "$SIRUI_SCRATCH_ROOT" = "/home/wangly/hdd-store/scratch/sirui"
   test "$(python -c 'import platform; print(platform.python_version())')" = "3.14.4"
   python -m pip check
   timeout 15s mysql --login-path="$SIRUI_DB_LOGIN_PATH" \
     --batch --skip-column-names -e 'SELECT 1'
   ```
   如果 Python 环境审计或依赖缺失，先在 clean、exact-revision checkout 上运行 `bash scripts/install-server-environment.sh`；该脚本必须只使用清华镜像 `https://pypi.tuna.tsinghua.edu.cn/simple`。安装后重新核对，不允许任务脚本临时 `pip install`。如果只读数据库探针失败，停止真实数据任务并报告 login-path 错误；不得复制其他服务器的 `.mylogin.cnf` 或猜测密码。
7. 检查是否已有重任务：
   ```bash
   pgrep -af 'run_guarded.py|run_formal_panel|<TASK_PATTERN>' || true
   ```

注意：包含 Bash `$变量`、`$!`、`$(...)` 的多行远程命令，不要放在 PowerShell 双引号中。使用：

```powershell
$remoteScript = @'
set -euo pipefail
cd /home/wangly/src/sirui-quant-research
source scripts/server-env.sh
<COMMAND>
'@
$remoteScript | ssh sirui-server-wangly bash -s
```

如果遇到失败，但之前结果中有按同一业务合同生成、且能由证据验证的部分，可以复用；不得把不完整结果冒充成功结果。

重任务必须使用：

```bash
python scripts/run_guarded.py \
  --name "<RUN_ID>" \
  --memory-max 100G \
  --manifest-out "<RUN_ROOT>/guard_manifest.json" \
  --log "<RUN_ROOT>/formal.log" \
  --lock-name heavy_task \
  --watchdog-timeout "<TIMEOUT>" \
  --watchdog-check-interval 30 \
  --watchdog-path "<PROGRESS_PATH>" \
  --watchdog-cpu-progress \
  -- <BUSINESS_COMMAND>
```

`100G` 保持不变：该账户的运行合同以 `memory.high=120 GiB` 为基线，guard 至少预留 20 GiB。若 guard 的实际 cgroup 预检不满足该合同，立即停止，不要自行提高资源值。

launcher 保存到 `<RUN_ROOT>/launcher.sh`，不要只放 `/tmp`。使用 nohup：

```bash
nohup bash "<RUN_ROOT>/launcher.sh" \
  > "<RUN_ROOT>/launcher.log" 2>&1 < /dev/null &
printf '%s\n' "$!" > "<RUN_ROOT>/launcher.pid"
```

立即返回 PID、RUN_ROOT、output、scratch、launcher/formal log、guard manifest、result JSON 和运行 revision。

运行中每 30–50 秒用短 SSH 检查 PID、子进程、CPU/RSS、formal log、guard 和真实进度路径。日志短暂无新增不等于失败；只有 watchdog、OOM、非零退出或长期完全无进展才判失败。

完成后按本任务实际合同检查 result JSON、guard exit code、OOM、资源峰值、输出文件、scratch orphan 和业务正确性。多模式任务必须使用相同 revision/日期/universe/资源配置，分别运行并保存 comparison JSON；观察性比较不得写成因果 A/B。

证据哈希保存成文件：

```bash
EVIDENCE_FILES=(
  "<RUN_ROOT>/launcher.sh"
  "<RUN_ROOT>/guard_manifest.json"
  "<RESULT_JSON>"
  # 多模式任务再加入 <COMPARISON_JSON>
  # 确实存在时再加入 evidence.tar.gz
)

mkdir -p "<RUN_ROOT>/evidence"
for f in "${EVIDENCE_FILES[@]}"; do test -f "$f"; done
sha256sum "${EVIDENCE_FILES[@]}" > "<RUN_ROOT>/evidence/SHA256SUMS"
sha256sum --check "<RUN_ROOT>/evidence/SHA256SUMS"
```

SHA-256 只证明文件未被改动，不替代业务正确性验证。不要无条件写死某个历史 evidence tar 文件名。

如果结果需要稍后同步给 `wenjie`，最终 RUN_ROOT 必须位于 `/home/wangly/hdd-store/outputs/sirui/published/<PROJECT>/<RUN_ID>`；本任务只完成计算与业务验收，不自动执行跨账户同步，除非我明确要求。

最后检查：
- launcher 和重任务均已退出；
- 服务器 checkout clean 且仍为业务 revision；
- 本地任务改动已 commit/push；
- 本地原有无关修改保持不变；
- 不删除 output、scratch 比较结果、launcher、guard、result JSON 或 SHA256SUMS。

汇报必须区分：
1. 业务运行 revision；
2. 当前 `wangly` 服务器 HEAD；
3. 当前本地 HEAD；
4. 正确性证据；
5. 实测性能；
6. 未执行或证据不足项；
7. 机械外推；
8. 未经人工批准的默认值；
9. 所有结果和证据路径；
10. 结果是否已封存、是否仍待同步到 `wenjie`。
```
