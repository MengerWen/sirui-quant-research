# SZSE344 标签 v2：V4 学习率实测

依据 PLAN/2026-11-03-model-szse344-labels-v2-lr.md（含5e18ade3）及decisions/2026-11-03-szse344-model-design.md。用户已接受U7调度并授权V4；只做Development五折，不发布新合同，不进入B6、最终重训或test。302132的代码变更原因已在V3报告记录，missing_quote保持，不补取。

## 开发前函数级复用评核

| 入口与调用链 | 已有证据、限制 | 本次决定 |
|---|---|---|
| cohort_scheduler.run_cohort_queue / EvaluationWorkers / szse344_runtime.run_cohort | U7固定三单元45个早期检查点及15个自然停止终态模型文本/预测逐位一致；30单元55分51秒、平均14.404核、峰值67.878GiB。评价和模型共用CPU槽，原M10保持。 | 直接复用模型推进、五折屏障及停止；共享槽改为用户安排的15。扩展可选评价函数和逐折观察回调，记录四条报告序列及最好检查点OOF；默认调用方行为保持。 |
| NativePath / training_spec / build_formal_candidates / checkpoints / CohortStopper | 原LightGBM4.7.0库SHA 573d57e8a2c6290c2271b99b87afa7a802e796eafc9e8d66aefa0913cbc1616a；检查点ceil(1/lr)、耐心ceil(20/lr)，双指标M10。 | 原库、原目标构造、种子及M10不改；用现行naive baseline覆盖PLAN指定S/D及学习率。模型仅驻内存；回调归属原生线程CPU、评价进程CPU及协调线程CPU，单列共享发布成本。 |
| PreparedInputs.load / sources.read_frame / szse344_data.day_block | B4按完整股票池预处理、签收列序和逐对象SHA；PreparedInputs要求旧标签合同且包含test日期，不能直接作为v2研究输入。 | 复用完整SHA读取和day_block；新入口只索引425个Development日，绑定唯一v2集合及其features.json来源，不读取test载荷、不发SQL。两周期对齐的特征数组共享，不再标准化或改变排除。 |
| DatasetCache.bind/dataset/check_fields / restore_current_weights | U7已验证完整训练行和分箱复用、当前全1权重重绑；缓存4GiB、单项2GiB，原初始化锁保护。 | 直接复用；身份绑定v2集合、344列和本研究参数，分箱线程1，热根总8GiB；不复用旧标签的分箱身份。 |
| evaluate_checkpoint / checkpoint_summary / metrics | v2多头、空头、中间价评价及进程传输已验收；回归已有全部q，LONG20默认只报告L20。 | 回归沿用原评价；LONG20用同一选股及收益函数另报L/A的q=5%、20%，原L20停止输入逐值不变。各序列按mean_bp最大保留最好检查点OOF及中间价L，完全并列保留。 |
| interday_count_comparison.newey_west_standard_error / pandas.rank,corr | 项目已有Bartlett HAC日收益标准误，已有日收益报告用lag=1；不复制HAC实现。 | 逐日配对，低学习率减高学习率，lag=1。规则1及LONG20补测只看L20，其余三条并列报告；排名保留平均名次并报告Spearman。 |
| Monitor / observe_scope_resources / run_guarded_request / ObjectPublication | U7分钟资源和异常停止、正式已发布main启动及原生上传/完整回读已实际通过。旧Monitor假定独占，guard请求旧值固定16核。 | 复用资源采样和发布；只允许已核对F公告下载scope并行，其余计算触发停止。请求显式cpu_slots=15、guard1500%、100GiB、swap0、交易冻结；80GiB主动停止。 |

## 输入、规模和资源准入

- 唯一标签来源：V3 collection.json，SHA 75d55670c8f2feaea7e0a1f9a8b3b3df6deb96c7beb6b200bba9bc58e39941e5；features.json为其直接签收依赖，SHA 3e66b9765a14bc8be4f509947ce91460001998b26e09331d7e17e3bb977f112c。
- 完整基础清单54单元：回归48、LONG20排序6；每单元五折（2024-09、2024-12、2025-03、2025-06、2025-09），最多270个折模型。条件成立时另加LONG20的0.01两单元。各单元不是B6搜索候选发布。
- 开头固定六单元覆盖R1/R3/R5、S/D、两周期及四档学习率，并含排序；按同一正式代码签收后复用。前六单元完整墙钟（含初始化、评价、发布与排空）外推54单元，另计输入准备与最终归约/验收；超过10小时即不派发其余单元，保留结果并汇报。初始清单及次序在收益产生前冻结。
- wangly只保留F公告下载guard（1核、8GiB）；V4共享CPU槽15、最多8个驻留单元、最多8个评价进程，每模型及Arrow各1线程。V4 guard100GiB、swap0、80GiB主动停止；与F合计CPU不超过16、硬内存不超过108GiB，低于账户128GiB。开始前再次检查其他计算任务，不中断F。
- 内存模型复用U7八单元实际峰值67.878GiB，新增深树/长路径模型及日收益审计预留约6GiB，目标低于80GiB；首次深树及较低学习率长驻留尚未验证，运行中按scope实测，不能把U7视作v2全期稳定性验收。
- S3独立新增预算256MiB；控制128MiB；热根8GiB（其中分箱4GiB、单项2GiB，tmpfs计入scope）。沿用V3保守固定基数和已占包络494,517,538,071字节，再加本轮256MiB，投影494,785,973,527/500,000,000,000字节；启动前读取当前账户摘要及配额核对，较小摘要不抵扣原预算。其他任务10GiB待写和20GB故障余量保留。

## 正式运行前验收状态

