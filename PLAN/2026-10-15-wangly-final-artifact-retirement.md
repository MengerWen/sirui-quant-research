# wangly 已验收材料到期实施计划

**目标：** 按用户已明确的用途，退役历史F40事实、episode、逐股audit和uncertainty，精简已验收大清单/遥测，保护当前冻结评分、因子结果和必要验收。

**设计：** 先保存不可变到期凭证及原始SHA，再条件删除。历史深度重算和全包验证遇到到期材料须明确报告；当前冻结评分继续使用原参数、核参数表及R19实际依赖。控制材料采用有明确字段范围的摘要表示，保留原始签收身份，不把历史通过当作本次全载荷重验。

## 授权范围与保留集合

用户已批准五类全部操作，且明确全量147.50 GB F40事实到期，不以保留事实样本为前提。旧45日临时文件恢复及此前548日episode再生义务随历史定参中间产物退役；保留旧回执并新增到期说明，不改写历史事实。数值支持、day packs、冻结runtime、核参数表、R19来源、因子面板及实际运行依赖保护。

本地主目录main实施，保留其他任务ML330修改。不发SQL，不训练、不启动历史因子重算；只执行存储核验、到期、读者兼容与有界验收。

## 函数级复用评核

| 入口 | 已有契约与实测 | 决定 |
| --- | --- | --- |
| cleanup_wangly_s3.Objects.head/hash/delete | 完整流式SHA、前后HEAD、If-Match和删除后不存在；既有27项测试及真实去重 | 直接复用，不另建对象客户端 |
| cleanup_wangly_s3.apply | 固定计划、归属、预算、prepared断点和条件删除；上批12.906 GB全流程1879.97秒、平均0.097核 | 复用串行提交；以有界4路预读装饰器复用完整hash，减少I/O等待，不并行修改回执 |
| cleanup_f40_episode_cache.verified_rows | 4路有界预读、串行删除；原策略要求保留raw，与本次全量事实到期目的不同 | 复用有界队列设计；新增跨四类固定文件名的到期策略，不移除原脚本硬保护 |
| algobench.durable_control.durable_json | 标准库、文件及目录fsync、回读；已在Linux删除断点验收 | 直接复用到期凭证、计划和回执持久写入 |
| cleanup_completed_calibration_hot.terminal_proof | 601日封存、runtime SHA、完整验收和guard退出 | 每批前后复用，并保护实际核表/R19依赖 |
| formal_f40_stages._archive_reader/file_sha256、calibrate_open5m_f40_stages._day_stage/_prepared_day | 历史恢复会读取raw、episode和audit，缺失可能触发重算 | 在共享入口明确识别到期材料，旧重算拒绝；保留数值支持不受影响 |
| result_transfer_contract.verify | 原始_SUCCESS、manifest及严格文件集合/SHA | 对已声明到期的包提供明确拒绝，保留严格默认语义；保留文件验收另记录范围，不伪称原包完整 |
| formal_order_audit_retention.release_record/released_day_matches | ext4 fallback、不可变内容身份、释放后保留文件复核 | 到期凭证沿用相同持久化原则；控制精简须迁移其绑定，不能直接绕过原SHA |
| formal_panel._read_json/resolve_day_manifest、formal_day_manifest_codec | JSON/gzip统一读取和manifest字段编码 | 先完整评核消费者，再在共同读取层兼容摘要，不新增各入口平行解析器 |
| run_cancel_phase_prescreen.main / 历史研究合同 | 整套旧研究固定生成bootstrap、uncertainty及配套明细；正式冻结评分使用独立入口 | 标记这项已完成研究的生命周期终点，在取数及计算前拒绝重复生成；因子点值、标签、收益与质量结果继续保留 |
| Objects.request | 标准S3签名、错误脱敏、条件读取与删除 | 复用签名能力增加正文SHA与If-Match PUT；摘要迁移先持久凭证，再条件替换，最后完整回读 |
| release_model328_order_audits._release_day_locked | 完整验收后逐日释放及终态记录 | 在完成日边界自动摘要化；原acceptance、来源receipt和COMMIT保留原字节，校验同时绑定原身份与摘要物理SHA |

## 分批实施与验收

1. 从已有完整清单限定五类目标，重新HEAD并绑定原manifest/receipt SHA；检查进程引用及当前main版本。新到期记录固定路径、类型、预算和旧恢复义务终止范围。
2. 编写标准库到期凭证读取及精确拒绝入口，测试越界、篡改、未知缺失、普通冻结入口不受影响、prepared删除中断恢复；Windows隔离pytest与Linux同范围验证。
3. 提交推送后同步wangly；在guard内4路完整hash预读、串行持久prepared及条件删除，最终确认全目标不存在，冻结控制和保留数值集合完整性通过。
4. 独立完成大清单/telemetry摘要读取与历史签收兼容、验收后写入策略，以及uncertainty未来默认关闭。先代表日完整测试，再覆盖全部已验收日；未验收日期继续保护。
5. 每项完整改动及时独立commit/push。最终记录逐类净释放、保留摘要、完整性、吞吐/CPU/内存和S3真实小写入结果；不把对账余额称为实时计费用量。

## 资源与证据

账户16核/128G。第一批主要是S3流式读与条件操作，4路8 MiB读取，guard 8G；归档载荷不落系统盘。JSON精简先按实际单日内存测量确定并发，预算不超过100G。控制凭证保存在持久ext4并回读，原始研究数据留公司服务器。只输出元数据、SHA及汇总；不全桶递归扫描，不读管理员接口。

日摘要默认存放于`/home/wangly/.local/state/sirui/accepted-detail-summaries/`，与既有订单释放凭证同属持久home；单对象上限8MiB。摘要与原验收身份绑定，载荷和凭证分别fsync、回读后才条件删除S3大正文。正常验收、旧引用读取和续跑显式识别摘要位置，不再要求已退役正文存在。S3原位摘要模式仍使用If-Match PUT，并须先通过独立条件写入探针。运行中以正常对象写入探针判断桶能否写入，不通过配额账面余额推断。

两个真实验收日的单worker摘要化实测峰值5,652,525,056字节、31.56秒，覆盖162.62MB压缩遥测。原盘点中该系列最大165.68MB；按这一上界放大，16worker约92.1GB，低于100GiB guard上限并保留约15GB余量。全批使用16个独立日期进程、每进程单线程；压缩输入超过180MB时停止，避免套用未经验收的内存模型。公司服务器上另有第一批8GiB guard，合计配置上限108GiB低于128GiB账户限制。
