# 深市 344 基准登记：szse344-baseline-v1

按 [R1–R3 计划](../../PLAN/2026-11-08-model-szse344-baseline-registration.md)及 [D19–D23](../../decisions/2026-11-03-szse344-model-design.md)登记已签收对象。登记引用原签收对象。R3 归约已签收的逐日两腿，补全 A。完整机器可读登记见[同名 JSON](2026-11-08-model-szse344-baseline-registration.json)。

## 身份与冻结配置

- 合同版本：`szse344_multih_v2`。
- 合同指纹：`55752d4523d31665b4160f367a17383b09497228fc90c9d8d24ceb5b9d8804d5`。
- 输入指纹：`75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5`。
- 成员清单：`szse344-d19-members-v1`；逻辑哈希 `cc3d1008ec6814162967e6fa805a0083d17b808239ce37140e8cdfbe7dc82267`。
- 特征 344 列；方法 `R1-a0-full_no_decay`，学习率 0.10；种子 20260918、20260919、20260920、20260921、20260922；15 折。
- 每个周期 5 套树 × 5 个种子，共 25 个最终模型，预测等权平均。已存预测为 float32，集成均值用 float64。
- D20 的 D18 核对结果为 `unchanged`：成员和冻结轮数沿用 D19。

| 周期 | 树 ID | 冻结轮数 |
| --- | --- | ---: |
| 11:30 | `t330-5173e747443d3aa7` | 110 |
| 11:30 | `t330-40ba810a472e4896` | 170 |
| 11:30 | `t330-f3f937c924b1bf58` | 60 |
| 11:30 | `t330-210170a794dc5a4c` | 50 |
| 11:30 | `t330-e77755d77e29752f` | 60 |
| 收盘 | `t330-25e7bb54e67326f1` | 90 |
| 收盘 | `t330-8f0ac4eb66eaa045` | 100 |
| 收盘 | `t330-e77755d77e29752f` | 60 |
| 收盘 | `t330-34e9f4cf59dcf568` | 50 |
| 收盘 | `t330-8163f87e94fa3686` | 110 |

## 代码与证据

| 阶段 | 完整代码 SHA |
| --- | --- |
| T1_members | `093de42e9a3bdf204d4097a06d77ee52497caed3` |
| T2_oof | `cff61cabf9f047c9c6be9f89cb818ed17bcf92ba` |
| T3_T5_models_and_test | `1998919617530c211901368aa3f381c265e9ce6e` |
| D23_R3 | `b441d5c91cb0571420158346a774d5c4510fa827` |
| D20_evaluation | `2c9c55556f40767eac7f98ce6372e1017fe78b0b` |

计划及决策依据版本：`3b9272d7786c189635ee8aeaa6598b0a91dbfc76`。D20 报告与证据版本：`d32792e40f9f620113aa3da33900636993c890d1`。
成绩逐项摘自 [D20 证据](2026-11-08-model-szse344-absolute-returns-evidence.json)的 `evaluation[*].ensemble.metrics`（`subset=all, strategy=L`），已与 wangly 的 D20 `result.json` 原值比对一致；L 沿用原收益、Sharpe 和 t。D20 证据的 Git blob SHA-256：`bf26a4ab7bd51f60ee9900d847fd9533246f450c5425473c1ea759a027f56723`。

## 日期与评价口径

| 集合 | 日期范围 | 交易日数 |
| --- | --- | ---: |
| Development 最终拟合 | 2024-01-02 至 2025-09-30 | 425 |
| Development OOF | 2024-07-01 至 2025-09-30 | 308 |
| test 已看段 | 2025-10-09 至 2026-06-30 | 176 |
| test 未看段 | 2026-07-01 至 2026-10-30 | 82 |

