# 沪市公开撤退分、纯成交计入与余量被动性修正

1. 沪市定义从 `92203ac1fdc5f0b8aa54b30938515b67c805b779` 生效。C1 修正经典响应纯成交撤退，C2 将纯成交计入 f13、f33、f40、f42 两个 targetrepair 与 f36 价格分支，C3 将 f06/x06 改为入场前被动性。178 个源列更换定义和注册身份，实际有值变化也是 178 个；对应 px/act 或 shared 登记共 328 个新身份，其他身份保持。

2. 深市默认代码审计未变；r2 原代表集合 30 股 ×352列＝10,560 项逐位核对全部通过。

3. 全市场八个经典响应分量（f38、f41、f42 own/opp、f44–f47）的绝对差总和减少94.6769%；计入纯成交的五组分量（targetrepair含双列、f36为完整分量）减少89.2628%。px 30股相关0.841912→0.936341，族赢家变化20.3884%→9.6918%；act 30股相关0.841797→0.934292，族赢家变化20.4200%→9.8637%。全市场新union订单相关缺少可复用的逐订单原生数组，未以样本代替全市场；f51复合分量另列于根列指标。

附件入口：[逐列比较](2026-10-22-sse-public-retreat-pure-passivity-evidence/delivery/source-comparisons.csv)、[逐列归因](2026-10-22-sse-public-retreat-pure-passivity-evidence/delivery/column-attribution.csv)、[纯成交分支逐条审计](2026-10-22-sse-public-retreat-pure-passivity-evidence/delivery/pure-execution-branches.csv)、[证据说明](2026-10-22-sse-public-retreat-pure-passivity-evidence/README.md)。当前定义和身份登记在[列登记表](2026-10-21-sse-visible-v3-columns.csv)与[替换规则表](2026-10-21-sse-visible-v3-substitution-rules.csv)。

## 发布与执行状态

| 环节 | 状态 |
| --- | --- |
| 本地提交 | 数值定义92203ac1、正式验收70495bf2；报告提交SHA见发布回执 |
| GitHub推送 | 执行版本已核对远端；报告推送的独立核对见发布回执 |
| wenjie同步 | 正式计算70495bf2，订单归因09ec1cfa，最终登记87be6614；报告同步见发布回执 |
| 业务运行 | 2888股完成；市场公开5776遍，深市30股复核；另有三股归因9遍 |

[发布回执](2026-10-22-sse-public-retreat-pure-passivity-evidence/publication-receipt.json)分别记录本地提交、GitHub推送、wenjie快进同步和业务运行，推送不代替同步或运行。

## 正确性与版本

固定2026-06-30、szse-matching-episodes-v6、认证60分片与冻结R19。参考头SHA-256为 `620cbf9350f04c0aa59dc1f67e981ae55f18a82d8891ca72480fab458d06e05d`；分片由read_acceptance_receipt逐一校验。排除302132，Doris查询0。289项单元与回归测试通过；测试guard及日志另存。公开默认v4，`substitute_public_input(..., public_definition="v3")` 或 `FactorInputOptions(public_definition="v3", public_order_behavior=True, ...)` 显式复现历史，注册使用 `registration_rows(..., public_definition="v3")`。未改真实委托类型门、匹配图、回放或event_prestate。

未受C1–C3影响的 174 列在全部两版2888股逐位相同；其中原27股回归覆盖27股。第1、2类86列共496,736项与深市逐位相同。有限值比uint64位模式，双方NaN等价。

## 根分量改前与改后

下表将每个分量买卖两列、全部股票日的绝对差相加，逐项对照改前和改后；不同分量不共享量纲权重。详细的旧/新相对差、中位数、P99、最大值、影响占比与秩相关均在source-comparisons.csv，当前定义的根列指标列于随后表格。

