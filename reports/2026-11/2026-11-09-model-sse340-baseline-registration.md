# 沪市 340 基准登记：sse340-baseline-v1

按 Q1–Q2 登记沪市两周期签收对象。完整数值、逐对象路径、字节数和 SHA-256 见同名 JSON。[计划](../../PLAN/2026-11-09-model-sse340-close-and-registration.md) · [登记 JSON](2026-11-09-model-sse340-baseline-registration.json)

## 身份与冻结配置

- 合同 `sse340_multih_v1`，逻辑指纹 `899511acdaeaa9aa2b2ac0bd3fc4dc5b15bbc038c67f2c8802b8aaf0cd7b02a0`，文件 SHA-256 `6f5a200fa16331410f096851ffb5f62cf423818bf906546c898af5c15a29f426`。
- 11:30 方法 `R1-a0-rolling_252`，成员清单逻辑哈希 `b4da691edbba29072348d51d7a340aae009af06cdd1cfbd8556a995dfaec9c52`。
- 收盘方法 `R1-a0-full_hl120`，成员清单逻辑哈希 `60b4dcbca6384f9d5fc709f15fcb23035f30aec303ec808dd576d12e2b51e770`。
- 340 列，学习率 0.10，种子 20260918–20260922，15 折。
- 每周期 5 套树和 5 个种子。25 个最终模型预测等权平均。
- 11:30 按 H9 先过 Sharpe ≥ 3，再按 L5 选前 5 套。收盘按 H14 在全部已签收检查点内取每套树的最高 L5，按 L5 排名前 5，跨树并列按树 ID 排序。收盘未设 Sharpe 门槛。

| 周期 | 规则 | 树 ID | 冻结轮数 | 检查点 L5（bp） | 检查点 Sharpe |
| --- | --- | --- | --- | --- | --- |
| 11:30 | H9 | `t330-2e2daecdec4b64cd` | 170 | 21.92 | 3.6619 |
| 11:30 | H9 | `t330-f3f937c924b1bf58` | 200 | 21.57 | 3.4911 |
| 11:30 | H9 | `t330-5173e747443d3aa7` | 100 | 21.52 | 3.4816 |
| 11:30 | H9 | `t330-629ac830010da9bf` | 50 | 21.17 | 3.4816 |
| 11:30 | H9 | `t330-210170a794dc5a4c` | 60 | 21.14 | 3.3533 |
| 收盘 | H14 | `t330-25e7bb54e67326f1` | 90 | 17.33 | 1.9367 |
| 收盘 | H14 | `t330-5173e747443d3aa7` | 90 | 17.14 | 1.9514 |
| 收盘 | H14 | `t330-8163f87e94fa3686` | 120 | 16.30 | 1.8250 |
| 收盘 | H14 | `t330-5de07a79d06558f5` | 190 | 16.28 | 1.8986 |
| 收盘 | H14 | `t330-629ac830010da9bf` | 100 | 16.08 | 1.8679 |

## 实际运行版本

| 阶段 | 完整 SHA |
| --- | --- |
| 原 682 日标签 | `63f5998fbd4a246e50bf2240d563548039e626f6`、`37c7239dda0a2c7fa6c7c6e9ee58415565eb0ffb`、`5b47fab8ef9d66d3f3fc51dca23f99459f350644` |
| H13 补日和全期标签核对 | `9924e1916501d9f2c4ee6a9f6e2df9049c598b9b` |
| P3–P4 两段搜索 | `26a942a66dbfad8df13b181fb4c1bfc3fcfed4ad` |
| 11:30 T1 | `26a942a66dbfad8df13b181fb4c1bfc3fcfed4ad` |
| 11:30 T2 | `26a942a66dbfad8df13b181fb4c1bfc3fcfed4ad`、`343609377612de4cf07cc70c563fa4290e7c32b2` |
| 11:30 T3–T5 | `343609377612de4cf07cc70c563fa4290e7c32b2` |
| 收盘 T1–T5 | `0b83eb37981357e8912c4640392dfd2d7a399b9d` |
| 收盘最终模型拟合 | `0b83eb37981357e8912c4640392dfd2d7a399b9d` |
| Q2 对象读回 | `0b83eb37981357e8912c4640392dfd2d7a399b9d` |