L 按 D20 使用对手价绝对收益：出场买一时间加权均价 ÷ 入场卖一时间加权均价 − 1，每笔等权，不减基准。不再单独报告 S。D23 为多空两腿各分配一半资金。每日 A_q = (L_{q/2} + S_{q/2}) / 2，两腿各按实际成交股票等权，股数不等的日子也纳入。入选但全部不可交易的一腿沿用 0，有头寸但缺估值的一腿沿用缺失。全市场同期中间价收益、超额 L、中间价 L 都是事后统计列，只报告，不参与选优或新因子比较。

## 全市场集成成绩

每格为收益均值（bp） / 年化 Sharpe / t。数值保留两位小数；JSON 保留 D20 的 L 和 D23 的 A 原始数值。

| 阶段 | 周期 | 日数 | L1 | L5 | L10 | L20 | A1 | A5 | A10 | A20 |
| --- | --- | ---: | --- | --- | --- | --- | --- | --- | --- | --- |
| Development OOF | 11:30 | 308 | 72.05 / 7.36 / 8.14 | 38.25 / 5.07 / 5.60 | 25.89 / 3.64 / 4.03 | 17.35 / 2.53 / 2.79 | 48.02 / 8.91 / 9.85 | 9.05 / 2.72 / 3.01 | 0.95 / 0.34 / 0.38 | -4.63 / -2.01 / -2.22 |
| Development OOF | 收盘 | 308 | 61.87 / 5.08 / 5.61 | 34.02 / 3.25 / 3.59 | 23.21 / 2.28 / 2.52 | 14.98 / 1.52 / 1.68 | 72.93 / 11.34 / 12.53 | 23.80 / 6.60 / 7.30 | 9.08 / 2.98 / 3.29 | 0.37 / 0.14 / 0.16 |
| test 已看段 | 11:30 | 176 | 29.10 / 3.30 / 2.75 | 17.18 / 2.50 / 2.09 | 11.68 / 1.82 / 1.52 | 5.14 / 0.87 / 0.73 | 23.02 / 4.33 / 3.62 | 5.00 / 1.42 / 1.19 | 1.00 / 0.30 / 0.25 | -1.68 / -0.56 / -0.47 |
| test 已看段 | 收盘 | 176 | 32.34 / 3.03 / 2.53 | 21.87 / 2.46 / 2.05 | 15.89 / 1.88 / 1.57 | 9.59 / 1.21 / 1.01 | 46.53 / 7.80 / 6.52 | 15.67 / 3.92 / 3.28 | 8.31 / 2.31 / 1.93 | 3.10 / 0.96 / 0.80 |
| test 未看段 | 11:30 | 82 | 12.60 / 1.37 / 0.78 | -14.23 / -1.65 / -0.94 | -23.02 / -2.65 / -1.51 | -27.60 / -3.22 / -1.84 | 10.10 / 1.90 / 1.08 | -15.48 / -3.51 / -2.00 | -23.16 / -5.38 / -3.07 | -26.49 / -6.46 / -3.69 |
| test 未看段 | 收盘 | 82 | 3.90 / 0.29 / 0.17 | -16.37 / -1.19 / -0.68 | -26.67 / -1.97 / -1.12 | -27.54 / -2.12 / -1.21 | 38.72 / 5.24 / 2.99 | -12.77 / -2.31 / -1.32 | -20.28 / -3.53 / -2.01 | -26.50 / -4.93 / -2.81 |

## 种子波动

以下摘自 D20 输入指纹绑定的 `development.json`：`horizons.<周期>.seed_spread.<树 ID>.seed_sd_bp`，定义为同一套树五个种子的 Development L5 均值样本标准差。原签收值使用超额口径，作为 D19 的历史种子波动参考。D20 证据未单列绝对口径种子标准差，本次不重算，也不将历史值改称绝对口径统计。

