# 冻结因子增量生产

生产日期、冻结定标样本、输入快照、执行版本和结果批次分别绑定。新增日期不改写参数包中的定标日历；已签收历史结果和输入保持不可变。

## 生产范围

`formal_factor_production_scope.production_scope` 接受交易所、实际日期、逐日股票数与集合哈希、冻结参数文件SHA、定标日历和输入完成凭证SHA。范围不限定601日、特定起始日或列数，沪深分别使用各自参数和manifest。

原料CLI通过 `--production-scope` 和 `--production-scope-sha256` 传递范围。启动检查继续验证原定标合同，同时验证独立生产日历、所选日期和时点股票集合；省略这两个参数时沿用既有启动合同。

深市入口 `run_corrected344_incremental.py` 从父批次和已验收输入生成范围。`qualification` 只处理本轮首日；正式资格通过后，`bulk` 只处理其余日期。下一轮可以从新的交易日开始，不需要重新提交7月以来的全部日期。

`--dates-file` 可指定已验收输入内本轮实际请求的ISO日期JSON列表，省略时使用该输入的全部日期。首日资格绑定完整请求列表的哈希，批量与恢复不得改变范围。新的输入快照仍引用冻结参数所属的原父批次；已有新增结果通过结果集合登记，无需改写原601日验收或把上轮增量凭证冒充参数来源。

## 执行版本

参数相同不代表源码实现等价。新检出使用自己的真实revision、完整业务源码身份及运行依赖；父批次和输入仍保留原版本。跨版本凭证必须来自同日、同范围、同参数与资源的两个完整已验收样本，并通过面板全部值、NaN及原科学审计对照。

原样本执行版可以早于父批次执行版。入口先核对父预检`selected_version`中的样本路径和SHA，并回读完整样本；样本源码与父批次选版源码不同时，还须核验父预检绑定的既有控制衔接凭证。新完整对照使用原样本的真实revision，父批次revision单独保留，不改写历史样本身份。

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

已有多轮结果时，通过 `--result-collection` 提供包含全部已验收批次的最新索引。入口核对冻结科学身份、拒绝本轮重复计算已签收日期，并将全部结果根和共享输入纳入原成果容量包络：结果按根去重，输入按路径和SHA去重；恢复中的本轮结果由原生进度核算。首日资格结果也计入批量的外部留存量。

## 完整批次验收

`scripts/verify_factor_incremental_bank.py` 是深市正式验收入口，输入实际启动记录、guard原件和输出凭证位置。它核对源码版本、完整输入和父批次身份、生产范围、原生与控制进度、四来源COMMIT、面板全部股票覆盖、日/月科学审计、逐日对象库存、guard资源与正常退出；scope仍运行时拒绝签发。

```text
python scripts/verify_factor_incremental_bank.py --source-root <运行仓库> --launch <实际启动记录> --guard-manifest <本轮guard原件> --output <新验收凭证>
```

首日资格凭证同时绑定实际执行版本和兼容文件SHA。批量入口必须沿用同一资格，不能用另一版本的首日签收放行。公共 `formal_factor_bank_acceptance.verify_bank` 也支持沪市340列，沪市适配层保留自己的覆盖、对象库存与实际执行记录；现有活动生产入口不改。

## 多批次结果集合

每个日期只有一个来源，各批次须具有相同交易所、冻结科学身份及完整列序。索引引用原生运行身份和正式验收凭证，面板保留在原位置。读取时使用 `ReceiptStore.load` 校验COMMIT和载荷，再核对日期、股票键、交易所与因子数值。

`scripts/build_factor_result_collection.py` 接收以下请求：

```json
{
  "exchange": "XSHE",
  "banks": [
    {"root": "<原601日结果根>", "dates": ["<已验收日期>"], "acceptance": {"path": "<原验收凭证>", "sha256": "<完整SHA-256>"}},
    {"root": "<首日结果根>", "dates": ["<本轮首日>"], "acceptance": {"path": "<首日正式凭证>", "sha256": "<完整SHA-256>"}},
    {"root": "<批量结果根>", "dates": ["<其余已验收日期>"], "acceptance": {"path": "<批量正式凭证>", "sha256": "<完整SHA-256>"}}
  ]
}
```

日期列表必须属于各自凭证的实际验收范围，不用示例的单个占位元素代替所需整段日期。原生身份的完整日历可以大于该批实际验收范围，便于沪市A/B批次分别登记；未验收日期不能进入索引。对象存储批次另带原 `object_publication`；其字段为规范mount与alias/bucket，不包含凭据。

```text
python scripts/build_factor_result_collection.py --request collection-request.json --output collection.json --hot-root <本任务有界读取暂存>
```

后续追加在请求中指定 `extend` 为已有索引路径，`banks` 只列新批次。扩展核验旧凭证与运行身份，不复制或重新扫描旧面板；实际读取某日时仍完整核验该日原生签收。沪市使用 `exchange: XSHG` 和自身340列manifest，支持A/B批次在同一原始日历下选择各自实际验收日期。

深市模型prepare请求可以提供 `collection`、`collection_sha256`、`collection_hot_root`，替代固定的history/incremental两个批次。原双批次请求继续可用。模型仍执行原有日期、分钟标签、成分股与授权约束，新增结果集合不授权训练。

## 部署与运行边界

先在本地main完成检查、提交和推送，再按AGENT.md检查服务器引用并同步。活动中的沪市601日任务继续使用其原检出、断点和参数；不因公共代码发布而更新或重启它。深市已验收82日输入可直接按原内容身份消费，无需重新取数或估参。

跨版本完整样本对照、真实新增首日及连续运行的公司数据证据必须实际取得后才能声称通过。开发阶段的本地替身验证证明接口、拒绝条件和持久读取行为，不构成正式补算授权。

后续启动顺序为：核对已发布源码并按服务器规约同步空闲检出；核验实际环境；取得原版本和目标版本完整样本的兼容凭证；以独立目录完成新增首日并签发资格；补齐连续运行、恢复、容量和全期工期证据后再进入批量；完成批次验收后扩展结果索引。任一证据不足时不进入下一阶段。沪市接入时复用公共范围、兼容、环境、验收与集合模块，并保留其交易所专用的生产调度和覆盖核算；本轮没有改造或接管其活动入口。
