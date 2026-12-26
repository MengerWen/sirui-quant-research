# XSHE 固定退出决策的时间对照

登记签名 5a5186a8af5cea7fbba1b97756ebeb70101b0660594cc7a5dfda66a9d0ce5475。
四个独立交易日 2024-12-16、17、20、25，原 8 键和新增 201 键，T、D、B 共 381 行，各臂独立。
输入由 join W20 匿名签收 dccb9437e4685c4a22c66c8cdd2c380430b70fac11c57a33c2525ae0f9f24fa5、
其原机归档及 model W25–28 签收共同限定。无查询，无策略选择。仅用于检验采样节奏。

## 复用及新增

- W23 after_pages.ranged、legacy、sealed 复核两种页。分阶段读取，禁止通过旧退出定价筛选新委托。
  复用原机 join W20/archive 的 model@f9f55f365、exec@b70d39664 和 W28 sealed_import.read_phase。
  只把早盘开仓申请与回报交给冻结函数，买先的交收资格、历史就绪时刻均未知。
- 三组北京时间全局决策 D 为 11:20:00、11:19:59、11:19:58。按 [D−3s,D) 内事件且
  E<R≤D，以 prior_limits.latest 判买一限价，含同批歧义和倒序保护。严格退出要求
  D+3s<E<R≤D+6s。两个原页在 11:20:00 拼接，先执行事件窗隔离。
  使用 after_compare.batches 保留首个合规实收整批。原 depth_page 固定 D，故只提取原
  relay_page.cpp 的 project 及 replay.hpp 中 Tape，原时钟不平移。只读离线批处理，不链接查询。
- prior_limits.leg、relay_probe.match 和 range_limits.additional 复用十档、整手、50ms 模拟回报、
  买卖 90/590 ppm 费用及成本守恒。W20 原版和严格版仅引用。after_compare.compare 只比较
  两侧已证同意图；共同部分按含费配对均价差，剩余部分按各自均价。双端各一跳按每配对股
  扣 0.02 元单列。不能用缺帧判定零成交。交易所库存、真实回报、终值和整户收益均不推定。
- 按 join.after.compare.gap 与 ledger.close_mark.value 的恒等式，逐日逐股在臂间及相同时点
  对照间求差，保存原机系数、现金差及未知退出量。现金用 10⁻⁷ 元，股价分，数量股。
  条件余量为买入减有成交证据的退出，含退出未知数量。可确认余量单列。打平所需终值为
  条件现金变化的相反数，并非价格预测。全抵销时无待求终值。无证券明细出机。
- 一进程一线程，四日常驻，原件逐页验签，单次统一批量解码。四日工程门墙钟目标 120 秒，
  含热区及父账户峰值不超过 85 GiB，零 swap。只在获批独立热区保留冻结、成交、逐日差量和
  摘要供 ledger 复验，工作区新增预算 1 GiB。guard 后 verify、resume 逐字核对签收，不补件。

入口在独立检出根目录。先运行 bash research/t0_index_alpha/exec/phase_run.sh stage REV，
以外部核对的 plan SHA 顺次运行同脚本 gate REV PIN、verify REV PIN GATE、resume REV PIN GATE。
本机测试用 scripts/run_windows_pytest.py 跑 test_exit_phase.py，Linux 用 python3 -B -m unittest
research.t0_index_alpha.exec.test_exit_phase 验证原生批处理。