| 周期 | 树 ID | 历史种子标准差（bp） |
| --- | --- | ---: |
| 11:30 | `t330-5173e747443d3aa7` | 0.953488 |
| 11:30 | `t330-40ba810a472e4896` | 0.530996 |
| 11:30 | `t330-f3f937c924b1bf58` | 0.426632 |
| 11:30 | `t330-210170a794dc5a4c` | 0.918202 |
| 11:30 | `t330-e77755d77e29752f` | 0.676528 |
| 收盘 | `t330-25e7bb54e67326f1` | 1.736467 |
| 收盘 | `t330-8f0ac4eb66eaa045` | 1.237340 |
| 收盘 | `t330-e77755d77e29752f` | 0.548508 |
| 收盘 | `t330-34e9f4cf59dcf568` | 1.528388 |
| 收盘 | `t330-8163f87e94fa3686` | 1.389714 |

## 基准实际使用的成交前提

这些是已签收基准隐含的前提。

- 09:35:00 信息截止，09:35–09:36 进场，未计计算和下单延迟。
- 买入按卖一价、卖出按买一价，以报价实际持续时长加权；每笔申报假设不超过对方第一档挂单量，未按实际下单金额核对。
- 11:30 周期出场窗口为 [11:00, 11:30)，收盘周期为 [14:27, 14:57)，不使用收盘集合竞价价格。
- 当天买卖默认对深市全部候选股票都有底仓（T+0）。
- 不计手续费和印花税；选中股票每笔等权，先算每日收益，再对日期等权。
- 涨跌停按 D2e：对方没有申报的时段按涨跌停价计入均价并标记；入场窗口整段无卖一沿用 no_long，整段无买一沿用 no_short；封死时段实际无法成交。

## 对象清单与读回核对

wangly 于 `2026-11-08T22:23:25.929010+08:00` 完成 110 个对象的逐项字节数和完整 SHA-256 核对，总计 446,766,891 字节。按对象串行回读，耗时 12.444 秒；另核对 5 份来源清单及 D20 `result.json`。
核对时服务器检出为 `d32792e40f9f620113aa3da33900636993c890d1`；本次未同步或修改服务器代码。使用现有 `ObjectPublication.read_json(with_sha256=True)`、`object_size`、`readback_sha256`，没有临时落盘或调用训练、预测、评价入口。

| 类别 | 数量 | 字节数 |
| --- | ---: | ---: |
| OOF 预测 | 50 | 205,005,576 |
| 最终模型 | 50 | 14,427,202 |
| test 预测 | 4 | 196,226,222 |
| D20 逐日序列 | 6 | 31,107,891 |

### OOF 预测

