# 开发期事前意图与内折短窗诊断

## 函数级复用评核

| 既有函数 | 采用范围及独立验证 |
| --- | --- |
| run_adapter.calendar、execution.dev、sources.read_day | 复用 425 日历和开发边界。read_day 的表名及列已固定，新增逐行组验日期和市场的 pre 读取器，在任何数据页之前核验元数据。 |
| window_signal.verify、_derive、_sequence | 复用逐帧累计量纲、间距、序号和可用时钟复算。保留原三日入口的动态触发拒收。日切入口额外要求实测完成时刻，尾盘只接独立签收的逐帧触发。 |
| standalone.freeze、structure._order、structure_feed._ladder | 共振按正向强度排序。另在相同证据上按整数金额分数排序压力差，保留双侧全序与原 2%、5% 名单。测试按日、时刻、市场、板块及方向隔离，未来盘口不能影响冻结。 |
| sources.features、accounting.fingerprint、structure.registration | 恢复和行业传导保持独立的多源接口，缺输入不补零。新范围按因子和持有期分别生成待登记签名，沿用 20 / 471 两账，不能覆盖历史。 |
| pair_mark._leg、probe_costs.leg | 复用十档实际扫量、整数分、两端逐笔费与 50ms 确认。新增首个新鲜帧及交易时段边界校验，未开与未平保留。各期限为互斥诊断。 |
| screen 的成熟日防线、run_adapter.sign、prior_probes._publish | 只用内折校准日的成熟结果。按日提交签收，读取前校验外部摘要。单写者按完整时点分批，防止批界改变排名。中断后核对已写分片及原件。 |

资源预算为单进程、单原生线程、按日串行，主要开销是逐帧字符串解析、末档整数复算和 Parquet 写入。后续由主控按独立日期安排最多 16 个单线程任务，同一账户一个 guard，按实测峰值限制并发。合成测试只核工程开销，服务端同参速度与容量未验。

## 单日签收

要求 PYTHONPATH 含仓根、因子/algobench/src、scripts、capacity 所在的 research/t0_index_alpha。日期来自外部签收的开发日历，run_adapter.calendar 验证 425 日。调用者按日提交同一命令，复跑时参数及输入保持不变。正式评估只用 117 日历史之后的 308 日。此入口没有取数或训练功能。

```sh
python -B -m research.t0_index_alpha.factor.day_intents \
  --input "$pre" --day "$day" --manifest-sha256 "$external_pin" --out "$out"
```

只接 $pre/YYYY-MM-DD/ 下列文件，摘要均为原文件 SHA256。生产端须在与事后行情物理分开的分区发布，调用端从独立验收记录取得 manifest 摘要。

- manifest.json 的键为 date、version、spec、producer、roster、markets。version 为 raw-r-completed-v1，spec 为 day_intents.SPEC，producer 为小写 40 位提交，roster 为名册文件摘要。markets 的 XSHE 和 XSHG 各含 sha256、rows、independent_r、covered、timezone、source。source 为来源签收摘要。可用需两项证明均为 true 且时区为 Asia/Shanghai。摘要不参与事件排序。
- roster.json 含 date、scope=all_date_valid、source_sha256、available_ns 和 sigma_bp。后者为事前全市场有效原码到个股波动率 bp 的映射，缺波动率仍须列名并给 null。名册及波动率须在当日连续竞价前可见。capacity.usable_codes 复核日期原码，不迁移得分。上市、停牌及 ST 等来源身份由上游逐日签收。缺行情保留名册对应行。
- XSHE.pre.parquet 和 XSHG.pre.parquet 严格按 day_intents.FIELDS 排列，全部 Arrow string，逐行组必须有单日及单市场统计。按日内北京时间纳秒 decision_ns 递增，同一时点可有多股。沿用 WINDOWS.md 的 window_signal.COLUMNS 和 SEQUENCE。额外的 feature_complete_ns 必须是实测完成时刻，逐帧满足 0 < E < R ≤ available ≤ complete ≤ decision。不能用决策时刻代填。序号、连续覆盖、独立时钟、窗口基准及累计金额缺证时均无资格。
- 每只股票须含原 18 个网格和 09:35:05 锚点。没有证据时给拒绝行，禁止省略该键。14:35 至 14:57 开区间上界内的逐帧事件按 trigger=-2、proof_group=tail_frame、event_id=决策纳秒字符串签收，须在实际完成时刻触发，窗口证明为 1。与固定网格同时到达时仅保留固定键。覆盖由 exec 独立证明，单帧或旧三日文件不能直接生成新证据。