| member | version | absolute_error_before | absolute_error_after | reduction |
| --- | --- | --- | --- | --- |
| f13_refresh_c | act | 5.7971981 | 2.2097677 | 0.61882143 |
| f13_refresh_c | px | 5.7971981 | 2.2097677 | 0.61882143 |
| f33_bbofollow_c | act | 5.0896718 | 0.68557462 | 0.86530082 |
| f33_bbofollow_c | px | 5.0896718 | 0.68557462 | 0.86530082 |
| f36_escalate_c | act | 60.378769 | 4.6564473 | 0.92287939 |
| f36_escalate_c | px | 60.378769 | 4.6564473 | 0.92287939 |
| f38_adaptive_c | act | 30.091788 | 6.463354 | 0.78521203 |
| f38_adaptive_c | px | 28.452311 | 2.3880683 | 0.91606769 |
| f40_iceberg_c | act | 116.39945 | 11.635928 | 0.90003451 |
| f40_iceberg_c | px | 116.39945 | 11.635928 | 0.90003451 |
| f41_reactive_c | act | 11.529614 | 2.4363558 | 0.78868714 |
| f41_reactive_c | px | 10.965869 | 0.95574505 | 0.91284366 |
| f42_bq_opp_c | act | 8.4946635 | 1.4155727 | 0.83335741 |
| f42_bq_opp_c | px | 6.9787242 | 0.63248554 | 0.90936946 |
| f42_bq_opp_targetrepair_c | act | 1.0716666 | 0.59973483 | 0.44037182 |
| f42_bq_opp_targetrepair_c | px | 1.0716666 | 0.59973483 | 0.44037182 |
| f42_bq_own_c | act | 14.77932 | 1.0519435 | 0.92882328 |
| f42_bq_own_c | px | 13.866181 | 0.34938642 | 0.97480298 |
| f42_bq_own_targetrepair_c | act | 1.3712962 | 0.62476652 | 0.54439709 |
| f42_bq_own_targetrepair_c | px | 1.3712962 | 0.62476652 | 0.54439709 |
| f44_deplete_c | act | 37.085368 | 9.5971348 | 0.74121506 |
| f44_deplete_c | px | 30.414465 | 3.2095797 | 0.89447193 |
| f45_spread_wid_c | act | 71.530147 | 0.092891343 | 0.99870137 |
| f45_spread_wid_c | px | 71.530147 | 0.092891343 | 0.99870137 |
| f46_imbflip_c | act | 4.4104736 | 0.53067834 | 0.8796777 |
| f46_imbflip_c | px | 4.0298982 | 0.29077835 | 0.92784474 |
| f47_voljump_c | act | 107.36566 | 0.12175265 | 0.998866 |
| f47_voljump_c | px | 107.36566 | 0.12175265 | 0.998866 |

相对差沿r2：|公开−深市|/max(|深市|,s)，s取深市有限绝对值中位数，零时取正绝对值中位数，全零取1。v4_vs_r2比较则将参照向量换成r2公开值。影响占比按逐位不同统计；秩相关为股票日截面Spearman。完整旧值/新值、方向和两版均保留，不省略恶化列。

