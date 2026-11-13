"""把沪深名单的调出代码与中证调样附件、上市公司风险警示公告逐一对应。"""
from collections import Counter
import json
import lzma

from audit_base_position_events import ROOT

D = ROOT / 'reports/2026-11/2026-11-13-csi2000-membership-weight-audit'
NOTICE_DATES = {
    '2024-08-07': 15342, '2024-08-26': 15357, '2024-09-18': 15390,
    '2025-03-17': 15575, '2025-04-14': 15613, '2025-05-12': 15648,
    '2025-08-11': 1006042, '2026-01-12': 3006027, '2026-02-05': 3006041,
    '2026-05-11': 3006120, '2026-10-12': 3006261, '2026-10-19': 3006227,
}
DELIST = 'https://disc.static.szse.cn/disc/disk03/finalpage/2024-09-06/242e7be7-2f4c-4340-8609-75a9009b527d.PDF'


def main():
    audit = json.loads((D / 'zero-recovery-audit.json').read_text(encoding='utf8'))
    attachments = json.loads((D / 'csi-attachments.json').read_text(encoding='utf8'))
    risk = json.loads(lzma.decompress((D / 'company-announcement-text.json.xz').read_bytes()))
    assert len({(r['event_date'], r['code']) for r in risk}) == 87
    assert all(r.get('pages') and r['code'] in ''.join(r['pages']) for r in risk)
    result = []
    for e in audit['nonregular_events']:
        day = e['effective_date']
        notice = next((a for a in attachments if a['id'] == NOTICE_DATES.get(day)), None)
        promotions = set()
        if notice:
            if notice['id'] == 3006227:
                rows = notice['data']['指数样本调整名单']
                index_row, = [r for r in rows if r[0] == '932000']
                assert index_row[2] == '603680' and index_row[6] == '001268'
                promotions = {index_row[2]}
            else:
                promotions = {str(r[2]).zfill(6) for r in notice['data']['调入'][1:]
                              if str(r[0]).zfill(6) == '000852'}
        removed = []
        for code in e['removed']:
            c = code[:6]
            company = [r for r in risk if r['event_date'] == day and r['code'] == c]
            if c in promotions:
                assert not company
                reason, urls = '调入中证1000', [notice['url']]
            elif company:
                assert all('风险警示' in ''.join(r['pages']).replace(' ', '') for r in company)
                reason, urls = '风险警示', [r['url'] for r in company]
            else:
                assert day == '2024-09-11' and c == '000861', (day, c)
                reason, urls = '退市', [DELIST]
            removed.append(dict(code=code, reason=reason, sources=urls))
        types = {r['reason'] for r in removed}
        kind = next(iter(types)) if len(types) == 1 else '风险警示与调入中证1000并存'
        result.append(dict(date=day, category=kind, added=e['added'], removed=removed,
            counts=dict(Counter(r['reason'] for r in removed)),
            evidence_scope='调出原因已逐股对照；除公告直接列示者外，调入替补及全部生效日仍以米筐名单观察为准。'))
    output = dict(schema='csi2000-membership-causes-v1', events=result,
        event_counts=dict(Counter(r['category'] for r in result)),
        removal_counts=dict(Counter(s['reason'] for r in result for s in r['removed'])),
        scope='已保留的沪深名单，非完整含北交所名单；不将调入调出数量差直接解释为数据缺失。')
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
