# ClusterLOB C1

面向 A 股 Level-2 算法足迹检测的订单流聚类项目。实现到达前全深度特征、因果滚动标准化、
K-means++、cluster OFI、生命周期和验证辅助；不实现 PnL、Sharpe、策略选择或回测。

## 数据与存储边界

- 单票 `audit-types` / `single-day` 是调试入口；`mvp` 使用共享日级调度器。
- 训练/测试日期和股票来自配置。每个日期三表各查询一次，并在内存中按 code 分发。
- 原始 `order`/`trade`/`cancel`、标准化订单、event records 和 midpoint 流均不得缓存。
- 可保存的是聚类分配、生命周期、returns、cluster health、centroids、图表、报告和调度清单。
- 断点续跑依据派生产物与 scheduler manifest，不依赖 prepared-day raw-like cache。

## 命令

```bash
source scripts/server-env.sh
python -m pip install -e '因子/clusterlob'

python -m clusterlob.cli --config configs/default.yaml \
  audit-types --code 000001 --date 2024-01-02
python -m clusterlob.cli --config configs/default.yaml \
  single-day --code 000001 --date 2024-01-02 --save
python -m clusterlob.cli --config configs/mvp_smoke.yaml \
  mvp --save --extract-workers 16 --compute-workers 16
```

`configs/default.yaml` 默认不填训练/测试日期，防止误跑大范围任务。产物写入
`$SIRUI_OUTPUT_ROOT/clusterlob/<run_name>`。全历史、全产品运行在容量核算前保持禁用。