| column | version | median | p99 | maximum | bitwise_changed_share | rank_correlation | absolute_error_reduction |
| --- | --- | --- | --- | --- | --- | --- | --- |
| f06_touchfleet_c__side_buy__den_all_orders__win_0930_0935 | px | 0 | 3.4969448e-16 | 6.5426888e-16 | 0.30193906 | 1 | 1 |
| f06_touchfleet_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 4.4488434e-16 | 9.2045755e-16 | 0.3715374 | 1 | 1 |
| f13_refresh_c__side_buy__den_all_orders__win_0930_0935 | px | 0.0081150104 | 0.080361327 | 0.69704069 | 0.8933518 | 0.99896873 | 0.58109359 |
| f13_refresh_c__side_sell__den_all_orders__win_0930_0935 | px | 0.0079198833 | 0.087582125 | 0.30676187 | 0.90477839 | 0.99892912 | 0.65110028 |
| f51_revcycle_c__side_buy__den_all_orders__win_0930_0935 | px | 0.0078234606 | 0.2053443 | 0.9305315 | 0.90443213 | 0.99630747 | 0.76845227 |
| f51_revcycle_c__side_sell__den_all_orders__win_0930_0935 | px | 0.0068414005 | 0.20792829 | 0.4326485 | 0.92139889 | 0.99564698 | 0.78634394 |
| f33_bbofollow_c__side_buy__den_all_orders__win_0930_0935 | px | 1.2339445e-06 | 0.66610494 | 4.3529234 | 0.80263158 | 0.98723928 | 0.84081723 |
| f33_bbofollow_c__side_sell__den_all_orders__win_0930_0935 | px | 1.738802e-06 | 0.47031077 | 2.6203764 | 0.84279778 | 0.99217037 | 0.88093926 |
| f36_escalate_c__side_buy__den_all_orders__win_0930_0935 | px | 0.01042589 | 0.18164966 | 1.6459985 | 0.94979224 | 0.99823158 | 0.91217845 |
| f36_escalate_c__side_sell__den_all_orders__win_0930_0935 | px | 0.0084979131 | 0.11266832 | 0.55139383 | 0.95256233 | 0.99862097 | 0.9324461 |
| f38_adaptive_c__side_buy__den_all_orders__win_0930_0935 | px | 0.021493832 | 0.23352343 | 1.5473668 | 0.90270083 | 0.99822897 | 0.91534745 |
| f38_adaptive_c__side_sell__den_all_orders__win_0930_0935 | px | 0.021596467 | 0.18222793 | 1.3504968 | 0.91897507 | 0.99833763 | 0.91674361 |
| f40_iceberg_c__side_buy__den_all_orders__win_0930_0935 | px | 0.013279779 | 0.11124981 | 0.22404512 | 0.98372576 | 0.99851641 | 0.90284731 |
| f40_iceberg_c__side_sell__den_all_orders__win_0930_0935 | px | 0.013773506 | 0.11131187 | 0.47030326 | 0.97576177 | 0.99885182 | 0.89681494 |
| f41_reactive_c__side_buy__den_all_orders__win_0930_0935 | px | 0.014815054 | 0.32819912 | 1.6668487 | 0.79085873 | 0.99754741 | 0.91359369 |
| f41_reactive_c__side_sell__den_all_orders__win_0930_0935 | px | 0.014941989 | 0.24868495 | 2.4371069 | 0.81336565 | 0.99802122 | 0.91207575 |
| f42_bq_own_c__side_buy__den_all_orders__win_0930_0935 | px | 0.0054178078 | 0.064606922 | 0.17742029 | 0.7648892 | 0.99984152 | 0.97673771 |
| f42_bq_own_c__side_sell__den_all_orders__win_0930_0935 | px | 0.0054849594 | 0.05605493 | 0.14127427 | 0.7998615 | 0.99985556 | 0.97276374 |
| f42_bq_opp_c__side_buy__den_all_orders__win_0930_0935 | px | 0.0075652527 | 0.1038931 | 0.24721279 | 0.75242382 | 0.99970801 | 0.91550281 |
| f42_bq_opp_c__side_sell__den_all_orders__win_0930_0935 | px | 0.0079986329 | 0.068929168 | 0.32418931 | 0.79639889 | 0.99972426 | 0.9035901 |
| f42_bq_own_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | px | 0.00091049423 | 0.012718783 | 0.047472541 | 0.73060942 | 0.99998973 | 0 |
| f42_bq_own_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | px | 0.0011189901 | 0.012543186 | 0.049244576 | 0.75554017 | 0.99998838 | 0 |
| f42_bq_opp_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | px | 0.00072983468 | 0.011937558 | 0.061469032 | 0.69529086 | 0.99998853 | 0 |
| f42_bq_opp_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | px | 0.0010817488 | 0.010844564 | 0.043470289 | 0.75069252 | 0.99998747 | 0 |
| f42_bq_own_targetrepair_c__side_buy__den_all_orders__win_0930_0935 | px | 0.0012060337 | 0.19673402 | 0.61916474 | 0.5034626 | 0.99853883 | 0.50824505 |
| f42_bq_own_targetrepair_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 0.19282791 | 0.38159423 | 0.49515235 | 0.99810766 | 0.57695088 |
| f42_bq_opp_targetrepair_c__side_buy__den_all_orders__win_0930_0935 | px | 0 | 0.27530057 | 0.76493911 | 0.47126039 | 0.99717473 | 0.37796873 |
| f42_bq_opp_targetrepair_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 0.22785632 | 0.46156092 | 0.49411357 | 0.99711823 | 0.49075188 |
| f44_deplete_c__side_buy__den_all_orders__win_0930_0935 | px | 0.010169635 | 0.083692728 | 0.24267552 | 0.89958449 | 0.99969303 | 0.90180701 |
| f44_deplete_c__side_sell__den_all_orders__win_0930_0935 | px | 0.010903336 | 0.068667951 | 0.24229007 | 0.91239612 | 0.99968367 | 0.88678245 |
| f44_deplete_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | px | 0 | 0.014557632 | 0.059158505 | 0.42520776 | 0.99997768 | 0 |
| f44_deplete_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 0.011139633 | 0.052760316 | 0.41793629 | 0.99997508 | 0 |
| f45_spread_nar_c__side_buy__den_all_orders__win_0930_0935 | px | 0.012593394 | 0.10420057 | 0.28508292 | 0.86322715 | 0.99970811 | 0 |
| f45_spread_nar_c__side_sell__den_all_orders__win_0930_0935 | px | 0.013386003 | 0.098019384 | 0.50104914 | 0.87880886 | 0.99960639 | 0 |
| f45_spread_wid_c__side_buy__den_all_orders__win_0930_0935 | px | 0 | 0.028853724 | 0.22902669 | 0.29605263 | 0.99993875 | 0.99882913 |
| f45_spread_wid_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 0.040642327 | 0.3085048 | 0.31752078 | 0.99990931 | 0.99857209 |
| f45_spread_nar_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | px | 0 | 0.10741235 | 0.38579363 | 0.35872576 | 0.99968844 | 0 |
| f45_spread_nar_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 0.058790817 | 0.41219912 | 0.34660665 | 0.99979299 | 0 |
| f45_spread_wid_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | px | 0 | 0.0018678658 | 0.0071532647 | 0.14819945 | 0.99999969 | 0 |
| f45_spread_wid_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 0.0020364663 | 0.010978047 | 0.1617036 | 0.99999944 | 0 |
| f46_imbflip_c__side_buy__den_all_orders__win_0930_0935 | px | 0.0058765912 | 0.13410436 | 0.74310343 | 0.75588643 | 0.99960656 | 0.93074504 |
| f46_imbflip_c__side_sell__den_all_orders__win_0930_0935 | px | 0.0067405887 | 0.12460835 | 0.43329033 | 0.77423823 | 0.99971576 | 0.92468988 |
| f46_imbflip_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | px | 0.00056394632 | 0.014435854 | 0.057206892 | 0.64473684 | 0.9999859 | 0 |
| f46_imbflip_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | px | 0.00082634202 | 0.013964122 | 0.051629145 | 0.67139889 | 0.99998279 | 0 |
| f47_voljump_c__side_buy__den_all_orders__win_0930_0935 | px | 0 | 0.02791121 | 0.42785543 | 0.32063712 | 0.99989892 | 0.99892275 |
| f47_voljump_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 0.035093505 | 0.22081966 | 0.32860111 | 0.99993833 | 0.99881047 |
| f47_voljump_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | px | 0 | 0.0014734813 | 0.0057450919 | 0.19252078 | 0.99999959 | 0 |
| f47_voljump_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | px | 0 | 0.0019253912 | 0.0066552274 | 0.1949446 | 0.99999909 | 0 |
| f06_touchfleet_c__side_buy__den_all_orders__win_0930_0935 | act | 0 | 3.4969448e-16 | 6.5426888e-16 | 0.30193906 | 1 | 1 |
| f06_touchfleet_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 4.4488434e-16 | 9.2045755e-16 | 0.3715374 | 1 | 1 |
| f13_refresh_c__side_buy__den_all_orders__win_0930_0935 | act | 0.0081150104 | 0.080361327 | 0.69704069 | 0.8933518 | 0.99896873 | 0.58109359 |
| f13_refresh_c__side_sell__den_all_orders__win_0930_0935 | act | 0.0079198833 | 0.087582125 | 0.30676187 | 0.90477839 | 0.99892912 | 0.65110028 |
| f51_revcycle_c__side_buy__den_all_orders__win_0930_0935 | act | 0.03107401 | 0.22314509 | 1.0597245 | 0.97056787 | 0.99673925 | 0.60504465 |
| f51_revcycle_c__side_sell__den_all_orders__win_0930_0935 | act | 0.034684531 | 0.22440161 | 0.51635229 | 0.97957064 | 0.99647574 | 0.59470877 |
| f33_bbofollow_c__side_buy__den_all_orders__win_0930_0935 | act | 1.2339445e-06 | 0.66610494 | 4.3529234 | 0.80263158 | 0.98723928 | 0.84081723 |
| f33_bbofollow_c__side_sell__den_all_orders__win_0930_0935 | act | 1.738802e-06 | 0.47031077 | 2.6203764 | 0.84279778 | 0.99217037 | 0.88093926 |
| f36_escalate_c__side_buy__den_all_orders__win_0930_0935 | act | 0.01042589 | 0.18164966 | 1.6459985 | 0.94979224 | 0.99823158 | 0.91217845 |
| f36_escalate_c__side_sell__den_all_orders__win_0930_0935 | act | 0.0084979131 | 0.11266832 | 0.55139383 | 0.95256233 | 0.99862097 | 0.9324461 |
| f38_adaptive_c__side_buy__den_all_orders__win_0930_0935 | act | 0.077018157 | 0.52159571 | 1.8413474 | 0.96918283 | 0.99678982 | 0.79963465 |
| f38_adaptive_c__side_sell__den_all_orders__win_0930_0935 | act | 0.097370165 | 0.42164906 | 1.3872955 | 0.97957064 | 0.99598519 | 0.7719035 |
| f40_iceberg_c__side_buy__den_all_orders__win_0930_0935 | act | 0.013279779 | 0.11124981 | 0.22404512 | 0.98372576 | 0.99851641 | 0.90284731 |
| f40_iceberg_c__side_sell__den_all_orders__win_0930_0935 | act | 0.013773506 | 0.11131187 | 0.47030326 | 0.97576177 | 0.99885182 | 0.89681494 |
| f41_reactive_c__side_buy__den_all_orders__win_0930_0935 | act | 0.06081361 | 0.60903854 | 2.1171556 | 0.9151662 | 0.99613957 | 0.80274001 |
| f41_reactive_c__side_sell__den_all_orders__win_0930_0935 | act | 0.078001542 | 0.48074971 | 2.4601779 | 0.94909972 | 0.99593055 | 0.7745101 |
| f42_bq_own_c__side_buy__den_all_orders__win_0930_0935 | act | 0.021858195 | 0.1512879 | 0.39598336 | 0.87361496 | 0.99954207 | 0.93994853 |
| f42_bq_own_c__side_sell__den_all_orders__win_0930_0935 | act | 0.026215498 | 0.16361638 | 0.38596035 | 0.92105263 | 0.99931723 | 0.91740055 |
| f42_bq_opp_c__side_buy__den_all_orders__win_0930_0935 | act | 0.023173689 | 0.18868 | 0.43221188 | 0.8566482 | 0.99936521 | 0.85644538 |
| f42_bq_opp_c__side_sell__den_all_orders__win_0930_0935 | act | 0.028760224 | 0.16718723 | 0.45152858 | 0.91551247 | 0.99920409 | 0.81274921 |
| f42_bq_own_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | act | 0.0077455146 | 0.052639191 | 0.17127523 | 0.85180055 | 0.99989262 | 0 |
| f42_bq_own_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | act | 0.01261937 | 0.073219685 | 0.15678327 | 0.89958449 | 0.9997623 | 0 |
| f42_bq_opp_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | act | 0.0057044236 | 0.048278087 | 0.15112142 | 0.82721607 | 0.99989719 | 0 |
| f42_bq_opp_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | act | 0.010562327 | 0.055192075 | 0.11296661 | 0.89923823 | 0.99982912 | 0 |
| f42_bq_own_targetrepair_c__side_buy__den_all_orders__win_0930_0935 | act | 0.0012060337 | 0.19673402 | 0.61916474 | 0.5034626 | 0.99853883 | 0.50824505 |
| f42_bq_own_targetrepair_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 0.19282791 | 0.38159423 | 0.49515235 | 0.99810766 | 0.57695088 |
| f42_bq_opp_targetrepair_c__side_buy__den_all_orders__win_0930_0935 | act | 0 | 0.27530057 | 0.76493911 | 0.47126039 | 0.99717473 | 0.37796873 |
| f42_bq_opp_targetrepair_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 0.22785632 | 0.46156092 | 0.49411357 | 0.99711823 | 0.49075188 |
| f44_deplete_c__side_buy__den_all_orders__win_0930_0935 | act | 0.035716588 | 0.22317497 | 0.52433431 | 0.96537396 | 0.99884857 | 0.77427953 |
| f44_deplete_c__side_sell__den_all_orders__win_0930_0935 | act | 0.04974264 | 0.22368902 | 0.33003313 | 0.97853186 | 0.99823339 | 0.70942344 |
| f44_deplete_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | act | 0 | 0.014557632 | 0.059158505 | 0.42728532 | 0.99997763 | 0 |
| f44_deplete_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 0.011139633 | 0.052760316 | 0.42174515 | 0.9999749 | 0 |
| f45_spread_nar_c__side_buy__den_all_orders__win_0930_0935 | act | 0.031695275 | 0.19591804 | 0.36079641 | 0.93144044 | 0.99942205 | 0 |
| f45_spread_nar_c__side_sell__den_all_orders__win_0930_0935 | act | 0.042921195 | 0.19990262 | 0.35528061 | 0.95429363 | 0.99913199 | 0 |
| f45_spread_wid_c__side_buy__den_all_orders__win_0930_0935 | act | 0 | 0.028853724 | 0.22902669 | 0.29605263 | 0.99993875 | 0.99882913 |
| f45_spread_wid_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 0.040642327 | 0.3085048 | 0.31752078 | 0.99990931 | 0.99857209 |
| f45_spread_nar_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | act | 0 | 0.10741235 | 0.38579363 | 0.36114958 | 0.99968831 | 0 |
| f45_spread_nar_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 0.058790817 | 0.41219912 | 0.35076177 | 0.99979245 | 0 |
| f45_spread_wid_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | act | 0 | 0.0018678658 | 0.0071532647 | 0.14819945 | 0.99999969 | 0 |
| f45_spread_wid_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 0.0020364663 | 0.010978047 | 0.1617036 | 0.99999944 | 0 |
| f46_imbflip_c__side_buy__den_all_orders__win_0930_0935 | act | 0.016973222 | 0.23978074 | 1.1400197 | 0.86357341 | 0.99924776 | 0.88767222 |
| f46_imbflip_c__side_sell__den_all_orders__win_0930_0935 | act | 0.02144326 | 0.24005603 | 0.50159805 | 0.90616343 | 0.99930578 | 0.87113789 |
| f46_imbflip_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | act | 0.0056618536 | 0.063781022 | 0.13644833 | 0.78774238 | 0.99984315 | 0 |
| f46_imbflip_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | act | 0.0088234069 | 0.066453735 | 0.1377013 | 0.85041551 | 0.99974621 | 0 |
| f47_voljump_c__side_buy__den_all_orders__win_0930_0935 | act | 0 | 0.02791121 | 0.42785543 | 0.32063712 | 0.99989892 | 0.99892275 |
| f47_voljump_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 0.035093505 | 0.22081966 | 0.32860111 | 0.99993833 | 0.99881047 |
| f47_voljump_eventmatch_c__side_buy__den_all_orders__win_0930_0935 | act | 0 | 0.0014734813 | 0.0057450919 | 0.19252078 | 0.99999959 | 0 |
| f47_voljump_eventmatch_c__side_sell__den_all_orders__win_0930_0935 | act | 0 | 0.0019253912 | 0.0066552274 | 0.1949446 | 0.99999909 | 0 |

