# 2026-10-26 Z3：P75 四配置分解核对

Z2 仍在采集。已验证 A 的原留存产物；B、C、D 尚未计算，Z3 尚未签收。

## r08 对照来源

按 `selected-version.json` 核对 2026-03-19 的完整过程收据 SHA `cc3c05a6e0875102eded4ad9dc832a4ad0f9e48c571b45f1fff443e070e52b0a` 和 guard SHA `ac434f00ef95f6c245ad744c204ca6fa3d36ab2889231f2e12bfcba146faa1c6`，均一致。原收据记录正确性、资源通过，完整业务耗时 388.554 秒，绑定 r08 `0cede02f02561e8bd5cd7200b6cfe62127538002`。

三个产物均从 wangly 的持久存储完整回读：344 列面板 9,300,420 字节、SHA `3d1d158dea05d39ce3be26d17baee587f38c35283054309ae41d93573b81cf95`；审计 27,817 字节、SHA `a2618f6ebb7de0e103ac4d5710814511d2ed8bec4ceff9e7bb1ccb1af2c01b34`；清单 876 字节、SHA `95227e0fccd5b8b769b58f361b85a95951587ca74daf0ce7b97d095b9b09117b`。A 可直接使用原结果，无需重算。原路径、完整过程收据和回读证明在 `z3-r08-source-inventory.json`、`z3-r08-artifact-readback.json`。

## 比较入口复用评核

`compare_raw_bank_exact.compare` 已核对股票日键、数值和缺失，但为每个差异单元生成一行，且浮点相等不会区分正负零。`compare_open5m_registered_panels.compare_registered` 已有排序键校验、逐列有界统计及有限值检查，更适合 Z3 和 Z5；在其上增加显式逐位比较选项和有限值最大绝对差。逐位选项禁止相对容差，NaN 只比较缺失状态；正式浮点值比较完整 IEEE-754 二进制表示。保留原默认比较行为。全期对照按列累计计数和最大差，不持久保存每个差异单元。

scope v1/v3 的列对齐仍须按范围文件顺序和 `logical_factor_id` 验证；允许变化集合由冻结范围的依赖和参数消费者确定。逐位比较函数通过单元测试不代表 Z3 不变量通过，真实判定须等待 B、C、D 产物及逐股特殊通道正 gap 计数。