| wangly 绝对路径 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-5173e747443d3aa7-20260918.parquet` | 4115019 | `3699676dcdc6c39062064446a944845f1d40b40e741371369546b2746ed32286` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-5173e747443d3aa7-20260919.parquet` | 4113888 | `2368330e597ee68833b7c8a4fd1aff06964ef39b5d790a9bd02b4376f23fbb1f` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-5173e747443d3aa7-20260920.parquet` | 4116210 | `585aad52060af54c82aa94030be1409f5640c7f1140a1895407c1a743b7920aa` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-5173e747443d3aa7-20260921.parquet` | 4114951 | `75193a6098db94bc4bdc3485926c48ebd60aef36da97886b318278880cd41b03` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-5173e747443d3aa7-20260922.parquet` | 4114749 | `9ccb862c6e5a82693f72c157989e71df2d4136b3e3fc5711c36c47fe17646936` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-40ba810a472e4896-20260918.parquet` | 4120639 | `6ea67471b54923c4a9e1d93e36c98e9d9dd4c27726e6e268edf0012716c37b05` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-40ba810a472e4896-20260919.parquet` | 4120381 | `739911d5be8dcca13179f172f5657cc458f2388d99684e02122b31a93167b1fc` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-40ba810a472e4896-20260920.parquet` | 4120806 | `6a4dbdf39524acc9de9834d60d455f706230e7ce8ef3ddc0d5f8b8fd2b13fe39` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-40ba810a472e4896-20260921.parquet` | 4119826 | `7f76204da7b3f0dea850ab25eec894919e911d047c1062efe2e48e6f17b845bb` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-40ba810a472e4896-20260922.parquet` | 4118480 | `e1f24703d16561810be1c4e6bc59c92a84b9290b9b14e67f0c7e11eafb6218b0` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-f3f937c924b1bf58-20260918.parquet` | 4103673 | `5e83bf8647702152a2e69b00eb158e67ce7aebe638607b7e52eaffffb2489ad7` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-f3f937c924b1bf58-20260919.parquet` | 4102861 | `2a7b30aa1d5ac32d802a3cfc137c1dfd5c12cc0e7d5859bdf2ca5befc383f51a` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-f3f937c924b1bf58-20260920.parquet` | 4103258 | `9c8622087022858cb9d2118aa22912243f197f6c8dbfcfe033736d0feed70841` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-f3f937c924b1bf58-20260921.parquet` | 4102921 | `04f18550a69ee4bbf5fb59c21a24e39983ed777f56ed972bfd95c3ae1673a7ca` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-f3f937c924b1bf58-20260922.parquet` | 4103161 | `4b3368d5a8c5bc0a5e35c3d9171d354903088024676666bed0d2788f1913393e` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-210170a794dc5a4c-20260918.parquet` | 4118114 | `0769514fac3aa17026a4b503c8ad5c3ab7a8e5902ad850a3e8709bcb2825182f` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-210170a794dc5a4c-20260919.parquet` | 4117016 | `97d6695984120c7182f617707aab0f6577a99d16d2c89c2ad3920c8a4e5cc149` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-210170a794dc5a4c-20260920.parquet` | 4118646 | `482f259251038025dbec8ca86bcfcb581404e4f87f686e4d2b843219da48d39c` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-210170a794dc5a4c-20260921.parquet` | 4118038 | `6ea30577195504c3cff661341b3599b9dffe3055a1b7a98363e6f11c2934bfe9` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-210170a794dc5a4c-20260922.parquet` | 4117720 | `dc420d0b33979d0243181f483f572bfb0c69b7b103b0960d143b8dda74c82703` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-e77755d77e29752f-20260918.parquet` | 4110030 | `858311bc8961aa5e7a2c3d24aa660c126c597c33f6e54930eeea09e475756631` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-e77755d77e29752f-20260919.parquet` | 4109942 | `84fa56fefe62dd80d6323659ffea906013c35d06d79ccd16408d16ede874d7ff` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-e77755d77e29752f-20260920.parquet` | 4110361 | `72243583f4d16f9d22711596d206fa66865c30a91b9d169d827f02fdf6329535` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-e77755d77e29752f-20260921.parquet` | 4109543 | `2688570deb50b3c6a1ddb0ee57a26a579aee160da165d3b3c333e62b3a637245` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/morning-t330-e77755d77e29752f-20260922.parquet` | 4109805 | `e5ba7bed7b89a9001bb40628c170945e3f3937df8dfd3ba5c9019d1df569002d` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-25e7bb54e67326f1-20260918.parquet` | 4096949 | `38ccd3fd89ff0dbeea1db9aa57a98ce811c5d21d9018a499ea2f0fb1cd6f76e8` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-25e7bb54e67326f1-20260919.parquet` | 4097291 | `de7576b77aa72101fa664c9785258a25facade000c9732daa99adb6c4050e5bc` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-25e7bb54e67326f1-20260920.parquet` | 4095751 | `f1f7e7d69c7c4f83731a247802bd28775640e92f1185131629d40a44f8fb360d` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-25e7bb54e67326f1-20260921.parquet` | 4096351 | `41674531365ca3d50b126f196877e2d62b8a30edf8e5321b6e92a16b65ca0513` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-25e7bb54e67326f1-20260922.parquet` | 4097622 | `3d59aaa0737556b933f669104ee7a565e378b85e4ac065542e9c22187d19fe11` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8f0ac4eb66eaa045-20260918.parquet` | 4084646 | `cf116324d6448c9c27055498b78e9d4bcf97b43280672d5dc45eadde99a10970` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8f0ac4eb66eaa045-20260919.parquet` | 4085891 | `9a9de1f0e4de563f77125f45bccf23710b7cbdf97e440a6ec87cd95005400a9a` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8f0ac4eb66eaa045-20260920.parquet` | 4085278 | `1c33f813d5be35571dcb8ceed1dab8a557e39bacbe70546ecc91724736d21991` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8f0ac4eb66eaa045-20260921.parquet` | 4085057 | `d5102f5733a961fd510a187a894e31086eb2370c822f18f9cb2b1b8a2d001446` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8f0ac4eb66eaa045-20260922.parquet` | 4084355 | `fa96e96ae1b3fa74acd53b5a9613946156d17aee9d7ce80a1b6fa693bbffdebb` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-e77755d77e29752f-20260918.parquet` | 4072294 | `903dd46b4b60732451aec81ca82e3bcda2e91c1e9d8e2bed40acf87b8aa0b776` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-e77755d77e29752f-20260919.parquet` | 4072450 | `7edcd28a1a5a9a26f811de9a8e1eb8ff2351af857e2d6b6ce6063a76bd11d933` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-e77755d77e29752f-20260920.parquet` | 4072594 | `d2297b4c36ddded9d16f4f89b52ccd36d7e596d04c044256e3123d560027151b` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-e77755d77e29752f-20260921.parquet` | 4072537 | `4a4616c573069ada7a05badeba9e1a88b705627affb080f2ae44f43611a9c5f7` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-e77755d77e29752f-20260922.parquet` | 4072594 | `71950aab504cec07890ba55939be93590126d2dcbfc951667af452a792617854` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-34e9f4cf59dcf568-20260918.parquet` | 4088579 | `fba6a0cbe33e9748a43c79cd9e125902c6f69f2ce836f46048cb2c2468ad6006` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-34e9f4cf59dcf568-20260919.parquet` | 4089091 | `70eb9300ee5448dc3dc8a4e00ef0f4b62d88c56ac32a3d60c684026258b7ed3e` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-34e9f4cf59dcf568-20260920.parquet` | 4088861 | `308acb18e5d02d162d730997f7c21a20bf005548ea28f9829ae1f4af0c92aebb` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-34e9f4cf59dcf568-20260921.parquet` | 4088718 | `f35bae48439c5430d67c9236e2d15edb1fe7596a1004736a47ad1548d65cfba3` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-34e9f4cf59dcf568-20260922.parquet` | 4088333 | `85d3ffa1a3075b7ca0d2070c442c9deea00b8f91c5b26b947283edb6f861f4b0` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8163f87e94fa3686-20260918.parquet` | 4091432 | `e3241b8c4e116db0479b5d162badef75c3c42aaee3a43745cb811363f9ca0c98` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8163f87e94fa3686-20260919.parquet` | 4093016 | `7d6a7cf58414e8944b87cd1bc718aa732c47a988e8e69564ecb941e89352d538` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8163f87e94fa3686-20260920.parquet` | 4092200 | `c408472af00270115787d59c7735b08bbb1fd772aad32f9f58d5ded03f951321` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8163f87e94fa3686-20260921.parquet` | 4091052 | `f717aad5341c7a875788ceab4c9152975614ba40c39c6c1a0ede59cabfc2f0e9` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof/close-t330-8163f87e94fa3686-20260922.parquet` | 4092596 | `20d0344226f166607424510e2f69a89dd2447d150575b70d04cbc0734a0281be` |