| 项目 | 状态与证据范围 |
|---|---|
| 科学正确性 | 54单元参数、v2输入身份、排序报告与原L20一致、共享调度M10不变、最好OOF及配对统计已通过Windows正式入口。23项集成通过、1项因本机缺LightGBM跳过；后续15项与最终9项规则/恢复检查通过。实际原库身份和深树参数在服务器正式初始化时回读核对。 |
| 执行身份 | 启动前绑定已推送main、实际服务器SHA、原LightGBM库、环境锁、15槽及运行argv；不得运行本地未提交源码。 |
| 全期规模 | 54基础单元/270折模型，最多补2单元；检查点每单元最多118个；逐日收益只保留各序列最好检查点，不保留逐检查点股票预测。 |
| 连续稳定性 | U7原调度证据可复用；本轮v2、S/D和不同学习率的交接、驻留与自然排空由前六及正式运行实测，未完成部分保持未验证。 |
| 恢复与容量 | 单元报告及直接依赖完整SHA签收，恢复用预期清单减签收集合；身份不同或签收损坏拒绝。启动前复核256MiB/128MiB/8GiB和个人配额至少1GiB余量。 |
| 工期 | PLAN旧粗估70CPU小时仅作定位；15槽约4.7小时计算下限，未包含新标签停止变化。前10%完整单元为正式速度门，超过10小时停下；不把微基准或局部高利用率作全期验收。 |

## 产物与生命周期

任务名szse344-lr-v4-20261104-01a1a0ce。本机D:/MG/_TaskRuntime/sirui/同名任务根，预算64MiB/1000文件，消费者为Windows聚焦测试、运行证据及报告；测试夹具结束后释放，日志和结果规范来源为本报告证据目录，2026-11-11复查。

服务器控制根/home/wangly/.local/state/sirui/同名任务根；热根/tmp/wangly-同名任务根；持久结果根/home/wangly/hdd-store/outputs/sirui/同名任务根。模型、临时股票预测只在内存，单元完成后关闭；热分箱在最后消费者结束、签收回读及无引用核对后释放。保留冻结清单、四条检查点曲线、最好OOF/中间价L、配对与排名分析、D8摘要、资源/异常及处置凭证。恢复能力覆盖已签收单元，不承诺中途模型轮次恢复。V4结束报告wangly的15核已释放，F公告下载继续按其任务安排运行。

## 代码分发检查

代码及本机检查已提交并推送4613d52bd05ff076c504fe2ce92612421c8eb62c，GitHub main已核对包含。wangly main仍为108918c2d4807e422035b7de5d29c2b5dac293cf；同步前完整引用检查通过，账户仅有获准保留的F公告下载，没有其他计算任务。

既有GitHub只读部署密钥162267448为enabled/verified，服务器私钥与登记公钥匹配，属主wangly、权限0600。首轮同步经有界重试恢复，后续同步再次遇到publickey拒绝，根因未确定。经用户授权，在wangly新增只读部署密钥168727478，指纹SHA256:LauGxTpvICbAYmuemYO6CS6gwhz9ifEGaOwpXmbb69I；GitHub回读read_only/verified/enabled均为true。私钥仅在wangly的.config/sirui-github-deploy/readonly-20261104-v4保存，属主1007、权限0600，未传出服务器。旧密钥及原transport均保留；运行副本选择同目录git-transport-20261104-v4。GitHub端最后使用时间10:51:47 UTC与成功fetch相符，之后快进至02a223e70b7e84dfc290e89964720446b3056a33并核对干净main。实际源码分发始终来自GitHub。

wangly已快进同步4613d52b并核对main干净检出，2026-11-04 17:55起进入V4正式运行。scope为guard-szse344-lr-v4-r01-6a3fa3ea.scope，实际cpu.max为1500000/100000（15核）；F公告下载未被中断。具体身份和诊断见本报告证据目录github-authentication-preflight.json。Windows测试日志及执行记录已保存；三个测试夹具目录共61文件、27,829逻辑字节已释放并核对不存在，另一个测试批次没有创建夹具目录。

## 首批运行与恢复

首轮于18:31:20退出，退出码4，已签收R1-D-close-0.1、R3-D-close-0.03、R5-S-morning-0.05、LONG20-S-close-0.1四单元。最后一次分钟采样覆盖2129.406秒、24483.938 CPU秒，平均11.498核，峰值44.299GiB，swap和OOM均为0。完整资源序列、退出记录、单元报告及独立收据保存在证据目录r01-*。

触发停止的是PID1361471，命令为默认环境的python -、工作目录/home/wangly。记录没有其CPU用量，事后进程已消失，无法确认其用途，不能据此认定存在其他计算。运行监控对未知stdin进程记录创建时间、CPU增量及持续时间；复用U7外部CPU大于0.5核的停止门，持续30秒仍未辨明也停止。其他未获准外部程序及启动前未知研究进程仍直接阻止运行；不读取其他会话stdin或环境变量。

监控与恢复聚焦检查10项通过。18:39账户复查没有其他研究进程，F下载guard已结束。恢复保留原冻结清单、研究身份、四个完整SHA签收结果和原probe-clock；累计计时包含首轮未完成工作及恢复间隔，不重置速度门。r02请求在同步失败时被正式入口的SHA检查拒绝，没有启动业务计算。r03在02a223e7完成同步后恢复，只补首六单元中缺少的两单元；完整前六签收后按既定公式外推，未通过时不派发其余48单元。没有SQL或test载荷读取。

首轮guard总收据未落盘：向S3FS的algobench/reports/guard目录写入失败。资源证据限于已保留的分钟采样，最后约32秒的scope成本没有最终收据；四个业务单元另经原生对象上传、完整SHA回读和独立收据签收。r03的guard总收据改写本任务ext4控制目录，业务签收位置及原生读写保持不变。
