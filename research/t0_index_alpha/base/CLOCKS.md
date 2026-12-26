# 深市早盘快照与逐笔接收时钟

## 复用评核与证据边界

- 逐笔来源复用 `flow_gate.checkpoint/run_day` 的四日单板块摘要链与派生分片。先验日、页链和分片哈希，再验日期统计并读每股最大 E 和最大 R。最大值可能来自不同行，不能相减当作逐笔延迟。旧投影无同 R 聚集统计，故预先固定两板各一只（号段起点加一），只在 [09:34,09:35) 各查一次三表代码、E 和 R 交叉验证。样例不外推全板。
- 任务目录无快照日分片。exec 侧 `reader.hpp::read_snapshot` 与 `t0_stage0` 用到的原始盘口不在本机位的签收对象内。模型分数、窗口水位、旧均价及三秒合成簿都不能还原官方帧的 E/R 对。复用 `snapshot.external_snapshot.external_gateway` 无偏移规则分支、`QueryPlan.for_research` 与 `load_table_code_range`，不复用会选择异日 capture 或按批次平移的投影。快照仅取 code、source_event_time 和 source_receive_time。逐笔只取 code、data_time 和 received_time。二者均由公共网关按单日、半开事件时间窗和闭合代码区间取数，源字段不使用任何 SQL 转换。对照 `snapshot.io._reference_select_sql`、`bounded_page_io._read_one` 与 `page_processing.process_code_range_payload` 的真实解析测试。
- `lv2_snapshot_workspace/DATA_SUMMARY_for_smartmoney.md` 第 1–3 节给出旧样本本地接收、UTC 展示和 seq 排序限制。Doris DATETIME 裸值依 `snapshot.events._to_exchange_local_naive` 的北京口径解释。拒绝非预期时区标签，不手调偏移。按 `docs/agents/data-contracts.md`，历史 capture_received_utc_us 存在异日回填，不能认证采集端；原始接收、导入重放和拥堵须用同批次权威链路记录区分。聚集和延迟只测现象。
- 复用 `flow.LAG_MS`、`flow_gate.BOARDS`、`density_width` 与 `gate.publish`。四日逐日专用 guard，账户共享工位串行一条，80 代码起步，至多 512，四线程 Arrow，每次一页，100 万行和 64 MiB 硬预算。只保留单板块窄时间数组供向量化分位与同 R 归并，低频核验不新增逐笔循环。每板至多 200 万行，每日传输止损 512 MiB，不落原始行情。tmpfs 可用 255 GiB，已用任务区 867 MiB，新匿名回执预计小于 2 MiB，保留到主控验收。无新增付费接口。

## 复验

从独立工作树运行 `scripts/run_windows_pytest.py`，指定本目录的 test_flow.py 和 test_clocks.py。PYTHONPATH 包含仓根及 lv2_snapshot_workspace/src。网关测试只用合成行。

激活 wangly 项目环境，在专用干净检出内运行 `bash research/t0_index_alpha/base/clock_day.sh YYYY-MM-DD FULL_SHA ATTEMPT`。租约内逐日调用，日期仅限 2024-09-25、26、27、30，ATTEMPT 为不重复的小写字母数字编号。原日回执锁在 `clocks.PINS`，聚合结果位于 `/tmp/wangly-t0ia-base/clocks-<12位SHA>/<日期>/audit.json`。同版按板块断点续跑，已有板块只回读。guard 为同根的 clocks-日期-编号.guard.json。

- snapshot.all 取 [09:30,09:35:05)，opening 取 [09:30,09:35)，迟到指原 R 严格晚于 09:35:05，分母为该窗口全部原行。可见只计 E < R ≤ 09:35:05。shared_r_rows 在板块内计重复 R 的行，same_code_r_rows 针对可见记录逐股计。延迟 bins 仅纳入正值，0 号桶保留为空，1 号桶从 0 至 1 毫秒，按 lag_ms_lower_bounds 左闭右开。分位采用向上取位。
- latest_event_age_ms 用最新可见事件，last_receive_age_ms 用最后接收，last_receive_worst_event_age_ms 对最后接收批次用最老事件。覆盖只回答有无时间戳帧，未读取价量，不证明双侧报价或十档可成交。
- flow.input_floor_slack_ms 是决策减去开盘窗截止与三表最后输入 R 的较晚值。仅界定已使用输入可能就绪的下界，未含完整性确认、计算、申报。minute_probe 只核固定样例，不能还原全量逐笔的同 R 聚集。
