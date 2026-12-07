# 开发前复用评核

- `lv2_snapshot_workspace/native/research_cli/ArrowCpp.cmake`：直接 include，链接 Arrow/Compute/Parquet C++，无 Python 查找；复用 `arrow_io.hpp::read_parquet, take, check, column_as, table, write_parquet`（已检查列投影、读回验证和 NULL 保留）。Arrow IPC 新增独立读取，复用相同 Table 入口；日期分区白名单与精确 schema 由 eval_core 独立检查。
- `research_cli/cli.hpp::trading_day`：复用严格公历日期解析，交易日历必须由调用方显式给出（含首个评估日前一交易日），不推断自然日。
- `因子/factor_lab/src/factor_lab/evaluate.py::_safe_corr/_cross_section_ic/_ir`：参考有限值配对和样本标准差，独立 C++ 实现，不复用 Python 或旧 09:35 代码。Pearson IC 非 rank IC；未定义统计不作为有效观测。
- `third_party/nlohmann-json/json.hpp`：直接复用已版本化 JSON 库。
- 旧遗产的口径缺陷以 data-contracts.md 为准；无旧模块链接或修改。IntentStream、排队、库存与多轮撮合不在本次范围。
- 合成夹具不拉取 Doris/米筐数据，trial_count=0。输入按交易日分区、按 (时间,证券) 排序，join 为有序查找；单次评估成本 O(N log N + N K²)，K 为风险风格维数+行业数，截断门逐时点重跑（仅用于有界验证夹具或显式运行 CI；不是正式大规模生产耗时承诺）。容量网格复用已计算的权重与兑现收益。串行归约以确保 bit-exact；构建/读表最多 4 线程，正式大负载须按 16 核/100G 预算先测端到端，不以合成夹具推断全年吞吐。
- 生命周期：本地 D:/DevCache/tmp/sirui/p1-d-eval-core、服务器 /tmp/<user>-p1-d 为 U0 可再生热区；仅 git 源码及 E:/MG/_TaskRuntime/sirui/active/p1-d-eval-core-20261207 保留小型合成 JSON 和验收回执；不落真实证券数据、不写控制面。
