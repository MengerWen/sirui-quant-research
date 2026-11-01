# 冻结因子增量生产

生产日期、冻结定标样本、输入快照、执行版本和结果批次分别绑定。新增日期不改写参数包中的定标日历；已签收历史结果和输入保持不可变。

## 生产范围

`formal_factor_production_scope.production_scope` 接受交易所、实际日期、逐日股票数与集合哈希、冻结参数文件SHA、定标日历和输入完成凭证SHA。范围不限定601日、特定起始日或列数，沪深分别使用各自参数和manifest。

原料CLI通过 `--production-scope` 和 `--production-scope-sha256` 传递范围。启动检查继续验证原定标合同，同时验证独立生产日历、所选日期和时点股票集合；省略这两个参数时沿用既有启动合同。

深市入口 `run_corrected344_incremental.py` 从父批次和已验收输入生成范围。`qualification` 只处理本轮首日；正式资格通过后，`bulk` 只处理其余日期。下一轮可以从新的交易日开始，不需要重新提交7月以来的全部日期。

## 执行版本

参数相同不代表源码实现等价。新检出使用自己的真实revision、完整业务源码身份及运行依赖；父批次和输入仍保留原版本。跨版本凭证必须来自同日、同范围、同参数与资源的两个完整已验收样本，并通过面板全部值、NaN及原科学审计对照。

`scripts/verify_factor_execution_compatibility.py` 接收两个样本引用JSON，每份引用包含实际 `path`、完整 `sha256`，对象存储引用还包含原 `object_publication`。它复用原样本、guard、日签收及科学审计读取，不执行因子计算。

```text
python scripts/verify_factor_execution_compatibility.py --source-reference source-reference.json --target-reference target-reference.json --output execution-compatibility.json
```

生产时核对凭证的原版本、目标版本、目标完整源码清单、科学身份、344列列序、资源和原选版样本SHA。缺少对照或源码再次变化时拒绝，不通过扩大控制文件白名单放行。该凭证不替代新增日期首日与连续运行验收。

## 业务环境

依赖热目录通过锁文件和安装RECORD逐文件核验。环境检查不安装包、不修改既有环境、不读取Doris。环境请求示例：

```json
{
  "lock": "/home/wangly/src/sirui-quant-research/requirements/server-py314.lock",
  "layers": [
    {"manifest": "/tmp/<task>/business-runtime/runtime_cache.json", "modules": ["numpy", "pandas", "pyarrow", "numba", "llvmlite", "scipy", "psutil", "yaml"]},
    {"manifest": "/tmp/<task>/quote-runtime/runtime_cache.json", "modules": ["rqdatac.services.basic"]}
  ],
  "parquet_probes": [
    {"path": "/home/wangly/hdd-store/outputs/sirui/<accepted-input>/reference-output/<reference>.parquet", "sha256": "<完整SHA-256>", "required_columns": ["date", "code"]}
  ]
}
```

先按已有锁定依赖层配置解释器和PYTHONPATH，再运行：

```text
python scripts/verify_factor_production_runtime.py --request runtime-request.json --output runtime-acceptance.json
```

检查实际导入路径、包字节、Parquet读取与数据类型，并以同一解释器启动继承环境的子进程再次核对。深市生产要求全部业务模块，以及本轮已签收L1参考文件的真实读取；包能import不能单独替代业务验收。

增量入口需要额外提供 `--runtime-request`、`--runtime-acceptance` 和 `--execution-compatibility`。恢复继续绑定原范围、环境、兼容凭证和执行控制来源，不能改写旧attempt的身份。

## 部署与运行边界

先在本地main完成检查、提交和推送，再按AGENT.md检查服务器引用并同步。活动中的沪市601日任务继续使用其原检出、断点和参数；不因公共代码发布而更新或重启它。深市已验收82日输入可直接按原内容身份消费，无需重新取数或估参。

跨版本完整样本对照、真实新增首日及连续运行的公司数据证据必须实际取得后才能声称通过。开发阶段的本地替身验证证明接口、拒绝条件和持久读取行为，不构成正式补算授权。
