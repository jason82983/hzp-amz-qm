# -*- coding: utf-8 -*-
"""白牌定位分析引擎（指令 35）。

输入 = zg_rank_snapshot.py 抓下来的 zg_raw.json（热卖榜 + 新品榜）。
输出 = 控制台诊断 + JSON + 十节 HTML（第 10 节＝定价合理性范围，W21 ① 扩展）。纯标准库。

为什么需要它：
  榜单原始快照只有「排名 / ASIN / 价格 / 评分 / 评论数 / 标题」，但「白牌能站在
  第几名、靠什么条件站上去」必须用统一口径算，否则每次换一套说法，报告之间没法比。

品牌三层分档（唯一口径，见 SKILL 指令 35）：
  T1 公众品牌   = 有线下渠道 / 大众认知的国际品牌（内置清单，可用 --t1 覆盖）
  T2 跨境头部   = 在亚马逊类目里已做出规模的中国卖家品牌（内置清单，可用 --t2 覆盖）
  T3 白牌       = 不在 T1/T2 的其余品牌（含无品牌前置的裸标题）
  「出现次数」与「评论规模」只用于**事后校验**，不参与分档——初版用「出现 ≤2 次即白牌」
  曾把 Columbia / KEEN / BRUNO MARC 全判成白牌（2026-11-05 实测），已废弃。

用法：
    py white_label_position.py --dir "<快照目录>" --ours B0MASK0016,B0MASK0028 --own-brand BRAND-A
    py white_label_position.py --raw zg_raw.json --t2 "Dannto,LeIsfIt" --dry-run
"""
import argparse
import io
import json
import os
import re
import sys
from statistics import median, mean

sys.stdout.reconfigure(encoding='utf-8')

LIST_ZH = {'best_sellers': '热卖榜', 'new_releases': '新品榜'}
NODE_URLS = {
    'new_releases': 'https://www.amazon.com/gp/new-releases/fashion/{node}/ref=zg_bs_tab_t_fashion_bsnr',
    'best_sellers': 'https://www.amazon.com/Best-Sellers/zgbs/fashion/{node}/ref=zg_bsnr_tab_t_fashion_bs',
}

# T1：公众品牌（有线下渠道/大众认知）
KNOWN_T1 = [
    'Columbia', 'KEEN', 'Merrell', 'Sorel', 'Salomon', 'Timberland', 'Timberland PRO',
    'New Balance', 'Skechers', 'Under Armour', 'Dr. Martens', 'ECCO', 'Clarks',
    'Rockport', 'Hush Puppies', 'Florsheim', 'Stacy Adams', 'Nunn Bush', 'Deer Stags',
    'Bostonian', 'Steve Madden', 'Dunham', 'Propét', 'Drew', 'Orthofeet', 'Apex',
    'Muck Boot', 'Bogs', 'Kamik', 'Lacrosse', 'Xtratuf', 'Wolverine', 'Carhartt',
    'ARIAT', 'Danner', 'Oboz', 'L.L.Bean', 'Vasque', 'Asolo', 'La Sportiva', 'Scarpa',
    'Lowa', 'Hanwag', 'The North Face', 'Arc\'teryx', 'Patagonia', 'Helly Hansen',
    'Pajar', 'UGG', 'Teva', 'Chaco', 'Palladium', 'Hi-Tec', 'Jack Wolfskin',
    'Levi\'s', 'Dockers', 'Kenneth Cole', 'Calvin Klein', 'Tommy Hilfiger',
    'Polo Ralph Lauren', 'Nautica', 'Izod', 'Haggar', 'Crocs', 'Nike', 'Adidas',
]
# T2：跨境头部（亚马逊类目内已做出规模的中国卖家品牌）
KNOWN_T2 = [
    'NORTIV 8', 'ALEADER', 'CAMEL CROWN', 'DREAM PAIRS', 'BRUNO MARC', 'Project Cloud',
    'FitVille', 'WHITIN', 'Mishansha', 'HISEA', 'Dannto', 'LeIsfIt', 'Vostey',
    'Coostar', 'Wondamo', 'ziitop', 'ROCKMARK', 'CARENURSE', 'Eagsouni', 'OUTJET',
    'Hanani', 'XPETI', 'ROCKROOSTER', 'Ozark Trail', 'GLOBALWIN', 'KENSBUY',
    'MAYZERO', 'SANOFFY', 'Trespass', 'Amoji', 'LARNMERN', 'TWAYNICE', 'Kricely',
]
# 标题首词是通用词 → 说明这条 listing 标题未以品牌开头，记为「裸标题」
GENERIC_HEAD = {
    "men's", 'mens', "women's", 'womens', 'unisex', 'kids', "kid's", 'boys', 'girls',
    'waterproof', 'winter', 'snow', 'ankle', 'mid', 'extra', 'wide', 'big', 'size',
    'new', 'fashion', 'classic', 'outdoor', 'warm', 'fur', 'the', 'a', 'amazon',
}


def norm_title(t):
    return re.sub(r'\s+', ' ', (t or '').strip())


def match_prefix(title, names):
    """按长度降序做前缀匹配，返回命中的规范名或 None。"""
    up = norm_title(title).upper()
    for n in sorted(names, key=len, reverse=True):
        if n and up.startswith(n.upper()):
            return n
    return None


def classify_brand(title, t1, t2):
    """返回 (tier, brand, note)。tier ∈ T1/T2/T3。"""
    hit = match_prefix(title, t1)
    if hit:
        return 'T1', hit, ''
    hit = match_prefix(title, t2)
    if hit:
        return 'T2', hit, ''
    head = norm_title(title).split()[0] if norm_title(title) else ''
    if head.lower().strip(',') in GENERIC_HEAD:
        # 裸标题：首词是通用词，说明标题未以品牌开头；不要把 "Womens" 当作品牌写进报告
        return 'T3', '(裸标题)', '裸标题（首词为通用词「%s」，非品牌）' % head
    return 'T3', head, ''


def rank_list(v):
    order = sorted(range(len(v)), key=lambda i: v[i])
    r, i = [0.0] * len(v), 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
            j += 1
        avg = (i + j) / 2 + 1
        for k in range(i, j + 1):
            r[order[k]] = avg
        i = j + 1
    return r