## 纯成交计入

pure-contributions.csv给出正式聚合入口的有效源得分：已执行生命周期与观察期处理，尚未按方向和订单分母归约。正分纯成交订单数与分数在聚合订单轴统计，尚未施加最终count_base和方向掩码，不能直接当作具体股票日列的分子订单数。f36为完整分量，不能把主动性分支也算成新增价格分支。r2原生存储的五分量纯成交分数独立列出；订单数跨分量或版本不可相加。原价格/数量核及匹配公式保持。

## 第3类逐列归因与残差

共有18个列×版本触发“秩相关<0.99或相对差中位数>0.1”。class3-attribution-required.csv逐列登记，column-attribution.csv逐行对应。在000001、300577、300750上额外运行native/px/act共9遍，分别与已保存的正式向量核对9×352＝3,168项逐位相同；观察钩子不改变返回对象或评分。它们是必要的三股归因诊断，不计作市场两遍或新的深市全市场。

| member | side | version | median | rank |
| --- | --- | --- | --- | --- |
| f16_queueimp_same_c | buy | px | 0 | 0.94365329 |
| f16_queueimp_same_c | sell | px | 0 | 0.95023858 |
| f16_frontkeep_c | buy | px | 0 | 0.93328718 |
| f16_frontkeep_c | sell | px | 0 | 0.94442444 |
| f16_priorityworse_c | buy | px | 0.097597929 | 0.97869189 |
| f16_priorityworse_c | sell | px | 0.11744959 | 0.98220319 |
| f33_bbofollow_c | buy | px | 1.2339445e-06 | 0.98723928 |
| f16_queueimp_same_c | buy | act | 0 | 0.94365329 |
| f16_queueimp_same_c | sell | act | 0 | 0.95023858 |
| f16_frontkeep_c | buy | act | 0 | 0.93328718 |
| f16_frontkeep_c | sell | act | 0 | 0.94442444 |
| f16_priorityworse_c | buy | act | 0.097597929 | 0.97869189 |
| f16_priorityworse_c | sell | act | 0.11744959 | 0.98220319 |
| f33_bbofollow_c | buy | act | 1.2339445e-06 | 0.98723928 |
| f76_algo_trend8_align_eventmatch_c | buy | act | 0.11081843 | 0.9907717 |
| f76_algo_trend8_align_eventmatch_c | sell | act | 0.13520344 | 0.98588673 |
| f78_algo_trend32_align_eventmatch_c | buy | act | 0.10927436 | 0.99068761 |
| f78_algo_trend32_align_eventmatch_c | sell | act | 0.13650171 | 0.98615367 |

