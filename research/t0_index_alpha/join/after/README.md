# 四日成交时钟与收盘差量核证

预检 cd7c9bceac2c8b412ff401203d5283f74560715b4415c538be4f4a3f49e0dd5e。独立日为 2024-12-16、17、20、25，XSHE 原有 8 和新增 201 股票日，381 条分臂申请。冻结 T、D、B 各 300 万条件预算，买卖分别 90、590 ppm。决策为北京时间 09:35:05 与 11:20:00，抵达为决策加三秒，实收不晚于决策加六秒。原规则、仅退出事件严格晚于抵达、双端均严格晚于抵达分别汇总。无真实交收或终值，不作选优或跨日合并。

## 原机复核

在 wangly 的 /tmp/wangly-t0ia-join-w20 使用独立检出。launch.py 内固定 Git 对象。stage 前用 prefetch 列出所需 Git blob，在独立检出内备齐。stage 仅导出依赖并登记参数、源码散列及封存根目录。签收 plan.json 外部 SHA 后用单锁 guard 执行 gate，实测本次原定全部四日，单进程、常驻、16 核 100G、零 swap、峰值含临时文件不超过 85 GiB，墙钟目标 120 秒，超过目标停止。通过 verify_guard_efficiency.py 再以同参 verify 从签收断点核对并发布。第二次 verify 校验重入。仅限该次租约。原始页、逐股结果、异常及差量保留原机，供估值组复核，后续由主控按保留义务处置。禁止查询或补价。

```sh
J=research/t0_index_alpha/join/after
python -B "$J/launch.py" stage
bash "$J/run.sh" "$REV" "$PIN" gate
bash "$J/run.sh" "$REV" "$PIN" verify "$GATE_SHA" "$GUARD_SHA"
bash "$J/run.sh" "$REV" "$PIN" resume "$GATE_SHA" "$GUARD_SHA"
```

## 函数复用

- exec.after_pages.library 与 after_compare.run 先验封存摘要和委托，解码 W25 至 W27 各页一次。after_compare.compare 保留同单同量及剩余量两项，以共同有证意图计算，费用另列。
- model.sealed_import.read_phase、entry、exit_plan、terminal、aggregate、settlement 复核 W28 六段键、时钟、费率、委托、守恒。ledger.close_mark.freeze、value 复核原版余仓与差量。page_hash 仅离线编译原接口规定的模板摘要，未连接行情服务。
- 每个时序单独计算已证成交留下的待估数量，其中退出未证部分独列。股数差按日按证券求差后去零，不合并不同股票或日期。现金差加股数差乘未复权收盘价才是条件差额。缺一价只影响该日该差量，未知成交仍需补独立时钟和回报。等量可抵销只对当前条件数量成立。
- 联调只核四日签收口径。join W19 匿名逐日结果用于机外复验。禁止将条件现金差、未平成本或收盘打平值作为整户净收益。
