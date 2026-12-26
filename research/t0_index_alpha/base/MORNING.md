# 深市早盘事前输入签收

## 函数级复用与证据界限

- 用 `formal_corrected344_manifest.CURRENT_METHOD_SCOPE` 对应的 v3 冻结文件逐列映射，按 source 聚合，保留 old 末尾恢复的 16 列。用 `feature_mount.filter_szse344_collection_before_open` 和 `track.SZSE344_COLL_SHA` 校验开发期清单，`DevSealedCatalog.read_parquet_bytes` 校验单日解码。另加本地文件尾部检查，原 `sources.Reader.footer` 依赖远端对象。
- `formal_model328_sources.old` 接原始订单生命周期库（272 列），`formal_cancel_source.research_plan` 接买撤和卖撤（各 24 列），`formal_depth_source.research_plan` 接重建深度（24 列）。撤单和深度的 order、trade、cancel 查询按 data_time 截至 09:35，均缺逐源实收。old 还需原生产入口签收完整依赖，不能仅靠同名列推断。开盘前初始化状态也须计入来源。
- `export_szse344_dev425_sealed._export_one_day` 只输出日、代码与值。Wave3 的 data_loader 在解锁后衰减先验分，Wave4 的静态列分类只说明事件窗口。四组均没有可从这些对象单独证明的实收列。只验收逐源时钟和对原值的重放一致性，不重算因子。
- `compute_causal_stock_slot_sigma_bp` 有缺历史时的先验回退。仅接收有个股观测、截至前收的已签收波动率。历史 H 不参与名单或标签。
- `t0_stage0/panel.cpp::query_next_snap_taker` 的等待窗口和旧快照回退无法证明严格成交。直接验收 `exec/receipts.hpp::write_header` 的主动双腿及 `Tape::first` 的首个新鲜实收证明。复用 `gate.private_panel/publish` 不可变发布，最后提交与 model 1e6ad6a92 的 `Source._strict` 对接的清单。Python 只做逐日窄表验收和向量化汇总，不撮合、不训练。

## 逐日最小输入

`python -m research.t0_index_alpha.base.morning audit` 输出四组的完整列名、来源和归档可证明列清单，无需数据访问。归档路径由 `track.SZSE344_COLL_REL` 标识，签收方把已隔离的 `collection.json`、`shards/日期.parquet` 和以下凭证放到同一只读根目录。日期均为 ISO 日，北京时间日内纳秒。每表仅有唯一的 date、六位深市 code 与下列字段，时钟、数量、费用用 int64。所有行组必须含非空、同日的 date 统计。

外部签收方提供 `inputs.json` 原始字节 SHA256。根字段为 `schema=xshe344.inputs.v1`、`exchange=XSHE`、`factor_sha256` 和 `days[日期][类别]`。类别记录绑定同名文件夹内该日 Parquet 的 `sha256`、`independent_received_clock=true` 和 `sources` 中每项独立来源的原始凭证 SHA256。签收方须确认来源身份、日界、完整性和逐事件时序。校验器校验签收清单、日文件及其内容的一致性，无法从摘要本身证明原始采集真实。禁止自签缺失来源。

| 类别 | 清单附加字段与 sources 键 | 每股字段 |
|---|---|---|
| roster | rows、full_universe=true，security_master | received_ns、available_ns，09:30 前独立冻结的全市场名单，含无行情、停牌和无因子行 |
| sigma | asof 为上一交易日，prior_closes | sigma_bp、observations、received_ns、available_ns，正的个股前收波动率和观测数，接收与可用时间按当日开盘前服务记录 |
| old、cancel_buy、cancel_sell、depth | factor_day_sha256、scope_sha256，order、trade、cancel，old 另需 quote_tick 验证来源 | 本组全部重放值、computed_ns，以及逐源的 源名_event_ns、源名_received_ns、源名_complete |
| fills | mature_date、mature_ns，ten_level、frozen_intents、first_fresh_replay | decision_ns、side=0、exit_ns，以及 active_open_ 和 active_close_ 两组 `morning.LEG_FIELDS`。仅取同一已冻结意图方案的主动成交，保留 reason 和实际股数 |

逐源时间取参与计算的事件和实收各自最大值，complete 为布尔值，覆盖全部依赖及初始化、数据缺口检查和窗口闭合。因子事件窗口为 [09:30,09:35)，实际实收不得晚于计算完成，计算完成不得晚于 09:35:05。旧值须全组有限且逐列相等。名单外键冲突或坏分区直接拒绝。缺行、空值或迟到不递补。只有所有组和个股波动率都通过的行才写入实际最大实收和解锁后的可用时刻。

开平各自按已签收决策后 3 至 6 秒首个新鲜实收十档，事件严格晚于对应决策。开仓最终回执后才可退出，退出采用实际上午订单和成交时刻。双腿须等量全成，回执延迟至少 50ms。绝对标签以买入成交额为分母按双边成交差扣实际费用（买 0.9、卖 5.9 bp，冲击已在成交金额内）。相对标签再扣当日同板块已匹配均值。统一采用当天两目标和全板块都已结清的签收上界，最早 11:30，可延迟到后续开发日。跨午未平、部分成交、缺报价或缺回执均无目标。该标签仅供拟合，不能替代整户收益。

## 调用与复验

```text
python -m research.t0_index_alpha.base.morning compile ROOT PIN OUT FIRST LAST HISTORY_BEFORE
```

按折指定含首尾的范围，仅打开早于 HISTORY_BEFORE 的历史日成交凭证。OUT 必须与输入分离。按日输出 subset（组级事件、实收、计算完成时刻和盘前证据，可按组映射回原分片）、clock 全名单及历史 labels。audit.json 记录覆盖、状态和摘要。若有日无任何完整凭证行，或历史成交凭证未签收，仅供诊断。严格模式最后发布 manifest.json，标准输出 proof_sha256 交给 `Source(reader,"strict",OUT,proof_sha256)`。各折使用独立输出目录，重入须保持输入、代码与范围相同。

本机合成桩见 `test_morning.Fixture`。测试只在进程内替换归档清单摘要。将同版本模型包置于 PYTHONPATH，使用项目 Windows 测试入口，并给 LOG 与 TMP 指定独立工作树内专用路径。

```text
python -B -X utf8 scripts/run_windows_pytest.py --log LOG --timeout 120 -- research/t0_index_alpha/base/test_morning.py -v --tb=short --basetemp TMP -p no:cacheprovider
```
