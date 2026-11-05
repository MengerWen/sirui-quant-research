# 第 17 轮 1b 输入核对与停止记录

**状态：输入集合核对通过，传输准入未通过；16 列未计算、未签收。**

正式期为 2024-01-02 至 2026-10-30，两市各 683 日。第 1 批预注册及定义保持，热身前的缺失按结构性缺失单列，不回填、不缩短窗口。细项见 [JSON](2026-11-05-batch1b-acceptance.json) 和 [第 1 批计算 PLAN](../../../PLAN/2026-10-31-factor-candidates-batch1-compute.md)。

|市场|账户及签收集合|清单 SHA-256|覆盖|
|---|---|---|---|
|沪市|wenjie：`outputs/sirui/sse-latest-20261103-01a19eb6/collections/2026-10-30/collection.json`|`cbb07fd89a3a3a6c451bd81c34cf4834ad670cb688c07acdb7d86595b1cbd158`|683 日；原 A564+B37、恢复 2 日、新增 80 日|
|深市|wangly：`outputs/sirui/published/szse-model328-factor-bank/szse-incremental-completion-20261101/result-collection-final.json`|`3837fdfe461bf053eeb1f59d6aef8f6e2d550dfe3c11aac2875cd802b11549f6`|683 日；原 601 日和新增 82 日|

沪市通过本账户原生 GET 回读；深市通过只读原文件回读。两份完整 SHA、日历与列登记一致。S3FS 的 collections 虚拟目录显示 root 权限，直接文件读取返回 Permission denied；原生读取正常，未修改目录权限。未把集合元数据核对称为全量因子载荷复验。

两市均有下列 6 个输入，沪市使用下表原名，深市集合使用 `old__` 加原名；原 old256 分片使用原名，由签收 receipt 和 scope 的 original/model 映射对应。

|列|买侧|卖侧|
|---|---|---|
|f54_algo_union_strength|`f54_algo_union_strength__side_buy__den_all_orders__win_0930_0935`|`f54_algo_union_strength__side_sell__den_all_orders__win_0930_0935`|
|f126_algo_shock_withdrawal|`f126_algo_shock_withdrawal__side_buy__den_all_orders__win_0930_0935`|`f126_algo_shock_withdrawal__side_sell__den_all_orders__win_0930_0935`|
|f133_directional_taker_net|`f133_directional_taker_net__side_buy__den_all_orders__win_0930_0935`|`f133_directional_taker_net__side_sell__den_all_orders__win_0930_0935`|

## 传输停止条件

只读分页盘点原 601 日 `old256/days/` 的全部 `factors.parquet`：601 文件、**4,372,861,295 字节（4.073 GiB）**，单文件 6,930,191–7,573,951 字节。起止文件、首文件签收 SHA 及前缀在 JSON。此数仅为已确认的传输下界，还不含新增 82 日、PIT 行业与股票池、全部已签收批次的相关性对照。

6 列包含在 256 列原始分片中；已签收集合没有单独的六列投影入口。wangly 本轮禁止抽取、合并计算，而完整文件中转已超过两会话合计 3 GiB 的门槛。因此按第 17 轮 PLAN 停在 D 的输入传输项：未传输因子面板，未为缩减传输另做抽取，未启动一个季度试跑或全期计算。后续传输清单和完整 SHA 验证仍待此项审核决定。

每列 10 个独立前缀、未来信息、按年市场的结构性缺失、所有已签收批次的 |r| 对照及 market 每日同值均未执行，不能视为验收通过。五族状态保持 reviewed。未创建 batch1b 输出目录，无本项计算缓存或副本。
