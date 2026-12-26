# 同方向比较与十档盘口事前排名

## 函数级复用与边界

- 抽出 prior_probes 的名册验证，沿用 _pinned、_unique、_publish 和 run_window.digest。沿用原四日白名单、外部 SHA256、重复键拒绝、原子发布和重入对账。旧 _inputs 会读取执行日签收，早盘入口只使用名册部分。
- 参照 join 的 95dca38eece051717b9393e98add52e47d13b5c2。exec/account_feed.py 的 read_pre 需要含 post 引用的 summary，且未独立外钉名册。这里独立验证 pre 及名册，沿用双块有序全键和每行 2048 字节上限。join/agreement_feed.snapshot 缺少对十档空洞及深档分母的判定。新增单帧整数金额检查，单日一次流式解压，最多 8192 个证券，两侧精确有理数排序。瓶颈为 JSON 解析及排序，单进程单线程，不读取行情库。
- probe_costs.aggregate 提供整池探针申请、成交、未平及费用恒等式。paired 只提供双闭合子集，不能作为排名依据。用独立的日板同执行方向差对照匿名汇总。window_join.selection_delta 依赖账户 policy，独立排名只按代码集合求交差。
- accounting.fingerprint 使用已有试验签名。record 的 factor 检验必须有 p 值，合成及工程期只登记待检签名，不产生 p、q 或修改历史计数。

## 固定假说与资格

近档相对深档买方压力增加，预期买先相对同侧全池改善，压力下降时卖先相对同侧全池改善。只有一个信号。按前日名册日切，全市场四板分排，不使用账户底仓、标签、后段成交或未来报价。仅工程诊断，未证明盘前名册可见性、时区、停牌覆盖、因子计算完成时刻及两路来源一致性。没有拟造可用时刻、模型折或交易资格。

1. 独立从外部接收日期、名册及 SHA256、pre 根目录与该日 pre.json 的 SHA256。正式来源另钉执行 git。日目录只读 pre.json 与 pre.jsonl.gz，核身份、压缩及解压摘要、两块有序全键、原因计数。11:20 块仅核表完整性，不投影盘口。整表失败拒收该件。整表摘要存于独立回执，早盘冻结文件只绑定身份、名册及早盘投影。
2. 09:35:05 决策，09:35:04 含端点截断。要求官方口径且 09:30:00 ≤ E < R ≤ 截断。执行端 reference 只给最后一帧，无法独立验证此前是否遗漏可用帧。该帧不合格就缺证，不从后段或未交付的更早帧补值。时钟冲突、冲突帧、缺盘口、交叉、单侧、单位异常、总量不足均留原键与原因。旧窗口缺前驱或缺累计量等不否决独立合格单帧。
3. 十档严格按价格顺序，分和股必须是整数。只允许尾部连续 [0,0]，内洞拒绝。最优档及深档均须两侧有量，空分母或单侧深档无分数。每档金额为价格分乘股数。amounts_fen 顺序为买一、卖一、买二至十、卖二至十。score 保存 (买一−卖一)/(买一+卖一) 减 (深买−深卖)/(深买+深卖) 的精确分子分母。
4. 买先降序，卖先升序，同分按代码升序。新信号完整有值池含零，分日板各取向上取整的 2% 和 5%，保留全排名。两侧为互斥探针。旧信号 flow_order 为签收原强度全排名，flow_positive 为原方向严格大于零的名单。delta 对照各自名单，common_rank_delta 在共同有值池分别重排，Spearman 用平均秩，常数或空池为 null。相关性只检验冗余迹象，不证明独立增益。
5. registration 使用两个事前源文件规范文本摘要与固定规则，经 accounting.fingerprint 生成单一待检签名。按签名原子发布到专用输出 pending 目录。跨日、跨侧、覆盖比例、重入不增记。主矩阵 20、因子 471 为继承底数，既有历史签名需主控对照，不能由底数推定查重完成。后续真实检验才可将同一 attempt 与合法 p 交 accounting.record，合成运行不改任何正式账本。

## 复现与执行联调

从仓库根目录设置 PYTHONPATH 包含仓库、因子/algobench/src 和 scripts。在独立树联测时，FACTOR_JOIN、FACTOR_EXEC_PARENT 指向上述锁定 join 树 research/t0_index_alpha 的只读绝对目录。沿用 WINDOWS.md 的 Windows 测试入口，显式加入 test_structure.py、test_standalone.py 和 test_prior_probes.py。测试名 test_fixed_rank_and_pool 的临时目录包含完整合成输入，合成命令使用 --synthetic 替代 --exec-git 及其参数。

```bash
python -B -m research.t0_index_alpha.factor.direction_contrast \
  --input "$SIGNED_ANONYMOUS" --sha256 "$PIN" --out "$OUT/contrast.json"
python -B -m research.t0_index_alpha.factor.structure \
  --day "$DAY" --roster "$ROSTER" --roster-sha256 "$RPIN" --input "$FEED_ROOT" \
  --pre-sha256 "$PRE_PIN" --exec-git "$FEED_GIT" --out "$OUT"
python -B -m research.t0_index_alpha.factor.structure_audit \
  --day "$DAY" --roster "$ROSTER" --roster-sha256 "$RPIN" --input "$PROBE_ROOT" \
  --summary-sha256 "$PROBE_PIN" --exec-git "$PROBE_GIT" \
  --frozen "$LOCK" --frozen-sha256 "$LOCK_PIN" --out "$OUT"
```

- 仅限 PRIOR 四个工程日。输出根下 l1_minus_l2_l10_notional_v1/模式/日期/ 保留 frozen.json 及按 pre 摘要前缀命名的签收件。events 含名册全键和拒因，boards 按 00、30、60、68 分组，sides 下的 order 是从第一名开始的代码序列，cuts 的 selected 是冻结头部。接收方先从独立回执核实完整 frozen_sha256。
- 事后才接入 PROBES.md 的独立全池探针根目录、版本及单日摘要，要求同名册、同日、每股双侧完整探针和 11:20 退出表。重新验证冻结排名，再核十档主动成交、50ms 回报、两端费用及余股。probes.json 中 full_pool 是同执行侧全板名册，ranked 是有分数池。两档头部、原方向及原头部各保留申请、未开、部分成交和未平股数。无净额的记录保持未知，conditional_closed_only 仅为单侧已闭合子集。实际联调还需执行端证明 pre 与探针同一源快照和逐时点时钟可用。
- direction_contrast 的输入按日期/板/信号方向分组。双闭合子集按同一开仓侧分别算净额除以本组单边毛开仓金额，乘 10000，买先买向减卖向，卖先卖向减买向。各日板等权。无闭合样本则该差和对应等权均值为 null。固定一手且部分开仓不能完整退出，故条件股数可由 n 乘 100 股或科创 200 股推回。可算每股净额，无法从汇总恢复逐股收益率的等权或股数加权均值。
- 推翻条件须在获准全开发期、同侧同日板和同成本、含未平风险的独立样本外对照中检验。若共同覆盖内方向排序只重复原信号，或两档相对同侧全池及原信号均无增量，则独立方向信息假说不获支持。只在事后闭合子集改善也不足以支持假说。工程样本不能决定翻转、调参、入选或淘汰。
- 单日单写者，异常时重用独立输出目录，已发布签收冲突即停。只保留联调所需冻结件与匿名审计汇总，禁止回传证券明细。未授权全期落盘。
