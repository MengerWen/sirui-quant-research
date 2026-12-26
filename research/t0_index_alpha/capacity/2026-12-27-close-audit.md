# 深市未平仓收盘估值的来源核查

## 核验范围

固定 2024 年 12 月 16、17、20、25 日。签收的三组未平持仓合计 105 行，按日期和证券去重后分别有 20、16、11、13 个键。真实名单只留在 wangly 的 /tmp/wangly-t0ia-model-w28/daily。manifest.json 的 SHA256 为 5024ba35f2e33a0f6e111bad9ecfa24564519662e91ec6714fa3d49bb7bba32b。plan.json 保存五份主控签收件的版本、摘要、日清单摘要、实际加载代码及预算。receipt.json 不含逐股信息。

## 生产和消费依据

下表的 anchors 指 因子/algobench/src/algobench/anchors。只查本机代码和任务签收件，未核数据库生产部署。

| 核查点 | 可验依据 | 结论 |
|---|---|---|
| 日切与字段 | anchors/l1_io.py 第 46、69–167 行；snapshot/bounded_page_io.py 第 31–51 行 | XSHE，单日等值，代码上下界相同，原字段按字符串返回。可限定单键。不能证明上游入库换算。 |
| 原价与复权 | anchors/l1_fetch.py 的 build_daily_price、build_adjusted_daily 及第 404–470 行 | 前者将 close 转为数值并过滤无成交行。后者另按当日与锚日累计因子之比调整价格。只能证明项目缓存分路。旧区间查询不执行。 |
| 原价备选 | anchors/rqdata_fetch.py 第 1397–1414 行 | get_price 日频明确 adjust_type=none 且跳过停牌。缺本次同日原件与独立单位证明，账簿也只接 DorisL1。不得改签来源。 |
| 可复用原件 | model.sealed_import.mark_inventory 及已签 mark_sources，capacity.close_pages.CONTRACTS | 深市参考片未覆盖四日，早盘标签未验为收盘。旧九月范围不扩大。不能代用翌日前收、最后成交或分钟线。 |
| 时钟与资格 | ledger.close_mark._prices、value，model 和 join 签收件 | 读取时间须带时区并晚于收盘。成交量和成交额为正只能证明活动。停牌、公司行动、持股基数、修订、发布、实收和计算完成均需独立签收。终值仅供日终，不能输入决策。 |

## 接口与重开条件

1. 复用 close_pages.COLUMNS 和 RANGES、stream._stock、ledger.close_mark.freeze/page_hash。整市场 read_partition/check_pages 的区间覆盖规则不适用于稀疏单键。每个键调用一次单页契约，参数为 daily_bar、day、exchange=XSHE、lower=upper、五字段、max_bytes=4096、max_rows=2、timeout_s=8。第二行用于发现重复，有效行至多一行。60 页上限共 245760 字节，尝试时限相加 480 秒，等待窗口与排队另计。无自动重试。
2. 完成生产口径审核前，真实路径只允许在另获授权后由原机离线调用下列预检。needs 来自经独立签收的 plan.json。只返回摘要，逐股材料不出机。锁定依赖同本机，Python 入口可在原机独立使用，无需读取 Windows 目录。

```python
from pathlib import Path
from research.t0_index_alpha.capacity.close_packet import compile_only
root = Path("/tmp/wangly-t0ia-model-w28/daily")
for day, need in needs.items():
    print(compile_only(root, day, need))
```

3. 先取得数据所有方签收的生产表字段合同、四日部署和修订版本、原始未复权正式日收盘定义、人民币元每股及比例、停牌和除权处理。另核每键行动和托管股数，记录实际时钟。独立审查件须绑定原件摘要、适用范围、页与版本。审核后才可另行开放真实读取及估值，禁止自签。只有价格证明时仍不能推定平仓成交、费用或整户净利。
4. close_packet.assemble 只接固定合成清单和模拟读取器。原件及独立审核摘要在构包和消费时复核。按清单去重，先排他登记再写页与摘要，孤立尝试必须核对，缓存错日、错键或被改写即拒绝。close_packet.mark 复用账簿 value，按分逐组核对数量与金额。合成清单与真实清单摘要隔离，真实清单进入审核时直接关闭。合成估值不会补入真实缺项。

## 本机复算

在本分支根目录使用项目 Windows 测试环境。下列命令只用本机 Git 对象生成固定依赖。核对两次输出摘要相同、测试无跳过。副本和日志留在新目录。

```powershell
$r='E:/MG/_TaskRuntime/sirui/active/t0-index-alpha-20261226'
$p='research/t0_index_alpha/capacity'
$out='D:/DevCache/tmp/sirui/t0ia-capacity-w19-'+[guid]::NewGuid().ToString('N')
$py='D:/DevEnv/Miniconda3/envs/mg_anaconda3/python.exe'
$env:GIT_NO_LAZY_FETCH='1'
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONUTF8='1'
New-Item -ItemType Directory "$out/src" |Out-Null
foreach ($entry in @('4e34b251b09293ea5e705cd3180b6405ee27a2f1 ledger','8feb69fb6d97c06c7577be06434b12ff340c13cf model','47c4f89245c91995d74a20fa4bd4a1391848ab92 join','47c4f89245c91995d74a20fa4bd4a1391848ab92 factor','47c4f89245c91995d74a20fa4bd4a1391848ab92 exec','332f937e43adeb09565baf8b6bc3c65066eed93d base')){
$rev,$name=$entry.Split(' ')
git archive --format=tar --output "$out/$name.tar" $rev -- "research/t0_index_alpha/$name"
if($LASTEXITCODE){throw $name}
tar -xf "$out/$name.tar" -C "$out/src"
if($LASTEXITCODE){throw $name}
}
$env:PYTHONPATH="$PWD;$PWD/因子/algobench/src;$out/src;D:/DevCache/tmp/sirui/factor-1221-deps;D:/DevCache/uv/archive-v0/JG1QEzc2xuRIjuKs;$PWD/research/t0_index_alpha;$out/src/research/t0_index_alpha";$env:OMP_NUM_THREADS='1';$env:OPENBLAS_NUM_THREADS='1';$mod='research.t0_index_alpha.capacity.close_audit';
& $py -B -m $mod "$r" "$out/delivery" --plan-only
& $py -B scripts/run_windows_pytest.py --log "$out/final.log" --timeout 300 -- "$p" -p no:cacheprovider -q --tb=short --basetemp "$out/final-work"
& $py -B -m $mod "$r" "$out/delivery"
& $py -B -m $mod "$r" "$out/delivery"
```