def spearman(pairs):
    pairs = [(a, b) for a, b in pairs if a is not None and b is not None]
    if len(pairs) < 4:
        return None
    rx = rank_list([p[0] for p in pairs])
    ry = rank_list([p[1] for p in pairs])
    mx, my = mean(rx), mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return (num / den) if den else None


def r2(v):
    return None if v is None else round(v, 2)


def med(vs):
    vs = [v for v in vs if v is not None]
    return median(vs) if vs else None


def read_price(rho):
    if rho is None:
        return '样本不足，不做判断'
    if rho >= 0.4:
        return '显著：越便宜排名越前（价格敏感）'
    if rho <= -0.4:
        return '显著：越贵排名越前（价格不是决定项）'
    return '不显著：价格与排名基本无关'


def read_reviews(rho):
    if rho is None:
        return '样本不足，不做判断'
    if rho <= -0.5:
        return '强：评论越多排名越前（评论壁垒）'
    if rho <= -0.25:
        return '中：评论越多排名越前，但强度不足以单靠堆评论'
    if rho >= 0.25:
        return '反向正相关（新品榜常态，不能当壁垒证据）'
    return '不显著：评论与排名基本无关'


def tier_stat(items):
    """给定一组已标注 tier 的榜单项，出分层统计。"""
    by = {'T1': [], 'T2': [], 'T3': []}
    for r in items:
        by[r['tier']].append(r)
    out = {}
    for t, rs in by.items():
        ps = [r['price'] for r in rs if r.get('price')]
        rv = [r['reviews'] for r in rs if r.get('reviews') is not None]
        out[t] = {
            'n': len(rs),
            'share_pct': round(len(rs) / len(items) * 100, 1) if items else None,
            'best_rank': min([r['rank'] for r in rs if r.get('rank')] or [0]) or None,
            'price_median': r2(med(ps)),
            'price_min': r2(min(ps)) if ps else None,
            'price_max': r2(max(ps)) if ps else None,
            'reviews_median': med(rv),
            'reviews_min': min(rv) if rv else None,
            'in_top10': sum(1 for r in rs if (r.get('rank') or 999) <= 10),
            'wide_hits': sum(1 for r in rs if r.get('wide_hit')),
        }
    return out


def analyze(rows, list_key, t1, t2, our_asins, top_n=None):
    rs = [r for r in rows if r.get('list') == list_key]
    rs.sort(key=lambda r: r.get('rank') or 10 ** 6)
    if top_n:
        rs = rs[:top_n]
    for r in rs:
        tier, brand, note = classify_brand(r.get('title'), t1, t2)
        r['tier'], r['brand'], r['brand_note'] = tier, brand, note
        r['wide_hit'] = bool(re.search(r'\bwide\b|wide toe|extra wide', r.get('title') or '', re.I))

    ps = [r['price'] for r in rs if r.get('price')]
    rv = [r['reviews'] for r in rs if r.get('reviews') is not None]
    tiers = tier_stat(rs)

    # T3 过半数分界：前 k 名里 T3 占 ≥50%
    majority_rank, seen, seen3 = None, 0, 0
    for r in rs:
        seen += 1
        if r['tier'] == 'T3':
            seen3 += 1
        if seen >= 3 and seen3 / seen >= 0.5:
            majority_rank = r['rank']
            break

    rho_price = spearman([(r['price'], r['rank']) for r in rs if r.get('price')])
    rho_rev = spearman([(r['reviews'], r['rank']) for r in rs])

    return {
        'list': list_key, 'list_zh': LIST_ZH.get(list_key, list_key), 'n': len(rs),
        'price_median': r2(med(ps)), 'price_mean': r2(mean(ps)) if ps else None,
        'price_min': r2(min(ps)) if ps else None, 'price_max': r2(max(ps)) if ps else None,
        'le50_pct': round(sum(1 for x in ps if x <= 50) / len(ps) * 100, 1) if ps else None,
        'le60_pct': round(sum(1 for x in ps if x <= 60) / len(ps) * 100, 1) if ps else None,
        'reviews_median': med(rv), 'reviews_min': min(rv) if rv else None,
        'reviews_max': max(rv) if rv else None,
        'rho_price_rank': r2(rho_price), 'rho_price_read': read_price(rho_price),
        'rho_reviews_rank': r2(rho_rev), 'rho_reviews_read': read_reviews(rho_rev),
        'tiers': tiers,
        't3_majority_rank': majority_rank,
        'wide_hits': sum(1 for r in rs if r['wide_hit']),
        't3_items': [{'rank': r['rank'], 'asin': r['asin'], 'brand': r['brand'],
                      'price': r2(r.get('price')), 'rating': r.get('rating'),
                      'reviews': r.get('reviews'), 'wide_hit': r['wide_hit'],
                      'brand_note': r['brand_note'],
                      'title': (r.get('title') or '')[:90]}
                     for r in rs if r['tier'] == 'T3'],
        't2_items': [{'rank': r['rank'], 'asin': r['asin'], 'brand': r['brand'],
                      'price': r2(r.get('price')), 'reviews': r.get('reviews')}
                     for r in rs if r['tier'] == 'T2'],
        'ours_in_list': [{'rank': r['rank'], 'asin': r['asin'], 'brand': r['brand'],
                          'tier': r['tier'], 'price': r2(r.get('price')),
                          'rating': r.get('rating'), 'reviews': r.get('reviews')}
                         for r in rs if r.get('asin') in our_asins],
    }


def judge_type(bs, nr):
    """类目结构类型判定（规则固化，见 SKILL 指令 35 第 5 节）。"""
    t3 = bs['tiers']['T3']
    t12_price = med([v for v in (bs['tiers']['T1']['price_median'],
                                 bs['tiers']['T2']['price_median']) if v is not None])
    best = t3['best_rank'] or 999
    share = t3['share_pct'] or 0
    if best > 10 and share <= 20:
        return '品牌壁垒型', ['T3 最好名次 %s（>10）且只占 %.1f%%（≤20%%），前 10 被 T1/T2 锁住'
                             % (best, share)]
    if best <= 10 and t12_price and t3['price_median'] and t3['price_median'] <= t12_price * 0.85:
        return '价格驱动型', ['T3 已进前 %s 且价格中位 $%.2f ≤ T1/T2 $%.2f × 0.85，靠低价切入'
                             % (best, t3['price_median'], t12_price)]
    if best <= 10:
        return '属性驱动型', ['T3 已进前 %s，但价格中位 $%s 与 T1/T2 $%s 无明显价差（未低于 85%%），'
                             '说明靠细分属性 / listing 质量而非低价'
                             % (best, t3['price_median'], t12_price)]
    return '混合型', ['T3 最好名次 %s、份额 %.1f%%，未形成单一决定因素' % (best, share)]


