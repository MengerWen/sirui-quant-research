# 中证 2000 连续账户联验

## 两版回执和四户对账

在工作树根目录执行 `powershell -NoProfile -File research/t0_index_alpha/join/full_accounts/reproduce.ps1 -Task E:/MG/_TaskRuntime/sirui/active/t0-index-alpha-20261226 -Out research/t0_index_alpha/join/outputs/w19`。只复核两版时加 `-ProbesOnly`。预检 74476b45077c1c6b5771d59dd9fb689f88401587e30fdbea21f940c3fb790f05。按下列同一 308 日清单及非连续四日复核，日历 SHA256 129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94。四户各一亿，买卖分别 90、590 ppm。

固定 Git 对象 base 332f937e4、capacity 99af12709、ledger edb2e7685。复用 day_evidence.consume、lineage.load_for_join 和 select 逐日查资格，复用 W18 已签日历、分层和逐臂对账，按模型 38373969e 与 f9f55f365 分流。8 键 32 页只作子集核对，扩充的 201 键与首批合为 209 键。按日按臂核股数、双端费用、已配对损益和未平成本。逐单包沿用原账户驱动，terminal.mark_day 与 terminal.compare_accounts 独立核对连续链。未知终值和公司行动不补值。

默认调用 launch.py integrate 和 synthetic。integrate 按主控签收件的 source、digest 验签。四日结果在 result.json 的 body.result.days 下，subset 已含在 conditional 内。additional_exposures 是分臂申请覆盖差，跨臂有重叠。唯一键、复用页和同实收时钟无冲突取自已签生产审计，本机只重核摘要、分层和逐日分臂恒等式。终值、真实交收和时钟未证时，comparison 的账户差额为空。按日原机接口使用下述 replay，同一独立签收链的 opening.rows 提供 action 和 limit_up。公司行动需要补齐交收和未平腿调整凭证，当前账簿拒绝未支持的变动。已签空意图与缺单户、缺终值分别处理。

## 原签收口径与复用清单

W18 签收件采用开发日历 2024-07-01 至 2025-09-30 的 308 日，保留无申请日，急涨段 2024-09-24 至 10-15 共 11 日。双端覆盖单列 2024-12-16、17、20、25。首次版本、源文件清单和参数见 launch.py 与 evidence.py。预检签名 c894fb7763a59a0a2bbaef133699756b7c908e7356ecf84ca906f953916cc461。

- obligations.test_pinned 的 Git 对象隔离方式用于装载固定版本依赖。obligations.competition.compare_accounts 固定三日三户与指定拒单，在纵向回归中原样执行。四户共同日循环直接复用其 Continuous.run_day、TargetOrders、run.publish 与独立目录重入方式。保留原计费、股数、备款、回执及估值约束。账户结果使用 score_accounts.bridge 拆分自身前收、固定本金、资金规模与外流。指数与基差独立列。缺指数不影响两户差额。
- projection.DAYS/PREV、relay_days.weights、reconcile.read 复用封存日历、独立来源和严格 JSON 验签。只读控制件及其已签匿名回执。窗口、申请和局部成交均不生成账户净利。逐日标记档案候选、就绪与交收缺口，不将版本拼接成实证。
- 单进程单线程。控制件每份读一次，合成门 4 日后按同参数重入扩至 308 日，逐日四份独立账簿。单日输入按需读。耗时以本机运行回执为准，不外推真实盘口成本。
- 预期反例包括缺一户、缺终值、改签、股票错位、晚时钟、零申请、未平跨日、回报前后以及恢复时重复结算。合成结果只检验工程。同源实际全期需另行获得机器、同参速度门与独立复验。

## 可复算入口

在仓库根目录，以项目 Python 环境运行。先令 J 指向 research/t0_index_alpha/join/full_accounts，O 指向本分支 join/outputs 下的新目录，P 为签收件所在的控制目录。每个输出目录锁定一个版本。受限机器沿用项目资源守护器，不能直接在控制检出运行计算。

```sh
python -B -P "$J/launch.py" synthetic --out "$O/synthetic"
python -B -P "$J/launch.py" integrate --source "$P" --out "$O/integrate"
python -B -P "$J/launch.py" probe --source "$SIGNED_JSON" --sha "$RECEIPT_SHA256" --out "$O/probe"
python -B -P "$J/launch.py" replay --source "$BUNDLE" --sha "$MANIFEST_SHA256" --out "$O/accounts"
```

需要本机可读的三个固定 Git 对象、Python 3.14 和锁定依赖，合成与回归额外使用 pytest。脚本不取数。合成入口先验四日重复启动，首四日处理墙钟限 10 秒，完整 308 日后再验重复启动，生成 timings.json。该门仅检验本机合成文件读写与账簿接口。integrate 使用已签本机匿名原件，核对全部日期。probe 仅接受两版指定生产者提交和已签内容摘要，W26 对应 allocation.groups，W27 对应 decomposition 和独立的入场、退出统计。新增版本须独立验签。

### 原机按日接入

replay 用于签收后在源端重放。manifest.json 外部签收，键以 synthetic.generate 的输出为例，真实包须用 synthetic=false 与原日历和证券轴。禁止沿用合成轴。ownership 及其摘要对应首日已交收现金与股数。capacity_sha256 为 shared 下的容量清单摘要，或四户各自 capacity 子目录的清单摘要。独立容量清单逐日核对共同市场输入，允许交收、可卖数和后续账簿随各户真实状态变化。原投影器必须可读 codes.txt、joint-codes.txt、manifest.json、opening 和 projection 分区。

日期键 YYYY-MM-DD。days 覆盖全轴，缺日填 null。每个有效日写 prior、end 摘要和 arms 下各户的 pre、post 摘要。

- prior/日期.json 提供 day、previous、index、start_ns、targets 和 roster_sha256。targets 逐项为交易所、六位代码、目标股数，含退出名单零目标。排序证券键用 ledger.run.digest 签收。不得由后续持仓推定目标。
- 户名/pre/日期.json 提供 date、arm、complete、roster_sha256 和按 events.priority 排序的 intents，严格使用 ledger.events.Intent。收到与完成时间分列，要求训练标签成熟。签收完整空列表才代表零意图。订单使用北京时间日内整数纳秒、元、股。
- 户名/post/日期.json 提供 date、arm 和 orders。每个获准子单按 order_id 给出准入后实际 Intent 的 intent_sha256 与独立 Tape。主动成交逐笔使用整数分和千万分之一元手续费，撤余需终报。未申报或拒绝的委托不能有回报。执行端须已独立证明同账户同盘口消耗、成交尺及源时序，账簿不重造盘口。
- end/日期.json 提供 date、marks（交易所、代码、元）和可空 index_total_return_bp。缺单户输入断该户后续链，缺共同日或终值断相应比较，不补零。篡改、无效时钟、证券错位及不完整终值报错。spot 入口没有期指回报输入，基差保留未知。正式运行前还需同版独立审查和真实同参准入。

每户日文件为 Continuous 的独立断点，仅留原机。result.json 按日记录差额、分母、外流与市场体制，缺一日即不报对应全期均值。完整数据也不自动获得正式资格。