## 日期和评价口径

| 集合 | 范围 | 交易日数 |
| --- | --- | --- |
| Development 最终拟合 | 2024-01-02 至 2025-09-30 | 425 |
| Development OOF | 2024-07-01 至 2025-09-30 | 308 |
| test 已看段 | 2025-10-09 至 2026-06-30 | 176 |
| test 未看段 | 2026-07-01 至 2026-10-30 | 82 |

L 按 D20 使用对手价绝对收益，每笔等权。按 D21 不单报纯空 S。D23 的 A 为半仓多头与半仓空头，每腿以实际成交股票等权，两腿股数不等也计算。H13 双侧无报价且有可用涨跌停价时按 D2e 替代执行价，中间价收益为空。同期基准、超额 L 和中间价 L 仅作事后统计。

## 全市场成绩

每格依次为日均收益 bp / 年化 Sharpe / t。

| 阶段 | 周期 | q | 沪市 L | 沪市 A |
| --- | --- | --- | --- | --- |
| Development OOF | 11:30 | 1% | 46.09 / 5.88 / 6.50 | 8.30 / 1.81 / 2.01 |
| Development OOF | 11:30 | 5% | 21.44 / 3.45 / 3.82 | -5.84 / -2.21 / -2.44 |
| Development OOF | 11:30 | 10% | 13.95 / 2.34 / 2.58 | -9.25 / -3.98 / -4.40 |
| Development OOF | 11:30 | 20% | 9.23 / 1.61 / 1.78 | -11.16 / -5.58 / -6.17 |
| Development OOF | 收盘 | 1% | 37.61 / 3.63 / 4.01 | 31.81 / 5.59 / 6.18 |
| Development OOF | 收盘 | 5% | 16.84 / 1.89 / 2.09 | -0.28 / -0.09 / -0.10 |
| Development OOF | 收盘 | 10% | 11.64 / 1.38 / 1.52 | -5.20 / -2.02 / -2.24 |
| Development OOF | 收盘 | 20% | 7.27 / 0.90 / 1.00 | -8.09 / -3.94 / -4.36 |
| test 已看段 | 11:30 | 1% | 35.61 / 4.33 / 3.62 | 10.48 / 2.11 / 1.76 |
| test 已看段 | 11:30 | 5% | 19.40 / 2.71 / 2.27 | -0.40 / -0.10 / -0.08 |
| test 已看段 | 11:30 | 10% | 12.51 / 1.90 / 1.59 | -2.82 / -0.73 / -0.61 |
| test 已看段 | 11:30 | 20% | 5.37 / 0.93 / 0.78 | -4.60 / -1.32 / -1.10 |
| test 已看段 | 收盘 | 1% | 41.33 / 3.77 / 3.15 | 30.91 / 5.08 / 4.25 |
| test 已看段 | 收盘 | 5% | 24.17 / 2.47 / 2.06 | 9.97 / 2.39 / 1.99 |
| test 已看段 | 收盘 | 10% | 16.28 / 1.81 / 1.51 | 3.29 / 0.82 / 0.69 |
| test 已看段 | 收盘 | 20% | 7.35 / 0.94 / 0.79 | -0.86 / -0.24 / -0.20 |
| test 未看段 | 11:30 | 1% | 2.00 / 0.19 / 0.11 | 2.78 / 0.50 / 0.29 |
| test 未看段 | 11:30 | 5% | -31.45 / -2.82 / -1.61 | -30.39 / -5.17 / -2.95 |
| test 未看段 | 11:30 | 10% | -34.74 / -3.31 / -1.89 | -35.01 / -5.76 / -3.29 |
| test 未看段 | 11:30 | 20% | -33.19 / -3.64 / -2.08 | -35.02 / -6.31 / -3.60 |
| test 未看段 | 收盘 | 1% | -38.40 / -2.46 / -1.40 | 3.83 / 0.48 / 0.27 |
| test 未看段 | 收盘 | 5% | -48.94 / -2.97 / -1.70 | -20.84 / -3.11 / -1.77 |
| test 未看段 | 收盘 | 10% | -43.36 / -2.88 / -1.65 | -30.39 / -4.45 / -2.54 |
| test 未看段 | 收盘 | 20% | -33.69 / -2.59 / -1.48 | -31.13 / -5.09 / -2.90 |

