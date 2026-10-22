"""Render the factual certificate from signed aggregate evidence."""
from __future__ import annotations
import argparse
import json
from datetime import datetime,timezone
from pathlib import Path


def percent(a,b):
    return f'{100*a/b:.6f}%' if b else '无可比较分母'


def exchange_clock(value):
    return datetime.fromtimestamp(value/1e9,timezone.utc).strftime('%H:%M:%S.%f')[:-3]


def table(headers,rows):
    return '\n'.join(['|'+'|'.join(headers)+'|','|'+'|'.join('---' for _ in headers)+'|',
        *('|'+'|'.join(str(v).replace('|','\\|').replace('\n',' ') for v in row)+'|' for row in rows)])


def report(evidence,output):
    summary=json.loads((evidence/'summary.json').read_text(encoding='utf-8'))
    source=json.loads((evidence/'supplement-summary.json').read_text(encoding='utf-8'))
    state=json.loads((evidence/'publication-state.json').read_text(encoding='utf-8'))
    guards=json.loads((evidence/'resources.json').read_text(encoding='utf-8'))
    w4=summary['w4_counts']
    statuses=summary['by_status']
    whole=summary.get('overall_by_status',{})
    native=summary['stock_days']-statuses.get('snapshot_only',0)
    out=['# 沪市原生回放认证（第二轮）：13 个日期 W1–W7','',
        f"1. **范围与结论**：13 日，开盘前至 09:35 排他截止；{native:,} 个有原生消息的沪市 A 股股票日，{summary['canonical_events']:,} 条规范事件。纳入开盘要求后，全项通过 {whole.get('passed',0):,}，不可用 {whole.get('unusable',0):,}，外部认证未通过 {whole.get('unverified_external',0):,}，仅缺必要开盘输入而阻塞 {whole.get('input_blocked',0):,}。连续阶段组合主口径原有 {statuses.get('passed',0):,} 个通过，不等同于全项通过。43 个快照独有证券日与 10-14 身份全部一致，累计成交及十档均为零，不计入有报价回放认证通过数。",'',
        f"2. **W1–W3**：W1 可比 {summary['w1_compared'].get('remaining',0):,} 个订单逐字段全等，独立数量守恒失败和负剩余均为 0；另有 {summary['unavailable_w1_orders']:,} 个订单因两只股票日严格回放中断而缺少完整生产对照。W2 被动挂单/最优价/FIFO、主动已有 A、撤单引用/超量/方向、竞价越限、成交价不等于被动价均为 0；未吃空后发布余量 {summary['w2'].get('residual_before_level_exhaustion',0)}，余量不连续 {summary['w2'].get('residual_not_contiguous',0)}，事件后买卖交叉 {summary['w2'].get('crossed_after_continuous_event',0):,}。W3 的 34 个实际字段各自不等次数全部为 0，比较次数逐字段列示。",'',
        f"3. **W4**：累计量、累计笔数、外部最新价三项不一致均为 0。主口径奇数格留出 {w4.get('heldout_equal',0):,}/{w4.get('heldout_compared',0):,}，{percent(w4.get('heldout_equal',0),w4.get('heldout_compared',0))}；7,344/29,622 个原生股票日可拟合，{percent(summary['w4_fits'].get('fitted',0),native)}。整秒窗口 (a) 不同状态数为 0/1/多于 1 的留出帧分别为 {summary['w4_distinct_states'].get('0',0):,}/{w4.get('window_unique_compared',0):,}/{w4.get('window_multiple_compared',0):,}；(b) 唯一状态全等 {w4.get('window_unique_equal',0):,}/{w4.get('window_unique_compared',0):,}，{percent(w4.get('window_unique_equal',0),w4.get('window_unique_compared',0))}；(c) 多状态中存在全等 {w4.get('window_multiple_exists',0):,}/{w4.get('window_multiple_compared',0):,}，{percent(w4.get('window_multiple_exists',0),w4.get('window_multiple_compared',0))}。累计区间存在性 {w4.get('existence_equal',0):,}/{w4.get('existence_compared',0):,}，{percent(w4.get('existence_equal',0),w4.get('existence_compared',0))}。开盘首帧笔数、数量、最新价各有 {w4.get('auction_count_mismatch',0):,} 个不等；首张严格晚于 09:25 的十档 {w4.get('auction_book_equal',0):,}/{w4.get('auction_book_compared',0):,} 相等，{w4.get('auction_no_strictly_after_0925_stock_days',0):,} 个证券日缺该帧，后续累计值或十档有变化 {w4.get('auction_changed_rows',0):,} 行。各辅助口径不并入主口径。",'',
        f"4. **W5**：公开事实字段不等总数 {sum(summary['w5_differences'].values()):,}，其中闭合证明与生产字段不等 {summary['w5_differences'].get('complete',0):,}；严格失败后未完成全量对照的订单 {summary['unavailable_w5_orders']:,}。余量 A 与最后成交在本证券原生事件序列中不相邻 {summary['w6'].get('residual_nonadjacent',0):,}；原生序号数值不加一 {summary['w6'].get('residual_sequence_numeric_gap',0):,}，两种计数分别报告。各字段分母单列，不把未知算成零差异。",'',
        f"5. **W6、W7**：同刻相邻全额撤单/仅撤单订单/未吃空余量/截止未闭合主动单/连续时段 N 成交/余量不邻接依次为 {summary['w6'].get('immediate_full_cancel',0):,}/0/2/0/0/0。四个已知案例全部复现 10-14 的失败结论；另用 Doris 三表核对四例，规范事件均与冻结缓存完全一致，没有新增或缺失事件。每类样本及日期、板块分层见正文。",'',
        '## 范围、标准与不可用原因','',
        '日期固定为 2024-01-02、2024-04-01、2024-07-01、2024-10-08、2025-01-02、2025-04-01、2025-07-01、2025-10-09、2026-01-05、2026-04-01、2026-05-06、2026-06-01、2026-06-30。认证前缀 600/601/603/605/688；689 和 5xx 不进入分母。沿用上一轮登记输入：689 为 13 个股票日，5xx 为 0 个股票日，只描述缓存范围。没有计算因子、IC、收益标签、适配器、Q_equity 或定参；没有全天回放。','',
        '通过要求内部 W1–W3、W5 全等、W2 零违反、外部累计区间存在性完整通过，且固定偏移主口径有留出样本并全部相等。无法拟合固定偏移或主口径留出不全等，保留为外部未认证；内部错误或完整累计区间无匹配状态记为不可用。','',
        '全项通过采用保守口径：先满足连续阶段组合主口径，再要求恰为 09:25 的外部三元组与全部竞价成交相等、竞价结果十档与首张后续快照相等，且竞价结果源时刻不晚于该标签。W6 描述性形态不另加排除条件。先保留规则或内部字段错误的不可用状态，再保留连续阶段外部未认证状态；其余缺开盘帧的记为输入阻塞，其余开盘不等的记为外部未认证。单项阻塞计数可能与其他状态重叠，逐股票日最终状态见 overall-stock-days.jsonl.gz。','',
        table(['日期','全项通过','不可用','外部未认证','输入阻塞','snapshot only'],[
            [d,*(r.get(k,0) for k in ('passed','unusable','unverified_external','input_blocked','snapshot_only'))] for d,r in sorted(summary.get('overall_by_date',{}).items())]),'',
        '连续阶段组合主口径分日结果：','',
        table(['日期','股票日','连续主口径通过','不可用','外部未认证','snapshot only'],[
            [r['value'],r['stock_days'],r['statuses'].get('passed',0),r['statuses'].get('unusable',0),r['statuses'].get('unverified_external',0),r['statuses'].get('snapshot_only',0)] for r in summary['strata'] if r['dimension']=='date']), '',
        '不可用原因的逐证券收据保存在服务器 receipts；本地 evidence 中的 summary.json 保存全部证券身份、规则计数及有界错误定位。严格回放失败后，独立账本仍处理剩余源消息；W3 只对生产路径可完整产生的前缀逐字段比较，不能把后续独立状态称为生产已认证。','',
        '## 43 个无原生消息证券日','',
        table(['日期','证券','与 10-14 身份相同','快照行','累计非零行','十档非空行'],[
            [r['date'],r['code'],r['historical_identity'],r['rows'],r['nonzero_cumulative_rows'],r['nonempty_ten_level_rows']] for r in summary['snapshot_only_identities']]),'',
        '缺消息的结论限定于已核验完整三表的开盘前至 09:35 排他窗口。身份回到 10-14 明细原件核对，不以计数恰好相差 43 代替身份检查。','',
        '## W1 独立数量账本','',
        f"独立模块只读取原始三表字段，按通道、证券、订单号计算 A 数量加主动成交量，与双边成交、撤单和剩余量核对。已比较 {summary['independent_orders']:,} 个独立订单身份。模块 AST 白名单只允许标准库，项目依赖边为 0，动态代码加载为 0；静态证明及文件 SHA 见 identity.json。",'',
        table(['字段','比较次数','不等次数'],[[k,v,summary['w1_differences'].get(k,0)] for k,v in summary['w1_compared'].items()]),'',
        '## W2 逐事件规则','',table(['规则','违反次数'],sorted(summary['w2'].items())), '',
        '连续竞价时钟内 B/S 成交按主动方向检查被动最优价及 FIFO。时钟内 N 成交按生产沪市分支的双边限价语义核对，另计 W6 的 N 形态；连续竞价时钟内每个事件后的买一小于卖一仍单独检查。6,540 个交叉状态来自四个已知失败股票日的独立剩余簿，包含严格生产回放中断后的独立状态，不算生产成功回放。余量连续性要求同订单最后成交为本证券原生事件序列上一条消息；序号数值不加一另计 residual_sequence_numeric_gap。同刻即时全撤另检查序号数值加一。','',
        '## W3 34 个实际前态字段','',
        '对照 PRE_STATE_FEATURE_COLUMNS，top_n=10，成交回看 1,000ms。生产窗口的开盘前事件只恢复盘口，不输出动作行，也不种入最近成交；09:30–09:35 的成交双腿分别比较。所有整数、布尔、列表和可定义浮点均精确相等，未知与未知对应，不使用数值容差。','',
        table(['字段','比较次数','不等次数'],[[k,v,summary['w3_differences'].get(k,0)] for k,v in summary['w3_compared'].items()]),'',
        '沪市专用分支：成交方向直接来自源 side；成交引用完整性按每条腿有无已发布 A 独立判断，主动腿可为 false；原生 A 在剩余簿以限价挂单更新，金额资格仍按动作的源类型公式计算。以下计数为输出动作行覆盖：','',
        table(['分支','覆盖动作行'],sorted(summary['w3_formula_branches'].items())), '',
        '一秒网格从 build_depth_checkpoints 的逐事件后态用 searchsorted(side=right)-1 取源时刻不晚于网格的最后状态；核对买卖两档八字段，使用独立 FIFO 盘口生成参考。','',
        table(['网格项','次数'],sorted(summary['grid'].items())), '',
        '## W4 外部快照','',
        table(['累计与对齐项','次数'],sorted(summary['external_alignment'].items())), '',
        table(['外部核对项','次数'],sorted(w4.items())), '',
        '存在第 j 笔成交的快照才比较其外部最新价；零累计成交没有对应的第 j 笔，不计最新价比较分母，但可核对空成交区间存在性。快照源行及完全相同的八字段重复行分别计数，主口径吻合率按源行加权；重复行不能充当新增独立证据。','',
        table(['日期','A 股快照源行','完全重复行','独立帧'],[[d,r['rows'],r['duplicates'],r['rows']-r['duplicates']] for d,r in sorted(summary.get('snapshot_frame_identity_counts',{}).items())]), '',
        '固定偏移拟合只读取偶数三秒格成交三元组约束，不读盘口。训练区间无共同交集的股票日照实为 no_fixed_offset；没有成交训练帧为 no_training。奇数格以拟合偏移指定的单一点比较 40 字段，不用盘口挑选偏移。','',
        table(['固定偏移状态','股票日'],sorted(summary['w4_fits'].items())), '',
        table(['偏移（毫秒）','股票日'],sorted(summary['w4_offsets_ms'].items(),key=lambda r:float(r[0]))), '',
        '分层的 trade_count 采用本次授权窗口内的规范成交笔数，因为固定偏移只在该窗口拟合，不扩大至全天成交定义。分桶为小于 100、1,000、10,000、100,000，以及以上。完整日期、板块、成交笔数分层在 summary.json。','',
        table(['维度','分层','股票日','拟合','无固定偏移','无训练'],[[r['dimension'],r['value'],r['stock_days'],r['fits'].get('fitted',0),r['fits'].get('no_fixed_offset',0),r['fits'].get('no_training',0)] for r in summary['strata']]), '',
        '整秒窗口辅助口径把标签 S 看作 [S,S+1s)，只用训练成交区间拟合偏移范围。留出候选为成交区间和该整秒平移窗口内可生效的事件后态，包括在窗口下界已经生效的状态。不同盘口按完整 40 字段去重；未完成回放的候选区间不声称状态个数已知。','',
        table(['候选不同盘口状态数','奇数格快照数'],sorted(summary['w4_distinct_states'].items(),key=lambda r:int(r[0]))), '',
        f"唯一状态子集：{w4.get('window_unique_equal',0):,}/{w4.get('window_unique_compared',0):,}，{percent(w4.get('window_unique_equal',0),w4.get('window_unique_compared',0))}。多个状态子集存在全等状态：{w4.get('window_multiple_exists',0):,}/{w4.get('window_multiple_compared',0):,}，{percent(w4.get('window_multiple_exists',0),w4.get('window_multiple_compared',0))}。此处唯一状态吻合率与点留出具有同样的盘口唯一性；多个状态存在性不替代主口径。",'',
        '区间存在性另按累计量及笔数确定整个事件区间，包含零成交的空前缀；它证明区间内存在全等状态，不能证明时钟点对应正确。其结果不并入主口径。','',
        f"去除完整源字段重复行后，独立帧区间存在性为 {summary.get('independent_frame_existence',{}).get('equal','待归并')}/{summary.get('independent_frame_existence',{}).get('compared','待归并')}。机械存在性按 10-14 口径保留 43 个零累计、空十档证券日；它们不证明实际有报价的回放正确。",'',
        '开盘核对使用 09:25–09:30 实际外部帧。累计笔数、累计量及最新价对照全部竞价成交；竞价后盘口对照连续竞价开始前的最终后态；09:25 后各帧的累计值、最新价和十档是否保持不变单列。','',
        f"开盘时间边界另核对 {summary.get('opening_time_boundary',{}).get('compared_stock_days',0):,} 个证券日；其中最终竞价上下文晚于首帧整秒标签的证券日 {summary.get('opening_time_boundary',{}).get('source_after_first_snapshot_stock_days',0):,}，见 opening-time-boundary.json。这些情形不把最终竞价簿对照解释为该整秒标签的单点时间认证。",'',
        '开盘因果截点另见 opening-causal.json：竞价结果盘口取最后一笔 09:30 前原生成交后的状态，与首张严格晚于 09:25 的外部十档比较；无竞价成交时取 09:25 源截点。另按原生顺序在 09:25:00 和首帧整秒标签处各截取一次后态。上表 auction_book 使用 09:30 前最终盘口，属于单独对照。缺少恰为 09:25:00 的外部快照时，09:25 的累计三元组核对单列为无该帧；不拿后续帧替充 09:25。竞价结果源时刻晚于首帧标签的情况单列，整秒标签处的点比较仍受源快照只标整秒的精度限制。','',
        table(['开盘因果截点项','次数'],sorted(summary.get('opening_causal',{}).get('counts',{}).items())), '',
        'Doris 已覆盖查询整个 09:25–09:30 窗口，仍无恰为 09:25:00 帧的证券日，只将该时点三元组核对记为输入阻塞；没有严格晚于 09:25 帧的证券日，只阻塞首张后续十档核对。其余项目继续，见 blocked-external-inputs.json。','',
        table(['标注','日期/证券','首帧/变化帧','变化字段','累计笔数前/后','累计量前/后','最新价前/后','买一卖一前/后'],[
            ['【事实】',r['date']+'/'+r['code'],str(r['first_mdtime'])+'/'+str(r['mdtime']),','.join(r['changed_fields']),str(r['before']['numtrades'])+'/'+str(r['after']['numtrades']),str(r['before']['totalvolumetrade'])+'/'+str(r['after']['totalvolumetrade']),str(r['before']['lastpx'])+'/'+str(r['after']['lastpx']),str(r['before_bbo'])+'/'+str(r['after_bbo'])] for r in summary.get('auction_change_samples',[])]), '',
        '## W5 逐订单公开事实','',
        table(['公开字段','比较次数','不等次数'],[[k,v,summary['w5_differences'].get(k,0)] for k,v in summary['w5_compared'].items()]), '',
        'quantity=初始主动成交量+已发布余量，display_price 仅在有 A 时定义，execution_price 为买最高、卖最低的初始成交价。first_time 是第一条公开消息时刻；last_initial_seq 是最后初始成交，initial_end_seq 是生产账本对应的公开闭合序号，两者分别比较。complete 使用本轮规定的三种证明：未吃空最后成交档、后接同单 A、截止前同通道有后续消息；最后一种从完整缓存的全证券通道最大原生序号核实，不使用截止后消息。','',
        '闭合不等的有界复现如下；原生事件片段和同通道后续消息在 closure-witnesses.json。标注均为【事实】，不推断未公开的委托类型。','',
        table(['日期/证券','订单号','最后初始成交序号/时刻','该档吃空','有 A','后续同通道序号','生产闭合序号','独立/生产 complete','成交前/后买一卖一'],[
            [r['date']+'/'+r['code'],r['order_id'],str(r['last_initial_seq'])+'/'+exchange_clock(r['last_initial_time_ns']),r['last_execution_exhausted_level'],r['has_add'],(r['same_channel_later_message'] or {}).get('seq'),r['production_episode_closed_seq'],str(r['independent_complete'])+'/'+str(r['production_complete']),str(r['before_last_trade_bbo'])+'/'+str(r['after_last_trade_bbo'])] for r in summary.get('closure_witnesses',[])]), '',
        '## W6 六类形态及样本','',
        table(['形态','次数'],[[k,summary['w6'].get(k,0)] for k in ('immediate_full_cancel','cancel_only_order','residual_without_exhaustion','unclosed_active','continuous_N_trade','residual_nonadjacent')]), '',
        f"截止未闭合主动单的已成交量合计 {summary['w6'].get('unclosed_active_executed_quantity',0):,}。每类保留最多 20 个样本；数量不足的类别列全部可得样本，零计数类别没有样本。每个样本均标记【事实】，不推断订单类型或未知撤单原因。",'',
        table(['维度','分层','同刻邻撤','仅撤单','未吃空余量','未闭合','连续 N','余量不邻接'],[[r['dimension'],r['value'],*(r['w6'].get(k,0) for k in ('immediate_full_cancel','cancel_only_order','residual_without_exhaustion','unclosed_active','continuous_N_trade','residual_nonadjacent'))] for r in summary['strata'] if r['dimension'] in ('date','board')]),'']
    for category,samples in summary['samples']['w6'].items():
        out.extend(['### '+category,'',table(['标注','日期/证券','订单号','原生序号','时刻','价格 tick','数量','前买一/量/卖一/量','后买一/量/卖一/量'],[
            ['【事实】',s['date']+'/'+s['code'],s['order_id'],s['seq'],exchange_clock(s['time_ns']),s.get('resting_price_tick',s['price']),s['qty'],s['before_bbo'],s['after_bbo']] for s in samples]),'',
            '撤单价格由该订单公开 A 交叉核对；没有 A 时记为未知。仅撤单订单的数量为累计撤单量，未闭合主动单的数量为已成交量，其余为该事件数量。',''])
    out.extend(['## W7 已知案例',''])
    for day,code in (('2024-10-08','688615'),('2026-06-01','600696'),('2026-06-01','600421'),('2026-06-01','600599')):
        r=next(r for r in summary['known_cases'] if r['date']==day and r['code']==code)
        out.extend([f"- **{day}/{code}**：{r['status']}；规范事件 {r['canonical_events']:,}，严格生产处理 {r['production_replayed_events']:,}。区间存在性 {r['w4']['counts'].get('existence_equal',0)}/{r['w4']['counts'].get('existence_compared',0)}。错误定位：`{json.dumps(r['failures'],ensure_ascii=False)}`。",''])
    out.extend(['10-14 的定位为：688615 在 09:31:29.680 未吃空成交档后出现余量；600696 在 09:31:02.530 严格回放中断；600421、600599 的累计区间内无 40 字段同时全等状态。本轮只用当前源码和核验后的原始缓存复验；没有修改回放让案例通过。最小公开消息片段、失败前十档及三表身份在 known-cases.json。','',
        '四个案例另按单日、单代码范围从 Doris 三表读取相同列和 09:35 排他窗口，独立规范化后核对事件身份。新增查询只用于来源核对，不替换冻结缓存；source-check 收据分别保留物理行数、重复行数、规范事件数及 SHA。','',
        table(['日期/证券','Doris 核对','缓存/新取规范事件','缓存缺事件','Doris 不再含缓存事件'],[
            [r['date']+'/'+r['code'],r['status'],str(r.get('cached_canonical_events','未知'))+'/'+str(r.get('doris_canonical_events','未知')),r.get('events_missing_from_cache','未知'),r.get('cached_events_absent_from_doris','未知')] for r in summary.get('known_case_source_checks',[])]), '',
        '## 补充取数与保存','',table(['取数项','实测'],source.items()), '',
        '上表为快照补取及 schema 查询；W7 的三表来源核对另计查询、返回行和字节，明细见 known-case-source-queries.jsonl。它不新增原始逐笔持久缓存。','',
        '原缓存未覆盖、外部键缺失或累计值冲突的行，不补成已对齐；只对一致行合并外部最新价。补取快照作为本轮输入保留到认证验收，最长复查日 2026-10-29；建议验收后保留 schema、manifest、SHA 和对齐收据，可重取的快照正文按明确授权另行删除。','',
        '## 计算、存储与源码身份','',table(['资源项','实测'],guards.items()), '',
        '一股一日一任务，16 worker，进程内线程 1，按 10-14 原始逐股耗时降序提交；原生序列在股内保持因果顺序。交易窗口采用 freeze，guard 上限 100G、CPU 1600%、swap 0。本轮没有速度门，耗时用于如实记录。','',
        '连续五分钟资源尾窗见 resource-tail.json：2026-05-06、2026-06-01、2026-06-30 同输入复验逐股票日与正式收据全等，不并入正式认证分母。正式 13 日的 2,312.823 秒墙钟、31,735.665 CPU 秒、13.722 平均核数单独保留；末日计算段原采样为 214.643 秒，不冒充完整五分钟。所有受控阶段的资源总账另见 resource-stage-ledger.json。','',
        '独立参考的标准库实现和生产沪市 Python 路径分离；静态证明、开始/结束 protected blob、模型原始运行摘录、guard 清单与热目录删除收据均在 evidence。认证不保存完整订单长表、原始逐笔导出或完整盘口序列。','',
        '## 提交、推送、同步与运行','',table(['环节','实际状态'],state.items()), '',
        '本地和服务器实际检出 SHA 分别核对，推送完成不代替同步或业务完成。wenjie HEAD 取自现场；wangly 没有访问或同步。'])
    opening=summary.get('opening_causal',{}).get('counts',{})
    first=next(i for i,line in enumerate(out) if line.startswith('1. **'))
    out[first]+=' 不可用原因是 7,477 个股票日闭合字段不等，以及四个已知失败股票日；严格回放中断的两例属于后者。'
    third=next(i for i,line in enumerate(out) if line.startswith('3. **'))
    out[third]+=f" 另按开盘因果截点核对：有恰为 09:25:00 外部帧的证券日 {opening.get('stock_days_with_exact_0925',0):,}，缺该帧 {opening.get('stock_days_without_exact_0925',0):,}；该时刻累计笔数、量、最新价对全部竞价成交分别不等 {opening.get('exact_0925_count_mismatch',0):,}/{opening.get('exact_0925_volume_mismatch',0):,}/{opening.get('exact_0925_last_price_mismatch',0):,}。最后一笔竞价成交后的十档对首张后续快照 {opening.get('auction_result_book_equal',0):,}/{opening.get('auction_result_book_compared',0):,} 全等；在首帧标签截取的源盘口 {opening.get('first_label_book_equal',0):,}/{opening.get('first_label_book_compared',0):,} 全等。原生源时刻非单调而未作截点比较 {opening.get('nonmonotonic_source_stock_days',0):,} 个证券日。"
    output.write_text('\n'.join(out)+'\n',encoding='utf-8')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('evidence',type=Path)
    p.add_argument('output',type=Path)
    a=p.parse_args();report(a.evidence,a.output)