### 最终模型

| wangly 绝对路径 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-5173e747443d3aa7-20260918.txt` | 198595 | `7e4ba9f76b83aba4b64a9a78785da1a8c7de2df6d6f4e530149d7f76bddd29fd` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-5173e747443d3aa7-20260919.txt` | 198520 | `141f210704f316fc1b0e7d4709ed6cba7b61af008db256ccd918b463a7bb50b6` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-5173e747443d3aa7-20260920.txt` | 198175 | `30377ad57dccc7bc371dadf75c59a7085f0f73702ab636d3baddcc6e55869809` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-5173e747443d3aa7-20260921.txt` | 198286 | `ab86080c63bbecf60c5f942aeec51bec600ed095c0156fa367bceb263205825d` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-5173e747443d3aa7-20260922.txt` | 198689 | `d7afb820aa6d066bde9dc31b95e4e8a9a4ea647febea5527cb008ac3f56e2db6` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-40ba810a472e4896-20260918.txt` | 294169 | `d8214c7ccfa362b8c6c78e1a72ed39c850abfe5da15ecf4c9bab7956a943a1a2` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-40ba810a472e4896-20260919.txt` | 293961 | `82e93f36a9332066345798b135bd42fe9132b6190e7aae99dfa4fc44d727635a` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-40ba810a472e4896-20260920.txt` | 294128 | `6ab357fddd2cd1ca687c6d1ed24d09d7c1e5927a23a9cf04e3fab761becad17e` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-40ba810a472e4896-20260921.txt` | 294289 | `2849b8e29525786709b79e919ff19e7509a6ad126369c4758d0390c0024f5b37` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-40ba810a472e4896-20260922.txt` | 294154 | `a1ed06bcc904f917a2639add8db560c8e7b25c9ade96624e22554986956fbe94` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-f3f937c924b1bf58-20260918.txt` | 119025 | `d85879792742592c710e891a0ca20ef5937933ff6fe4f0bbee511be2209062aa` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-f3f937c924b1bf58-20260919.txt` | 119289 | `7efc8403b25e88fd969901b66da5c059c1319e06157c0e46ce016e01bb2d97c1` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-f3f937c924b1bf58-20260920.txt` | 118583 | `a5134630366dc330e78eead403068c24e5c146ff7743d87b575a3ae8f5bbe7a7` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-f3f937c924b1bf58-20260921.txt` | 119301 | `984ac5edd439eed125f9f410af2f3ab52834412b07ef28776ab290ad1d318612` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-f3f937c924b1bf58-20260922.txt` | 118873 | `37c044c42c12caf7fc75adba2db9be1b4313a2f45eca1332e8145318b4143968` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-210170a794dc5a4c-20260918.txt` | 335295 | `40663f0992dbe2ee982fe2288a4bf178768424c74576e70f9912ee98816e7ac7` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-210170a794dc5a4c-20260919.txt` | 335203 | `1a0484e9f80998d838a9122094974e4cdf112e5fb154511ad37a3971933f94e1` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-210170a794dc5a4c-20260920.txt` | 335041 | `ed12b96c4b672e3f4d56918d9aa447c9248a9a50a1d59ac09c7b359dc7ed6b93` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-210170a794dc5a4c-20260921.txt` | 334956 | `114fdba3c814445034b1ee8b8dd8d45cf834f4cffef148e0323d55c83a297f94` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-210170a794dc5a4c-20260922.txt` | 334869 | `255796711e52e1c17e1ff72f8c5f8cb76e0bde8fafdb3e5f354933afd9efdd73` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-e77755d77e29752f-20260918.txt` | 210730 | `7b6d26d136be2b2ed180bbfd7738b83189ded5b1d58febd4a2abb58836e94b57` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-e77755d77e29752f-20260919.txt` | 210919 | `599fd66adafa55278b6b98d267995f33b4a15fcfabc5e0f00fff9f8fba96fd55` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-e77755d77e29752f-20260920.txt` | 210779 | `0591166fd4788fd0dd5dee19c509201a77e446646740fc7cbe0dd56422abc6ca` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-e77755d77e29752f-20260921.txt` | 211157 | `bb190a28ba0fc31deaef9a69f80f696ddad0d244e776dda41a2179886165032d` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/morning-t330-e77755d77e29752f-20260922.txt` | 210949 | `4f9a51f80ec20e74ad017dbc84e2535b6a25f83570796ab0ffbacfee86dc3bdf` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-25e7bb54e67326f1-20260918.txt` | 555990 | `9f0ec7f87c6da5660980cdef31b673b86997fafa1b07c1ea92335e124d94b395` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-25e7bb54e67326f1-20260919.txt` | 549382 | `929875e28af0f44b3f7d41463a3eaa6e98a7f2f20e5d5ab7cdbcaf222f0eaec9` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-25e7bb54e67326f1-20260920.txt` | 560400 | `f5a7cfe508668f462ae3eabc335b5d72b310b37318485e8874620372525f0613` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-25e7bb54e67326f1-20260921.txt` | 554351 | `6ffcb3c571fe25adb5e9db792801fcc6b3962c94c9d5a4795bf6bcbb4843de2b` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-25e7bb54e67326f1-20260922.txt` | 555441 | `dfcc15d9879919cf1af2c3199e415fc7a9a2abb3d6238305654d6dc4c3af6072` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8f0ac4eb66eaa045-20260918.txt` | 264724 | `52fa2354459e2b53f8fe486bd2fd019dc3364c67280786f75a3aa1ef0c435524` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8f0ac4eb66eaa045-20260919.txt` | 263850 | `e692a690556d1933cc935ead8715b4df23f380c6b278bbcdc250322c5e8be3d9` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8f0ac4eb66eaa045-20260920.txt` | 264037 | `0be9e8f8c75026de298e21a22efd62a66db8409576ec34ebaf181942c017e464` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8f0ac4eb66eaa045-20260921.txt` | 261337 | `a88ba6df46b717d13cf86f35d1f53baeeffa5bceae32d14bc6cb2bbf1b90a4e0` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8f0ac4eb66eaa045-20260922.txt` | 266424 | `4a84fd71c1592b8866eb8f36496144484c4d2eb7da7eb7a04db9adc284e969fd` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-e77755d77e29752f-20260918.txt` | 210864 | `671cf27eac09cc2a87255eee533a3c34666f4dce6e332824db848cf790d398fe` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-e77755d77e29752f-20260919.txt` | 210994 | `9e52d7159677e282d236eb6ea4410ddacc50d0ecdf49ca238547a94ac50726b6` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-e77755d77e29752f-20260920.txt` | 210930 | `b1f1fbb405b1b73885010d8e1b9630a2af2a8cc96d117453088fb94bf5e75466` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-e77755d77e29752f-20260921.txt` | 210888 | `f7962b406fe6c6d826ba385ba4aa85d72630f860b029fec88878e9f2c3bbf985` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-e77755d77e29752f-20260922.txt` | 210810 | `deec95928b1ab174e87fdff716f9cb7dac4dbf7ea57b49d2b1747afebf754d50` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-34e9f4cf59dcf568-20260918.txt` | 333045 | `2c4ee72336a915fa3bdbf7da55459f7507e58d347852d6d527e9263ccae57205` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-34e9f4cf59dcf568-20260919.txt` | 333211 | `9761d5382b31aa088c91694a3ef3c4b1c6c01a187e802b0589ef50a687301121` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-34e9f4cf59dcf568-20260920.txt` | 332868 | `4782bd3fd491d01e1d19a4d6ac16af50e435b9c6abaaaf404b1fb38a424c18ff` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-34e9f4cf59dcf568-20260921.txt` | 332833 | `061d8eab484b0586a8e971795d5a07491dccc97621880f8c8ca3277ad8964bcd` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-34e9f4cf59dcf568-20260922.txt` | 333206 | `ebb7336e49c2aa9b1e8c1439f91ff84ae1fe3eae8684d5d1c20b081bbc74033a` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8163f87e94fa3686-20260918.txt` | 364678 | `df6498155646316b792a76b05bbbf7b11c58059d81a9cf1a9983e7f3e237038f` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8163f87e94fa3686-20260919.txt` | 365187 | `ca82399df9bfd62c23f56c561b13c3f381f2cb510869fc6d39277f04b3ab4773` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8163f87e94fa3686-20260920.txt` | 364903 | `3a829fc86cf68bf168a101b149a40503f1323cb4b5e6cf6598f6b31e70c17347` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8163f87e94fa3686-20260921.txt` | 363375 | `b3d79af79a1521fb061639333c9e6a2bcefa3dcf3cc0189da10126b4496f67ba` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/models/close-t330-8163f87e94fa3686-20260922.txt` | 365539 | `4c6e11e3eda1336b8869cda62061659d825ff0879652a264022f32b77ba404c4` |