## 种子波动

同一套树五个种子的 Development 绝对 L5 均值样本标准差。

| 周期 | 树 ID | 种子间标准差（bp） | 原检查点标准误（bp） | 各种子标准误（bp） |
| --- | --- | --- | --- | --- |
| 11:30 | `t330-2e2daecdec4b64cd` | 0.74 | 5.41 | 5.41 / 5.45 / 5.43 / 5.42 / 5.46 |
| 11:30 | `t330-f3f937c924b1bf58` | 1.13 | 5.59 | 5.59 / 5.59 / 5.60 / 5.55 / 5.50 |
| 11:30 | `t330-5173e747443d3aa7` | 1.11 | 5.59 | 5.59 / 5.66 / 5.64 / 5.63 / 5.53 |
| 11:30 | `t330-629ac830010da9bf` | 0.43 | 5.50 | 5.50 / 5.51 / 5.48 / 5.45 / 5.38 |
| 11:30 | `t330-210170a794dc5a4c` | 1.03 | 5.70 | 5.70 / 5.69 / 5.65 / 5.78 / 5.72 |
| 收盘 | `t330-25e7bb54e67326f1` | 1.40 | 8.09 | 8.09 / 8.09 / 8.00 / 8.11 / 8.06 |
| 收盘 | `t330-5173e747443d3aa7` | 1.21 | 7.94 | 7.94 / 8.08 / 7.87 / 8.09 / 7.97 |
| 收盘 | `t330-8163f87e94fa3686` | 1.17 | 8.08 | 8.08 / 8.12 / 8.20 / 8.22 / 8.15 |
| 收盘 | `t330-5de07a79d06558f5` | 0.57 | 7.75 | 7.75 / 7.81 / 7.74 / 7.76 / 7.78 |
| 收盘 | `t330-629ac830010da9bf` | 0.89 | 7.79 | 7.79 / 7.81 / 7.87 / 8.02 / 7.91 |

## 成交前提

- 09:35:00 信息截止，09:35–09:36 进场，未计计算和下单延迟。
- 买入按卖一价、卖出按买一价，以报价实际持续时长加权；每笔申报假设不超过对方第一档挂单量，未按实际下单金额核对。
- 11:30 周期出场窗口为 [11:00, 11:30)，收盘周期为 [14:27, 14:57)，不使用收盘集合竞价价格。
- 当天买卖默认对沪市全部候选股票都有底仓（T+0）。
- 不计手续费和印花税；选中股票每笔等权，先算每日收益，再对日期等权。
- 涨跌停按 D2e：对方没有申报的时段按涨跌停价计入均价并标记；入场窗口整段无卖一沿用 no_long，整段无买一沿用 no_short；封死时段实际无法成交。

## 对象与读回

在 wenjie 上逐个核对了 118 个对象的字节数和完整 SHA-256，共 360,442,495 字节。每周期登记 25 份 OOF、25 个最终模型和两份 test 预测。683 日标签集合登记其签收清单。

正式索引 `/home/wenjie/hdd-store/outputs/sirui/formal-results/sse340-baseline-v1` 指向 `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search`。

wenjie 可读取索引的链接目标，S3 对象接口也已验证结果根合同。当前 S3FS 挂载拒绝穿过结果根上级目录，沿链接直接访问目录会遇到权限错误。

### 共享合同、标签集合和签收汇总