directional-order-decomposition.csv.gz按具体列和方向给订单数、带符号与绝对贡献差。上层按(新U−旧U)×旧X＋新U×(新X−旧X)拆分；union进一步分成六成员排除和保留成员得分传播。另列经济订单/目的活动分母、族排序、零活动边界及浮点闭合余量。乘子仅在非零源得分上可恢复时，零边界保留为联合项，不分摊成单一原因。基础成员按真实类型、pX/原价、Qv、首消息、挂出价及未解释源订单分差分组。算术分解精确闭合，但观察到的字段差别不冒称唯一根因。30股有效源订单分数补充在order-score-differences.csv.gz，r2完整市场f16候选级归因另存。

没有非零诊断样本覆盖的触发列、以及无法继续解释的订单残差，独立标为unattributed，不并入其他原因。因此未解释残差仍未完成唯一归因验收。本轮没有新增真实缓存隐藏字段扰动，也没有重跑深市全市场。

## union A

下表30股新旧结果使用相同股票集合；全市场旧值另列。L/P/C/R族内成员赢家相对深市的变化、分母和排除六成员后的变化在union.json逐族保存，所有族全零为无证据。r2未保存逐族成员赢家充分统计，因此逐族表报告新定义对深市的差别，不能当作逐族改前/改后比较。

