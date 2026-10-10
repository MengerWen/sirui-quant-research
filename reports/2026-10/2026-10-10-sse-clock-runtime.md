# 2026-10-10 沪市每日时钟入口与验收状态

当前合同与验收见 [秒边界序号映射复验](2026-10-10-sse-sequence-map-reacceptance.md)：代码已采用原生序号边界 E 映射、默认 sequence，并拒绝 messages 和旧身份。全窗口及长间隔通过，部分跨度档仍超 2%；正式配置未封存，R9 未启动。下文旧时钟运行数值只描述当时测量，原生相邻视图不再用于验收，单对分位数不作为验收标准。

自动时钟入口及其工程测试已经接入；**科学口径尚未通过真实事件距离验收**。2026-10-10 用户决定正式目标单位为 sequence，因为适配器缩放的是原生序号差。沪市完整序号曲线与深市每通道开盘前最活跃 3 只为待封存规则。

本次真实核对中，归并时间戳后的 sequence 比值中位数约 0.98–0.99，但开盘头 10 秒的积分加权比值仅为 0.71–0.90；原生相邻事件视图还受同时间戳零积分影响。按用户规定的停止条件，没有修改 `messages` 运行默认值、缓存规则版本或正式股票池入口，没有重新运行 sequence clock-only。消息条数配置不能作为序号差适配器的已接受正式时钟；新的 sequence 配置和哈希未生成。完整统计见 [事件距离与报价核对](2026-10-10-sse-sequence-distance-audit.md)。

以下工程测试和 messages clock-only 数值均是已保存执行证据，不等于通过 sequence 科学验收。真实沪市评分因缺独立结构参数，未启动。

## 接入与成本

`run_open5m_raw_bank.py --exchange XSHG --date YYYY-MM-DD` 先检查独立 XSHG 结构参数和核参数。通过后，以完整沪市正式字段读取一次输入，截断 09:35，生成时钟，再将完整输入及原始查询回执交给正式 scheduler。第一只股票处理之前配置已写入输出，正式面板指纹包含实际时钟。scheduler 从本次自有本地暂存读取三表，不再重复读取沪市大表；临时目录随退出清理。正式评分还要求接受的 XSHG L1 股票池及报价校验。

现有代码默认目标仍为沪市三表每秒消息条数，尚未切换，不能作为正式口径。用户确定的正式目标为沪市序号流速；深市参考为每通道当日 09:30 前消息最多的 3 只股票，以代码升序处理同量。参考流速使用三表序号曲线，不把选中股票的消息条数当作整个深市通道条数。段宽默认 1 秒。口径差与真实验收状态见 [真实时钟验收](2026-10-10-sse-clock-estimate-validation.md)。

2026-06-30 自动阶段的深市额外成本：开盘前排名保留 **2,833,434 行**，参考 15 只保留 **2,707,064 行**；含未选中股票及超预算重读实际返回 **24,668,279 行**、传输 **1,076,865,635 字节**、**54 条 SQL**。查询 drain 合计 10.22 秒，排名/参考与观测持久化阶段 14.68 秒。后续同类日可按约 540 万保留行、2,470 万返回行、1.00 GiB 传输、15 秒本地阶段作此次样本外推，不能当作跨日速度保证。沪市已由评分本来需要的完整输入提供，不需要额外完整表读取。

## 现有输出与缓存身份（sequence 身份升级未实施）

配置位于 `<output-root>/sse-clock/<date>/clock.json`，配套为 `clock.identity.json`、`stage.json`、`reference.parquet`、`target.parquet`、`target-message-rates.json`。逐股票观测留在公司服务器；入库配置、哈希、汇总和测试证据。

已有 messages 身份包含：日期、股票池规则、分段宽度、目标计数口径、代码完整 SHA、排他截止时间、输入字段契约、两市时钟消费的四字段归并观测哈希、完整沪市消息流速哈希及配置文件哈希。`--resume` 验证配置和缓存输入；身份不一致拒绝复用。评分续跑还核对新读取的沪市输入，只生成时钟的续跑无需发 SQL。不存在兼容身份时，不能只因文件存在而复用。