### test 预测

| wangly 绝对路径 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/test/morning-seen.parquet` | 62977507 | `0f3a3350f216f482f81a107847d1aa51a85bfcfab4428165477b1c0428822a4e` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/test/close-seen.parquet` | 62377550 | `e0432ce45d9b2ee9406ae76b0d2a831183b47ba63e8ba24c794c99904e68b586` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/test/morning-unseen.parquet` | 35569009 | `6e8f4a391abf0c879cd5e050c57e2c2274a027361490f65a4b928dc9ce30b8e4` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/test/close-unseen.parquet` | 35302156 | `9f1f5a093d5e0b125a6c2bbbed09712367aeec70d5448583fe99d7e3680bbaa0` |

### D20 逐日序列

| wangly 绝对路径 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108/development-morning.parquet` | 8356207 | `47bda1130c48b3b57ed967ee25d48514bc575ce3844382cdb037aea986f9bea2` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108/development-close.parquet` | 8482921 | `dc7ac1706d21d7153bcf11df56579a365e6d0f38f3236fe910af3e3c0c14d546` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108/test-morning-seen.parquet` | 4801055 | `42933a7aaedc506f801b52ecb1206c72ef70443b90fdc95460ba1dd849cdfc07` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108/test-close-seen.parquet` | 4919389 | `50aa02a9a27ed4ce10f40d9f0d2d43a3c8e178c7241e88a352b4af8e7a05372c` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108/test-morning-unseen.parquet` | 2245201 | `102449d79bea717204912232d1824aa4b4e5bba83aae1ab266f9832da3f7146b` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108/test-close-unseen.parquet` | 2303118 | `d7c9e6685b5934147497c26196b3fc3e787d60e20124bbfcfdcbcf5e8dc40831` |

