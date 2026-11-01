# 深市82日冻结因子正式补算

本次正式补算范围以已验收输入凭证为准：2026-07-01至2026-10-30，共82个交易日、237750股票日。原601日结果、冻结参数和82日输入继续保留。截至2026-11-01 14:19（上海时间），7月1日已正式验收，7月2日资格运行中；尚未完成82日批次。原601日与7月1日已进入602日结果集合，最终683日索引待完整验收。

## 已通过的准入

| 项目 | 实际证据 |
| --- | --- |
| 执行版本 | wangly干净main，d11aa614c11ba1b53078e8ba18d88f7b14cdd140；GitHub已包含目标版本 |
| 真实环境 | 锁定业务和报价依赖、实际导入、签收L1 Parquet及同环境子进程通过；不安装依赖，不发SQL |
| 完整同日样本 | 2026-03-19，2884股票日、344列；全部值、浮点位、NaN位置和原科学审计一致 |
| 完整命令资源 | 墙钟365.908510秒，CPU4073.269927秒，峰值43121143808字节，swap 0；计算区间观测15.78、15.31有效核 |
| 容量 | 沿用固定基数与原成果包络，保守峰值498773425621字节，硬配额500000000000字节 |

样本300秒参考线未达到；当前正式生产合同采用record_only。全82日工期尚待新日期分层连续实测，未把单样本外推当作已验证工期。

原完整样本实际执行版85548244，父批次版afb6f96d。入口绑定父预检中的原样本路径、SHA和既有控制衔接，再验证新完整对照，不改写历史身份。相关代码修正已独立提交88a8fb2f、d11aa614，定向检查30项通过。

环境凭证见[runtime-acceptance-r01.json](2026-11-01-szse-incremental-production-evidence/runtime-acceptance-r01.json)，兼容凭证见[execution-compatibility-r02.json](2026-11-01-szse-incremental-production-evidence/execution-compatibility-r02.json)。实际审计通过公共API执行：scientific_audits使用已存在的frame_exactness_identity处理嵌套字段，完整比较和certify_comparison均在100G/16核guard内完成，实际调用见[compare-launch-r02.json](2026-11-01-szse-incremental-production-evidence/compare-launch-r02.json)。计算源码和样本没有为这次审计改变。

## 已签收结果与当前运行

签收L1的全日num_trades只作为工作量代理，不是开盘窗口或图复杂度上界。7月1日覆盖市场总量最大日，7月2日覆盖单股最大日。后续新执行版先以最早未签收的7月3日取得资格，再连续运行9月21日至24日，覆盖中位及较低工作量，并复用签收做恢复验收。各实际生产阶段使用连续交易日段，所有新请求排除已签收日期；样本结果均进入多批次集合。

7月1日完成2894股票日、344列，四来源及合并面板、日月科学审计、对象库存、正常退出与资源门均通过。有效墙钟454.351917秒，CPU4874.017526秒，峰值42319339520字节，swap和OOM为0。[正式凭证](2026-11-01-szse-incremental-production-evidence/pilot-qualification-final-acceptance.json)和[602日索引](2026-11-01-szse-incremental-production-evidence/result-collection-r01.json)均保存在主控制目录，仓库保留逐字节一致的副本；索引不复制面板。

7月2日正在计算2895股票日。14:19时，股票001248的907521行输入已产生约6728万对候选关系，响应遍历仍持续推进，尚无可靠完成时间。scope内存峰值57507987456字节，swap与memory.max/OOM事件均为0。该长尾成本计入全期工期；不能用普通日耗时替代。

- 账户：wangly。
- 控制目录：/home/wangly/.local/state/sirui/corrected344-v3-production-20261101T050855Z。
- 7月1日结果：/home/wangly/hdd-store/outputs/sirui/published/szse-model328-factor-bank/corrected344-v3-production-20261101T050855Z/factor-bank。
- 7月2日控制目录：/home/wangly/.local/state/sirui/corrected344-v3-production-20261101T053448Z。
- 主控制及准入：/home/wangly/.local/state/sirui/szse-incremental-production-20261101。
- 状态：7月1日已正式签收，7月2日运行中；连续运行、恢复、其余日期和最终索引未验收。

恢复入口已补齐独立生产范围参数；派发队列已按附加准入上限回填小任务。修正分别发布为890409d1、8dc463f4，相关检查33项及24项通过。7月2日继续保留原执行检出d11aa614；其结束并验收后才同步调度修正。新执行版须重新完成整日逐位与科学审计对照，并以最早未签收日期取得资格、连续运行和恢复证据。当前没有把单元检查记作真实工程验收。

运行使用100G、swap 0、1600% CPU guard，保留交易日冻结机制。当前只读核对wenjie仍为293be7f8，沪市原生产scope活动；本次未更新、重启或控制其任务。

原601日验收SHA为9ecf68a2210de4625ed1776dd4c17e10fc76d0c18c49bbdcbb4e6485ee7070e3，82日输入SHA为f153b282e06733b77a0fb3afa2429e62f462df3d7169b4bbc07d22a014d361f9。新计算均使用独立目录，未估参或重新准备输入。

## 材料保留

正式凭证与guard原件保存在服务器所属任务目录，报告引用的小型副本已逐文件核对服务器和本地SHA。对照样本及其小型失败元数据共216084384字节、113对象，仍承担兼容验收读取义务，纳入临时峰值预算。

本地任务目录D:/MG/_TaskRuntime/sirui/szse-incremental-production-20261101。两轮普通清理累计删除46个无引用合成测试文件，逻辑字节478986；未测物理回收量。测试日志、运行收据和本轮凭证工作副本保留供交付核对，复查日期2026-11-09。没有本轮临时worktree。