## 冻结表与执行端

日目录包含 identity.json、按市场分片的双向全事件 Parquet、最后提交的 receipt.json。签收包含每个文件的摘要、总行数、各规则申请量和按规则、市场、板块、时段及方向拆分的 reasons。保留拒绝行。没有签收的目录不能消费。输入或内核变更须使用新输出目录，恢复时逐片比对，发现漂移即停。

```python
from research.t0_index_alpha.factor import decay

for intent in decay.requests(out, day, receipt_sha256, rule=decay.RULES[0]):
    key = {k: intent[k] for k in (*decay.KEY, "rule", "intent_id", "evidence_sha256")}
    result = decay.probe(intent, read_post(key))
```

- 最小事件键是 date、exchange、code、decision_ns、event_id、side，跨规则另带 rule、intent_id、evidence_sha256。每个规则分别消费，不能把各期限或各规则的成交加总。申请含板块、顺位、强度、预先波动率和实际可用时钟。股数与底仓资格交给账户处理。压力差按买向降序、卖向升序，分数相同按代码升序，不翻向。两种截面比例沿用 structure.CUTS，彼此独立。缺深档不补零。独立试验签名共 3 个规则 × 4 个期限，待主控去重，未计入 BH 或主矩阵。
- read_post 是执行端独立验签后的单日回调，返回上述九键、covered、independent_r 和按实收排序的 books。每帧含 event_ns、received_ns、bids、asks。每侧十个 [整数分, 整数股]，尾部空档填 [0,0]。两端窗口均须完整，缺覆盖或缺独立实收拒收。已覆盖且无新帧用空数组。因子侧不读取任何未签收的 post 文件。
- entry 在决策后 3–6 秒，exit 以决策加 15、30、60、120 秒分别作为退出决定，再延迟 3–6 秒。只用事件时刻严格晚于相应决定的第一笔新鲜实收，同 R 冲突拒绝。午休或 14:57 截断，无法退出留余股。探针仅用于独立成交诊断，科创 200 股，其余 100 股。实际扫量和两端费用由 pair_mark 与 probe_costs 逐笔复核。未开、未平净额为空。账户共享深度、准备金、资金接力和尾部估值由执行账簿负责。
- decay.inner_decay(days, test_start, out, pins, read_post, rule) 只接受 22 日步长的外折起点和此前 30 个校准日的全部冻结摘要。当天决定及确认均当日成熟。分市场、板块、时段、方向列全申请和各期限未开、未平、余股计数。四期限均闭合且有事前波动率的交集才计算条件均值。用双端净额相对实际开仓金额的 bp 除以个股事前波动率，取首次降至 15 秒正基准一半的候选期限。无正基准、无交集或未达到均返回空。不自动选期限，不生成外折或整户判优结果。

## 本机合成验证

从仓库根目录运行。按 MARKED.md 配置只读联测依赖，Windows 入口使用唯一测试目录。

```powershell
$f='research/t0_index_alpha/factor'
$v="$f/.verify/$([guid]::NewGuid())"
python -B scripts/run_windows_pytest.py --log "$v/check.log" --timeout 160 -- $f -p no:cacheprovider -q --tb=short --basetemp "$v/tmp"
```

test_day_intents.source 可生成独立的单日合成输入并返回外部摘要。后续同参速度门需覆盖实际尾盘逐帧密度和最大日，保留每个交易日落盘与重入，核算每进程同时常驻一批加一个完整时点、排序副本及压缩缓冲的峰值。日切只读一日，内折只累计分组计数，不持有全期面板。
