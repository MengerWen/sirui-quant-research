# 前日权重缺口的离线核验

## 签收和复用

- gap_days.local 校验 successor38 的派单合同、七份签收件和有 source 的六份原件。W8 由 dispatch68、capacity-w8-verified 的 git 与日期定位。826afaddd 和本次开发基线的 day_source.py Git 对象均为 c086f153db057b15f106d2564889016ca60778c2。
- 复用 projection 的原日历摘要和 lineage._checked_days。按 W17 空 versions 排出前日，独立用 W32 的 registration.calendar、days、prior 及 lag_cost.calendar/coverage 核对。原机只验已签 W32 denominators.json，取日期键重建，逐日表与本机 plan.json 须同摘要。W32 的 109 日另有 10 日缺上个交易日的成本档，不能用补权重解决。
- 首四个决策日为 2024-07-02、2024-09-24、2024-10-08、2025-04-01。其余先排急涨缺日，再按日期。只核原机本账户已有 capacity、capacity-w12 和本轮目录下 cache/932000.INDX/前日 的 weights.*.json 和 weights.request 元数据。已有尝试或未独立签收的候选均须核对，不能重查。未命中不证明上游无数据。
- gap_archive.load_for_join(plan, root, day, pin) 只收冻结缺日的决策日 date 和外部验签的单日文件摘要。root 为本机位获准的绝对缓存根，pin 为空表示无已验日片。返回匿名元数据与原机专用的前日交易所键到 Decimal 或 None 的映射。只接同一 SDK 来源，代码转换复用 _exchange_stock，独立对照 join.relay_days.weights.table。for_model 转为原码加市场后缀，按 model.exposure.state 校对。lookup 保留 no_day、no_row、null、zero、positive，整份空响应不得视为已签日片。合成材料用独立目录和 synthetic 标记。任何来源均不得推算持仓、盘前实收或未平估值。

## 读取条件

docs/agents/server-environment.md 第 43 行和 RQSource._prepare 只锁定 wenjie 的既有配置。原 _native_day 限定原六月和九月窗口。核 SDK 版本、Python 源码树及连接库摘要不触发 SDK 初始化。此入口无真实请求能力。不得为本轮改写配置、放宽旧白名单、移用凭据或访问成分接口。

未来须另核机位、账户本人授权、0600 和属主、单日公开调用与初始化无越界依赖、额度和同版审阅。plan.json 的 conditional.pages 按 index_weights_ex 的 start_date=end_date 锁定。先核本机签收和请求占位，单连接每次前后确认剩余额度与实际新增字节，取最小剩余预算。旧版每次预留 2 MiB，若全额计入，64 MiB 仅容纳 32 次。首日后按实耗重估，不能按 194 次承诺。异常、限流、未签收、计量不明均停，禁止自动重试。权重单位仍需独立凭证。

## 本机复算

在本临时分支根目录使用 Windows 项目环境。独立归档只取本机 Git 对象。离线首次执行与重入应返回相同摘要，测试须无跳过。

```powershell
$r='E:/MG/_TaskRuntime/sirui/active/t0-index-alpha-20261226'
$p='research/t0_index_alpha/capacity'
$out='D:/DevCache/tmp/sirui/t0ia-capacity-w20-'+[guid]::NewGuid().ToString('N')
$py='D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe'
$env:GIT_NO_LAZY_FETCH='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONUTF8='1'
New-Item -ItemType Directory "$out/src" |Out-Null
foreach ($entry in @('4e34b251b09293ea5e705cd3180b6405ee27a2f1 ledger','6204e8b5e715e55b8f26ae29dfa0acc6d0f4a73a model','71e336c9e5cbd002295648813cd1fb5219733bbf join','71e336c9e5cbd002295648813cd1fb5219733bbf factor','71e336c9e5cbd002295648813cd1fb5219733bbf exec','332f937e43adeb09565baf8b6bc3c65066eed93d base')){
$rev,$name=$entry.Split(' ')
git archive --format=tar --output "$out/$name.tar" $rev -- "research/t0_index_alpha/$name"
if($LASTEXITCODE){throw $name}
tar -xf "$out/$name.tar" -C "$out/src"
if($LASTEXITCODE){throw $name}
}
$env:PYTHONPATH="$PWD;$PWD/因子/algobench/src;$out/src;D:/DevCache/tmp/sirui/factor-1221-deps;D:/DevCache/uv/archive-v0/JG1QEzc2xuRIjuKs;$PWD/research/t0_index_alpha;$out/src/research/t0_index_alpha";$env:OMP_NUM_THREADS='1';$env:OPENBLAS_NUM_THREADS='1';$mod='research.t0_index_alpha.capacity.gap_days';
& $py -B scripts/run_windows_pytest.py --log "$out/suite.log" --timeout 300 -- "$p" -p no:cacheprovider -q --tb=short --basetemp "$out/work"
& $py -B -m $mod --task "$r" --output "$out/local"
& $py -B -m $mod --task "$r" --output "$out/local"
```

## 原机复核

仅在租约内，使用 GitHub 独立临时检出，按项目环境激活。guard 采用默认单重锁、1600%、100G、swap 0。以下为 guard 内的业务命令，先验四日工程门及资源，再做离线目录复核。按相同参数重入，核 audit.json 和 plan.json 的 SHA256。

```bash
p=/tmp/wangly-t0ia-capacity-w20
pin=efb4baa70b254230249e6e5b98e6d661c5177d6c078af714a66ac372b4811cdb
python -B -m research.t0_index_alpha.capacity.gap_days --expected "$pin" --output "$p/gate" --gate
python -B -m research.t0_index_alpha.capacity.gap_days --expected "$pin" --output "$p/offline"
```

仅可回传白名单匿名统计、日期、摘要与资源回执。原始日志、异常和证券级材料留机。此次工程门覆盖文件验签、目录查缺、合成单日解码和重入，不能用于外推真实下载速度或收益。
