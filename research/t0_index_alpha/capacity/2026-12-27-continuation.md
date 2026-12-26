# 中证 2000 余下 190 个前交易日的复验与交接

## 签收边界

只在本机执行模拟和签收件核验。真实续跑未授权。旧代码、日期白名单、W20 和 W22 的 execution_authorized=false 均保留。新入口没有实取命令行开关。

| 原件 | 固定身份 |
|---|---|
| 原提交 | 1dadafaaca8f7431e966df6299ef36f6e4ba4799 |
| W20 计划 | efb4baa70b254230249e6e5b98e6d661c5177d6c078af714a66ac372b4811cdb |
| W22 registration.json | 2a53e92c9bea55622aef23aa24bc1598bafdf185201a310e10c2d3bfeb6a719c |
| W22 anonymous.json | 204c01be22a284bda269acc32ea9428c04706bc6b88acefe1126e2e2073f7d53 |
| W22 remaining.json | 40a4d481f302b785bfce47c3b4b62bf86503b3db89eab7b3099af5906aba179d |

continue_priors.schedule 复用 native_priors.frozen，按 W20 条件页 [4:] 重建 W22 留机清单并校验实际字节摘要。首五个决策日为 2024-10-09、10、11、14、15，对应前日 08、09、10、11、14。逐页严格核日期、单指数及唯一交易所键。旧 104 日区间、109 日模型、114 日并集各自保留。W22 增至 118 日的仅为日期并集，仍缺急涨 5/11 日。2025-03-31 的 7 个北交所键只保留在 W22 同版来源。没有补成分、补零或归一。单位为比例假设，历史发布、实收、修订时刻、实际交收可卖和账户终值均未知。

## 本机复算

按同目录 2026-12-27-prior-gaps.md 的本机复算段运行至 PYTHONPATH 设置。使用独立的新 $out 和指定的 $r。仅需本机签收件和固定 Git 对象。join、exec、factor 取 71e336c9e5cbd002295648813cd1fb5219733bbf，model 取 6204e8b5e715e55b8f26ae29dfa0acc6d0f4a73a，ledger 取 4e34b251b09293ea5e705cd3180b6405ee27a2f1，base 取 332f937e43adeb09565baf8b6bc3c65066eed93d，base 的上级目录也须在 Python 搜索路径中。

```powershell
$mod='research.t0_index_alpha.capacity.continue_priors'
foreach($phase in 'simulate','simulate','verify'){
    & $py -B -m $mod $phase --task "$r" --output "$out/run"
    if($LASTEXITCODE){throw $phase}
}
& $py -B scripts/run_windows_pytest.py --log "$out/suite.log" --timeout 300 -- "$p" -p no:cacheprovider -q --tb=short --basetemp "$out/suite-temp"
```

预期 190、0、0 次模拟调用。每页 2,000 行，包含换码、沪深及北交所、空值和零值。simulation.json 的 SHA256 为 0c7b553126f102f6183de5ac48fe6b1fbcfacddf19e2fb5c4f85fdddec66818d。模拟结果不可当作已取得的历史日片。

## 原机只读复验

待独立获租后，在 wenjie 独立检出本提交并挂入上述固定依赖。按项目 guard 的默认 heavy_task 单重锁、1600% CPU、100G、swap 0 运行以下业务命令，不加载账户配置。固定原件目录为 /tmp/wenjie-t0ia-capacity-w22。该命令验原注册、首页、四份请求占位、四份日片、逐页回执、余日清单及匿名结果。沿用旧版 run_gate 的无 source 路径，保留原提交身份，不执行已过租约的旧实取入口。

```bash
python -B -m research.t0_index_alpha.capacity.continue_priors gate-replay
```

## 预算与停止条件

W22 规范化响应 631,245 B，归档 632,397 B，额度差合计 41,283 B，有两页差为零。逐页取响应、归档与额度差三者最大值，起始累计 632,397 B。每次调用前核剩余额度和累计预算，预留 2 MiB，累计上限取 64 MiB 和外部配额上限中较小者。若每次耗尽预留，只够再取 31 页。按 W22 最大单页估计，四页与余页合计 31,325,757 B。按四页墙钟线性估计余页约 811 秒，按 625,000 B/s 预留的串行等待合计约 638 秒。均非保证值。超过三分钟须按项目 watch_remote_exit.py 和原生退出回调托管，长任务依规验准入，严禁据此估算收益。

## 独立审阅与未来单日入口

1. 审核 continue_priors.read_gate、schedule 和 _local 的信任链。当前轮只核本机脱敏签收和合成四页只读反例，未在原机执行新版本。
2. 审核 prior_authority.validate、_proof、host 和 NativeSession。真实入口仅供外部主控在新授权内调用 prior_authority.execute(directory, revision)，revision 必须是实际部署并独立审阅通过的完整 Git SHA。只允许固定原机工作目录 /tmp/wenjie-t0ia-capacity-continuation/repo。默认关闭。控制目录及 approved.json 须由独立主体持有且运行账户不可写。该受保护交接条件在本轮未核实，不得自行建锚或变更权限。approved.json 给出 grant 与 review 两个外部文件的 SHA256。grant.json、review.json 字段及拒绝规则见 validate，审阅件须使用 day_source.encode 的规范字节。不得用本轮派单、模拟凭证或自填参数放行。
3. 复核 grant 中的目标、日期、起止时间、独立审阅、账户、保护窗、单重锁、内存及托管。首次单页以 prefix=0、stop=1、prefix_sha256=continue_priors.initial_pin() 为范围，后续 prefix 为已验连续页数，stop 为允许达到的绝对页数。断点续接须由主控独立核准上一页 seal.json 的 SHA256。源端同日校验、SDK 源码及连接库、额度、单连接间隔沿用 W8 与 W22。不得为重入改动原始文件。
4. 审核 run、_prefix、_request、_consume。请求前独占持久化，返回后回读。预算不足、不可验证占位、同日异版、跨日、断网、额度不明、空响应、超限均停止。完整缓存位于原机 cache，模拟位于本机 synthetic。异常、证券级内容和账户余额不得出机。完整验签可用 verify_completed(root, expected)，只接受外部锁定的 anonymous.json 摘要。
5. 逐页核对 gap_archive.load_for_join、join.relay_days.weights.table、gap_archive.for_model 和 model.exposure.state。按市场保留缺股、零、空值，拒绝混版和证券重复。正式资格及可卖性不随日期覆盖自动提升。