### 来源清单

| wangly 绝对路径 | 字节数 | SHA-256 |
| --- | ---: | --- |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/development.json` | 2216909 | `0b8b5d2cbc754803d52dd0c530332d3cadf58856adecb555bd6c70a9dc94d027` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/frozen.json` | 233172 | `daa14c62aa39bc3aa2151e65daa38c29f7f67ef82658467c713fcf3ab0f3415a` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/members.json` | 25330 | `5b6aca09ab04e41f2fa0499e69935300aea67e33ad72ead97533a8419186999b` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/oof.json` | 45739 | `cb990fcb9639f2ace67ec247dcb0f2e37c175a76412aba23762b7400970c97d1` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107/test.json` | 3895554 | `defb6023df83044c9773158f66413ce335fd597b4f90bea0118bf5ca4853debb` |
| `/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108/result.json` | 14653026 | `82e8ecbf2f77efb8437e05206eb20262d89d6247f19765ea780910b39723664a` |

## 正式索引与保留

正式链接：`/home/wangly/hdd-store/outputs/sirui/formal-results/szse344-baseline-v1` → `/home/wangly/hdd-store/outputs/sirui/szse344-selection-test-20261107`。链接状态：已创建并核对。D20 根 `/home/wangly/hdd-store/outputs/sirui/szse344-absolute-returns-20261108` 只在本文件引用，不另建链接。

服务器只新增上述一个链接，不写其他内容。原模型、预测和 D20 序列继续保存在各自签收根；未复制、删除或改写。两份登记文件作为长期索引提交 GitHub。
本地临时材料仅为请求、登记生成脚本和读回摘要，预算 2 MiB；证据已并入登记，5 个临时文件（131,758 逻辑字节）及任务临时目录已释放，无遗留项。协调目录保留开始、结束记录，复查日期为 2026-11-15。
R3 的新增对象和逐位核对记录见 [D23 机器证据](2026-11-09-model-szse344-d23-evidence.json)。R1–R2 对象清单及验收凭证保留其原签收范围。
