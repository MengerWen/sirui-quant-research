# 现有因子：逐列参照与基础定义

生成日期：2026-10-30。生成依据 commit：`9674901c4b6559d95a202554e5a8eeea2548e6f6`。

列清单以两个正式 scope 及八个参照族为准，逐列核对深市 344、沪市 340；没有加入 scope 之外的历史列。下列基础 ID 是现有库的命名，不是本轮新增族或变体。

分组依据：[参照族登记](../../families/)；深市 [因子/algobench/configs/open5m_corrected_344_scope_v3.json](../../../../因子/algobench/configs/open5m_corrected_344_scope_v3.json)；沪市 [因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json)。

本材料按参照族拆分；请同时上传本文件与 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。附录完整保留该族 272 列，不截断。

## 窗口、方向、分母与说明来源

- 同名列在两市的输入口径可能不同。沪市逐项按 source_column 关联当前 scope registrations.definition_json 的 construction 原文（同一来源列的 px/act 等登记版本分别保留）；公共输入使用 Qv、首次公开消息 t0、实际 A 公开量和公开成交价。Nv 分母遵循沪市可观察新单资格，不把不可见原始母单或真实提交量当作已知。沪市注册的 union_members、replay、response、marketability_method 等完整合同见正式 scope；下文含义不能覆盖这些合同。
- 现有 scope 都是 `[09:30,09:35)` 的开盘五分钟窗口；买卖方向按正式列名保留，只登记实际存在的方向。深市模型列加 old__/depth__/cancel_buy__/cancel_sell__ 前缀，沪市使用对应正式列名。
- 旧库列的 `side_buy/side_sell` 分子按订单方向分组，`den_all_orders` 是窗口双边全部有效去重新订单数；不能改成各方向订单数，也不能当作 ADV、成交额或盘口深度分母。见 [PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml](../../../../PLAN/factor_preregister_intraday_open5m_count_proxy_v2.yaml) 的 denominator 和 projections。
- depth 的 dm01–dm11 以双边全部有效新订单数 N 为分母；dm12 为该侧命中数 C/N 再乘五个一分钟箱的归一化熵 H。提交前盘口、原始提交量和主动撮合结束证据按 depth PLAN §3；开盘前上下文只用于初始化，不进入分母。
- cancel 的年龄带为 `[1s,10s)`，周期为 500/1000ms；cph01–cph05 各有 heat_20ms/heat_50ms，cph06–cph07 为 sharp_20_50ms。实际 buy/sell 列按 [PLAN/2026-09-09-cancel-phase-buy-sell-completion.md](../../../../PLAN/2026-09-09-cancel-phase-buy-sell-completion.md)；早期 pooled total PLAN 不代表这两组方向列。分母必须逐列读 den token，不能统一解释成订单数。
- 含义优先摘录有明确中文解释的现有文档，逐条注明路径和行号；找不到明确文字的记“未找到说明”。8/27 解释/审计是含义线索，不代表其审计建议均已实施；当前字段、登记逻辑及校准定义同时列出，具体函数行为仍以当前代码和正式合同为准。
- 深市当前方法登记：[PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml](../../../../PLAN/factor_preregister_intraday_open5m_raw_bank_v7.yaml)，由 [因子/algobench/src/algobench/formal_corrected344_manifest.py:20](../../../../因子/algobench/src/algobench/formal_corrected344_manifest.py#L20) 的 CURRENT_METHOD_REGISTRY 绑定。consensus 采用该登记的 raw_observable 定义；基础记录、21 个 eventmatch 模板及四个 f16 分量均取该文件。历史记录内的 win_0930_1030 不覆盖本次 scope 的 win_0930_0935。

## FAM-REF-SSE-CANCEL-BUY-001 · 沪市 cancel-phase 买侧

市场：sse；列数：24。权威登记：`因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=cancel_buy); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666`。

参照族文件：[原登记](../../families/FAM-REF-SSE-CANCEL-BUY-001.yaml)。

### cph01_cancel_phase_kernel_energy

含义：检测任意相位是否存在任意可分辨多峰结构。 来源：[PLAN/2026-09-01-cancel-phase-factor-library-implementation.md:23](../../../../PLAN/2026-09-01-cancel-phase-factor-library-implementation.md#L23)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：域内所有事件对的heat核能量，扣对角，沿原归一。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_event_pairs；win=win_0930_0935；side=buy。

```text
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935__side_buy
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_event_pairs__win_0930_0935__side_buy
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935__side_buy
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_event_pairs__win_0930_0935__side_buy
```

### cph02_cancel_phase_cross_cycle_coherence

含义：检测同一相位模板是否跨等待周期重复。 来源：[PLAN/2026-09-01-cancel-phase-factor-library-implementation.md:24](../../../../PLAN/2026-09-01-cancel-phase-factor-library-implementation.md#L24)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：不同cycle之间的heat核相干，沿原跨周期分母。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_cycle_pairs；win=win_0930_0935；side=buy。

```text
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935__side_buy
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935__side_buy
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935__side_buy
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935__side_buy
```

### cph03_cancel_phase_cross_fitted_total_variation

含义：估计跨周期复现的全部异常相位质量，降低多峰数量对二次能量的机械稀释。 来源：[PLAN/2026-09-01-cancel-phase-factor-library-implementation.md:25](../../../../PLAN/2026-09-01-cancel-phase-factor-library-implementation.md#L25)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：奇偶完整cycle交叉拟合的相位TV，沿原概率归一。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_fit_cycles；win=win_0930_0935；side=buy。

```text
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935__side_buy
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935__side_buy
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935__side_buy
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935__side_buy
```

### cph04_cancel_phase_kernel_attention_energy

含义：将相位结构的二阶能量相对于全部有效新订单强度进行尺度化。 来源：[PLAN/2026-09-01-cancel-phase-factor-library-implementation.md:26](../../../../PLAN/2026-09-01-cancel-phase-factor-library-implementation.md#L26)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：域内heat能量/(Nv_side²·原核常数)，Nv_side是本方向通过原质量门的有效可见生命周期订单数。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_all_orders_squared；win=win_0930_0935；side=buy。

```text
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935__side_buy
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935__side_buy
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935__side_buy
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935__side_buy
```

### cph05_cancel_phase_cross_order_kernel_energy

含义：只比较不同订单，防止单订单拆分消息自行制造相位集中。 来源：[PLAN/2026-09-01-cancel-phase-factor-library-implementation.md:27](../../../../PLAN/2026-09-01-cancel-phase-factor-library-implementation.md#L27)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：不同订单之间的heat核能量，扣同单自贡献。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_order_pairs；win=win_0930_0935；side=buy。

```text
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935__side_buy
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935__side_buy
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935__side_buy
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935__side_buy
```

### cph06_cancel_phase_sharp_kernel_energy

含义：使用统一 Fourier 标度的 20ms–50ms 差核测量窄锐结构。 来源：[PLAN/2026-09-01-cancel-phase-factor-library-implementation.md:28](../../../../PLAN/2026-09-01-cancel-phase-factor-library-implementation.md#L28)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：所有事件对20–50ms差核锐度，沿原分母，保留负值。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_sharp_20_50ms；den=den_event_pairs；win=win_0930_0935；side=buy。

```text
cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935__side_buy
cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935__side_buy
```

### cph07_cancel_phase_cross_order_sharp_kernel_energy

含义：在不同订单之间计算同一锐度差核，排除单订单拆包的锐度自贡献。 来源：[PLAN/2026-09-01-cancel-phase-factor-library-implementation.md:29](../../../../PLAN/2026-09-01-cancel-phase-factor-library-implementation.md#L29)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：跨订单20–50ms差核锐度，扣同单自贡献。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_sharp_20_50ms；den=den_cross_order_pairs；win=win_0930_0935；side=buy。

```text
cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935__side_buy
cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935__side_buy
```

## FAM-REF-SSE-CANCEL-SELL-001 · 沪市 cancel-phase 卖侧

市场：sse；列数：24。权威登记：`因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=cancel_sell); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666`。

参照族文件：[原登记](../../families/FAM-REF-SSE-CANCEL-SELL-001.yaml)。

### cph01_cancel_phase_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：域内所有事件对的heat核能量，扣对角，沿原归一。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_event_pairs；win=win_0930_0935；side=sell。

```text
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935__side_sell
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_event_pairs__win_0930_0935__side_sell
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935__side_sell
cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_event_pairs__win_0930_0935__side_sell
```

### cph02_cancel_phase_cross_cycle_coherence

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：不同cycle之间的heat核相干，沿原跨周期分母。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_cycle_pairs；win=win_0930_0935；side=sell。

```text
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935__side_sell
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935__side_sell
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935__side_sell
cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935__side_sell
```

### cph03_cancel_phase_cross_fitted_total_variation

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：奇偶完整cycle交叉拟合的相位TV，沿原概率归一。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_fit_cycles；win=win_0930_0935；side=sell。

```text
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935__side_sell
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935__side_sell
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935__side_sell
cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935__side_sell
```

### cph04_cancel_phase_kernel_attention_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：域内heat能量/(Nv_side²·原核常数)，Nv_side是本方向通过原质量门的有效可见生命周期订单数。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_all_orders_squared；win=win_0930_0935；side=sell。

```text
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935__side_sell
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935__side_sell
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935__side_sell
cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935__side_sell
```

### cph05_cancel_phase_cross_order_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：不同订单之间的heat核能量，扣同单自贡献。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_order_pairs；win=win_0930_0935；side=sell。

```text
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935__side_sell
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935__side_sell
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935__side_sell
cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935__side_sell
```

### cph06_cancel_phase_sharp_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：所有事件对20–50ms差核锐度，沿原分母，保留负值。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_sharp_20_50ms；den=den_event_pairs；win=win_0930_0935；side=sell。

```text
cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935__side_sell
cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935__side_sell
```

### cph07_cancel_phase_cross_order_sharp_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

沪市正式构造原文：version=shared：年龄一律为tC-t0，按原10ms格、500/1000ms周期、heat/sharp核计算：跨订单20–50ms差核锐度，扣同单自贡献。分母不足沿原不可用规则，不把数据损坏或数学未定义造为0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_sharp_20_50ms；den=den_cross_order_pairs；win=win_0930_0935；side=sell。

```text
cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935__side_sell
cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935__side_sell
```

## FAM-REF-SSE-DEPTH-001 · 沪市 depth-match

市场：sse；列数：20。权威登记：`因子/algobench/configs/sse_public_340_scope_v3.json#columns (source=depth); content_sha256=4137a50de897f42939892ad814bd4417e8791823d0fea34eb19db5f1221a6666`。

参照族文件：[原登记](../../families/FAM-REF-SSE-DEPTH-001.yaml)。

### dm01_exact

含义：提交时精确匹配一档。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:116](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L116)。

沪市正式构造原文：version=shared：I(A_hard且Qv=D1)；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm01_exact_buy
dm01_exact_sell
```

### dm02_confirmed

含义：数量匹配且实际执行确认。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:117](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L117)。

沪市正式构造原文：version=shared：dm01·I(初始撮合已闭合且主动成交总量=一档成交量=D1)；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm02_confirmed_buy
dm02_confirmed_sell
```

### dm05_lot_floor

含义：按 100 股网格向下对应深度。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:120](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L120)。

沪市正式构造原文：version=shared：I(A_hard且D1>=100且Qv=floor(D1/100)·100)；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm05_lot_floor_buy
dm05_lot_floor_sell
```

### dm06_soft_under

含义：一档以下 1% 范围内的软匹配。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:121](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L121)。

沪市正式构造原文：version=shared：A_hard·I(Qv<=D1)·max(0,1-(D1-Qv)/(0.01D1))，D1=0沿原0/不可用约定；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm06_soft_under_buy
dm06_soft_under_sell
```

### dm07_fresh_match

含义：匹配一秒内发生数量变化的最优档。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:122](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L122)。

沪市正式构造原文：version=shared：dm01·I(D1(t0)≠D1(t0-1s-)且p1(t0)=p1(t0-1s-))；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm07_fresh_match_buy
dm07_fresh_match_sell
```

### dm08_adaptive_repeat

含义：短时连续的变数量匹配。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:123](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L123)。

沪市正式构造原文：version=shared：本单与同方向紧邻可见可成交候选都命中dm01、t0间隔<=1s且Qv不同；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm08_adaptive_repeat_buy
dm08_adaptive_repeat_sell
```

### dm09_two_level

含义：精确对应前两档累计量。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:124](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L124)。

沪市正式构造原文：version=shared：Qv按已定值。若Qv=D1+D2、D1,D2>0且闭合初始执行实际遍历p1和p2，则R2由实际执行证明为1；有A余量且Qv>已执行量时，用公开停止价/剩余挂单和当时仍在的p2判断有效执行边界。按原两档尺寸意图归约，不要求原市价子类型。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm09_two_level_buy
dm09_two_level_sell
```

### dm10_excess_cancel

含义：只拿当前一档流动性并迅速撤余量。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:125](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L125)。

沪市正式构造原文：version=shared：Qv>D1，初始撮合闭合且只吃完p1，随后同价A显示余量、<=100ms主动全撤、无期间被动T；p2存在时由公开停止/显示报价界限定有效一档执行。按原方向/Nv归约；无A主动C的纯T贡献0。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm10_excess_cancel_buy
dm10_excess_cancel_sell
```

### dm11_recent

含义：基础匹配的近期权重。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:126](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L126)。

沪市正式构造原文：version=shared：dm01·2^(-(09:35-t0)/60s)；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
dm11_recent_buy
dm11_recent_sell
```

### dm12_persistent

含义：基础匹配在五分钟内的持续分布。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:127](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L127)。

沪市正式构造原文：version=shared：本方向dm01计数C·五个分钟命中频率熵H/Nv；按原双边共同Nv归约（dm12已在式中含Nv）。A_hard采用现有公开初始撮合资格：有入场主动T即成立，纯被动A无可成交性。初始块和盘口须通过原输入质量检查。 来源：[因子/algobench/configs/sse_public_340_scope_v3.json](../../../../因子/algobench/configs/sse_public_340_scope_v3.json) 的 registrations.definition_json。

展开：side=buy,sell；win=win_0930_0935；den=C/N * H。

```text
dm12_persistent_buy
dm12_persistent_sell
```

## FAM-REF-SSE-OLD-001 · 沪市旧因子库

272 列完整明细与基础因子含义见 [existing-factors-FAM-REF-SSE-OLD-001.md](existing-factors-FAM-REF-SSE-OLD-001.md)，作为本材料的必读附录。

## FAM-REF-SZSE-CANCEL-BUY-001 · 深市 cancel-phase 买侧

市场：szse；列数：24。权威登记：`因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=cancel_buy].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784`。

参照族文件：[原登记](../../families/FAM-REF-SZSE-CANCEL-BUY-001.yaml)。

### cph01_cancel_phase_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_event_pairs；win=win_0930_0935；side=buy。

```text
cancel_buy__cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935
cancel_buy__cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_event_pairs__win_0930_0935
cancel_buy__cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935
cancel_buy__cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_event_pairs__win_0930_0935
```

### cph02_cancel_phase_cross_cycle_coherence

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_cycle_pairs；win=win_0930_0935；side=buy。

```text
cancel_buy__cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935
cancel_buy__cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935
cancel_buy__cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935
cancel_buy__cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935
```

### cph03_cancel_phase_cross_fitted_total_variation

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_fit_cycles；win=win_0930_0935；side=buy。

```text
cancel_buy__cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935
cancel_buy__cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935
cancel_buy__cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935
cancel_buy__cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935
```

### cph04_cancel_phase_kernel_attention_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_all_orders_squared；win=win_0930_0935；side=buy。

```text
cancel_buy__cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935
cancel_buy__cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935
cancel_buy__cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935
cancel_buy__cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935
```

### cph05_cancel_phase_cross_order_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_order_pairs；win=win_0930_0935；side=buy。

```text
cancel_buy__cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935
cancel_buy__cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935
cancel_buy__cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935
cancel_buy__cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935
```

### cph06_cancel_phase_sharp_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_sharp_20_50ms；den=den_event_pairs；win=win_0930_0935；side=buy。

```text
cancel_buy__cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935
cancel_buy__cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935
```

### cph07_cancel_phase_cross_order_sharp_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_sharp_20_50ms；den=den_cross_order_pairs；win=win_0930_0935；side=buy。

```text
cancel_buy__cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935
cancel_buy__cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935
```

## FAM-REF-SZSE-CANCEL-SELL-001 · 深市 cancel-phase 卖侧

市场：szse；列数：24。权威登记：`因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=cancel_sell].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784`。

参照族文件：[原登记](../../families/FAM-REF-SZSE-CANCEL-SELL-001.yaml)。

### cph01_cancel_phase_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_event_pairs；win=win_0930_0935；side=sell。

```text
cancel_sell__cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_event_pairs__win_0930_0935
cancel_sell__cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_event_pairs__win_0930_0935
cancel_sell__cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_event_pairs__win_0930_0935
cancel_sell__cph01_cancel_phase_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_event_pairs__win_0930_0935
```

### cph02_cancel_phase_cross_cycle_coherence

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_cycle_pairs；win=win_0930_0935；side=sell。

```text
cancel_sell__cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935
cancel_sell__cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935
cancel_sell__cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_cycle_pairs__win_0930_0935
cancel_sell__cph02_cancel_phase_cross_cycle_coherence__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_cycle_pairs__win_0930_0935
```

### cph03_cancel_phase_cross_fitted_total_variation

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_fit_cycles；win=win_0930_0935；side=sell。

```text
cancel_sell__cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935
cancel_sell__cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935
cancel_sell__cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_fit_cycles__win_0930_0935
cancel_sell__cph03_cancel_phase_cross_fitted_total_variation__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_fit_cycles__win_0930_0935
```

### cph04_cancel_phase_kernel_attention_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_all_orders_squared；win=win_0930_0935；side=sell。

```text
cancel_sell__cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935
cancel_sell__cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935
cancel_sell__cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_all_orders_squared__win_0930_0935
cancel_sell__cph04_cancel_phase_kernel_attention_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_all_orders_squared__win_0930_0935
```

### cph05_cancel_phase_cross_order_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_heat_20ms,kernel_heat_50ms；den=den_cross_order_pairs；win=win_0930_0935；side=sell。

```text
cancel_sell__cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935
cancel_sell__cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_500ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935
cancel_sell__cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_20ms__den_cross_order_pairs__win_0930_0935
cancel_sell__cph05_cancel_phase_cross_order_kernel_energy__age_1000_10000ms__period_1000ms__kernel_heat_50ms__den_cross_order_pairs__win_0930_0935
```

### cph06_cancel_phase_sharp_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_sharp_20_50ms；den=den_event_pairs；win=win_0930_0935；side=sell。

```text
cancel_sell__cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935
cancel_sell__cph06_cancel_phase_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_event_pairs__win_0930_0935
```

### cph07_cancel_phase_cross_order_sharp_kernel_energy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：age=age_1000_10000ms；period=period_1000ms,period_500ms；kernel=kernel_sharp_20_50ms；den=den_cross_order_pairs；win=win_0930_0935；side=sell。

```text
cancel_sell__cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_500ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935
cancel_sell__cph07_cancel_phase_cross_order_sharp_kernel_energy__age_1000_10000ms__period_1000ms__kernel_sharp_20_50ms__den_cross_order_pairs__win_0930_0935
```

## FAM-REF-SZSE-DEPTH-001 · 深市 depth-match

市场：szse；列数：24。权威登记：`因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=depth].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784`。

参照族文件：[原登记](../../families/FAM-REF-SZSE-DEPTH-001.yaml)。

### dm01_exact

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm01_exact_buy
depth__dm01_exact_sell
```

