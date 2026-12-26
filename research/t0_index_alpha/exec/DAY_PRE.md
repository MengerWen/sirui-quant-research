# 单日事前窗口（raw-r-completed-v1）

消费契约锁定 factor@bb6446e378281dd761b45b21658733751519ac41 的 DAY_INTENTS.md 和 day_intents.py。输出仅限研究。日内时钟单位为北京时间纳秒。Python 发布耗时、原生回放耗时均不得写进历史完成列。

## 复用与入口

|入口|复用边界|
|---|---|
|day_pre.hpp 的 day_pre::stream|调用方传入原生 Source、日期、经外部核准的当日全名单 Pool、Metrics、按代码返回 Evidence 的函数、指定最大盘口年龄和输出流。复用 width、load_with_intervals、read_snapshot 和 ClockStats，返回按板块的收包审计。无逐笔、订单、持有期或收益输入。|
|day_pre::stock、day_pre::latest|可直接传入单股 Tape。保留 18 网格和早盘锚。按 Tape.receipts 找截止前最后批次，独立检验同刻歧义、双侧连续价量、总量和 E/R 新鲜度。当前批拒绝后不回退。窗口前段冲突可与当前有效盘口并存。|
|witness、raw_window|重算 D 前 15 秒及前序，使用原始单股序号、同 R 原计数、逐输入可用时间、独立覆盖水位和完成时刻。新增可选尾段触发实收参数，未传时保持旧规则。沿用严格屏障，要求 through=D，屏障已到且完成在屏障之后或同刻，并且不晚于 D。只有独立原件可支持同刻完成。|
|day_pre.publish、verify|复用 seal、verify.check_window 和原名册去重。单写者用日内 SQLite 主键外排，按时刻及代码分块写入两个市场。核页尾日期、市场、摘要及回执后原子发布整个日目录，重入要求外部 receipt 摘要。|

全天按 [09:30,11:30)、[13:00,14:57) 读事件原帧，窗口严格按 R 截至 D。早盘 D=09:35:05。本契约与提前一秒的历史模拟时钟分离。独立尾段触发以 Evidence.triggers 中的实收 R 对应实测完成 D，14:35 起至连续竞价结束，D 同固定键时只保留固定键。缺完成时仅以 R 标记拒绝观察键，trigger=-2，未证明触发，完成列空。无合格收包的股票保留所有固定键，缺钟及跨段计入原始审计。无法从缺失 R 重构尾段事件总数。

## 签收

原生调用示意，max_age_ns 和名册由调用方在开盘前冻结。history 仅为外部独立采集输入，Capture 指针须在本股调用期间有效。只有快照时返回空 Evidence，严禁从排序后的帧生成序号或从下一帧生成水位。

```cpp
auto history = [](const auto&){ return day_pre::Evidence{}; };
auto clocks = day_pre::stream(source, day, pool, metrics, history, max_age_ns, out);
```

source/YYYY-MM-DD/ 下的 pre.csv 为原生无头 ASCII 行，字段顺序为 day_pre.FIELDS 加 EXTRA。roster.json 按因子契约提供 date、scope=all_date_valid、source_sha256、available_ns 和 sigma_bp。无独立盘前名册时拒绝发布，不沿用模拟前日名单。日期有效原码由 factor 通过 capacity.usable_codes 再核。

外部签收 source.json 字段如下，示例生成逻辑见 test_day_pre.source。所有散列为小写十六进制。

- date、version、spec、producer 分别为 ISO 日期、raw-r-completed-v1、w1.4 SHA256、生产提交 40 位 SHA。
- mode 为 snapshot、capture 或 synthetic。native_sha256、stream_sha256、roster 为可执行文件、pre.csv 和原名册的 SHA256。max_age_ns 为 E 和 R 相对 D 的最大年龄。
- markets 下 XSHE、XSHG 各含 source（独立来源回执摘要）、rows（含拒绝行）、timezone=Asia/Shanghai、independent_r、covered。snapshot 强制 covered=false，不能提供合格完成列。synthetic 只用于隔离测试，外部调用方须核对 mode 和来源。禁止从待验日片自行提升资格。

```python
from research.t0_index_alpha.exec import day_pre
from research.t0_index_alpha.factor import day_intents
doc = day_pre.publish(source, pre, day, source_pin)
# 独立验收后从外部回执取 receipt_pin，重入传 resume_pin=receipt_pin。
accepted = day_pre.verify(pre, day, receipt_pin)
frozen = day_intents.freeze_day(pre, out, day, accepted["manifest_sha256"])
```

每市 pre.parquet 严格对应 39 个字符串字段。books.parquet 另存同键的最新盘口、时钟及拒因，价量为分和股，先买盘后卖盘。因子只读 pre。绑定到来源摘要的 receipt.json 保留分项拒因和发布秒数，重放性能另报。若历史独立完成未知，factor 可首先报 completion，细分原因查原始 proof_reason 和 book_reason。

## 取列与资源

按单日 snapshot 投影，最小计算列为 code、source_event_time、source_receive_time、source_time_basis、ask_total_qty、bid_total_qty、total_turnover、total_volume 和两侧十档 price/qty（共 48 列）。当前原生 reader 还读 cancel_buy_money、cancel_sell_money，共 50 列，Capture 按整帧绑定。另需独立序号、可用时钟、屏障和触发回执。仅 42 列的时钟探针以及旧派生面板均不足以证明。

单日串行，4 线程解析，零逐笔负载时同前缀最多 16 股/批。共享 SQL 门，单页 100 万行、64 MiB、120 秒，单股 32000 帧。发布检查单日 CSV ≤4 GiB，单行 ≤1 MiB，SQLite 缓存目标 32 MiB，Arrow 4096 行一块。另预留排序库和两类 Parquet 同时驻盘。合成最大年龄 6 秒，不是生产默认值。未获全期准入。

## 本机合成复验

在本工作树的独立 D 盘临时目录设置 TMPDIR。WSL 只编译合成入口。固定四板各一股，其中一股无行情。7 月 9 日及 8 月 30 日只模拟上午跨段，7 月的具体异常方向未知。9 月 25 日另含冲突和迟完成。

```bash
s=research/t0_index_alpha/exec
g++ -O2 -std=c++20 -pthread -Ilv2_snapshot_workspace/native "$s/test_day_pre.cpp" -l:libcrypto.so.3 -o "$TMPDIR/example"
for d in 2024-07-09 2024-08-30 2024-09-25; do "$TMPDIR/example" "$d" synthetic "$TMPDIR/$d.csv"; done
"$TMPDIR/example" 2024-09-25 projection "$TMPDIR/projection.csv"
```

Windows 以 EXEC_DAY_SAMPLES 指向同目录，PYTHONPATH 含仓根、因子/algobench/src、scripts 和项目既有依赖。测试由本机 Git 对象只读导出 factor 和 capacity@d4632c95a，不连接服务器。

```powershell
python -B scripts/run_windows_pytest.py --log "$run/check.log" --timeout 200 -- research/t0_index_alpha/exec/test_day_pre.py -p no:cacheprovider -vv --tb=short --basetemp "$run/tmp"
```