| version | scope | orders | correlation | family_changed_share |
| --- | --- | --- | --- | --- |
| px | r2_full_market | 14079004 | 0.91276813 | 0.17464005 |
| px | r2_same_sample30 | 496773 | 0.84191157 | 0.20388387 |
| px | new_sample30 | 496773 | 0.93634104 | 0.096917506 |
| act | r2_full_market | 14079004 | 0.91252198 | 0.17499647 |
| act | r2_same_sample30 | 496773 | 0.84179712 | 0.20419991 |
| act | new_sample30 | 496773 | 0.93429167 | 0.098636601 |

| version | family | eligible | changed | share |
| --- | --- | --- | --- | --- |
| px | L | 74198 | 0 | 0 |
| px | P | 186271 | 60752 | 0.32614846 |
| px | C | 331922 | 25811 | 0.077762245 |
| px | R | 193442 | 20621 | 0.10660043 |
| act | L | 74198 | 0 | 0 |
| act | P | 186271 | 60752 | 0.32614846 |
| act | C | 331922 | 25813 | 0.077768271 |
| act | R | 194782 | 25799 | 0.13245064 |

r2的[退役准备凭证](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/closeout-prepared.json)和[收尾凭证](2026-10-21-open5m-queue-f16-dm-decisions-r2-evidence/closeout.json)记录了逐订单union比较临时材料的删除；本轮现场也确认原热目录不存在。股票日向量和旧union充分统计不包含“原生订单分数×当前公开订单分数”的交叉乘积。本轮不重跑深市全市场，因此当前全市场订单相关与族赢家变化保留为未验证；不把30股数字标成2,888股验收。

