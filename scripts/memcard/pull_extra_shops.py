# -*- coding: utf-8 -*-
"""补齐 STORE-D / STORE-F / STORE-G 三个店铺的活动快照，合并进现有 json（按 campaign_id 去重）"""
import json, os
from lx_mcp import LX

TMP = os.path.dirname(os.path.abspath(__file__))
PROFILES = {
    'STORE-D': '900000000000045',   # 4A1
    'STORE-F': '9000000000000046',  # 8A1 / 8A2
    'STORE-G': '9000000000000047',  # 9A1 / 9A5 / 9A6
}
WINS = {
    'all_products_camps.json': '2026-10-26 - 2026-11-02',
    'all_products_camps_60d.json': '2026-09-03 - 2026-11-02',
}

lx = LX()
for fn, win in WINS.items():
    p = os.path.join(TMP, fn)
    old = json.load(open(p, encoding='utf-8'))
    have = {str(x.get('campaign_id')) for x in old}
    new = []
    for shop, pid in PROFILES.items():
        page, rows_all = 1, 0
        while page <= 8:
            r = lx.call('action', {'toolId': 'ad_campaign_report', 'params': {
                'profile_ids': [pid], 'report_date': win, 'page': page,
                'length': 300, 'sort_field': 'spends', 'sort_type': 'desc'}})
            d = (r or {}).get('data') or {}
            rows = d.get('data') or []
            total = d.get('recordsFiltered') or 0
            for x in rows:
                x['_shop'] = shop
            new += rows
            rows_all += len(rows)
            print('%s %s page%d rows=%d filtered=%s' % (fn, shop, page, len(rows), total))
            if len(rows) < 300 or rows_all >= total:
                break
            page += 1
    add = [x for x in new if str(x.get('campaign_id')) not in have]
    merged = old + add
    json.dump(merged, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    print('%s: 原 %d + 新增 %d = %d' % (fn, len(old), len(add), len(merged)))

# 汇总
c = json.load(open(os.path.join(TMP, 'all_products_camps_60d.json'), encoding='utf-8'))
for shop in PROFILES:
    rs = [x for x in c if x.get('_shop') == shop]
    print('%-7s 活动 %d' % (shop, len(rs)))