def print_block(d):
    print('\n=== %s（%d 项）===' % (d['list_zh'], d['n']))
    print('价格 中位 $%s 均值 $%s 区间 $%s~$%s ｜ ≤$50 %.1f%%  ≤$60 %.1f%%'
          % (d['price_median'], d['price_mean'], d['price_min'], d['price_max'],
             d['le50_pct'] or 0, d['le60_pct'] or 0))
    print('评论 中位 %s 区间 %s~%s' % (d['reviews_median'], d['reviews_min'], d['reviews_max']))
    print('ρ(价格,名次) %s → %s' % (p(d['rho_price_rank']), d['rho_price_read']))
    print('ρ(评论,名次) %s → %s' % (p(d['rho_reviews_rank']), d['rho_reviews_read']))
    for t in ('T1', 'T2', 'T3'):
        s = d['tiers'][t]
        print('  %s %2d 项 %5.1f%% ｜最好名次 %-4s ｜前10 %d ｜价格中位 $%-7s ｜评论中位 %-6s ｜宽楦 %d'
              % (t, s['n'], s['share_pct'] or 0, s['best_rank'], s['in_top10'],
                 s['price_median'], s['reviews_median'], s['wide_hits']))
    print('T3 过半数分界 #%s ｜ T3 评论最低 %s' % (d['t3_majority_rank'], d['tiers']['T3']['reviews_min']))
    if d['ours_in_list']:
        for o in d['ours_in_list']:
            print('  ★ 我方在榜：%s #%s [%s] $%s %.1f★ %s 评论'
                  % (o['asin'], o['rank'], o['tier'], o['price'], o['rating'] or 0, o['reviews']))
    else:
        print('  · 我方未进本榜前 %d' % d['n'])


def p(v):
    return 'NA' if v is None else '%+.2f' % v


def fmt(v):
    """ρ 的自然语言格式化（与 p 等价，保留旧调用名）。"""
    return p(v)


# ---------------- HTML 渲染 ----------------
def money(v):
    return '—' if v is None else '$%.2f' % v


def pct(v):
    return '—' if v is None else '%.1f%%' % v


def pick_version(out_dir, code):
    """优先用同目录 naming.py 取号；失败退回 V001（不阻断出报告）。

    naming.next_version 返回 int（1/2/…），必须格式化成 V001 —— 直接拿它拼文件名会
    生成 `{Code}_1_35_…` 这类缺 V 段的名字，违反四要素硬规则。
    """
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import naming
        v = naming.next_version(out_dir, code, 35, 'html', content_like=('白牌定位判断',))
        if isinstance(v, int):
            return 'V%03d' % v
        v = str(v).strip()
        return v if v.upper().startswith('V') else 'V%03d' % int(v)
    except Exception:
        return 'V001'