## 耗时、核数与存储

guard实际墙钟3812.186秒，冻结2699.882秒，有效墙钟1112.304秒；总CPU10257.870秒，平均有效核数9.2222。业务退出前约5分钟（实测293.234秒）平均0.8671核，即16核额度的5.42%；最后一条采样距业务退出1.277秒。该范围包含最终分片保存，计算池尾段另列。峰值54,510,833,664字节；100GiB硬上限。

| code | version | wall_seconds | cpu_seconds |
| --- | --- | --- | --- |
| 000725 | act | 274.98019 | 274.94997 |
| 000725 | native | 326.31305 | 325.93388 |
| 000725 | px | 261.32878 | 260.95756 |

000725任务内顺序执行原生代表股复核、px、act三遍；其他股票完成后只剩这一个股级任务。保留一股一任务的调度单位，因此尾段核数下降，未按速度门判定成败。

含输入、30股原生复核、公开计算和持久化的市场批次吞吐为2.5964股/有效秒，公开引擎次数为5.1928遍/有效秒；该分母不是纯公开评分耗时。

另列三股订单归因：guard墙钟115.527秒、CPU112.283秒、峰值15,959,293,952字节；3个股级进程，合计9遍，不混入市场5776遍。

一股一任务，以r2保存的px/act总CPU秒数降序派发，000725优先且现场确认为第一个开始；每进程原生线程1，16个worker，公共16GiB＋每worker4GiB的保守准入预算80GiB。采用CPU耗时衡量计算负荷，避免共享IO等待改变重股顺序。早盘冻结经helper确认，09:35解冻后继续；本轮没有速度门。原始缓存与r2向量留在wenjie，产物仅压缩向量、摘要及有界证据；不创建worktree或新的逐笔缓存。

正式分片和本地68项导出证据均已回读核对。重复检查点的2,880条记录与规范full结果完全相同，删除其头、分片及已回读的写入探针，共29,850,839字节；未删除原始缓存或r2。任务前缀最终保留40,052,560字节，低于64MiB预算；本任务guard scope、定时器和guard暂存均无遗留，复查日2026-11-22。个人ext4读数6,598,380/10,000,000KiB；两个不可stat的tmpfs挂载告警不影响该ext4读数。S3实时可靠配额仍不可得，以上是任务前缀逻辑字节，不是S3物理可用容量。凭证见[存储收尾](2026-10-22-sse-public-retreat-pure-passivity-evidence/delivery/storage-closeout.json)。

所有可控主会话模型配置及实际turn_context为gpt-6.1-sol/xhigh；无子代理或业务模型调用。应用内部不可逐调用覆盖的辅助调用不在此证明范围。wangly未连接、同步或运行。