### dm02_confirmed

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm02_confirmed_buy
depth__dm02_confirmed_sell
```

### dm03_price_room

含义：价格允许第二档，数量止于一档。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:118](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L118)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm03_price_room_buy
depth__dm03_price_room_sell
```

### dm04_price_cap

含义：价格和数量同时约束一档。 来源：[PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md:119](../../../../PLAN/2026-09-08-C7.1-depth-match-buy-sell-factor-implementation.md#L119)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm04_price_cap_buy
depth__dm04_price_cap_sell
```

### dm05_lot_floor

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm05_lot_floor_buy
depth__dm05_lot_floor_sell
```

### dm06_soft_under

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm06_soft_under_buy
depth__dm06_soft_under_sell
```

### dm07_fresh_match

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm07_fresh_match_buy
depth__dm07_fresh_match_sell
```

### dm08_adaptive_repeat

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm08_adaptive_repeat_buy
depth__dm08_adaptive_repeat_sell
```

### dm09_two_level

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm09_two_level_buy
depth__dm09_two_level_sell
```

### dm10_excess_cancel

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm10_excess_cancel_buy
depth__dm10_excess_cancel_sell
```

### dm11_recent

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=all_valid_new_orders_N。

```text
depth__dm11_recent_buy
depth__dm11_recent_sell
```

### dm12_persistent

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=buy,sell；win=win_0930_0935；den=C/N * H。

```text
depth__dm12_persistent_buy
depth__dm12_persistent_sell
```

## FAM-REF-SZSE-OLD-001 · 深市 旧因子库

市场：szse；列数：272。权威登记：`因子/algobench/configs/open5m_corrected_344_scope_v3.json#features[source=old].model_column; content_sha256=6614fc78927452ea9f45ab6fc7d15f7d9515cef41270a5ab6db3d1d8f9a7b784`。

参照族文件：[原登记](../../families/FAM-REF-SZSE-OLD-001.yaml)。

### f03_curg_hybrid_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f03_curg_hybrid_c__side_buy__den_all_orders__win_0930_0935
old__f03_curg_hybrid_c__side_sell__den_all_orders__win_0930_0935
```

### f04_fastcancel_1s_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f04_fastcancel_1s_c__side_buy__den_all_orders__win_0930_0935
old__f04_fastcancel_1s_c__side_sell__den_all_orders__win_0930_0935
```

### f05_fleet_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f05_fleet_c__side_buy__den_all_orders__win_0930_0935
old__f05_fleet_c__side_sell__den_all_orders__win_0930_0935
```

### f06_touchfleet_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f06_touchfleet_c__side_buy__den_all_orders__win_0930_0935
old__f06_touchfleet_c__side_sell__den_all_orders__win_0930_0935
```

### f07_pfexit_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f07_pfexit_c__side_buy__den_all_orders__win_0930_0935
old__f07_pfexit_c__side_sell__den_all_orders__win_0930_0935
```

### f10_repost_cf_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f10_repost_cf_c__side_buy__den_all_orders__win_0930_0935
old__f10_repost_cf_c__side_sell__den_all_orders__win_0930_0935
```

### f10_repost_rf_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f10_repost_rf_c__side_buy__den_all_orders__win_0930_0935
old__f10_repost_rf_c__side_sell__den_all_orders__win_0930_0935
```

### f10_repost_both_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f10_repost_both_c__side_buy__den_all_orders__win_0930_0935
old__f10_repost_both_c__side_sell__den_all_orders__win_0930_0935
```

### f11_urgentrep_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f11_urgentrep_c__side_buy__den_all_orders__win_0930_0935
old__f11_urgentrep_c__side_sell__den_all_orders__win_0930_0935
```

### f12_residrep_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f12_residrep_c__side_buy__den_all_orders__win_0930_0935
old__f12_residrep_c__side_sell__den_all_orders__win_0930_0935
```

### f13_refresh_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f13_refresh_c__side_buy__den_all_orders__win_0930_0935
old__f13_refresh_c__side_sell__den_all_orders__win_0930_0935
```

### f14_pricesave_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f14_pricesave_c__side_buy__den_all_orders__win_0930_0935
old__f14_pricesave_c__side_sell__den_all_orders__win_0930_0935
```

### f15_aggrep_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f15_aggrep_c__side_buy__den_all_orders__win_0930_0935
old__f15_aggrep_c__side_sell__den_all_orders__win_0930_0935
```

### f16_queueimp_same_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f16_queueimp_same_c__side_buy__den_all_orders__win_0930_0935
old__f16_queueimp_same_c__side_sell__den_all_orders__win_0930_0935
```

### f16_priceprio_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f16_priceprio_c__side_buy__den_all_orders__win_0930_0935
old__f16_priceprio_c__side_sell__den_all_orders__win_0930_0935
```

### f16_frontkeep_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f16_frontkeep_c__side_buy__den_all_orders__win_0930_0935
old__f16_frontkeep_c__side_sell__den_all_orders__win_0930_0935
```

### f16_priorityworse_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f16_priorityworse_c__side_buy__den_all_orders__win_0930_0935
old__f16_priorityworse_c__side_sell__den_all_orders__win_0930_0935
```

### f19_c2mkt_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f19_c2mkt_c__side_buy__den_all_orders__win_0930_0935
old__f19_c2mkt_c__side_sell__den_all_orders__win_0930_0935
```

### f51_revcycle_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f51_revcycle_c__side_buy__den_all_orders__win_0930_0935
old__f51_revcycle_c__side_sell__den_all_orders__win_0930_0935
```

### f26_aggburst_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f26_aggburst_c__score_v2__side_buy__den_all_orders__win_0930_0935
old__f26_aggburst_c__score_v2__side_sell__den_all_orders__win_0930_0935
```

### f27_childseq_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f27_childseq_c__score_v2__side_buy__den_all_orders__win_0930_0935
old__f27_childseq_c__score_v2__side_sell__den_all_orders__win_0930_0935
```

### f28_liqswitch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f28_liqswitch_c__side_buy__den_all_orders__win_0930_0935
old__f28_liqswitch_c__side_sell__den_all_orders__win_0930_0935
```

### f29_softrun_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f29_softrun_c__side_buy__den_all_orders__win_0930_0935
old__f29_softrun_c__side_sell__den_all_orders__win_0930_0935
```

### f30_longrun_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f30_longrun_c__side_buy__den_all_orders__win_0930_0935
old__f30_longrun_c__side_sell__den_all_orders__win_0930_0935
```

### f31_hcrun_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f31_hcrun_c__side_buy__den_all_orders__win_0930_0935
old__f31_hcrun_c__side_sell__den_all_orders__win_0930_0935
```

### f32_reprice_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f32_reprice_c__side_buy__den_all_orders__win_0930_0935
old__f32_reprice_c__side_sell__den_all_orders__win_0930_0935
```

### f33_bbofollow_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f33_bbofollow_c__side_buy__den_all_orders__win_0930_0935
old__f33_bbofollow_c__side_sell__den_all_orders__win_0930_0935
```

### f34_queueopt_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f34_queueopt_c__side_buy__den_all_orders__win_0930_0935
old__f34_queueopt_c__side_sell__den_all_orders__win_0930_0935
```

### f35_costsave_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f35_costsave_c__side_buy__den_all_orders__win_0930_0935
old__f35_costsave_c__side_sell__den_all_orders__win_0930_0935
```

### f36_escalate_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f36_escalate_c__side_buy__den_all_orders__win_0930_0935
old__f36_escalate_c__side_sell__den_all_orders__win_0930_0935
```

### f37_complete_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f37_complete_c__side_buy__den_all_orders__win_0930_0935
old__f37_complete_c__side_sell__den_all_orders__win_0930_0935
```

### f38_adaptive_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f38_adaptive_c__side_buy__den_all_orders__win_0930_0935
old__f38_adaptive_c__side_sell__den_all_orders__win_0930_0935
```

### f40_iceberg_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f40_iceberg_c__side_buy__den_all_orders__win_0930_0935
old__f40_iceberg_c__side_sell__den_all_orders__win_0930_0935
```

### f41_reactive_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f41_reactive_c__side_buy__den_all_orders__win_0930_0935
old__f41_reactive_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_own_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f42_bq_own_c__side_buy__den_all_orders__win_0930_0935
old__f42_bq_own_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_opp_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f42_bq_opp_c__side_buy__den_all_orders__win_0930_0935
old__f42_bq_opp_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_own_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f42_bq_own_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f42_bq_own_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_opp_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f42_bq_opp_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f42_bq_opp_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_own_targetrepair_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f42_bq_own_targetrepair_c__side_buy__den_all_orders__win_0930_0935
old__f42_bq_own_targetrepair_c__side_sell__den_all_orders__win_0930_0935
```

### f42_bq_opp_targetrepair_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f42_bq_opp_targetrepair_c__side_buy__den_all_orders__win_0930_0935
old__f42_bq_opp_targetrepair_c__side_sell__den_all_orders__win_0930_0935
```

### f43_qdformal_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f43_qdformal_c__side_buy__den_all_orders__win_0930_0935
old__f43_qdformal_c__side_sell__den_all_orders__win_0930_0935
```

### f43_qdformal_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f43_qdformal_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f43_qdformal_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f44_deplete_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f44_deplete_c__side_buy__den_all_orders__win_0930_0935
old__f44_deplete_c__side_sell__den_all_orders__win_0930_0935
```

### f44_deplete_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f44_deplete_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f44_deplete_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f45_spread_nar_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f45_spread_nar_c__side_buy__den_all_orders__win_0930_0935
old__f45_spread_nar_c__side_sell__den_all_orders__win_0930_0935
```

### f45_spread_wid_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f45_spread_wid_c__side_buy__den_all_orders__win_0930_0935
old__f45_spread_wid_c__side_sell__den_all_orders__win_0930_0935
```

### f45_spread_nar_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f45_spread_nar_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f45_spread_nar_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f45_spread_wid_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f45_spread_wid_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f45_spread_wid_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f46_imbflip_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f46_imbflip_c__side_buy__den_all_orders__win_0930_0935
old__f46_imbflip_c__side_sell__den_all_orders__win_0930_0935
```

### f46_imbflip_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f46_imbflip_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f46_imbflip_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f47_voljump_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f47_voljump_c__side_buy__den_all_orders__win_0930_0935
old__f47_voljump_c__side_sell__den_all_orders__win_0930_0935
```

### f47_voljump_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f47_voljump_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f47_voljump_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f81_algo_recent_jump_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f81_algo_recent_jump_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f81_algo_recent_jump_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f66_algo_ofi8_align_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f66_algo_ofi8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f66_algo_ofi8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f67_algo_ofi8_oppose_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f67_algo_ofi8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f67_algo_ofi8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f68_algo_ofi32_align_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f68_algo_ofi32_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f68_algo_ofi32_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f69_algo_ofi32_oppose_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f69_algo_ofi32_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f69_algo_ofi32_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f70_algo_tradeflow8_align_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f70_algo_tradeflow8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f70_algo_tradeflow8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f71_algo_tradeflow8_oppose_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f71_algo_tradeflow8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f71_algo_tradeflow8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f76_algo_trend8_align_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f76_algo_trend8_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f76_algo_trend8_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f77_algo_trend8_oppose_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f77_algo_trend8_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f77_algo_trend8_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f78_algo_trend32_align_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f78_algo_trend32_align_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f78_algo_trend32_align_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f79_algo_trend32_oppose_eventmatch_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f79_algo_trend32_oppose_eventmatch_c__side_buy__den_all_orders__win_0930_0935
old__f79_algo_trend32_oppose_eventmatch_c__side_sell__den_all_orders__win_0930_0935
```

### f02_cfrac_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f02_cfrac_c__side_buy__den_all_orders__win_0930_0935
old__f02_cfrac_c__side_sell__den_all_orders__win_0930_0935
```

### f04_fastcancel_3s_c

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f04_fastcancel_3s_c__side_buy__den_all_orders__win_0930_0935
old__f04_fastcancel_3s_c__side_sell__den_all_orders__win_0930_0935
```

### f54_algo_union_strength

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f54_algo_union_strength__side_buy__den_all_orders__win_0930_0935
old__f54_algo_union_strength__side_sell__den_all_orders__win_0930_0935
```

### f55_algo_family_breadth

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f55_algo_family_breadth__side_buy__den_all_orders__win_0930_0935
old__f55_algo_family_breadth__side_sell__den_all_orders__win_0930_0935
```

### f56_algo_second_strongest_family

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f56_algo_second_strongest_family__side_buy__den_all_orders__win_0930_0935
old__f56_algo_second_strongest_family__side_sell__den_all_orders__win_0930_0935
```

### f57_algo_third_strongest_family

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f57_algo_third_strongest_family__side_buy__den_all_orders__win_0930_0935
old__f57_algo_third_strongest_family__side_sell__den_all_orders__win_0930_0935
```

### f58_algo_spread_wide

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f58_algo_spread_wide__side_buy__den_all_orders__win_0930_0935
old__f58_algo_spread_wide__side_sell__den_all_orders__win_0930_0935
```

### f59_algo_queue_crowded

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f59_algo_queue_crowded__side_buy__den_all_orders__win_0930_0935
old__f59_algo_queue_crowded__side_sell__den_all_orders__win_0930_0935
```

### f60_algo_opponent_thin

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f60_algo_opponent_thin__side_buy__den_all_orders__win_0930_0935
old__f60_algo_opponent_thin__side_sell__den_all_orders__win_0930_0935
```

### f61_algo_book_align

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f61_algo_book_align__side_buy__den_all_orders__win_0930_0935
old__f61_algo_book_align__side_sell__den_all_orders__win_0930_0935
```

### f62_algo_book_oppose

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f62_algo_book_oppose__side_buy__den_all_orders__win_0930_0935
old__f62_algo_book_oppose__side_sell__den_all_orders__win_0930_0935
```

### f63_algo_passive_neartouch

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f63_algo_passive_neartouch__side_buy__den_all_orders__win_0930_0935
old__f63_algo_passive_neartouch__side_sell__den_all_orders__win_0930_0935
```

### f64_algo_stale_quote_250ms

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f64_algo_stale_quote_250ms__side_buy__den_all_orders__win_0930_0935
old__f64_algo_stale_quote_250ms__side_sell__den_all_orders__win_0930_0935
```

### f65_algo_stale_quote_1000ms

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f65_algo_stale_quote_1000ms__side_buy__den_all_orders__win_0930_0935
old__f65_algo_stale_quote_1000ms__side_sell__den_all_orders__win_0930_0935
```

### f66_algo_ofi8_align

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f66_algo_ofi8_align__side_buy__den_all_orders__win_0930_0935
old__f66_algo_ofi8_align__side_sell__den_all_orders__win_0930_0935
```

### f67_algo_ofi8_oppose

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f67_algo_ofi8_oppose__side_buy__den_all_orders__win_0930_0935
old__f67_algo_ofi8_oppose__side_sell__den_all_orders__win_0930_0935
```

### f68_algo_ofi32_align

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f68_algo_ofi32_align__side_buy__den_all_orders__win_0930_0935
old__f68_algo_ofi32_align__side_sell__den_all_orders__win_0930_0935
```

### f69_algo_ofi32_oppose

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f69_algo_ofi32_oppose__side_buy__den_all_orders__win_0930_0935
old__f69_algo_ofi32_oppose__side_sell__den_all_orders__win_0930_0935
```

### f70_algo_tradeflow8_align

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f70_algo_tradeflow8_align__side_buy__den_all_orders__win_0930_0935
old__f70_algo_tradeflow8_align__side_sell__den_all_orders__win_0930_0935
```

### f71_algo_tradeflow8_oppose

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f71_algo_tradeflow8_oppose__side_buy__den_all_orders__win_0930_0935
old__f71_algo_tradeflow8_oppose__side_sell__den_all_orders__win_0930_0935
```

### f72_algo_aggressive

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f72_algo_aggressive__side_buy__den_all_orders__win_0930_0935
old__f72_algo_aggressive__side_sell__den_all_orders__win_0930_0935
```

### f73_algo_depth_consuming

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f73_algo_depth_consuming__side_buy__den_all_orders__win_0930_0935
old__f73_algo_depth_consuming__side_sell__den_all_orders__win_0930_0935
```

### f74_algo_multilevel_sweep

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f74_algo_multilevel_sweep__side_buy__den_all_orders__win_0930_0935
old__f74_algo_multilevel_sweep__side_sell__den_all_orders__win_0930_0935
```

### f75_algo_instant_fill

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f75_algo_instant_fill__side_buy__den_all_orders__win_0930_0935
old__f75_algo_instant_fill__side_sell__den_all_orders__win_0930_0935
```

### f76_algo_trend8_align

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f76_algo_trend8_align__side_buy__den_all_orders__win_0930_0935
old__f76_algo_trend8_align__side_sell__den_all_orders__win_0930_0935
```

### f77_algo_trend8_oppose

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f77_algo_trend8_oppose__side_buy__den_all_orders__win_0930_0935
old__f77_algo_trend8_oppose__side_sell__den_all_orders__win_0930_0935
```

### f78_algo_trend32_align

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f78_algo_trend32_align__side_buy__den_all_orders__win_0930_0935
old__f78_algo_trend32_align__side_sell__den_all_orders__win_0930_0935
```

### f79_algo_trend32_oppose

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f79_algo_trend32_oppose__side_buy__den_all_orders__win_0930_0935
old__f79_algo_trend32_oppose__side_sell__den_all_orders__win_0930_0935
```

### f80_algo_short_volatility

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f80_algo_short_volatility__side_buy__den_all_orders__win_0930_0935
old__f80_algo_short_volatility__side_sell__den_all_orders__win_0930_0935
```

### f81_algo_recent_jump

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f81_algo_recent_jump__side_buy__den_all_orders__win_0930_0935
old__f81_algo_recent_jump__side_sell__den_all_orders__win_0930_0935
```

### f82_algo_same_book_frontloaded

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f82_algo_same_book_frontloaded__side_buy__den_all_orders__win_0930_0935
old__f82_algo_same_book_frontloaded__side_sell__den_all_orders__win_0930_0935
```

### f83_algo_opponent_book_frontloaded

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f83_algo_opponent_book_frontloaded__side_buy__den_all_orders__win_0930_0935
old__f83_algo_opponent_book_frontloaded__side_sell__den_all_orders__win_0930_0935
```

### f84_algo_same_best_thickness

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f84_algo_same_best_thickness__side_buy__den_all_orders__win_0930_0935
old__f84_algo_same_best_thickness__side_sell__den_all_orders__win_0930_0935
```

### f85_algo_opponent_best_thickness

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f85_algo_opponent_best_thickness__side_buy__den_all_orders__win_0930_0935
old__f85_algo_opponent_best_thickness__side_sell__den_all_orders__win_0930_0935
```

### f91_algo_trade_price_concentration

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f91_algo_trade_price_concentration__side_buy__den_all_orders__win_0930_0935
old__f91_algo_trade_price_concentration__side_sell__den_all_orders__win_0930_0935
```

### f92_algo_trade_direction_price_change_alignment

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f92_algo_trade_direction_price_change_alignment__side_buy__den_all_orders__win_0930_0935
old__f92_algo_trade_direction_price_change_alignment__side_sell__den_all_orders__win_0930_0935
```

### f96_algo_time_weighted_spread_wide

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f96_algo_time_weighted_spread_wide__side_buy__den_all_orders__win_0930_0935
old__f96_algo_time_weighted_spread_wide__side_sell__den_all_orders__win_0930_0935
```

### f98_maker_wide_spread

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f98_maker_wide_spread__side_buy__den_all_orders__win_0930_0935
old__f98_maker_wide_spread__side_sell__den_all_orders__win_0930_0935
```

### f99_maker_refresh

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f99_maker_refresh__side_buy__den_all_orders__win_0930_0935
old__f99_maker_refresh__side_sell__den_all_orders__win_0930_0935
```

### f100_maker_depletion_refill

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f100_maker_depletion_refill__side_buy__den_all_orders__win_0930_0935
old__f100_maker_depletion_refill__side_sell__den_all_orders__win_0930_0935
```

### f101_maker_against_book

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f101_maker_against_book__side_buy__den_all_orders__win_0930_0935
old__f101_maker_against_book__side_sell__den_all_orders__win_0930_0935
```

### f103_maker_balanced_sides

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f103_maker_balanced_sides__side_buy__den_all_orders__win_0930_0935
old__f103_maker_balanced_sides__side_sell__den_all_orders__win_0930_0935
```

### f104_stale_quote_refresh

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f104_stale_quote_refresh__side_buy__den_all_orders__win_0930_0935
old__f104_stale_quote_refresh__side_sell__den_all_orders__win_0930_0935
```

### f105_queue_competition

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f105_queue_competition__side_buy__den_all_orders__win_0930_0935
old__f105_queue_competition__side_sell__den_all_orders__win_0930_0935
```

### f106_taker_aggressive

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f106_taker_aggressive__side_buy__den_all_orders__win_0930_0935
old__f106_taker_aggressive__side_sell__den_all_orders__win_0930_0935
```

### f107_taker_depth_consuming

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f107_taker_depth_consuming__side_buy__den_all_orders__win_0930_0935
old__f107_taker_depth_consuming__side_sell__den_all_orders__win_0930_0935
```

### f108_taker_multilevel_sweep

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f108_taker_multilevel_sweep__side_buy__den_all_orders__win_0930_0935
old__f108_taker_multilevel_sweep__side_sell__den_all_orders__win_0930_0935
```

### f109_taker_child_execution

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f109_taker_child_execution__side_buy__den_all_orders__win_0930_0935
old__f109_taker_child_execution__side_sell__den_all_orders__win_0930_0935
```

### f110_taker_buy_pressure

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy；den=den_all_orders；win=win_0930_0935。

```text
old__f110_taker_buy_pressure__side_buy__den_all_orders__win_0930_0935
```

### f111_taker_sell_pressure

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f111_taker_sell_pressure__side_sell__den_all_orders__win_0930_0935
```

### f112_trend_execution_buy

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy；den=den_all_orders；win=win_0930_0935。

```text
old__f112_trend_execution_buy__side_buy__den_all_orders__win_0930_0935
```

### f113_trend_execution_sell

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f113_trend_execution_sell__side_sell__den_all_orders__win_0930_0935
```

### f114_counterflow_buy_liquidity

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy；den=den_all_orders；win=win_0930_0935。

```text
old__f114_counterflow_buy_liquidity__side_buy__den_all_orders__win_0930_0935
```

### f115_counterflow_sell_liquidity

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f115_counterflow_sell_liquidity__side_sell__den_all_orders__win_0930_0935
```

### f118_withdraw_spread_widening

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f118_withdraw_spread_widening__side_buy__den_all_orders__win_0930_0935
old__f118_withdraw_spread_widening__side_sell__den_all_orders__win_0930_0935
```

### f119_withdraw_volatility_jump

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f119_withdraw_volatility_jump__side_buy__den_all_orders__win_0930_0935
old__f119_withdraw_volatility_jump__side_sell__den_all_orders__win_0930_0935
```

### f120_withdraw_imbalance_flip

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f120_withdraw_imbalance_flip__side_buy__den_all_orders__win_0930_0935
old__f120_withdraw_imbalance_flip__side_sell__den_all_orders__win_0930_0935
```

### f121_cancel_impact_signed_250ms

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f121_cancel_impact_signed_250ms__side_buy__den_all_orders__win_0930_0935
old__f121_cancel_impact_signed_250ms__side_sell__den_all_orders__win_0930_0935
```

### f122_cancel_impact_abs_250ms

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f122_cancel_impact_abs_250ms__side_buy__den_all_orders__win_0930_0935
old__f122_cancel_impact_abs_250ms__side_sell__den_all_orders__win_0930_0935
```

### f123_algo_refill_100ms

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f123_algo_refill_100ms__side_buy__den_all_orders__win_0930_0935
old__f123_algo_refill_100ms__side_sell__den_all_orders__win_0930_0935
```

### f124_algo_refill_500ms

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f124_algo_refill_500ms__side_buy__den_all_orders__win_0930_0935
old__f124_algo_refill_500ms__side_sell__den_all_orders__win_0930_0935
```

### f125_algo_refill_1000ms

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f125_algo_refill_1000ms__side_buy__den_all_orders__win_0930_0935
old__f125_algo_refill_1000ms__side_sell__den_all_orders__win_0930_0935
```

### f126_algo_shock_withdrawal

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f126_algo_shock_withdrawal__side_buy__den_all_orders__win_0930_0935
old__f126_algo_shock_withdrawal__side_sell__den_all_orders__win_0930_0935
```

### f127_algo_herding_follow

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f127_algo_herding_follow__side_buy__den_all_orders__win_0930_0935
old__f127_algo_herding_follow__side_sell__den_all_orders__win_0930_0935
```

### f128_algo_herding_contrarian

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f128_algo_herding_contrarian__side_buy__den_all_orders__win_0930_0935
old__f128_algo_herding_contrarian__side_sell__den_all_orders__win_0930_0935
```

### f131_maker_minus_taker

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f131_maker_minus_taker__side_buy__den_all_orders__win_0930_0935
old__f131_maker_minus_taker__side_sell__den_all_orders__win_0930_0935
```

### f132_refill_minus_withdrawal

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f132_refill_minus_withdrawal__side_buy__den_all_orders__win_0930_0935
old__f132_refill_minus_withdrawal__side_sell__den_all_orders__win_0930_0935
```

### f133_directional_taker_net

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f133_directional_taker_net__side_buy__den_all_orders__win_0930_0935
old__f133_directional_taker_net__side_sell__den_all_orders__win_0930_0935
```

### f87_algo_return_excess_kurtosis

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f87_algo_return_excess_kurtosis__side_buy__den_all_orders__win_0930_0935
old__f87_algo_return_excess_kurtosis__side_sell__den_all_orders__win_0930_0935
```

### f88_algo_realized_semivariance_balance

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f88_algo_realized_semivariance_balance__side_buy__den_all_orders__win_0930_0935
old__f88_algo_realized_semivariance_balance__side_sell__den_all_orders__win_0930_0935
```

### f89_algo_contiguous_path_efficiency

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f89_algo_contiguous_path_efficiency__side_buy__den_all_orders__win_0930_0935
old__f89_algo_contiguous_path_efficiency__side_sell__den_all_orders__win_0930_0935
```

### f90_algo_max_drawdown_strength

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f90_algo_max_drawdown_strength__side_buy__den_all_orders__win_0930_0935
old__f90_algo_max_drawdown_strength__side_sell__den_all_orders__win_0930_0935
```

### f93_algo_spread_normalized_realized_volatility

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f93_algo_spread_normalized_realized_volatility__side_buy__den_all_orders__win_0930_0935
old__f93_algo_spread_normalized_realized_volatility__side_sell__den_all_orders__win_0930_0935
```

### f94_algo_detected_jump_path_share

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f94_algo_detected_jump_path_share__side_buy__den_all_orders__win_0930_0935
old__f94_algo_detected_jump_path_share__side_sell__den_all_orders__win_0930_0935
```

### f95_algo_trade_count_impact_illiquidity

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f95_algo_trade_count_impact_illiquidity__side_buy__den_all_orders__win_0930_0935
old__f95_algo_trade_count_impact_illiquidity__side_sell__den_all_orders__win_0930_0935
```

### f135_algo_max_runup_strength

含义与登记元信息见本材料同名基础因子；旧库各项在 [沪市旧族附录](existing-factors-FAM-REF-SSE-OLD-001.md)。

展开：side=side_buy,side_sell；den=den_all_orders；win=win_0930_0935。

```text
old__f135_algo_max_runup_strength__side_buy__den_all_orders__win_0930_0935
old__f135_algo_max_runup_strength__side_sell__den_all_orders__win_0930_0935
```
