# -*- coding: utf-8 -*-
"""拉 3 个店铺近 7 天全活动，按 portfolio 归组到产品"""
import json, os, collections
from lx_mcp import LX

PROFILES = {
    'STORE-A': '9000000000000044',
    'STORE-B': '9000000000000003',
    'STORE-C': '9000000000000016',
    'STORE-E': '9000000000000004',   # 6A1 骷髅朋克钱包链，全店仅 6A1.KL 一个组合
}
WIN = '2026-10-26 - 2026-11-02'

lx = LX()
allrows = []
for shop, pid in PROFILES.items():
    page = 1
    got = 0
    while page <= 6:
        r = lx.call('action', {'toolId': 'ad_campaign_report', 'params': {
            'profile_ids': [pid], 'report_date': WIN, 'page': page,
            'length': 300, 'sort_field': 'spends', 'sort_type': 'desc'}})
        d = (r or {}).get('data') or {}
        rows = d.get('data') or []
        for x in rows:
            x['_shop'] = shop
        allrows += rows
        got = d.get('recordsFiltered') or 0
        print(shop, 'page', page, 'rows', len(rows), 'filtered', got)
        if len(rows) < 300 or len(allrows) >= got:
            break
        page += 1

print('总活动行', len(allrows))
if allrows:
    keys = list(allrows[0].keys())
    print('字段:', [k for k in keys if 'port' in k.lower() or 'budget' in k.lower() or 'state' in k.lower() or 'bid' in k.lower()])
json.dump(allrows, open('all_products_camps.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

# 按 portfolio 归组
by_pf = collections.defaultdict(list)
for x in allrows:
    pid = x.get('portfolio_id') or x.get('portfolioId') or 'NONE'
    by_pf[str(pid)].append(x)

print('\n=== 按组合聚合 ===')
for pid, rows in sorted(by_pf.items(), key=lambda kv: -len(kv[1])):
    en = [x for x in rows if (x.get('state') or '').lower() == 'enabled']
    bud = 0.0
    for x in en:
        try:
            bud += float(x.get('budget') or x.get('daily_budget') or 0)
        except Exception:
            pass
    sp = sum(float(x.get('spends') or 0) for x in rows)
    od = sum(int(x.get('orders') or 0) for x in rows)
    nm = rows[0].get('portfolio_name') or ''
    print('%-18s %-28s 活动%3d enabled%3d $%6.2f 花费$%8.2f 单%4d | e.g. %s' % (
        pid, str(nm)[:28], len(rows), len(en), bud, sp, od, (rows[0].get('name') or '')[:36]))
