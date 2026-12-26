# 历史调仓与连续库存核验

## 范围和复用

仅供本机工程核验。签收关系、308 日映射、首日和八次候选调整在 plan.json，按日摘要在 bridge.json。程序不创建行情客户端。先核任务签名、五份主控验签回执及其 source 和 digest。lineage.load_for_join 消费已签日表，不再统计权重覆盖。base 的 prior_close_pin 只定位原件，不能证明逐股前收完整。join 和 ledger 保持整户未知。

- 复用 projection.document、signed 和 day_source._legacy 验签。两个独立开发期区间只各解压一次，另读三份已锁单日字典。quality._identity 只对照发行人键。对照时保留沪深以外市场，不能据权重推断名单、转移行情或补股。
- 复核 scripts/audit_csi2000_pit.py 的 schedule 及第 71–91 行。历史方法比较已启用名单和生效名单，前一交易日及以前最新月度快照与生效名单相同且逐股正权重时才启用，积压事件合并。真实交易还要核对可见时刻、已有持仓、在途委托及成交。probe_baseline_base_position.pit_monthly 使用跨期私有查询，load_sources 读取混期成分，均不调用。
- 旧成分审计见 reports/2026-11 下 2026-11-12-baseline-base-position-events.md 第 24、25、27 行，2026-11-13-csi2000-membership-weight-audit.md 第 26–28 行及 2026-11-13-csi2000-pit-audit.md 第 40–49 行。9 月 11 日、18 日和 3 月 17 日各记一进一出。逐股原件的键差支持复查这些事件，无法证明两次实际调仓。12 月区间表含 7 个北交所键，3 月字典未含这些键，不能算作 7 笔调出。
- 先按 offline_preflight 核两组当时有效的独立名单和相对已启用名单的变化。缺前日或执行日名单时先补对应日期和已启用版本。再按需核同版月末权重、原码、原单位、发布、生效、实收和计算完成时间。9 月 30 日深市前收摘要须回原机验签，另三份缺定位。逐日清单含首日，按日期、市场、种类和版本去重。每页须有独立范围、总行数和摘要，页缺失或重复即停，禁止越期分页后过滤。
- 现有公开月度入口依赖全代码解析，区间路径依赖日历且沿用上次值，单日字典没有返回日期。两笔 index_weights_ex 只列条件预算，均未入许可日，不能补正式月度权重。未来另获授权时也须先查原机签收、配置属主、权限、版本、物理边界和剩余额度。串行每笔预留 2 MiB，最高 625000 B/s，两笔预等待合计至少 6.71 秒。原机只留逐股原件，外传匿名摘要。

## 调用契约

1. 先以 bridge.plan(root) 取得 spec 和 seals。用 lineage.load_for_join 读取 seals["capacity-w17"] 指定路径和摘要。bridge.load_for_join(path, pin, spec, lineage_days) 读取独立签收的 bridge.json，只提供决策日到前日、候选步骤和前收摘要的映射。候选步骤不能驱动交易。
2. 首日只由 ledger.continuous.Continuous 初始化，独立验实股和现金。后续逐日调用 continuity.check(day, ns, packet, project, pin, checkpoint, ledger_pin)。day 为 date，ns 为北京午夜起纳秒，project 沿用 stream 的当日投影，checkpoint 是同一账户前日已验证的完整 ledger 日终回执。两项摘要必须由外部验签清单提供。pin 绑定 input_pin 的规范序列，ledger_pin 同时绑定 packet 和前日回执，禁止自行填入待验值。
3. packet 沿用 stream 的开盘包及整数分账簿净变动。增加 ledger_pin、completed、settled 和 event。settled 是独立交收单，cash 为整数分，shares 为市场代码对和股数的列表。event 含 active、current 两张独立原码名单、当日 asof、vintage、published、effective。proofs 另附 event 和 active 摘要。只有独立生效名单确证未变时可省去日权重。变动时本次两个断点要求 snapshot 等于前交易日，weight_vintage 和 event.vintage 一致，release 沿用 stream 的严格正权重和十亿分单位校验。总量不符保持待核，不改写原值。核验方负责证明单位、版本及历史时钟。
4. 复用 continuous._opening_snapshot、_reconcile 及 stream._settle 对账。_check 和 inventory._tick 核前收、原码、上市状态、停牌和卖出上限。Check.ownership 为已交收现货，sellable 为盘前证明上限，盘口和可成交量另核。event_gap 保留可核现货，不授权延续原策略。verified_carry 只证明本日结转。target_only 通过 stream.adapt 给目标股数与单笔申请，未生成成交。未平、冻结、保证金、非整分等留 ledger 唯一处理，ledger_only 不产生现货替身。公司行为或换码未核时需独立对账再恢复。跨日缺口须从最后可信断点补齐，禁止用新快照重置。
5. 日终另走 ledger.terminal.mark_day，缺终值不报告整户净收益。现行 Continuous._open 本身仍要求每日有效 release，独立库存核验不会绕过该条件。真实账户放行仍需上游证明与同版审阅。

## 本机复验

在独立工作树根目录用项目 Windows 测试环境，依赖见 2026-12-26-source-lineage.md。全部归档来自本地固定提交。验收时检查无跳过项。

```powershell
$R = 'E:/MG/_TaskRuntime/sirui/active/t0-index-alpha-20261226'
$OUT = "D:/DevCache/tmp/sirui/t0ia-capacity-w18-" + [guid]::NewGuid().ToString('N')
New-Item -ItemType Directory -Path $OUT
$env:GIT_NO_LAZY_FETCH='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:OPENBLAS_NUM_THREADS='1'
$env:OMP_NUM_THREADS='1'
$py='D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe'
$mod='research.t0_index_alpha.capacity.bridge'
git archive --format=zip --output "$OUT/ledger.zip" edb2e7685661fd32012823f49bca77d95bba49bd -- research/t0_index_alpha/ledger
git archive --format=zip --output "$OUT/join.zip" 8d4d1749223e84b847b9be58c2702a0f9f40b3ed -- research/t0_index_alpha/join
git archive --format=zip --output "$OUT/deps.zip" 8d4d1749223e84b847b9be58c2702a0f9f40b3ed -- research/t0_index_alpha/factor research/t0_index_alpha/exec
git archive --format=zip --output "$OUT/model.zip" f0a07cf83d26533293d551b7fb42563e24c70ef1 -- research/t0_index_alpha/model
git archive --format=zip --output "$OUT/base.zip" 332f937e43adeb09565baf8b6bc3c65066eed93d -- research/t0_index_alpha/base
$env:PYTHONPATH="$PWD;$PWD/因子/algobench/src;$OUT/ledger.zip;D:/DevCache/tmp/sirui/factor-1221-deps;$OUT/join.zip;$OUT/model.zip;$OUT/deps.zip;D:/DevCache/uv/archive-v0/JG1QEzc2xuRIjuKs;$PWD/research/t0_index_alpha;$OUT/deps.zip/research/t0_index_alpha;$OUT/ledger.zip/research/t0_index_alpha;$OUT/base.zip;$OUT/base.zip/research/t0_index_alpha"
& $py -B -m $mod $R "$OUT/delivery" --plan-only
& $py -B scripts/run_windows_pytest.py --log "$OUT/pytest.log" --timeout 300 -- research/t0_index_alpha/capacity -p no:cacheprovider -q --tb=short --basetemp "$OUT/work"
& $py -B -m $mod $R "$OUT/delivery"
& $py -B -m $mod $R "$OUT/delivery"
```
