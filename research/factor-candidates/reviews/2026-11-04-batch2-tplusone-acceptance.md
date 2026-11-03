# 第2批 TPLUSONE 补充合同核对

五列已按用户确认改写当前价定义并写补充预注册，保持 reviewed；公司行动准入未通过，计算未启动。本报告不将未计算列记成全缺失结果。

09:35 标签线 close 仅在线 volume>0 时有效，volume=0 时当前价缺失；完整审核原文已写入 logic.observation、availability.inputs 及五个 definition。原第12轮停算备注保留，并接上本轮补算说明，新增 round 12 pass。补充预注册使用 replaces_registry 及原 v1 的 SHA，只替换五个同 ID，公共读取器回读和逐字定义检查通过，其余25列及原冻结文件不改。

## 公司行动合同

1a 的已签收调整输入是 ex_cum_factor 和当日有效 prev_close；已验收的 stock_features 用 close/prev_close 构造可比日收益，历史窗口按日链乘，不以全期最终复权锚回填。1a/1c 的股本合同是 circulation_a/total_a 的历史 as-of 口径。上述资料没有签收将 T−1 分钟成本价格和相应成交股数同时换到 T 日尺度的变换及事件身份。稀疏复权因子或流通股本的相邻比值不能直接作为该合同，现金分红与送转对股数的影响也不能混用。

按本轮 PLAN B3，停止 TPLUSONE 五列。缺的是09:35前已知并生效的公司行动价格、股数联合调整合同及对应签收证据。本轮不新下载米筐数据，不自行建立替代算法；其余 C–E 继续。

|列|计算|缺失率|10项复算/未来信息|与既有25列相关|
|---|---|---|---|---|
|VAR-TPLUSONE-GAINMASS-001-01|未启动|不适用|未运行|未运行|
|VAR-TPLUSONE-GAINMASS-001-02|未启动|不适用|未运行|未运行|
|VAR-TPLUSONE-GAINMASS-001-03|未启动|不适用|未运行|未运行|
|VAR-TPLUSONE-GAINMASS-001-04|未启动|不适用|未运行|未运行|
|VAR-TPLUSONE-GAINMASS-001-05|未启动|不适用|未运行|未运行|

09:35线成交量为0的占比未测量：整项科学输入未通过，未为统计这项比例重新提取全期分钟。没有服务器业务运行、输出或新增查询；未重算已签收25列。

T+1 制度依据沪3.1.4、深3.1.4；分钟分母和盘后固定价格交易边界沿交易规则摘要第5、9节。原交易规则摘要不改。上述不足是本批计算合同的缺口，不从交易规则补出数据转换公式。

证据路径、LF内容SHA和逐列状态见[同名JSON](2026-11-04-batch2-tplusone-acceptance.json)。补充预注册为 PLAN/factor_preregister_candidates_batch2_round13_v1.yaml。代码实现没有启动，五列待审核后补足公司行动合同。
