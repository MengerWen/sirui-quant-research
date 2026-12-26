# 逐日权重来源与连续账户的证据边界

## 复算前约定

仅核工程覆盖。使用 `projection.DAYS/PREV` 的 308 个决策日和前日，不删无交易日。急涨组用 model 的 2024-09-24 至 10-15 日历交集。仅在报告切片时使用分组。所有输入固定在 `lineage.PINS` 及上游签收件内的摘要。以 `--plan-only` 先登记清单、脚本版本和日期，再对同一输出目录运行。单进程、单线程，固定小型元数据常驻，不申请服务器。发布物不含证券、评分、成交或收益。

- 复用 `projection.document` 逐层验签，`day_source.encode/commit_bytes` 做确定性输出及重入。签收摘要先于载荷解析，运行目录需分版本隔离。
- 用 `capacity.evidence.PINS` 和 w15 已核字典、SDK 路径、w16 窗口清单及事件映射。model@f0a07cf83d 的 `exposure.sources/state` 已按日生成分市统计和缺失状态。join@71e336c9e5 的 `relay_days.weights.archive` 已独立验签四种原件。直接用两者回执核交集和逐日状态，避免在本机解压原表或拉取 SDK。上游逐股表仍由 join 自行验签和持有。
- 复用 `stream.PROOFS` 作为逐日证据清单。历史 `audit_csi2000_pit.schedule` 的候选日从已核回执读取。旧程序会接触混期容器，不能调用。事件间冻结的是调整后的目标数量，实际数量、成交费用、分红和未平逐日递推。调仓失败保留缺口。现行 `stream.adapt` 逐日生成申请，不能通过重复昨日权重实现事件间持股。
- 同一轮核对三组集合、四来源交叠、急涨日、事件、冲突和缺口。日期新增量只计未覆盖的唯一决策日。各来源只作诊断，禁止自动补位、归一、等权和前填。无发布时间与实收证据时不授予交易资格。缺终值时整户结果未知。

```powershell
python -B -m research.t0_index_alpha.capacity.lineage --receipts $R --output $OUT --plan-only
python -B -m research.t0_index_alpha.capacity.lineage --receipts $R --output $OUT
```

`$R` 是主控签收目录，`$OUT` 是独立本机临时目录。复验同参数重入，应输出相同 SHA。用主控独立核定的摘要读取 `lineage.json`，不能把邻近文件自报的摘要当作信任根。

## join 调用约定

```python
from research.t0_index_alpha.capacity import lineage

days = lineage.load_for_join(path, expected_sha256)
choice = lineage.select(days, decision, source)
state, weight = lineage.lookup(days, decision, source, archive, stock)
```

- `path` 为 Path。调用方在已审环境一次性验签加载，`decision` 为日历内的 datetime.date，`source` 必选 range、dictionary、seed 或 sdk。四种互不替代。只读诊断不能用作事前特征或资格。model_source 是旧模型覆盖记录，不是今日路由。急涨标签、历史需求计数、价格核验从调用视图剥离。
- `archive` 是 join 的 `relay_days.weights.archive()[0]`，须由原机在核准范围内预先验签，按来源、前交易日 ISO 字符串、前日原码元组索引。接口信任该步骤，不能用匿名合计校验任意重组的逐股表。未获原机许可时只调用 select。不得用其他来源冒充，禁止按调用次数重复加载。额度和页约束见 bridge.independent_evidence，优先验本机缓存。超限页拆分前不得交付局部数据。
- `stock` 为前一交易日的 (交易所, 六位代码)，当日换码关系须另证。lookup 返回 no_day、no_row、null、zero、positive 和原值 Decimal 或 None。北交所仅供原值核对。目录有片但实际没读到时抛错。严格资格、可卖、未平估值由独立证据决定。
- `model_occurrences` 按原模型分组累计 shared、in、out 的状态出现次数，跨分组有重复，不等于证券数。事件间隔只描述历史调仓假设。验证真实持股需要实际交收、按日公司行动、可卖及占用凭证。上次调仓缺失时不能靠下一份快照自动恢复连续账。
- `--reuse-sha256` 接独立签收后的 lineage.json 摘要，跳过上游解析。独立复算不加该参数，输出目录新建或与原件逐字节核对。市值、权重与数量均不参与模型排序。

## 本机合成联测

从本分支根目录，沿用 README 的 Windows 测试环境。除 pytest、psutil、numpy、pandas、pyarrow、scipy 外，联测导入还需 lightgbm、threadpoolctl。下列 git archive 只读取本地锁定的代码对象。使用空的专属临时目录 $OUT，保留签收目录 $R 不写。

```powershell
$env:GIT_NO_LAZY_FETCH = "1"
git archive --format=zip --output "$OUT/ledger.zip" 7127e1d0f46e95e719b8ce94ccf3b6403ef911ec -- research/t0_index_alpha/ledger
git archive --format=zip --output "$OUT/join.zip" 71e336c9e5cbd002295648813cd1fb5219733bbf -- research/t0_index_alpha/join
git archive --format=zip --output "$OUT/deps.zip" 71e336c9e5cbd002295648813cd1fb5219733bbf -- research/t0_index_alpha/factor research/t0_index_alpha/exec
git archive --format=zip --output "$OUT/model.zip" f0a07cf83d26533293d551b7fb42563e24c70ef1 -- research/t0_index_alpha/model
git archive --format=zip --output "$OUT/base.zip" 9e8a3b99ed876c819a7f6fa6e16dfeb07bebc33c -- research/t0_index_alpha/base
$env:PYTHONPATH = "$PWD;$PWD/因子/algobench/src;$OUT/ledger.zip;$OUT/join.zip;$OUT/model.zip;$OUT/deps.zip;$PWD/research/t0_index_alpha;$OUT/deps.zip/research/t0_index_alpha;$OUT/ledger.zip/research/t0_index_alpha;$OUT/base.zip;$OUT/base.zip/research/t0_index_alpha;$env:PYTHONPATH"
python -B scripts/run_windows_pytest.py --log "$OUT/suite.log" --timeout 300 -- research/t0_index_alpha/capacity -p no:cacheprovider -q --tb=short --basetemp "$OUT/suite"
```

确认 test_join_and_model_contract 和账簿测试实际运行。单独检出缺少依赖时的跳过不能登记为联测通过。
