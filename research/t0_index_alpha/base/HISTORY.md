# 历史连续账户的日报验算

## 函数级复用评核

- 只核算 ledger.FILES 已签收的三个独立开发期日报。ledger.packet 和 reconcile 固定四日，不能推断中间净值连续，故另做全日历入口。先限定文件、尺寸和 SHA-256，先验日期键集合，再解析账户。复用 ledger.book、agree 和 require，补齐同构的 2% 现金开关账户。gate.publish 原子落盘，相同结果可重入。
- 固定 305adb2654cceff868eed57108dac061fd320843 的 因子/algobench/native/d5_twoway_ledger。沿用 cashbridge_grid、cashfive_grid 和 headfirst_grid 的 configs 与各自 report 的日报字段映射。原出表函数需要订单级底稿。日报只能核披露的算术和跨表对照。复用本检出同式 verify.hac，按 242 还原日单位。参照 cashbridge_report.excess_drawdown 复利计算相对收益回撤。
- 固定 reports/2026-12/2026-12-21-t0-live.md 的第 431、552、610、822 行。3% 现金开关对应 priority2_5_c3 与 base_only_c3，现金 5% 另报关单、前 2% 均分、前 5% 均分和保额扩股。头补 E 减 eq2，扩股 F 减 E，均为现金 3%。v14 C 单列。2% 现金 priority2 不能代替 W2。无 12 月 25 日 95/5 独立日报，不能认定其 +1.0922。固定映射后才计算，未新增试验。
- 仅本机匿名表，单进程标准库运算，数据共 308 日 × 16 条路径，重复路径用于交叉核验。无逐笔回放、拟合、账户重跑或远端访问。

## 原件和输出

从仓库根执行 `python -B -m research.t0_index_alpha.base.history`。仅打开 E:/MG/_TaskRuntime/sirui/active/t0-live-20261221/wangly/{cashbridge,cashfive,headfirst}/ 下的同名 -daily.csv。归档签名见 ledger.FILES 首个摘要。原版 calendar.txt 按每日期末尾 LF 验 129ea9b7588bf3cd48d049655cad98b529903941df38d1ea0b99ea0e72efad94。回执 calendar_sha256 另验日期间以 LF 分隔、末尾无换行的列表。

可重建的匿名回执位于本目录 .pytest_cache/history-308.json。将 T0IA_DAILY 设置为上面的 wangly 本机目录，按仓库规约用 scripts/run_windows_pytest.py 运行本目录 test_history.py 和 test_gate.py::test_vertical_daily_accounts。16 组披露栏含三组跨表重复，4928 个账户日不代表独立样本。

## 度量与证伪

- net 含基差，ex 在当日损益中减去基差。nav 按各自前收净值，rel 再减同日 index2000_bp。fixed 直接按当日净值变动除以一亿元，剔基差时先将 basis_bp 乘以各自前收净值还原为元。三类结果均按日等权，以 bp 计。沿用历史无外部出入金假设。剔基差和每腿加一跳均沿用原仓位路径。stress_ex 只对披露的日内成交腿加压。不能把 fixed 与原指数日收益直接相减。
- 年化跟踪误差按相对指数日收益样本标准差乘以 242 的平方根。最大回撤从 1 起算，按各自日收益序列复利，负值表示回落。相对回撤使用每日超额复利。HAC(5) 为逐日配对、未校正多重比较的历史区间。
- 任一文件身份、日期、前后净值、关单零残留、分项加总、同日指数或重复账户不合即停止。报告 0.6830 的核验允许四位小数舍入半单位。按 306 日删零、把基差留在分子或改用固定本金均改变估计量。分户日差不能由两户最终净值之差除以前收净值替代。
- 日报只含共同指数收益列，未独立取得指数原值、期货结算与换月序列。headfirst 未披露完整卖出金额及双端费用明细。三表不能检验原始选股时刻、逐笔成交、停牌可售股、底仓目标权重和跨日持仓真实性。

## 原策略输入边界

原生源目录为历史提交的 因子/algobench/native/d5_twoway_ledger。优先在 wangly 只读核查 run_cashbridge_server.sh 所指 /tmp/wangly-t0live-1221-r3/data/work 是否仍有签收件。本次未核远端存续。核对脚本内 d4b.scores、calendar.txt、codes.txt、prepare-audit.json、capacity-warmup.bin 五个 SHA，逐日验 projection、aligned、support、风险标记及基准、冲击、期指等输入，再核 flowaccount_report.EXPECTED_PREFUND_SHAS 的 pilot/full 各六份对照。头补另需原 sparelot 对照。历史脚本含构建和全期分支，不可直接整段运行。

若需重建，按 sz_native/prepare_d4b.py 与 base/sources.py 锚定 published/d4b-344-b0-predictions-20261207/ 的 morning-d4b-d-aware、morning-b0 和 validation，核键、掩码与折外覆盖。原预处理双通道还需 close 文件。混期来源必须源端拆分，尤其 IM 日结算和换月。禁止整表读后裁剪。

历史深市 N05 成员等权与完整中证 2000 指数不同。D 与 X 必须另在同一已签收底仓、同一公司行动、时钟、可售股、双端成本和期指路径规则下独立递推。D 还需按股日可用的预测时钟、折及成熟凭证。仅恢复归档分值不能取得交易资格。优先将旧输入验收安排在 wangly，实际股数账户在获准且所需输入齐备的库存原机运行。未获准不跨机传输。