def build_ctx(out, meta):
    bs, nr = out['best_sellers'], out['new_releases']
    t = {'bs': bs['tiers'], 'nr': nr['tiers']}
    t12_bs = t['bs']['T1']['n'] + t['bs']['T2']['n']
    t12_share = round(t12_bs / bs['n'] * 100, 1) if bs['n'] else None
    t12_price = med([v for v in (t['bs']['T1']['price_median'], t['bs']['T2']['price_median']) if v is not None])
    ours = bs.get('ours_in_list', []) + nr.get('ours_in_list', [])
    our_price = meta.get('price')
    if our_price is None and ours:
        our_price = ours[0].get('price')
    our_rev = ours[0].get('reviews') if ours else None

    def tier_rows(d, lk):
        r = []
        for k in ('T1', 'T2', 'T3'):
            s = d[k]
            r.append('<tr><td><span class="badge %s">%s</span></td><td class="num">%d</td>'
                     '<td class="num">%s</td><td class="num">%s</td><td class="num">%d</td>'
                     '<td class="num">%s</td><td class="num">%s</td><td class="num">%d</td></tr>'
                     % (k.lower(), k, s['n'], pct(s['share_pct']),
                        '—' if s['best_rank'] is None else '#%s' % s['best_rank'], s['in_top10'],
                        money(s['price_median']),
                        '—' if s['reviews_median'] is None else int(s['reviews_median']), s['wide_hits']))
        return '\n'.join(r)

    t2_rows = []
    for lk, zh in (('best_sellers', '热卖榜'), ('new_releases', '新品榜')):
        for it in (bs if lk == 'best_sellers' else nr).get('t2_items', []):
            t2_rows.append('<tr><td class="num">%s</td><td class="num">#%s</td><td>%s</td>'
                           '<td><code>%s</code></td><td class="num">%s</td><td class="num">%s</td></tr>'
                           % (zh, it['rank'], it['brand'], it['asin'], money(it['price']),
                              '—' if it['reviews'] is None else it['reviews']))
    t3_rows = []
    for lk, zh in (('best_sellers', '热卖榜'), ('new_releases', '新品榜')):
        for it in (bs if lk == 'best_sellers' else nr).get('t3_items', []):
            t3_rows.append('<tr><td class="num">%s</td><td class="num">#%s</td><td>%s</td>'
                           '<td><code>%s</code></td><td class="num">%s</td><td class="num">%s</td>'
                           '<td class="num">%s</td><td style="font-size:11.5px;color:#667085">%s</td></tr>'
                           % (zh, it['rank'], it['brand'], it['asin'], money(it['price']),
                              '—' if it['reviews'] is None else it['reviews'],
                              '✓' if it['wide_hit'] else '', it['title']))

    if ours:
        rows = []
        for o in ours:
            zh = '热卖榜' if o in bs.get('ours_in_list', []) else '新品榜'
            rows.append('<tr><td><code>%s</code></td><td>%s</td><td class="num">#%s</td>'
                        '<td><span class="badge %s">%s</span></td><td class="num">%s</td>'
                        '<td class="num">%s★</td><td class="num">%s</td></tr>'
                        % (o['asin'], zh, o['rank'], o['tier'].lower(), o['tier'],
                           money(o['price']), o.get('rating') or '—', o['reviews']))
        ours_block = ('<table><tr><th>ASIN</th><th>榜</th><th class="num">名次</th><th>分档</th>'
                      '<th class="num">价格</th><th class="num">评分</th><th class="num">评论</th></tr>%s</table>'
                      % '\n'.join(rows))
        ours_rank = '#%s' % min(o['rank'] for o in ours)
        ours_note = '%s ｜ %s ｜ %s 评论' % (
            '热卖榜' if ours[0] in bs.get('ours_in_list', []) else '新品榜',
            money(ours[0]['price']), ours[0]['reviews'])
        ours_cls = 'good'
    else:
        ours_block = ('<p class="risk">我方 16 个变体在两榜前 %d / %d 项内均未命中。'
                      '这只说明「未进前 N」，不等于没有竞争力——榜单是切片，不是类目全量。</p>'
                      % (bs['n'], nr['n']))
        ours_rank, ours_note, ours_cls = '未进前 N', '两榜均未命中', 'warn'

    gap = []
    if our_price is not None:
        for label, v, note in (
                ('我方售价', our_price, '当前在售价'),
                ('T1 中位', t['bs']['T1']['price_median'], '公众品牌溢价水平'),
                ('T2 中位', t['bs']['T2']['price_median'], '跨境头部的守位价格'),
                ('T3 中位', t['bs']['T3']['price_median'], '白牌的价格带'),
                ('全体中位', bs['price_median'], '类目整体锚'),
        ):
            if v is None:
                continue
            if v == our_price:
                desc = note
            elif our_price > v:
                desc = '我方高于该档 %.1f%%' % ((our_price - v) / v * 100)
            else:
                desc = '我方低于该档 %.1f%%' % ((v - our_price) / v * 100)
            gap.append('<tr><td>%s</td><td class="num">%s</td><td>%s</td></tr>' % (label, money(v), desc))
    if our_rev is not None:
        mn = t['bs']['T3']['reviews_min']
        md = t['bs']['T2']['reviews_median']
        if mn:
            gap.append('<tr><td>我方评论</td><td class="num">%s</td><td>距白牌进榜门槛 %s 条差 <b>%s</b> 条</td></tr>'
                       % (our_rev, mn, max(0, mn - our_rev)))
        if md:
            gap.append('<tr><td>T2 评论中位</td><td class="num">%s</td><td>距 T2 档位差 <b>%s</b> 条（%s 倍）</td></tr>'
                       % (int(md), max(0, int(md - our_rev)), round(md / our_rev, 1) if our_rev else '—'))

    best = t['bs']['T3']['best_rank'] or 999
    concl = [
        '白牌在热卖榜的天花板是 <b>#%s</b>，份额 <b>%s</b>（%d/%d 项）——前 10 被 T1+T2 锁住，白牌只能吃长尾。'
        % (t['bs']['T3']['best_rank'], pct(t['bs']['T3']['share_pct']), t['bs']['T3']['n'], bs['n'])
        if best > 10 else
        '白牌已经能进热卖榜前 <b>%s</b>，份额 <b>%s</b>——这个类目对白牌不封闭。'
        % (t['bs']['T3']['best_rank'], pct(t['bs']['T3']['share_pct'])),
        '真正占位的是 <b>T2 跨境头部</b>：热卖榜 %d 项（%s），最好 #%s，价格中位 <b>%s</b>、评论中位 <b>%s</b>——这就是白牌做起来之后的形态。'
        % (t['bs']['T2']['n'], pct(t['bs']['T2']['share_pct']), t['bs']['T2']['best_rank'],
           money(t['bs']['T2']['price_median']),
           '—' if t['bs']['T2']['reviews_median'] is None else int(t['bs']['T2']['reviews_median'])),
        '决定排名的是<b>评论</b>不是价格：ρ(评论,名次) = %s（%s），ρ(价格,名次) = %s（%s）。'
        % (fmt(bs['rho_reviews_rank']), bs['rho_reviews_read'],
           fmt(bs['rho_price_rank']), bs['rho_price_read']),
        '新品榜是白牌唯一能进前 10 的入口（白牌最好 <b>#%s</b>、占 %s），且新品榜白牌宽楦命中 %d 项 vs 热卖榜 %d 项——差异化属性在新品期有效。'
        % (nr['tiers']['T3']['best_rank'], pct(nr['tiers']['T3']['share_pct']),
           nr['tiers']['T3']['wide_hits'], t['bs']['T3']['wide_hits']),
        '我方：%s。' % ('仅 %s 在%s #%s，其余未进前 N' % (ours[0]['asin'], '热卖榜' if ours[0] in bs.get('ours_in_list', []) else '新品榜', ours[0]['rank']) if ours else '两榜均未命中'),
    ]
    concl_html = '\n'.join('<p>%s</p>' % c for c in concl)

    type_reasons = '\n'.join('<li>%s</li>' % r for r in out['type_reasons'])
    if out['type'] == '品牌壁垒型':
        advice = ('<ul><li><b>指令 31</b>：A 层不要用大词正面抢前 10，优先补宽楦长尾与新词，预算留给能进新品榜前 10 的入口。</li>'
                  '<li><b>指令 32</b>：泛词族优先属性族（宽楦 / 保暖），不要用品类本体大词族。</li>'
                  '<li><b>根因</b>：白牌缺的不是出价而是评论量级，广告只解决曝光、解决不了评论门槛。</li></ul>')
    elif out['type'] == '价格驱动型':
        advice = ('<ul><li><b>指令 31</b>：可以正面抢大词，但要先确认售价在 T3 价格带内、毛利扛得住。</li>'
                  '<li><b>指令 33</b>：价格是第一变量，调价前先跑保本 ACoS。</li>'
                  '<li><b>注意</b>：靠价格切入的类目，白牌之间会互相压价，注意别把自己压到亏损区。</li></ul>')
    elif out['type'] == '属性驱动型':
        advice = ('<ul><li><b>指令 31</b>：可以正面抢大词，属性词（宽楦等）优先级高于品类本体。</li>'
                  '<li><b>指令 32</b>：泛词族按属性族组织，词根组合优先「属性 × 品类」。</li>'
                  '<li><b>根因</b>：白牌靠差异化站住，护城河是属性不是价格，不要用降价换排名。</li></ul>')
    else:
        advice = ('<ul><li><b>指令 31 / 32</b>：没有单一决定因素，先按数据分层试探，不要一次性押注。</li>'
                  '<li><b>建议</b>：先跑指令 32 找出高转化词根族，再决定 A 层往哪个方向扩。</li></ul>')

    todos = [
        '是否要把当期新发现的跨境头部品牌补进 T2 清单（影响下一期分档口径）',
        '是否要用最近快照重跑一次，确认结构判定是否稳定',
        '是否要我方补评论（Vine / 站内促销）——这是品牌壁垒型的唯一破局点',
    ]
    todos_html = '\n'.join('<li>%s</li>' % x for x in todos)

    # ---- 08 盈利预估 ----
    price = meta.get('price')
    gp = meta.get('gross_profit')
    landed, fba = meta.get('landed'), meta.get('fba')
    crate = meta.get('commission_rate') if meta.get('commission_rate') is not None else 0.15
    cvr = meta.get('cvr') or 0.05
    cpc_now = meta.get('cpc')
    profit_missing = ''
    unit_rows, scen_head, scen_rows, price_rows = [], '', '', []
    gp_s, gpr_s, be_acos_s, be_cpc_s = '—', '—', '—', '—'
    kpi_gp_cls, kpi_be_cls, now_unit, now_note, profit_note = 'warn', 'warn', '—', '待填 CPC', ''

    if gp is None and price and landed is not None and fba is not None:
        gp = price - price * crate - landed - fba
    if gp is not None and price:
        gpr = gp / price
        be_acos = gpr
        be_cpc = max(0.0, gp * cvr)
        gp_s, gpr_s = money(gp), pct(gpr * 100)
        be_acos_s, be_cpc_s = pct(be_acos * 100), money(be_cpc)
        kpi_gp_cls = 'good' if gp > 0 else 'bad'
        kpi_be_cls = 'good' if be_acos > 0 else 'bad'

        if landed is not None and fba is not None:
            unit_rows = [
                ('售价', money(price), '当前在售价'),
                ('平台佣金（%.0f%%）' % (crate * 100), money(price * crate), '按类目佣金率'),
                ('到岸成本', money(landed), '采购 + 头程'),
                ('FBA 配送费', money(fba), '按尺寸分段'),
                ('单件毛利', money(gp), '售价 − 佣金 − 到岸 − FBA'),
                ('毛利率 ＝ 保本 ACoS', pct(gpr * 100), '广告花费占销售额超过此比例即亏'),
                ('保本 CPC（CVR %.0f%%）' % (cvr * 100), money(be_cpc), '单件毛利 × CVR'),
            ]
        else:
            unit_rows = [
                ('售价', money(price), '当前在售价'),
                ('单件毛利（给定）', money(gp), '由 --gross-profit 直接给，未拆成本明细'),
                ('毛利率 ＝ 保本 ACoS', pct(gpr * 100), ''),
                ('保本 CPC（CVR %.0f%%）' % (cvr * 100), money(be_cpc), '单件毛利 × CVR'),
            ]
        unit_html = '\n'.join('<tr><td>%s</td><td class="num">%s</td><td>%s</td></tr>' % r for r in unit_rows)

        cpcs = sorted({round(x, 2) for x in ([0.80, 1.02, 1.30, 1.60] + ([cpc_now] if cpc_now else []))})
        cvrs = [0.03, 0.05, 0.08, 0.10]
        scen_head = ''.join('<th class="num">%.0f%%</th>' % (c * 100) for c in cvrs)
        rows = []
        for c in cpcs:
            cells = []
            for v in cvrs:
                acos = c / (v * price) if price else None
                unit = gp - c / v
                cls = 'ok' if unit >= 0 else 'risk'
                cells.append('<td class="num %s">%s ｜ %+.2f</td>' % (cls, pct((acos or 0) * 100), unit))
            mark = '（实测）' if cpc_now and abs(c - cpc_now) < 1e-9 else ''
            rows.append('<tr><td class="num">$%.2f%s</td>%s</tr>' % (c, mark, ''.join(cells)))
        scen_rows = '\n'.join(rows)

        if cpc_now:
            unit_now = gp - cpc_now / cvr
            now_unit = '%+.2f' % unit_now
            now_note = 'CPC $%.2f · CVR %.0f%%' % (cpc_now, cvr * 100)
            kpi_be_cls = 'good' if unit_now >= 0 else 'bad'
            profit_note = ('<p>当前实测 CPC <b>%s</b> 高于保本 CPC <b>%s</b>（CVR %.0f%%）——'
                           '广告单本身是亏的，靠自然单摊平；要打平要么把 CPC 压到 %s 以下，'
                           '要么把 CVR 提到 %.1f%% 以上。</p>'
                           % (money(cpc_now), money(be_cpc), cvr * 100, money(be_cpc),
                              (cpc_now / gp * 100) if gp else 0))
        else:
            profit_note = '<p>未提供实测 CPC，只能给保本线；把当前 CPC 传进来（--cpc）可以算出单均盈亏。</p>'

        if landed is not None and fba is not None:
            scen = [('当前价', price)]
            if t['bs']['T2']['price_median']:
                scen.append(('跟到 T2 中位', t['bs']['T2']['price_median']))
            if t['bs']['T3']['price_median']:
                scen.append(('跟到 T3 中位', t['bs']['T3']['price_median']))
            for name, p2 in scen:
                g2 = p2 - p2 * crate - landed - fba
                r2v = g2 / p2 if p2 else 0
                if g2 <= 0:
                    verdict = '亏本，不可跟'
                elif r2v < 0.10:
                    verdict = '毛利仅 %.1f%%，广告空间几乎为零，不建议跟' % (r2v * 100)
                elif r2v < 0.18:
                    verdict = '毛利偏薄（%.1f%%），只能低广告占比运营' % (r2v * 100)
                else:
                    verdict = '可跟，保本 ACoS %s' % pct(r2v * 100)
                cls = 'risk' if (g2 <= 0 or r2v < 0.10) else 'ok'
                price_rows.append('<tr><td>%s</td><td class="num">%s</td><td class="num %s">%s</td>'
                                  '<td class="num">%s</td><td class="num">%s</td><td class="num">%s</td>'
                                  '<td class="%s">%s</td></tr>'
                                  % (name, money(p2), cls, money(g2), pct(r2v * 100),
                                     pct(r2v * 100), money(max(0.0, g2 * cvr)), cls, verdict))
        else:
            price_rows.append('<tr><td colspan="7">缺到岸/FBA 明细，无法做价格跟随推演</td></tr>')
    else:
        profit_missing = ('<p class="risk">未提供成本口径（<code>--landed</code> + <code>--fba</code>，'
                          '或 <code>--gross-profit</code>），本节不做预估——<b>不编数字</b>。'
                          '成本从 <code>&lt;Code&gt;_00_产品固定信息.md</code>「成本与价格口径」取。</p>')
        unit_html = '<tr><td colspan="3">—</td></tr>'
        scen_rows = '<tr><td colspan="5">—</td></tr>'
        price_rows.append('<tr><td colspan="7">—</td></tr>')

    # ---- 10 定价合理性范围（W21 ① 扩展；只给锚点与可复算边界，不给确定价格结论）----
    ps_price = meta.get('price')
    ps_landed, ps_fba = meta.get('landed'), meta.get('fba')
    ps_cost = ps_landed + ps_fba if (ps_landed is not None and ps_fba is not None) else None
    ps_floor = None
    if ps_cost is not None and crate < 0.90:
        ps_floor = ps_cost / (1.0 - crate - 0.10)   # 毛利率 10% 所需最低售价
    ps_bs_med, ps_nr_med = bs['price_median'], nr['price_median']
    ps_t1m = t['bs']['T1']['price_median']
    ps_t2m = t['bs']['T2']['price_median']
    ps_t3m = t['bs']['T3']['price_median']
    ps_range = '%s ~ %s' % (money(bs['price_min']), money(bs['price_max']))

    def ps_delta(v):
        if ps_price is None or v is None:
            return '—'
        d = ps_price - v
        if abs(d) < 0.005:
            return '持平'
        return '我方高 %s' % money(abs(d)) if d > 0 else '我方低 %s' % money(abs(d))

    ps_anchors = [
        ('热卖榜价格中位', ps_bs_med, '③ 两榜结构总览'),
        ('新品榜价格中位', ps_nr_med, '③ 两榜结构总览'),
        ('T1 公众品牌价格中位', ps_t1m, '④ 品牌三层分布'),
        ('T2 跨境头部价格中位', ps_t2m, '④ 品牌三层分布（白牌天花板样本）'),
        ('T3 白牌价格中位', ps_t3m, '④ 品牌三层分布'),
        ('热卖榜最低价', bs['price_min'], '③ 两榜结构总览'),
        ('热卖榜最高价', bs['price_max'], '③ 两榜结构总览'),
    ]
    if ps_floor is not None:
        ps_anchors.append(('成本允许的低价线（毛利率 10%）', ps_floor, '⑧ 单位经济反推'))
    ps_rows_html = '\n'.join(
        '<tr><td>%s</td><td class="num">%s</td><td>%s</td><td>%s</td></tr>'
        % (n, money(v), src, ps_delta(v)) for n, v, src in ps_anchors)

    if ps_price is None:
        ps_pos = '未给我方售价'
    elif ps_t2m and ps_price > ps_t2m:
        ps_pos = '高于 T2 中位（做起来的中国品牌档）'
    elif ps_t3m and ps_price < ps_t3m:
        ps_pos = '低于 T3 中位（白牌档）'
    elif ps_t3m and ps_t2m:
        ps_pos = '落在 T3 与 T2 中位之间'
    else:
        ps_pos = '缺榜单价格中位，不给位置判断'

    if ps_price is None:
        ps_concl = ('<p class="risk">未给我方售价（<code>--price</code>），'
                    '本节只能看榜单锚点，不能判断我方价格是否合理。</p>')
    else:
        ps_bits = ['我方现在卖 <b>%s</b>，热卖榜价格中位是 <b>%s</b>、白牌中位 <b>%s</b>、'
                   '做起来的中国品牌中位 <b>%s</b>；我方位置：%s。'
                   % (money(ps_price), money(ps_bs_med), money(ps_t3m), money(ps_t2m), ps_pos)]
        if ps_floor is not None:
            ps_bits.append('按现在的成本，价格低于 <b>%s</b> 就没有广告空间（毛利率跌破 10%%）；'
                           '这是可复算的下边界，不是建议售价。' % money(ps_floor))
        else:
            ps_bits.append('没给到岸成本与 FBA（<code>--landed</code> / <code>--fba</code>），'
                           '算不出成本下边界，这一节不能下结论。')
        ps_bits.append('往上有没有支撑，要看第 ④ 节品牌分布与第 ⑥ 节我方定位（评论与坑位）。')
        ps_bits.append('<b>判断依据还没有定型</b>，所以本节只给范围和依据，不回答「应该定多少钱」。')
        ps_concl = '<p>' + ''.join(ps_bits) + '</p>'

    ps_missing = ''
    if ps_bs_med is None and ps_nr_med is None:
        ps_missing = '<p class="risk">两榜快照都没有价格数据，本节不可用。</p>'

    return {
        'CODE': meta['code'], 'VERSION': meta['version'], 'GENERATED': meta['generated'],
        'LABEL': meta['label'], 'NODE': meta['node'],
        'N_BS': str(bs['n']), 'N_NR': str(nr['n']),
        'SNAPSHOT': meta['snapshot'], 'FETCHED': meta['fetched'], 'SNAPSHOT_DIR': meta['snapshot_dir'],
        'URL_BS': meta['url_bs'], 'URL_NR': meta['url_nr'],
        'T1_COUNT': str(meta['t1_count']), 'T2_COUNT': str(meta['t2_count']),
        'HIT_T1': str(t['bs']['T1']['n'] + t['nr']['T1']['n']),
        'HIT_T2': str(t['bs']['T2']['n'] + t['nr']['T2']['n']),
        'KPI_BEST_CLS': 'good' if best <= 10 else 'bad',
        'T3_BS_BEST': '—' if t['bs']['T3']['best_rank'] is None else '#%s' % t['bs']['T3']['best_rank'],
        'T3_BS_SHARE': pct(t['bs']['T3']['share_pct']), 'T3_BS_N': str(t['bs']['T3']['n']),
        'T3_NR_BEST': '—' if t['nr']['T3']['best_rank'] is None else '#%s' % t['nr']['T3']['best_rank'],
        'KPI_OURS_CLS': ours_cls, 'OURS_RANK': ours_rank, 'OURS_NOTE': ours_note,
        'CONCLUSION': concl_html,
        'BS_PRICE_MED': money(bs['price_median']), 'BS_PRICE_MEAN': money(bs['price_mean']),
        'NR_PRICE_MED': money(nr['price_median']), 'NR_PRICE_MEAN': money(nr['price_mean']),
        'BS_PRICE_RANGE': '%s ~ %s' % (money(bs['price_min']), money(bs['price_max'])),
        'NR_PRICE_RANGE': '%s ~ %s' % (money(nr['price_min']), money(nr['price_max'])),
        'BS_LE50': pct(bs['le50_pct']), 'NR_LE50': pct(nr['le50_pct']),
        'BS_LE60': pct(bs['le60_pct']), 'NR_LE60': pct(nr['le60_pct']),
        'BS_REV_MED': '—' if bs['reviews_median'] is None else str(int(bs['reviews_median'])),
        'NR_REV_MED': '—' if nr['reviews_median'] is None else str(int(nr['reviews_median'])),
        'BS_REV_RANGE': '%s ~ %s' % (bs['reviews_min'], bs['reviews_max']),
        'NR_REV_RANGE': '%s ~ %s' % (nr['reviews_min'], nr['reviews_max']),
        'BS_RHO_PRICE': fmt(bs['rho_price_rank']), 'NR_RHO_PRICE': fmt(nr['rho_price_rank']),
        'BS_RHO_REV': fmt(bs['rho_reviews_rank']), 'NR_RHO_REV': fmt(nr['rho_reviews_rank']),
        'BS_RHO_PRICE_READ': bs['rho_price_read'], 'NR_RHO_PRICE_READ': nr['rho_price_read'],
        'BS_RHO_REV_READ': bs['rho_reviews_read'], 'NR_RHO_REV_READ': nr['rho_reviews_read'],
        'BS_WIDE': str(bs['wide_hits']), 'NR_WIDE': str(nr['wide_hits']),
        'TIER_ROWS_BS': tier_rows(t['bs'], 'bs'), 'TIER_ROWS_NR': tier_rows(t['nr'], 'nr'),
        'T2_ROWS': '\n'.join(t2_rows), 'T3_ROWS': '\n'.join(t3_rows),
        'T12_SHARE': pct(t12_share),
        'T1_PRICE_MED': money(t['bs']['T1']['price_median']),
        'T2_PRICE_MED': money(t['bs']['T2']['price_median']),
        'T3_BS_TOP10': str(t['bs']['T3']['in_top10']),
        'T12_PRICE_MED': money(t12_price),
        'T3_BS_PRICE_MED': money(t['bs']['T3']['price_median']),
        'T3_BS_REV_MIN': '—' if t['bs']['T3']['reviews_min'] is None else str(t['bs']['T3']['reviews_min']),
        'T3_BS_REV_MED': '—' if t['bs']['T3']['reviews_median'] is None else str(int(t['bs']['T3']['reviews_median'])),
        'T2_BS_REV_MED': '—' if t['bs']['T2']['reviews_median'] is None else str(int(t['bs']['T2']['reviews_median'])),
        'T3_BS_WIDE': str(t['bs']['T3']['wide_hits']),
        'T2_BS_WIDE': str(t['bs']['T2']['wide_hits']),
        'T3_MAJORITY': '—' if bs['t3_majority_rank'] is None else '#%s' % bs['t3_majority_rank'],
        'OURS_BLOCK': ours_block, 'OURS_GAP_ROWS': '\n'.join(gap) or '<tr><td colspan="3">未提供我方售价与评论，无法对照</td></tr>',
        'TYPE': out['type'], 'TYPE_REASONS': type_reasons, 'ADVICE': advice, 'TODOS': todos_html,
        'PROFIT_MISSING': profit_missing, 'UNIT_ROWS': unit_html, 'SCEN_HEAD': scen_head,
        'SCEN_ROWS': scen_rows, 'PRICE_ROWS': '\n'.join(price_rows), 'PROFIT_NOTE': profit_note,
        'KPI_GP_CLS': kpi_gp_cls, 'KPI_BE_CLS': kpi_be_cls,
        'GP': gp_s, 'GP_RATE': gpr_s, 'BE_ACOS': be_acos_s, 'BE_CPC5': be_cpc_s,
        'NOW_UNIT': now_unit, 'NOW_NOTE': now_note,
        'PS_MISSING': ps_missing, 'PS_ROWS': ps_rows_html,
        'PS_OUR_PRICE': money(ps_price), 'PS_BS_RANGE': ps_range,
        'PS_FLOOR': money(ps_floor), 'PS_POSITION': ps_pos,
        'PS_CONCL': ps_concl,
    }


