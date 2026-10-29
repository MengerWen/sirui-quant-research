# 深市信号周期补充测量

执行定义见 `PLAN/2026-10-29-signal-horizon-decay.md` 第 11 节；第 0、3、4、9 节继续适用。

## 新增部分的复用评核

| 需求 | 已读实现、调用链与证据 | 决定 |
|---|---|---|
| 截面百分位秩 | `ml/open5m_330_evaluation.py::average_rank` 使用 scipy 平均秩；`daily_rankic` 调用它，现有评估测试覆盖同分。`signal_horizon::tail_metrics` 也使用相同平均秩 | 复用 `average_rank`，只增加有限值检查和平均秩 ÷ N − 0.5 |
| 逐日截面回归、残差、拟合值 | `evalv2/residualize.py::residualize_factors → _fit_residual` 会按中位数填缺失、按全表加入日期/证券固定效应；`test_evalv2_selectivity.py` 验证流动性控制与缺失控制记录。`evalx/incremental.py::residual_discrimination` 填零且只输出相关 | 两者均不满足本轮完整样本、逐日回归、三套分数和逐日系数的合同。新增轻量回归层，采用 numpy 最小二乘，保留截距、秩、R²及缺失计数；独立验收采用 scipy 不同求解驱动 |
| 残差与拟合值打分 | `signal_horizon.py::eligible_panel/evaluate_day/tail_metrics` 已实现代码破同分、ceil(qN)、先选后排方向、剔除后均值和 RankIC。主测量真实 K3 相对误差 3.44e-15 | 直接复用，不新写收益计算；三套分数使用同一完整样本股票池和原出场价格表 |
| 分半汇总与 t 值 | `signal_horizon.py::summarize_daily` 使用逐日等权、ddof=1、mean/std×sqrt(n)；`signal_horizon_study.py::analyze` 已按 2026-03 分半并保存逐日分组、M1 全期分档和含 t 的全期 CSV | 复用逐日结果、既定 M1 档位和汇总函数，只增加分组的分半键、两半差值与 K6 比较。全期其他市场状态的 t 直接读取主测量结果 |
| 行业数据 | `anchors/rqdata_fetch.py::BatchManifest.run` 依赖注册 schema；已有 schema 没有行业历史。`_atomic_write_parquet/_sha256_file/_load_rqdata_client`、`rqdata_minute_dataset.py::assert_download_window/quota_remaining` 可直接复用 | 另加行业数据适配与小型 manifest，复用原子写入、哈希、供应商初始化、窗口及额度检查；历史行业优先，失败才尝试最新分类 |

主测量取数、定价与评估模块直接复用。只读取来源数据和已验收结果，不重下载分钟线、不查 Doris。主测量分析业务耗时 690.537 秒，其中价格构建 247.769 秒、写入 171.274 秒；本轮省去这两项，只读取原价格表与开盘五根参考列。现有回归函数没有本轮合同下的独立性能记录，不能把旧模块正确性测试当作速度证据。

## 执行与存储预算

本轮业务固定为单进程、原生线程 1、CPUQuota=100%、nice 19、ionice c3、8 GiB 内存上限；此明确授权优先于一般 16 核并行建议，不进行多进程测速。预估分析少于 30 分钟，直接运行并记录阶段墙钟、CPU、吞吐和 guard 资源。

原始分钟数据及出场价格表不复制。新增分析持久化预算 16 MiB，含 N1/N2 日级指标、汇总、K5/K6、日志和回执；行业数据预算 8 MiB。临时检出与本任务字节码合计上限 1.5 GiB，放已预检的 `/tmp/wenjie-signal-horizon-followup-20261029-r01`。报告与本机证据总量不超过 5 MiB。回归分数及设计矩阵只在单日内存中存在，不长期铺满股票日。结果、身份和处置凭证回读成功后清理本任务临时检出；不清理输入或其他任务。

分析输出供本轮结论与复核；行业数据供本轮 N1b 及同阶段重评。保留至信号周期与状态研究结束或被正式数据替代，最迟 2026-12-31 复查。删除分析指标会失去日级复核能力，但可按已推送源码与已校验输入重算；删除行业数据需重新消耗米筐额度。
