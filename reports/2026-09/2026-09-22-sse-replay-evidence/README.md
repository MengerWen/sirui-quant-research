# 2026-09-22 沪市回放研究证据

- 服务器仓库：`/home/wenjie/src/sirui-quant-research`。
- 审计 revision：`0cedf22d5d531d6ac3e88e87966d6afae1429c0b`。源码读取前和报告交付前均检查工作区干净。
- `database_schema.tsv`：只读 `information_schema.columns` 查询结果；没有交易原始行。
- `audited_file_hashes.json`：九个核心文件的 SHA-256。对应本地文件没有未提交差异，本地和服务器 HEAD 一致。
- `probe_source_contract.py`：通过现有 `snapshot.QueryPlan`、`iter_table_by_code` 读取限定股票日、`data_time < 09:35:00` 的当日事件，含盘前上下文；只输出聚合质量诊断。
- `source_contract_summary.jsonl`：四个股票日的诊断和进程内用时。用时只是小查询的诊断值，不是因子性能测试。

- `probe_logical_orders.py`：逻辑订单研究参考实现，读取公司逐笔三表与库存原始快照；包含深市遮蔽对照和合成检查，直接调用现有cancel-phase与depth-match数学核。
- `logical_order_factor_probe.jsonl`：9个股票日的构造诊断、快照对账、1,475笔遮蔽订单对照、432个撤单相位值及216个深度匹配值；没有原始逐笔行。
- `logical_order_artifact_hashes.json`：参考脚本及最终运行输出的SHA-256。
- `probe_exact_book.py`、`exact_book_probe.jsonl`、`exact_book_summary.json`：真实盘口的被动价位、FIFO、全簿总量及快照事件切点验证。900幅快照的成交笔数/量/额、十档和买卖总量同时匹配；869幅唯一事件切点。原始时间标签下并非全部一致。
- `probe_factor_identifiability.py`、`factor_identifiability.json`：调用现有depth-match评分器，验证相同可见成交/盘口、不同原限价可产生不同dm03/dm04。全部输入为明确的合成数据。
- `exact_reconstruction_artifact_hashes.json`：精确重建验证脚本、输出与汇总的SHA-256。

执行使用服务器现有 `/home/wenjie/hdd-store/.venvs/sirui/bin/python`，设置 `OMP_NUM_THREADS=1`、`OPENBLAS_NUM_THREADS=1`，脚本经SSH标准输入执行。逻辑订单研究运行还设置 `PYTHONDONTWRITEBYTECODE=1`、`NUMBA_DISABLE_JIT=1`。没有安装依赖或修改服务器生产源码，没有启动正式因子生产或定标；研究脚本调用了两套独立因子的数学核。原始行情只驻留内存。

逻辑订单实验的解释见[构造方案](../2026-09-22-sse-logical-order-construction.md)。900幅快照在累计成交量相同且时间容差±3秒内均有十档匹配，但只有370幅匹配不晚于快照标签；快照只用于对账，不能据此声称逐笔切点已获独立验证。共享核输出采用有效订单属性，尚未完成与正式panel全部语义逐项对齐。

保持原因子逻辑的接入要求见[精确重建与等价验收](../2026-09-22-sse-exact-reconstruction-contract.md)。有效属性实验不能替代该验收。精确盘口验证使用更强的快照字段约束，并分别统计唯一切点、唯一全深度和唯一逐单状态。

缺失引用仅指截止前不存在对应 A。`trade_before_order` 以序号判断，指对应 A 在查询内存在但晚于该成交；它不证明 A 的时间就是原始申报时刻。按侧统计的引用条数不是订单数量。质量结果只覆盖这些样本，不能证明全历史或全市场无异常。