def render_html(out, meta, out_html):
    tpl_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'tpl', 'white_label_position.html')
    tpl = io.open(tpl_path, encoding='utf-8').read()
    ctx = build_ctx(out, meta)
    html = tpl
    for k, v in ctx.items():
        html = html.replace('{{%s}}' % k, str(v))
    left = re.findall(r'\{\{[A-Z0-9_]+\}\}', html)
    if left:
        raise SystemExit('模板占位符未替换：%s' % sorted(set(left)))
    io.open(out_html, 'w', encoding='utf-8').write(html)
    return out_html


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--raw', default='')
    ap.add_argument('--dir', default='')
    ap.add_argument('--ours', default='')
    ap.add_argument('--t1', default='', help='覆盖 T1 清单（逗号分隔）')
    ap.add_argument('--t2', default='', help='追加/覆盖 T2 清单（逗号分隔，追加在原清单前优先匹配）')
    ap.add_argument('--own-brand', default='')
    ap.add_argument('--top-n', type=int, default=0)
    ap.add_argument('--out-json', default='')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--html', action='store_true', help='生成十节 HTML 报告（含第 10 节定价合理性范围）')
    ap.add_argument('--code', default='', help='产品代码，如 {Code}')
    ap.add_argument('--version', default='', help='版本号 V<NNN>；缺省时用 naming.py 自动取号')
    ap.add_argument('--out-dir', default='', help='HTML 落盘目录（默认 06_SKILL分析报告/6-5-1_广告直操运营）')
    ap.add_argument('--price', type=float, default=None, help='我方当前售价（价格带对照用）')
    ap.add_argument('--landed', type=float, default=None, help='到岸成本（采购+头程）')
    ap.add_argument('--fba', type=float, default=None, help='FBA 配送费')
    ap.add_argument('--commission-rate', type=float, default=0.15, help='平台佣金率，默认 0.15')
    ap.add_argument('--gross-profit', type=float, default=None, help='直接给每单毛利，覆盖成本计算')
    ap.add_argument('--cvr', type=float, default=0.05, help='基准 CVR，默认 0.05')
    ap.add_argument('--cpc', type=float, default=None, help='当前实测 CPC，用于「当前单均」KPI')
    ap.add_argument('--label', default='', help='类目名，缺省从快照目录名解析')
    ap.add_argument('--node', default='', help='类目节点 ID，缺省从快照目录名解析')
    a = ap.parse_args()

    raw = a.raw or (os.path.join(a.dir, 'zg_raw.json') if a.dir else '')
    if not raw or not os.path.isfile(raw):
        raise SystemExit('找不到 zg_raw.json：先跑 zg_rank_snapshot.py，或用 --raw/--dir 指定')
    rows = json.load(io.open(raw, encoding='utf-8'))
    if not rows:
        raise SystemExit('zg_raw.json 为空')

    t1 = [x.strip() for x in a.t1.split(',') if x.strip()] or KNOWN_T1
    t2 = [x.strip() for x in a.t2.split(',') if x.strip()] + list(KNOWN_T2) \
        if a.t2.strip() else list(KNOWN_T2)
    ours = {x.strip() for x in a.ours.split(',') if x.strip()}

    bs = analyze(rows, 'best_sellers', t1, t2, ours, a.top_n or None)
    nr = analyze(rows, 'new_releases', t1, t2, ours, a.top_n or None)
    typ, reasons = judge_type(bs, nr)

    # 覆盖率自检：T1+T2 一个都没有 → 清单不匹配，结论不可信
    warn = []
    if bs['tiers']['T1']['n'] + bs['tiers']['T2']['n'] == 0:
        warn.append('热卖榜 T1+T2 = 0，品牌清单与本类目不匹配，本报告结论不可用')
    if bs['tiers']['T3']['n'] == bs['n']:
        warn.append('热卖榜全部落入 T3，说明清单未命中，检查是否传错类目或清单过旧')

    out = {
        'source': {'raw': os.path.abspath(raw), 'rows': len(rows),
                   't1_count': len(t1), 't2_count': len(t2),
                   'rule': 'T1 公众品牌 / T2 跨境头部 / T3 白牌；出现次数与评论规模只做校验不参与分档'},
        'warnings': warn,
        'type': typ, 'type_reasons': reasons,
        'own_brand': a.own_brand or None,
        'best_sellers': bs, 'new_releases': nr,
    }

    print_block(bs)
    print_block(nr)
    print('\n--- 结构类型 ---')
    print(typ)
    for x in reasons:
        print('  · ' + x)
    warn and print('\n⚠ ' + '\n⚠ '.join(warn))

    if a.out_json and not a.dry_run:
        io.open(a.out_json, 'w', encoding='utf-8').write(json.dumps(out, ensure_ascii=False, indent=1))
        print('\n已写入 %s' % os.path.abspath(a.out_json))

    # ---------- HTML 报告 ----------
    if a.html:
        if not a.code:
            raise SystemExit('--html 必须同时给 --code（产品代码）')
        import datetime
        snap_dir = os.path.abspath(os.path.dirname(raw))
        snap_label = os.path.basename(snap_dir)
        parent = os.path.basename(os.path.dirname(snap_dir))   # "Mens Snow Boots_5658904011"
        label, node = a.label, a.node
        if not node:
            m = re.search(r'_(\d{6,})$', parent)
            node = m.group(1) if m else ''
        if not label:
            label = re.sub(r'_\d{6,}$', '', parent) if parent else ''
        out_dir = a.out_dir
        if not out_dir:
            # 从快照目录往上找 09_广告日志，再落到 06_SKILL分析报告/6-5-1_广告直操运营
            probe = snap_dir
            for _ in range(12):
                if os.path.basename(probe) == '09_广告日志':
                    out_dir = os.path.join(os.path.dirname(probe),
                                           '06_SKILL分析报告', '6-5-1_广告直操运营')
                    break
                probe = os.path.dirname(probe)
            out_dir = out_dir or os.getcwd()
        os.makedirs(out_dir, exist_ok=True)
        ver = a.version or pick_version(out_dir, a.code)
        now_bj = datetime.datetime.utcnow() + datetime.timedelta(hours=8)
        mt = datetime.datetime.fromtimestamp(os.path.getmtime(raw))
        meta = {
            'code': a.code, 'version': ver,
            'generated': now_bj.strftime('%Y-%m-%d %H:%M'),
            'label': label or node, 'node': node or '—',
            'snapshot': snap_label,
            'fetched': mt.strftime('%Y-%m-%d %H:%M'),
            'snapshot_dir': snap_dir,
            'url_bs': NODE_URLS['best_sellers'].format(node=node),
            'url_nr': NODE_URLS['new_releases'].format(node=node),
            't1_count': len(t1), 't2_count': len(t2),
            'price': a.price,
            'landed': a.landed, 'fba': a.fba, 'commission_rate': a.commission_rate,
            'gross_profit': a.gross_profit, 'cvr': a.cvr, 'cpc': a.cpc,
        }
        fn = '%s_%s_35_白牌定位判断_%s.html' % (a.code, ver, now_bj.strftime('%Y%m%d_%H%M%S'))
        fp = os.path.join(out_dir, fn)
        render_html(out, meta, fp)
        print('\nHTML 报告已生成：%s' % fp)
        print('页头：%s ｜ 指令 35 · 白牌定位判断 ｜ 版本 %s ｜ 生成 %s（GMT+8）'
              % (a.code, ver, meta['generated']))


if __name__ == '__main__':
    main()