| wenjie 绝对路径 | 字节数 | SHA-256 |
| --- | --- | --- |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/contract.json` | 273937 | `6f5a200fa16331410f096851ffb5f62cf423818bf906546c898af5c15a29f426` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/labels/collection.json` | 965763 | `3233be64d5542a4e4e72617aff6fafa771269aa0907055834e927d9f182552c1` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/members.json` | 9716 | `8242139fc2c265b730a942133328683e5750c87df97987ca269ace4f7f6cbb00` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof.json` | 23079 | `3c6633cf2cc8c8640d5e312d45ef86a9d54e579e7d843079a90ea6f59a353a35` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/development.json` | 3337808 | `baa6948aa3f5111472aaa2ed710e6949a3aef9d1716b2829a087c3370467640d` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/frozen.json` | 120607 | `f91f9db87e61371b2c8399a8d4710842ca90cce900626f0198688ae3f14d69da` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/test.json` | 3806623 | `70f762e194023428a27651c2c12e33f856a8328abacfc29e19b98a4fc4857a98` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/complete.json` | 247 | `17120def3fc9e5e20168b9872cd7a08f951bbf5bcb788e1336804b5bdd368f68` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/members.json` | 63625 | `809ba81572df90151db47800bca3dc094367f9e63c58f4592c5e86bbbc399ee5` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof.json` | 23389 | `b65e120401ee05bf0d2b5502eb53b91ecd55365809a24a35d28d8702fcc97f2e` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/development.json` | 3336271 | `d4b0cb889c7303d7f78b75bbd5912c8aac23598dabe84b4319d637ef51f9acc8` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/frozen.json` | 120692 | `497192bdc26a84823b1dd5dd67750a141935528a22df29f0769b908307e4a4ff` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/test.json` | 3800093 | `2be74df261d007754b35ab4f299b41106a9f26d12f4ffecfbc6e7be356922205` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/complete.json` | 150 | `859fad57d6a1dfd6e9e54f01f5f070c063fa2ff02d46f37e33a29e46f8c063d0` |

### 11:30 OOF、最终模型和 test 预测

