# 取消相位因子实施审查

## 结论

24 个取消相位因子的 Fourier 数学核没有发现公式错误。独立事件对参照实现与批量实现一致，目标测试 117 项全部通过；Windows 跨盘临时目录回归 4 项通过。

当前 phase overlay 继承 count-proxy v3，而 v3 的 Scheme-B 校准仍标记为 `research_canary` 和 `unapproved_default: true`。因此 520 列只能作为显式研究 canary 使用，不能进入 Q2、full-history 评价或正式结果发布。生产身份需要人工决定。

## Claude 意见核对

| # | 意见的普通中文解释 | 核对结果 | 处理 |
|---|---|---|---|
| 1 | 服务器给评价脚本传了 `--registry`，但脚本不认识这个参数，所以任务会在评价开始前直接退出。 | 正确。命令行可稳定复现 exit 2；函数虽有 `registry_path`，argparse 和 `main()` 没接上。 | 增加必填 `--registry`，由 `main()` 传给 `run_evaluation()`；回归测试实际调用 CLI 入口并核对转发值。 |
| 2 | 相位任务借用了 v3，顺带把未获批准的 Scheme-B 和 f134 带进了正式面板，实际改动范围超过“只加相位因子”。 | 正确。v2 为 490+5，v3 为 491+5；phase overlay 因此是 515+5=520，而不是只在 v2 上加 24 列得到 514+5=519。 | 保留研究 overlay，移除 Notebook、评价器和结果构建器中的隐式 registry 默认值；正式运行入口、评价器和发布器拒绝未批准 registry。只有显式一日、无标签 canary 可放行。 |
| 3 | 事件抽取虽然最后用了 NumPy，中间仍逐行把时间戳转成 Python `Timestamp`，大股票日会有不必要的对象和循环成本。 | 正确。 | 改用 pandas datetime array 的 `asi8` 和 NumPy 唯一日期检查，不再逐行构造时间对象。 |
| 4 | canonical cancel 的 `NaT` 会被悄悄过滤；而年龄带外的 off-grid lag 会先被年龄过滤掉，也不会报错。 | 正确。两种输入都会掩盖上游数据违约。 | canonical `NaT` 明确报错；所有已匹配 lag 先核对 10ms 网格，再应用 `[1s,10s)` 年龄带。 |
| 5 | full-history 只要找到一些日期就会继续，少跑若干交易日也可能发布“成功”。 | 正确。准备阶段已经有完整 `INTERVAL_CONTRACT.json`，消费端没有使用。 | 评价器和结果构建器都必须读取区间契约，并逐日精确比较交易日清单、首尾日期和数量；最终结果还核对评价日数与面板日数。 |
| 6 | telemetry 写的是“只要配置了 phase 就记 1”，不是代码实际执行次数。 | 正确。 | telemetry 改读 stock-day workspace 的真实 cache miss 计数。 |
| 7 | 原“单周期 burst”测试只有一个周期，最多证明分母退化为 NaN，不能证明有其他周期背景时不会伪造跨周期证据。 | 正确。 | 测试加入均匀多周期背景，检查单周期集中只抬高总体能量，不制造跨周期相干。 |
| 8 | 合成测试没有覆盖等权 K 峰、逐周期随机旋转、固定总事件量下峰数增加。 | 正确。 | 增加 K=1/2/3/5/7 跨周期参照、200 组随机整周期旋转、固定 60 条事件且 K=1…10 的能量稀释测试。 |
| 9 | 下游 ML 仍写死 490+5=495，直接给它 520 列会失败。 | 事实正确，但不是本任务中的可直接修复缺陷。 | 现有 ML v2 合同同时冻结 registry hash、127 个入选特征和日期身份，改数字会破坏旧研究合同。是否让相位因子进入 ML，需要新建并批准 ML 合同。 |
| 10 | launcher 中的服务器路径、30 秒 watchdog 和 Notebook 输出目录可能与旧计划不一致。 | 这三点不构成实现错误。 | `SERVER_REPO` 与 `CONTEXT.md` 一致；30 秒是已有 watchdog 检查间隔；新 Notebook 目录用于避免覆盖旧版结果。未修改。 |
| 11 | 实施计划和方法报告仍有未提交内容，远端 revision 不能完整说明实现依据。 | 正确。 | 相位实施计划、方法报告和本审查报告列入本次交付；不包含 A-clean、CONTEXT 或旧因子报告等无关修改。 |

## 额外发现和修复

- registry 的跨盘测试使用 `os.path.relpath(D盘, C盘)`，Windows 会直接抛错。测试改为把完整相对继承链复制到临时目录；生产 loader 继续拒绝绝对 `base_registry`。
- phase 事件表自行计算的全订单分母此前没有与正式 aggregation 分母交叉核对。现在两者不一致时立即失败，并由事件表的已核对值进入 cph04。
- 最终结果此前只核对评价的 factor count，没有核对 `registry_hash` 和评价日数。现已补齐。
- evaluator、result builder 和 Notebook CLI 以前隐式选择未批准 phase overlay。现在 registry 必须显式传入。

## 验证

- 9 个目标测试文件：`117 passed in 85.24s`。
- Windows 跨盘 registry 回归：`4 passed in 6.57s`。
- 面板、结果构建和正式入口补充回归：`33 passed in 54.52s`。
- `compileall`、两个服务器 shell 脚本的 `bash -n`、`git diff --check`、评价器 `--help`：通过。
- 全包 pytest 在 56% 时被人工终止，终止前出现多个失败，没有最终统计。相关临时目录、pytest 缓存、日志和 Python 编译缓存已按要求删除，无法据此把失败归类为既有失败或本轮回归。不得把本次记录写成“全包通过”。

## 需要人工决定

1. 正式 registry 身份：
   - phase 直接继承 v2：519 列，只引入 24 个相位因子，范围最干净；
   - 正式批准 v3 Scheme-B：保留 520 列，同时接受 f54—f57 定义变化和 f134；
   - 新建联合版本：把 Scheme-B 与 phase 作为一个新的、明确批准的 520 列研究身份。
2. ML 是否接入相位列。需要新 registry hash、特征选择、日期和模型合同；不能修改旧 495 列合同冒充兼容。

在以上决定作出前，代码只允许显式的一日无标签 research canary，不运行真实历史数据、服务器任务或正式因子计算。