`--clock-only --exchange XSHG --date YYYY-MM-DD` 只生成时钟，不进入结构绑定、评分或标签路径。此模式允许从沪市 A 股代码区间发现观测范围，正式评分仍要求已经接受的股票池。仅单日使用此模式，不扩大至全历史。

## 已有工程检查与真实运行记录

合成测试覆盖自动生成、读缓存时不再调用 reader、日期/规则/宽度/版本/输入/文件哈希不一致拒绝、09:30 排名截断、09:35 因果截断、消息计数不含序号空缺、完整三表暂存及查询回执传递，以及 clock-only 在结构参数预检前独立执行。Linux 同时覆盖加速前态、原生沪市重建、完整旧库和 forkserver 回归。

Windows 使用 `scripts/run_windows_pytest.py`，控制台隔离成功；本任务的独立依赖目录提供 Numba，不修改全局环境。日志 [windows-tests.log](2026-10-10-sse-clock-runtime-evidence/windows-tests.log)，208 passed、1 skipped、pytest 20.85 秒。Linux 使用正式 Python 3.14 运行环境，日志 [linux-tests.log](2026-10-10-sse-clock-runtime-evidence/linux-tests.log)，209 passed、pytest 6.40 秒；guard 8.37 秒，内存峰值 0.503 GiB。

消息归桶使用整数纳秒边界，0.1 秒配置覆盖 0.299999999、0.300000000、0.700000000、09:34:59.999999999 与排除 09:35。最终 Windows 日志 [final-windows-tests.log](2026-10-10-sse-clock-runtime-evidence/final-windows-tests.log) 为 209 passed、1 skipped，pytest 21.23 秒、隔离 runner 24.188 秒；wenjie 快进至上述版本后，[final-linux-tests.log](2026-10-10-sse-clock-runtime-evidence/final-linux-tests.log) 为 210 passed，pytest 10.24 秒、scope 12.613 秒、峰值 0.493 GiB。完整命令、版本、资源在 [final-linux-guard.json](2026-10-10-sse-clock-runtime-evidence/final-linux-guard.json)，同步回执在 [final-test-sync.json](2026-10-10-sse-clock-runtime-evidence/final-test-sync.json)。

真实运行目录 `/home/wenjie/hdd-store/outputs/sirui/sse-clock-runtime-20261010/`。沪市 clock-only 实际 guard **69.529 秒、内存峰值 2.299 GiB**，无 swap/OOM；[clock-only-guard.json](2026-10-10-sse-clock-runtime-evidence/clock-only-guard.json) 包含完整参数、SHA、资源和退出码。沪市消息条数与参照 1,800 格完全相同，参考股票与任务 1 清单完全相同；配置 SHA256 `b20def564589f9d16e0efb2bb05aae22f7fd73b288ea0b2edf13c82af4ff2dec`。

实际同身份续跑成功，guard **11.149 秒、内存峰值 1.790 GiB**，仅读取缓存并计算哈希，配置未改写。无 SQL 路径由合成 reader 调用计数和实际执行代码/回执核对；[resume-guard.json](2026-10-10-sse-clock-runtime-evidence/resume-guard.json) 保存该次命令与资源证据。

`--preflight-only --exchange XSHG --diagnostic-stock 600000` 在 `validate_sse_runtime → resolve_stock_structural_scales → resolve_stock_metadata` 抛出 `SSEStructuralCalibrationRequired`；[preflight.log](2026-10-10-sse-clock-runtime-evidence/preflight.log)。guard 1.180 秒、退出码 1，确认未创建评分输出目录，也没有时钟取数或评分。没有使用深市参数填补 XSHG。

## 启动沪市结构标定前仍缺

通过事件距离验收的 sequence 时钟与缓存身份；接受的 XSHG L1 股票池、报价最小单位校验及其范围；独立沪市 stock_metadata 与九组结构参数的样本/分组/质量证据；独立 XSHG 核标定；冻结日期、窗口、此次时钟契约、输入与代码哈希；以及单独的结构标定运行授权。九组为 f16_priority_scales、f31_bottleneck_threshold、f40_matching_gates、lambda40、lambda42、f85_depth_scale、lambda_RV、z12_depth_scales、p03_depletion_scale。

沪市结构标定、核标定、真实评分与全历史均未启动。仅 wenjie 完成上述运行；wangly 未访问、未同步。