| wenjie 绝对路径 | 字节数 | SHA-256 |
| --- | --- | --- |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-2e2daecdec4b64cd-20260918.parquet` | 3345862 | `f1f0c93fd5be2936d1fd98bd4209faace5263ebdaf862db9b2155e9baabfabc7` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-2e2daecdec4b64cd-20260919.parquet` | 3345573 | `45d3b7755bd13018caef90687a0d7d36af152b1742835d0ea4f2a047395b3f29` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-2e2daecdec4b64cd-20260920.parquet` | 3345337 | `4ba2f532235300ba1ff509f3ee3ad0e46baf4692fe7cd1e6c61e9aeee8fcbbe4` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-2e2daecdec4b64cd-20260921.parquet` | 3345855 | `bdc6efdd63a5363567884c784e3d8b1af4121e4105948ffd3ee02f163fb6b2bd` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-2e2daecdec4b64cd-20260922.parquet` | 3345787 | `738ab8928db5593ef4ecfb2e8d0242ce47fb7e0ab6056399abd9308dea15c0b4` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-f3f937c924b1bf58-20260918.parquet` | 3352009 | `fa88ebb60546fc2b7d721fa90150ddb00aebf6ee4444a19ded6f11dc385bfbcd` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-f3f937c924b1bf58-20260919.parquet` | 3351970 | `877cf480d3a84bd84132cdbe8a7507016f254325b3e23eec81d8a1b406384ea7` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-f3f937c924b1bf58-20260920.parquet` | 3352003 | `f983f6415f6bf643d48e8abea23906bf0957e089599133b4355c69da738f6b9b` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-f3f937c924b1bf58-20260921.parquet` | 3351654 | `509fa04d227947ae8f2e2463e392cb06f68139b080c7daab69a8133a90bb183d` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-f3f937c924b1bf58-20260922.parquet` | 3351228 | `a2b071c04a990055d0724ccdc5ae1e458ec655914b56afe4d7647af9f2b3affc` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-5173e747443d3aa7-20260918.parquet` | 3349146 | `faebb74d8c941abc31d841f649632030e348616f4f6db0c18fb03af6f499a9d9` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-5173e747443d3aa7-20260919.parquet` | 3349354 | `ba6f0297064a62264c4f065dce4f39c13ba6b4c1fd59fef669f34ab0ce100977` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-5173e747443d3aa7-20260920.parquet` | 3349688 | `917ea160cf3a95e48c3be8e10b4a99cf9fe436e20b74c0c1a19907c6464297c6` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-5173e747443d3aa7-20260921.parquet` | 3349467 | `71ea70379ffc06ea968a2dc8875f78056c61a7eec3c4811c3148ff2c454e7c21` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-5173e747443d3aa7-20260922.parquet` | 3349489 | `121491a4ac171152de05b19375d7891415e4e0af4d4e940b89ffc846faf930a1` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-629ac830010da9bf-20260918.parquet` | 3342021 | `4d0a83a3c6e1ed504d4a750a3445d5f40ccfac2255be16f5c10839b3e1f0917f` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-629ac830010da9bf-20260919.parquet` | 3340229 | `ed4d485d759fc931fefbff09df69383aa44c035f7f2dcf43f6ebc7c01f54474d` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-629ac830010da9bf-20260920.parquet` | 3340780 | `018cb4e2a48667569d339a0ff887666c66a2af14b17253141b2c4e97d3658787` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-629ac830010da9bf-20260921.parquet` | 3340123 | `feddc2ea3c0a669862ce771e75bbf3900f729df99c7488a12d989cf81b669864` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-629ac830010da9bf-20260922.parquet` | 3340482 | `67ce71fa0705dab5f644d2ba4aa59fec6f11c1c6060a4d053503b4992b6a42cf` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-210170a794dc5a4c-20260918.parquet` | 3355484 | `0ac6d97ae751d0c4d338eb9cd991dd0dc11584c2e3db4ba6bf0de0c130350e9e` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-210170a794dc5a4c-20260919.parquet` | 3355803 | `00e22ce248c5ef0e5ca1441b511aa3f7647fd30f07abc46c57942dd2d88859de` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-210170a794dc5a4c-20260920.parquet` | 3355406 | `280870e8597d6359079e4d4178af355bbc2bd886d413a43535d4fd008adc3db3` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-210170a794dc5a4c-20260921.parquet` | 3355806 | `8dbe7cc89cbc70105ce9118b494d9ed8c409974166742946d23746d56dfa9889` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/oof/morning-t330-210170a794dc5a4c-20260922.parquet` | 3354842 | `505555521bd9ab37d7f54687c344a5e094ba9fdeb95660bc707fd285df13758f` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-2e2daecdec4b64cd-20260918.txt` | 160496 | `d81979c99f866d4dec11a1303d6de0c625dd0d62d557ba6b20fd74a37e193a33` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-2e2daecdec4b64cd-20260919.txt` | 160840 | `96032182a1d978be201dc7d67c11cf355ee19db9cb86b848ce76f81f52a45f30` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-2e2daecdec4b64cd-20260920.txt` | 160616 | `bd48b67b6f992006859c74c4bb89ca7a9e5fdfe68bf2a676b4cc4df23a68b18e` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-2e2daecdec4b64cd-20260921.txt` | 160576 | `8344b781e0aeecc34e4841e3623b31bf5b7a54210ffaf522c152b1fc57062355` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-2e2daecdec4b64cd-20260922.txt` | 160558 | `42de68c4cf4720f3ed0826e948ea8b9c84fb067023fe1451729bd6435f51e03c` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-f3f937c924b1bf58-20260918.txt` | 332046 | `a43bfd35a3f2c14bc075890778f4addd28bf8773bd13328ae9ca22ae39ccc326` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-f3f937c924b1bf58-20260919.txt` | 332714 | `f9960cba2b15a30103c4e8531d04a3a28d6c168c550996547309b398fa6fc342` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-f3f937c924b1bf58-20260920.txt` | 332456 | `dd3c316bc16266fb8e57d879c777b648a38e7b71914e0f2a683f14b5a89aa061` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-f3f937c924b1bf58-20260921.txt` | 332587 | `91b7d64af5d30947b5427405d136b524d0fd81b5dd45bf85ddeecd5a899975d6` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-f3f937c924b1bf58-20260922.txt` | 332572 | `1e99888992048aa8cc32b56766d6c1fedac44742577bc25393f340451b1e9812` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-5173e747443d3aa7-20260918.txt` | 178243 | `10e1cfc8a533d0ddfdbb63ce93aa02d7c8b386d0fd9b6e78da14039529ebf0d9` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-5173e747443d3aa7-20260919.txt` | 178192 | `7bbc1f432a4d5e2f735bd4ec7122bc137342ced1a1d2720114d823811c65bda2` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-5173e747443d3aa7-20260920.txt` | 178145 | `ae91060f9acea962301c39f3a94b5d3c9d3cfb84620622da2e1a8b8448fefb22` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-5173e747443d3aa7-20260921.txt` | 178133 | `29cb80ea0a105972dd5c0ba5513a6bb11d95ce7c4ef16320e57571e6c6c9c2d3` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-5173e747443d3aa7-20260922.txt` | 177968 | `c0dc3deb61ca214e33a3b1d1646b7d02ea04dbacc008eccf4843d66d8534d800` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-629ac830010da9bf-20260918.txt` | 97827 | `08a23987a43e5897d6718d2006014c9be9f3832450a9df434b721df2610b076f` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-629ac830010da9bf-20260919.txt` | 97809 | `05123658df5dc495da52a7d1f3fbe096fbfda4ed1a594ad0c23de480fc79d876` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-629ac830010da9bf-20260920.txt` | 97782 | `0c0686f6a988d6b05e74ff7d99fd6a2deee0aa98a5a7a4276ddf675cfc235a32` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-629ac830010da9bf-20260921.txt` | 98031 | `4ceac937131bd5894311d04ff5bb08b1731010d6b6e01336d5a6b34314edd06c` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-629ac830010da9bf-20260922.txt` | 97956 | `4956c0f9ceb8ba829b4a6f599d57e135bb1ccadfbb6d27b79d5dfe9b95279572` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-210170a794dc5a4c-20260918.txt` | 395370 | `b1b6442b6df9e717fe0ba96c795a62196495374dcadac832f0ef738c0bf927c2` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-210170a794dc5a4c-20260919.txt` | 395380 | `bd2c7dba6260bf978d4b44aa7f5e85e83ee03b705aa26b5b04953c6449819612` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-210170a794dc5a4c-20260920.txt` | 395141 | `52288bb30d9a62270a0cc092668184a9aafc8cd76a82b7719536b13d54e26273` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-210170a794dc5a4c-20260921.txt` | 395257 | `1d74e4f886eb507321f9f7d76761759c77411ae792e5ae6787e359ccaa9e3915` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/models/morning-t330-210170a794dc5a4c-20260922.txt` | 395597 | `5303cd4e1f0f7403d8585b9b0ec6cb9f022556728e112043ce1beefc593afba8` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/test/morning-seen.parquet` | 53263317 | `204fe2e6fd0501134f09b7b1b9f5990313d9f000c4af37ccbf43d87283e35514` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/test/morning-unseen.parquet` | 28395197 | `2991dd7b1714ccc959c9d7d4b5c52b1ede9d8d8bc665d072b182d4530492cfd2` |

### 收盘 OOF、最终模型和 test 预测

| wenjie 绝对路径 | 字节数 | SHA-256 |
| --- | --- | --- |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-25e7bb54e67326f1-20260918.parquet` | 3349395 | `95be635f7d34f00b33af40ab77bca4a74c0fab5069559f6af7cabec52d6c8166` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-25e7bb54e67326f1-20260919.parquet` | 3347780 | `c9579ec124b137c39466fcf31ee906848d8ed309e3ce3a7e1c080b41b16dfba7` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-25e7bb54e67326f1-20260920.parquet` | 3346977 | `e8ed33c674a0dea7b468b301f83bd7223b7e94686c41a4d26815ea91db301217` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-25e7bb54e67326f1-20260921.parquet` | 3347502 | `b315726c55beb09537f78f856962039258b00df91715823013198592d8cb1b60` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-25e7bb54e67326f1-20260922.parquet` | 3346627 | `484d2ea10608d532f1f232dc31e13dae70bbe31ef776ee365e2e81ea0159e810` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5173e747443d3aa7-20260918.parquet` | 3335388 | `f7158486775ae386e34c2c3938e288c3a45649738569420bfcf722223d10c1c7` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5173e747443d3aa7-20260919.parquet` | 3336119 | `95a41132211e30c3c20c2c1920939032256d75fce36b4c6c1f05f0b13dffa214` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5173e747443d3aa7-20260920.parquet` | 3335816 | `1a6e5f5609147b954c1d5f2073fbff9078ddf078da0a823e37e6a44a731763df` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5173e747443d3aa7-20260921.parquet` | 3336498 | `658e0b98ac903f62fa395026c518275d19fa6594b5287db8d7b36737c299c265` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5173e747443d3aa7-20260922.parquet` | 3335937 | `7f46f4705bdf17d51ae06206836d602643cc130993f62cc83e869cf55f62c241` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-8163f87e94fa3686-20260918.parquet` | 3344864 | `7857ef48c7fd6d41773bed647c0a1d7f5e93541c356be6033e4bee141e80a90b` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-8163f87e94fa3686-20260919.parquet` | 3345702 | `3e4505fa9c16fc161cd5ddcbba954d3932307f7d08de62a981b1e957235c7617` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-8163f87e94fa3686-20260920.parquet` | 3346257 | `3a7147175d63632660d2e75c1d6e65e9433664b00e91d5a12284cd39d8e4071a` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-8163f87e94fa3686-20260921.parquet` | 3345954 | `7ac029e1261e6c8c41befbae2ad6e56836cc1c7f8baa8aec3bf61c25eb82f4fb` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-8163f87e94fa3686-20260922.parquet` | 3347598 | `c48eec2016c75103a9e3758a7cdf4ae275ce5e137b63e2bb8aac31e0d04f4db6` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5de07a79d06558f5-20260918.parquet` | 3334078 | `b760d320ee6941fb30c42fd169789ec25900dc90f895d085796c6e4c80b88c8a` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5de07a79d06558f5-20260919.parquet` | 3335082 | `3ac602739feb7772b733f03e15cdf50d77e389eb1c612c9bedea3b020730a031` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5de07a79d06558f5-20260920.parquet` | 3334327 | `f049d225e8e28c5b34541d906081e43536416ecd4725ccc8e378e579a647335a` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5de07a79d06558f5-20260921.parquet` | 3334622 | `244499298a42978bd3865241dffd4258b22b17a0e602cef639e824cd8e6b2361` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-5de07a79d06558f5-20260922.parquet` | 3335001 | `2d6461f8fd5bab5628b1e02a87c27c643b1963269010c1f07c0ae9d3bdef26aa` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-629ac830010da9bf-20260918.parquet` | 3333561 | `b7a7a0580b4a4695081ee37eccb45b3ce125c508a8d143018211377a080d43dc` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-629ac830010da9bf-20260919.parquet` | 3333362 | `18d2b3f56922a22436e5bb8a79f070e838c9be155a5544e7b696d53f5720699c` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-629ac830010da9bf-20260920.parquet` | 3333287 | `a45a65183d28dc98e065ebe00f3b776cb7278184cb7a669bdf81b3ceb68a9fa9` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-629ac830010da9bf-20260921.parquet` | 3333312 | `cf28e98471d08c0e0489783a859a9ed3e4cca8b7e4d54f3968742f0f142dced7` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/oof/close-t330-629ac830010da9bf-20260922.parquet` | 3333556 | `c800a61127e7fdb26cc047d4cf1d8c5984cb5d1d06ce99a6a0c1a42c09416f6e` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-25e7bb54e67326f1-20260918.txt` | 640450 | `d224b943504e66661bd04e0f0eaf2b2a6a99a6c7948cdda0d35abcc1583764e7` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-25e7bb54e67326f1-20260919.txt` | 642715 | `3aaeb29964d80f975b2b9c8b9a2140ac9f82c68127ccb3324984f392dccb9132` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-25e7bb54e67326f1-20260920.txt` | 640786 | `1ff5d2521e173497587eae5e7d2dcb44d5bc661e8c1e6fe7de1639596bab3139` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-25e7bb54e67326f1-20260921.txt` | 637289 | `68777ffd5e6f1857d409552164743b78837cdc2c089b819ce82ccd4bf54dd013` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-25e7bb54e67326f1-20260922.txt` | 649839 | `c49d8cc51f5f55cf193f8a3360f4272368730d4584c7a39521c39603417c1a42` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5173e747443d3aa7-20260918.txt` | 183210 | `d61d8b2b0028bce034b11344709eb7703e97d9557f82b0cf2689ba94177fc162` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5173e747443d3aa7-20260919.txt` | 183246 | `d8b37d77999b9c7ad1437078014786ddf3eba32f2de5514bbaf850af1c948d91` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5173e747443d3aa7-20260920.txt` | 183273 | `0be68a009a8c09c2f446ff98a5292fd4b34e30d590e0acc1706bb9bf13fb4559` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5173e747443d3aa7-20260921.txt` | 183393 | `d70eb949986ff288252b1198e416bd1c5494b12a8387fc80b1af9322da1c8673` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5173e747443d3aa7-20260922.txt` | 183022 | `eb5bd86a4ea69747a766fad2b9bb066844167040f649980ed335153eb8ab7b04` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-8163f87e94fa3686-20260918.txt` | 445026 | `86c08544ef5216a02354acd1172aff2501fa96fa8ee8c2a151eb63deb3f0b21e` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-8163f87e94fa3686-20260919.txt` | 449121 | `0a4853a6f27e7e329419b6669945cecd274d9706afcc7fe0f8653f537dfecebc` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-8163f87e94fa3686-20260920.txt` | 453203 | `4e90999210d015873d0006968e72e7a7882441469571e5b03a04ed800a39c353` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-8163f87e94fa3686-20260921.txt` | 451895 | `9b20afcde5914028c38bc61175b38d2ea2856a81f2dcb4478e663f3fd8bf3702` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-8163f87e94fa3686-20260922.txt` | 449491 | `98c3314810aa9ecbf5c05a6496cf9c47edb9c0922f1cbe415fb5bab46b6a23ad` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5de07a79d06558f5-20260918.txt` | 195101 | `a6a248fefb295bbfc3b878142867fdd54a0cadff9c40b71406309232f8c84150` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5de07a79d06558f5-20260919.txt` | 194895 | `47cd6d147ca415a1b348779cfcbf67927772d8cd88784a8c6441867c252e04ff` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5de07a79d06558f5-20260920.txt` | 195273 | `372bd6815a3f85f998c531becd0bd9f3fcdc1fdd1a93f353cc232eaf2d99bb21` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5de07a79d06558f5-20260921.txt` | 195044 | `64ad3d797ba7cb596cd6d69c0ba5170394474327e20597e0fb27d0c3b1b325e1` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-5de07a79d06558f5-20260922.txt` | 195214 | `a3fa0f421276635364fd02a3a932af74621c551098ada5f786c28214a7af3056` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-629ac830010da9bf-20260918.txt` | 200600 | `4f846a00ef9bc56634147418bc308e72a8d3593a2a400964bd6d56009feab1d7` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-629ac830010da9bf-20260919.txt` | 200451 | `af670ed73ee3ef555ae81c5f079ef5bae8dc21457c384b905c800c85cb7a1418` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-629ac830010da9bf-20260920.txt` | 200686 | `fe588f7928ce6d1b3a607d0e5920bdb60f3c4101ccd9309ecf53150801f958ae` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-629ac830010da9bf-20260921.txt` | 200539 | `5b0d1e687348ff0c19f8d4622a9ed37cbf96b1431eaf716cfbbd4f4c770df1bc` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/models/close-t330-629ac830010da9bf-20260922.txt` | 200720 | `6acdd4518f2b33b2991eac36f54128e959f7fc98129a3476df4a78239d2d13e2` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/test/close-seen.parquet` | 53132353 | `2f1322262370afc4473d38f4f422146db4eea7cb04975d37a53af213e7ef737d` |
| `/home/wenjie/hdd-store/outputs/sirui/sse340-20261108-01a1bb92/search/close-h14/test/close-unseen.parquet` | 28388854 | `8180715a8c490c06a4b2a8f4b2aca2554bd1bec6c5240f38fa29aeedaeb446af` |
