# -*- coding: utf-8 -*-
"""对标整条链接流量词分析引擎（指令 36）。

输入 = 西柚 MCP ``get_parent_asin_keywords`` 的落盘 JSON（父体自动识别、固定近 7 天）
     + 我方关键词清单（领星 ``ad_campaign_keyword_report`` 落盘 JSON / CSV / 纯文本）
输出 = HTML 分析报告 + CSV 流量词明细（+ 可选 JSON）。纯标准库。

为什么需要它：
  对标的词盘一次几百到几千词，人工看不过来；而「我方到底覆盖了多少」如果用集合包含
  判定（``winter boots`` 视为覆盖 ``wide toe box winter boots``），覆盖率会被算虚高。
  本脚本用**连续 token 短语**判定覆盖，并强制走「品牌 → 否词 → 禁止项」三层过滤，
  保证「可争取缺口」是可以直接下单的词，而不是一堆抢不了或不该抢的词。

覆盖状态（唯一口径）：
  EXACT  已投同形      词完全一致
  PHRASE 近形已投      我方有只差 1 个修饰词以内的连续短语（词组匹配能吃到）
  NARROW 仅长尾变体    我方只有更长的版本，对标这个词本身没投
  WEAK   仅泛词覆盖    只被 2~3 词泛词顺带覆盖（如 winter boots），相当于没投
  NONE   未投          无任何对应

用法：
    py competitor_traffic_words.py --dbx dbx.json --ours kw.json --code {Code} \\
        --target B0MASK0011 --variations var.json --html --csv
    py competitor_traffic_words.py --dbx dbx.json --ours kw.csv --code {Code} \\
        --target B0MASK0011 --insight insight.json --dry-run
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path

sys.stdout.reconfigure(encoding='utf-8')

HERE = Path(__file__).resolve().parent
TPL = HERE / 'tpl' / 'competitor_traffic_words.html'

# ---------------------------------------------------------------- 清单（可覆盖）
# 品牌词：原则上不可抢（我方不是这些品牌，硬投只烧钱）
KNOWN_BRANDS = [
    'sorel', 'sorrell', 'columbia', 'timberland', 'll bean', 'll.bean', 'bean boots',
    'hey dude', 'nortiv', 'nortiv 8', 'hobibear', 'merrell', 'north face', 'northface',
    'skechers', 'ariat', 'refrigiwear', 'kamik', 'salomon', 'xero', 'orthofeet',
    'vans', 'sk8-hi', 'adidas', 'nike', 'bogs', 'muck', 'danner', 'red wing',
    'wolverine', 'carhartt', 'under armour', 'cloudrock', 'thermafits', 'fairbanks',
    'bugaboot', 'boondock', 'omni-heat', 'coldpack', 'hoka', 'keen', 'rocky',
    'kodiak', 'lacrosse', 'propet', 'dunham', 'free soldier', 'vostey', 'mountrek',
    'itasca', 'dr martens', 'doc martens', 'ecco', 'clarks', 'ugg', 'teva', 'chaco',
    'new balance', 'asics', 'puma', 'reebok', 'crocs', 'hisea', 'aleader',
    'dream pairs', 'bruno marc', 'fitville', 'whitin', 'mishansha', 'dannto',
]
# 默认否词（我方已否掉的词族）：命中即「主动放弃」，不算缺口
DEFAULT_NEG = ['hoka', 'columbia', 'll bean', 'botas', 'hunting']
# 记忆卡禁止项：产品五点**未**支撑的卖点，永久排除（不是缺口）
# 2026-11-05 用户纠正：防滑（slip resistant / non-slip / grip / traction）与
# 防泼水（water resistant / water repellent）**是我方真实卖点**，此前误列禁止，已移出。
# 五点原文：4. `durable rubber outsole delivers dependable grip across varied surfaces`；
#          标题/卖点3/ST 三处均写 `Water Resistant`。
DEFAULT_BAN = ['orthopedic', 'orthotic', 'steel toe', 'composite toe']

# 「耐受词」：产品**不完全具备**、但页面已明确免责，投它不构成虚假宣传。
# 2026-11-05 用户判断：搜 waterproof 的人多数只是「要防水」，防泼水可被接受；
# 只要页面写清是 water resistant（V8 五点原句 `These snow boots are not waterproof`）
# 就不产生预期落差，可以试其转化能力——故从禁止栏移到「可投但需页面免责」。
# 与 ALLOW_FEATURES 的区别：ALLOW = 五点已支撑（真卖点）；TOLERATED = 页面已免责（可试投）。
TOLERATED = ['waterproof', 'water proof']
TOLERATED_NOTE = ('线上 listing 实测（2026-11-05，<code>{Code}-B-10-1</code>）：标题不含防水，'
                  '亮点含 <code>a water-resistant upper</code>，五点第 3 条与描述末句均明写 '
                  '<code>These snow boots are not waterproof</code> —— '
                  '免责句在线，属「已免责的耐受词」：可投、可试转化，但'
                  '<b>不进主推</b>；文案每改一版须回查免责句是否还在。')

# 我方**真实卖点**词根：任何情况下不得进入禁止清单（硬护栏，防止清单再次漂移）
ALLOW_FEATURES = [
    'slip resistant', 'slip-resistant', 'non slip', 'nonslip', 'non-slip',
    'anti slip', 'anti-slip', 'grip', 'grippy', 'traction', 'ice traction',
    'water resistant', 'water-resistant', 'water repellent', 'water-repellent',
    'splash', 'resist moisture',
]

# 词族（一词可多标签）；顺序即报告行序
FAMILIES = [
    ('品类-靴泛', ['boot', 'boots']),
    ('品类-冬靴', ['winter boot', 'winter boots']),
    ('品类-雪靴', ['snow boot', 'snow boots']),
    ('功能-保暖', ['insulated', 'insulation', 'thinsulate', 'thermal', 'warm', 'heated',
                'fleece', 'fur', 'lined', 'liners']),
    ('功能-防滑', ['non slip', 'nonslip', 'slip resistant', 'anti slip', 'grip',
               'traction', 'ice traction']),
    ('功能-防泼水', ['water resistant', 'water-resistant', 'water repellent', 'splash']),
    ('功能-防水（耐受词）', ['waterproof', 'water proof', 'gore-tex', 'goretex']),
    ('宽楦/宽头', ['wide', 'width', '2e', '4e', 'toe box', 'extra wide', 'broad']),
    ('工装/户外', ['work', 'hiking', 'hunt', 'hunting', 'tactical', 'safety', 'steel toe',
                'construction', 'outdoor', 'trail', 'camping']),
    ('矫形/健康', ['orthopedic', 'orthotic', 'diabetic', 'plantar', 'arch support',
                'comfort', 'pain', 'neuropathy', 'bunion']),
    ('西语', ['botas', 'zapatos', 'hombre', 'nieve', 'invierno', 'termicas']),
    ('场景-运动', ['snowboard', 'ski', 'motorcycle', 'riding', 'cycling', 'fishing']),
    ('高度/款式', ['mid calf', 'ankle', 'tall', 'short', 'lace up', 'slip on', 'zip',
                'chelsea', 'chukka', 'high top', 'hightop']),
]
WIDE_FAMILY = '宽楦/宽头'

STATE_LABEL = {'EXACT': '已投同形', 'PHRASE': '近形已投', 'NARROW': '仅长尾变体',
               'WEAK': '仅泛词覆盖', 'NONE': '未投'}
STATE_CLASS = {'EXACT': 'b-exact', 'PHRASE': 'b-phrase', 'NARROW': 'b-narrow',
               'WEAK': 'b-weak', 'NONE': 'b-none'}
STATE_ORDER = ['EXACT', 'PHRASE', 'NARROW', 'WEAK', 'NONE']


# ---------------------------------------------------------------- 工具
def tokens(text):
    return re.sub(r'[^a-z0-9 ]', ' ', (text or '').lower()).split()


def contains(seq, sub):
    n = len(sub)
    return n > 0 and any(seq[i:i + n] == sub for i in range(len(seq) - n + 1))


def hit_any(text, words):
    low = (text or '').lower()
    for w in words:
        if re.search(r'(?<![a-z])' + re.escape(w.lower()) + r'(?![a-z])', low):
            return w
    return ''


def load_json_loose(path):
    raw = Path(path).read_text(encoding='utf-8')
    i = raw.find('{')
    if i < 0:
        raise SystemExit(f'不是 JSON：{path}')
    return json.loads(raw[i:])


def find_key(obj, key, depth=0):
    """在嵌套结构里找第一个同名键（西柚不同接口包了一层 data）。"""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            r = find_key(v, key, depth + 1)
            if r is not None:
                return r
    elif isinstance(obj, list) and obj:
        return find_key(obj[0], key, depth + 1)
    return None


def fmt_stamp(v):
    """ISO 时间戳 → ``2026-11-03 21:10（美西）``；非 ISO 原样返回。"""
    if not v:
        return '—'
    m = re.match(r'(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})', str(v))
    if not m:
        return str(v)
    return f'{m.group(1)}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)}（源时区）'


def pct(a, b, nd=1):
    return f'{a / b * 100:.{nd}f}%' if b else '—'


def fmt_int(v):
    return f'{int(v):,}'


# ---------------------------------------------------------------- 读西柚
def load_dbx(path):
    d = load_json_loose(path)
    data = d.get('data', d)
    items = data.get('list') or data.get('searchTerms') or []
    if not items:
        raise SystemExit('西柚数据里没有 list[]，确认是否为 get_parent_asin_keywords 的原始返回')
    stc = {x.get('type'): x.get('count') for x in (data.get('searchTermCount') or [])}
    # 该接口不返回 lastUpdatedTime，用各词条 ranks[].rankTime 的最大值作为「最新排名采样时刻」
    stamps = [r.get('rankTime') for it in items for r in (it.get('ranks') or []) if r.get('rankTime')]
    latest = max(stamps) if stamps else (data.get('lastUpdatedTime') or '')
    return {
        'parent': data.get('parentAsin') or '',
        'children': data.get('asins') or [],
        'page_size': data.get('pageSize'),
        'total': data.get('total') or len(items),
        'last_updated': latest,
        'counts': stc,
        'items': items,
    }


def load_variations(path):
    if not path:
        return {}, 0, ''
    d = load_json_loose(path)
    parent = find_key(d, 'parentAsin') or ''
    children = find_key(d, 'childAsins') or []
    dims = find_key(d, 'variationDimensions') or find_key(d, 'variationDimension') or []
    dist = find_key(d, 'variationDistribution') or {}
    parts = []
    if isinstance(dims, list):
        for dim in dims:
            if isinstance(dim, str):
                parts.append(dim)
            elif isinstance(dim, dict):
                name = dim.get('name') or dim.get('dimensionName') or ''
                vals = dim.get('values') or dim.get('value') or []
                if name and isinstance(vals, list) and vals:
                    parts.append(f'{name} {" / ".join(str(v) for v in vals)}')
                elif name:
                    parts.append(str(name))
    elif isinstance(dims, str):
        parts.append(dims)
    if not parts and isinstance(dist, dict):
        for k, v in dist.items():
            if isinstance(v, list) and v:
                parts.append(f'{k} {len(v)} 档')
    return {'parent': parent, 'children': children}, len(children or []), ' × '.join(parts)


# ---------------------------------------------------------------- 读我方词
def load_ours(path):
    """支持：领星落盘 JSON（data.data[].keyword_text）、CSV、纯文本（一行一词）。"""
    p = Path(path)
    raw = p.read_text(encoding='utf-8-sig')
    words = set()
    if raw.lstrip().startswith('['):
        for v in json.loads(raw[raw.find('['):]):
            if isinstance(v, str) and v.strip():
                words.add(v.strip().lower())
        if not words:
            raise SystemExit(f'我方关键词为空：{path}')
        return words
    if p.suffix.lower() == '.json' or raw.lstrip().startswith('{'):
        d = load_json_loose(path)
        rows = None
        if isinstance(d.get('data'), dict):
            rows = d['data'].get('data') or d['data'].get('list')
        if rows is None:
            rows = find_key(d, 'data') or []
        for r in rows or []:
            if not isinstance(r, dict):
                continue
            kw = (r.get('keyword_text') or r.get('keywordText') or r.get('searchTerm')
                  or r.get('term') or r.get('keyword') or '')
            if kw:
                words.add(kw.strip().lower())
    elif p.suffix.lower() in ('.csv', '.tsv'):
        delim = '\t' if p.suffix.lower() == '.tsv' else ','
        with open(p, encoding='utf-8-sig', newline='') as f:
            rd = csv.DictReader(f, delimiter=delim)
            col = None
            for cand in ('keyword_text', 'keywordText', 'searchTerm', 'term', 'term_raw',
                         'keyword', '关键词', '流量词'):
                if rd.fieldnames and cand in rd.fieldnames:
                    col = cand
                    break
            if col:
                for r in rd:
                    v = (r.get(col) or '').strip().lower()
                    if v:
                        words.add(v)
            else:  # 无表头：取第一列
                f.seek(0)
                for r in csv.reader(f, delimiter=delim):
                    if r and r[0].strip():
                        words.add(r[0].strip().lower())
    else:
        for line in raw.splitlines():
            v = line.strip().lower()
            if v and not v.startswith('#'):
                words.add(v)
    if not words:
        raise SystemExit(f'我方关键词为空：{path}')
    return words


# ---------------------------------------------------------------- 覆盖判定
def coverage_state(term, ours, our_tokens):
    t = (term or '').strip().lower()
    if t in ours:
        return 'EXACT'
    ts = tokens(t)
    n = len(ts)
    strong = weak = narrow = False
    for ot in our_tokens:
        if contains(ts, ot):
            if len(ot) >= max(2, n - 1):
                strong = True
            else:
                weak = True
        if contains(ot, ts):
            narrow = True
    if strong:
        return 'PHRASE'
    if narrow:
        return 'NARROW'
    if weak:
        return 'WEAK'
    return 'NONE'


# ---------------------------------------------------------------- 主计算
def sanitize_ban(ban_words, allow_words=None):
    """从禁止清单里剔除「我方真实卖点」词根。

    护栏存在的理由：2026-11-05 用户发现报告把**防滑**与**防泼水**当成禁止项——
    这两族是我方五点明写的卖点，禁掉等于把真实卖点当负资产，会把可争取清单算小。
    这里不依赖人记得改清单：只要词根落在 ``ALLOW_FEATURES``，一律从禁止项里删掉。
    """
    allow = allow_words or ALLOW_FEATURES
    kept, dropped = [], []
    for w in ban_words:
        w = (w or '').strip().lower()
        if not w:
            continue
        if any(a == w or a in w for a in allow):
            dropped.append(w)
        else:
            kept.append(w)
    for w in dropped:
        print(f'禁止项剔除：`{w}` 属我方真实卖点（五点已支撑），不作排除')
    return kept


def analyse(dbx, ours, neg_words, ban_words, brand_words):
    our_tokens = [tokens(w) for w in ours]
    rows = []
    for it in dbx['items']:
        term = (it.get('searchTerm') or '').strip()
        if not term:
            continue
        tr = (it.get('trafficSummary') or {}).get('traffic') or {}
        ar = (it.get('trafficSummary') or {}).get('trafficAcquisitionRate') or {}
        ranks = it.get('ranks') or []
        org = sorted(r.get('totalRank') for r in ranks
                     if r.get('position') == 'or' and r.get('totalRank'))
        sp = sorted(r.get('totalRank') for r in ranks
                    if r.get('position') == 'sp' and r.get('totalRank'))
        sb = [r.get('page') for r in ranks if r.get('position') == 'sb']
        sbv = [r.get('page') for r in ranks if r.get('position') == 'sbv']
        sor = [r.get('page') for r in ranks if r.get('position') == 'sor']
        oor = [r.get('page') for r in ranks if r.get('position') == 'oor']
        low = term.lower()
        # totalGrowthRate 从 0 起量时返回 Infinity，直接渲染会出「+inf%」占满季节表
        try:
            graw = float(tr.get('totalGrowthRate') or 0)
        except (TypeError, ValueError):
            graw = 0.0
        is_new = not math.isfinite(graw)
        rows.append({
            'term': term,
            'n': it.get('asinCount') or len(it.get('asins') or []),
            'tot': int(tr.get('total') or 0),
            'org': int(tr.get('organic') or 0),
            'adv': int(tr.get('advertising') or 0),
            'growth': 0.0 if is_new else round(graw * 100, 1),
            'new': is_new,
            'orgRk': org[0] if org else '',
            'spRk': sp[0] if sp else '',
            'sb': min(sb) if sb else '',
            'sbv': min(sbv) if sbv else '',
            'sor': bool(sor), 'oor': bool(oor),
            'acq': round(float(ar.get('total') or 0) * 100, 1),
            'status': coverage_state(term, ours, our_tokens),
            'brand': hit_any(low, brand_words),
            'neg': hit_any(low, neg_words),
            'ban': hit_any(low, ban_words),
            'tol': hit_any(low, TOLERATED),
        })
    rows.sort(key=lambda r: (-r['tot'], -r['adv']))
    return rows


def stats(rows, dbx):
    tot = sum(r['tot'] for r in rows)
    org = sum(r['org'] for r in rows)
    adv = sum(r['adv'] for r in rows)
    st = Counter(r['status'] for r in rows)
    st_t = {k: sum(r['tot'] for r in rows if r['status'] == k) for k in STATE_ORDER}
    st_n = {k: sum(1 for r in rows if r['status'] == k) for k in STATE_ORDER}
    has_org = [r for r in rows if r['orgRk'] != '']
    has_sp = [r for r in rows if r['spRk'] != '']
    sp_t = sum(r['tot'] for r in has_sp)
    brand = [r for r in rows if r['brand']]
    neg = [r for r in rows if r['neg']]
    ban = [r for r in rows if r['ban']]
    gap = [r for r in rows if r['status'] in ('NONE', 'WEAK', 'NARROW')]
    cand = [r for r in gap if not r['brand'] and not r['neg'] and not r['ban']]
    return {
        'total_words': len(rows), 'traffic': tot, 'traffic_org': org, 'traffic_adv': adv,
        'st_n': st_n, 'st_t': st_t,
        'org_words': len(has_org),
        'org_page1': sum(1 for r in has_org if r['orgRk'] <= 50),
        'org_top10': sum(1 for r in has_org if r['orgRk'] <= 10),
        'sp_words': len(has_sp),
        'sp_page1': sum(1 for r in has_sp if r['spRk'] <= 50),
        'sp_top10': sum(1 for r in has_sp if r['spRk'] <= 10),
        'sp_traffic': sp_t,
        'sb_words': sum(1 for r in rows if r['sb'] != ''),
        'sbv_words': sum(1 for r in rows if r['sbv'] != ''),
        'no_rank': sum(1 for r in rows if not r['orgRk'] and not r['spRk'] and not r['sb']),
        'zero_traffic': sum(1 for r in rows if r['tot'] == 0),
        'one_child': sum(1 for r in rows if r['n'] == 1),
        'ge10_child': sum(1 for r in rows if r['n'] >= 10),
        'brand_n': len(brand), 'brand_t': sum(r['tot'] for r in brand),
        'neg_n': len(neg), 'neg_t': sum(r['tot'] for r in neg),
        'ban_n': len(ban), 'ban_t': sum(r['tot'] for r in ban),
        'tol_n': sum(1 for r in rows if r['tol']),
        'tol_t': sum(r['tot'] for r in rows if r['tol']),
        'tol_cand_n': sum(1 for r in cand if r['tol']),
        'tol_cand_t': sum(r['tot'] for r in cand if r['tol']),
        'gap_n': len(gap), 'gap_t': sum(r['tot'] for r in gap),
        'cand_n': len(cand), 'cand_t': sum(r['tot'] for r in cand),
        'strong_n': st_n['EXACT'] + st_n['PHRASE'],
        'strong_t': st_t['EXACT'] + st_t['PHRASE'],
        'up': sum(1 for r in rows if r['growth'] > 0),
        'down': sum(1 for r in rows if r['growth'] < 0),
        'flat': sum(1 for r in rows if r['growth'] == 0),
    }


def funnel(rows, brand_on=True, neg_on=True, ban_on=True):
    """逐层筛的中间量，供报告漏斗表用。"""
    gap = [r for r in rows if r['status'] in ('NONE', 'WEAK', 'NARROW')]
    steps = [('未真正覆盖（未投 / 仅泛词 / 仅长尾变体）', len(gap), sum(r['tot'] for r in gap))]
    cur = gap
    if brand_on:
        cur = [r for r in cur if not r['brand']]
        steps.append(('去品牌词', len(cur), sum(r['tot'] for r in cur)))
    if neg_on:
        cur = [r for r in cur if not r['neg']]
        steps.append(('去已被我方否词拦的', len(cur), sum(r['tot'] for r in cur)))
    if ban_on:
        cur = [r for r in cur if not r['ban']]
        steps.append(('去「五点未支撑」卖点词根（最终可争取）', len(cur), sum(r['tot'] for r in cur)))
    return steps, cur


def families(rows):
    out = []
    total = sum(r['tot'] for r in rows) or 1
    for name, words in FAMILIES:
        hit = [r for r in rows if hit_any(r['term'], words)]
        if not hit:
            continue
        out.append({'name': name, 'n': len(hit),
                    't': sum(r['tot'] for r in hit),
                    'adv': sum(r['adv'] for r in hit),
                    'pct': sum(r['tot'] for r in hit) / total * 100})
    out.sort(key=lambda x: -x['t'])
    return out


def pick_candidates(cand, probe_words=None):
    """缺口里优先推的词：真没投 > 只被泛词蹭到，再按属性匹配度与增速加权。

    权重口径（可复算，改权重必须同步改 SKILL 指令 36）：
      status   NONE ×1.0 / NARROW ×0.7 / WEAK ×0.4（泛词已蹭到，加精确词边际价值低）
      宽楦宽头 ×1.8   保暖材质 ×1.4   广告已进前 20 ×1.3   7 日增速 >100% ×1.5
      工装场景（work / hunting / steel toe）×0.4（形态不符，抢来多半 0 单）
    """
    probe = probe_words or []
    MULT = {'NONE': 1.0, 'NARROW': 0.7, 'WEAK': 0.4}

    def score(r):
        s = float(r['tot']) * MULT.get(r['status'], 1.0)
        low = r['term'].lower()
        if hit_any(low, ['wide', 'toe box', 'width']):
            s *= 1.8
        if hit_any(low, ['insulated', 'thinsulate', 'thermal', 'fleece']):
            s *= 1.4
        if r['spRk'] != '' and r['spRk'] <= 20:
            s *= 1.3
        if r['growth'] > 100:
            s *= 1.5
        if hit_any(low, ['work', 'hunting', 'steel toe', 'safety toe']):
            s *= 0.4
        return s

    ranked = sorted(cand, key=score, reverse=True)
    if probe:
        idx = {r['term'].lower(): r for r in cand}
        chosen = [idx[p.lower()] for p in probe if p.lower() in idx]
        rest = [r for r in ranked if r not in chosen]
        return chosen + rest
    return ranked


# ---------------------------------------------------------------- 渲染
def esc(s):
    return (str(s).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'))


def badge(state):
    return f'<span class="badge {STATE_CLASS[state]}">{STATE_LABEL[state]}</span>'


def tag_html(r):
    out = []
    if r['brand']:
        out.append(f'<span class="tag t-brand">{esc(r["brand"])}</span>')
    if r['neg']:
        out.append(f'<span class="tag t-neg">否词:{esc(r["neg"])}</span>')
    if r['ban']:
        out.append(f'<span class="tag t-ban">禁止:{esc(r["ban"])}</span>')
    if r.get('tol'):
        out.append('<span class="tag t-tol">需页面免责</span>')
    return ' '.join(out)


TBL_HEAD = ('<tr><th>流量词</th><th class="num">子体</th><th class="num">总流量</th>'
            '<th class="num">自然</th><th class="num">广告</th><th class="num">自然排名</th>'
            '<th class="num">广告排名</th><th>我方状态</th><th>标记</th></tr>')


def word_table(rows, show_tag=True):
    if not rows:
        return '<p class="section-note">（无符合条件的词）</p>'
    out = [TBL_HEAD]
    for r in rows:
        out.append(
            '<tr><td>{t}</td><td class="num">{n}</td><td class="num">{tot}</td>'
            '<td class="num">{org}</td><td class="num">{adv}</td>'
            '<td class="num">{orgRk}</td><td class="num">{spRk}</td>'
            '<td>{st}</td><td>{tag}</td></tr>'.format(
                t=esc(r['term']), n=r['n'], tot=fmt_int(r['tot']),
                org=fmt_int(r['org']), adv=fmt_int(r['adv']),
                orgRk=r['orgRk'] or '—', spRk=r['spRk'] or '—',
                st=badge(r['status']), tag=tag_html(r) if show_tag else ''))
    return '<table>' + ''.join(out) + '</table>'


def build_html(ctx, tpl_text):
    kv = dict(ctx['kv'])
    body = tpl_text
    for k, v in kv.items():
        body = body.replace('{{' + k + '}}', str(v))
    left = re.findall(r'\{\{[A-Z0-9_]+\}\}', body)
    if left:
        raise SystemExit(f'模板占位符未替换：{sorted(set(left))}')
    return body


def main(argv=None):
    ap = argparse.ArgumentParser(description='指令 36 · 对标整条链接流量词分析')
    ap.add_argument('--dbx', required=True, help='西柚 get_parent_asin_keywords 落盘 JSON')
    ap.add_argument('--ours', required=True, help='我方关键词来源（领星 JSON / CSV / txt）')
    ap.add_argument('--code', required=True, help='产品代码，如 {Code}')
    ap.add_argument('--target', required=True, help='入口对标 ASIN（子体或父体均可）')
    ap.add_argument('--variations', help='get_asin_variations 落盘 JSON（取子体数与变体维度）')
    ap.add_argument('--parent', help='父体 ASIN（数据里取不到时手工指定）')
    ap.add_argument('--children', type=int, help='子体数量（无 variations 文件时手工指定）')
    ap.add_argument('--dims', help='变体维度描述，如 "Size 7W~15W × Color 3 色"')
    ap.add_argument('--neg', help='额外否词，逗号分隔（覆盖默认清单）')
    ap.add_argument('--ban', help='额外禁止项，逗号分隔（覆盖默认清单）')
    ap.add_argument('--brand', help='额外品牌词，逗号分隔（追加）')
    ap.add_argument('--insight', help='AI 判断注入 JSON（conclusion/judgements/actions/risks/…）')
    ap.add_argument('--pick', help='指定「最该先抢」的词，竖线分隔；缺省自动排序')
    ap.add_argument('--pick-top', type=int, default=6)
    ap.add_argument('--growth-floor', type=int, default=60, help='季节信号表的最小流量门槛')
    ap.add_argument('--out-dir', help='输出目录（缺省 <dbx 所在目录的 04 对标分析>）')
    ap.add_argument('--version', help='版本号，V001 形式；缺省自动取号')
    ap.add_argument('--html', action='store_true', help='输出 HTML（本指令必备）')
    ap.add_argument('--csv', action='store_true', help='输出 CSV 全量明细')
    ap.add_argument('--out-json', action='store_true', help='同时落 JSON 供复查')
    ap.add_argument('--dry-run', action='store_true', help='只打印统计，不落盘')
    args = ap.parse_args(argv)

    # 1) 取数
    dbx = load_dbx(args.dbx)
    var, child_n, dims = load_variations(args.variations)
    child_n = child_n or len(dbx.get('children') or []) or args.children or 0
    dims = dims or args.dims or ''
    parent = args.parent or dbx['parent'] or var.get('parent') or '未知'
    ours = load_ours(args.ours)

    # 2) 分类与统计
    ban_words = sanitize_ban((args.ban.split(',') if args.ban else DEFAULT_BAN))
    rows = analyse(dbx, ours,
                   (args.neg.split(',') if args.neg else DEFAULT_NEG),
                   ban_words,
                   KNOWN_BRANDS + ([b.strip() for b in args.brand.split(',')] if args.brand else []))
    S = stats(rows, dbx)
    steps, cand = funnel(rows)
    fam = families(rows)
    wide_rows = [r for r in rows if hit_any(r['term'], dict(FAMILIES)[WIDE_FAMILY])]
    neg_rows = [r for r in rows if r['neg']][:20]
    ban_rows = [r for r in rows if r['ban'] and not r['brand'] and not r['neg']]
    tol_rows = [r for r in rows if r['tol'] and not r['brand'] and not r['neg']]
    picks = pick_candidates(cand, args.pick.split('|') if args.pick else None)[:args.pick_top]

    print(f'== {args.code} / 对标 {args.target} / 父体 {parent} ==')
    print(f'词 {S["total_words"]}（自然 {S["org_words"]} 广告 {S["sp_words"]}）'
          f' 流量 {fmt_int(S["traffic"])}（自然 {pct(S["traffic_org"], S["traffic"])}'
          f' / 广告 {pct(S["traffic_adv"], S["traffic"])}）')
    for k in STATE_ORDER:
        print(f'  {STATE_LABEL[k]:<8} {S["st_n"][k]:>4} 词  流量 {fmt_int(S["st_t"][k]):>8}'
              f'  ({pct(S["st_t"][k], S["traffic"])})')
    print(f'强覆盖 {S["strong_n"]} 词 {fmt_int(S["strong_t"])}'
          f' = {pct(S["strong_t"], S["traffic"])}')
    for name, n, t in steps:
        print(f'  漏斗｜{name:<34} {n:>4} 词 {fmt_int(t):>8}')
    print(f'品牌 {S["brand_n"]} 词 / 否词 {S["neg_n"]} 词 / 禁止项 {S["ban_n"]} 词')
    print(f'耐受词 {S["tol_n"]} 词 / {S["tol_t"]} 流量'
          f'（其中进可争取 {S["tol_cand_n"]} 词 / {S["tol_cand_t"]} 流量）')
    print('最该先抢：' + '、'.join(f'{r["term"]}({r["tot"]})' for r in picks))

    if args.dry_run:
        return 0

    # 3) 输出目录与版本
    out_dir = Path(args.out_dir) if args.out_dir else Path(args.dbx).resolve().parent
    out_dir.mkdir(parents=True, exist_ok=True)
    sys.path.insert(0, str(HERE))
    import naming  # noqa: E402

    content = '对标流量词'
    version = args.version
    if not version:
        version = f'V{naming.next_version([out_dir], args.code, 36, "html|csv", content_like=(content,)):03d}'
    elif not re.fullmatch(r'V\d{3,}', version):
        version = f'V{int(version):03d}'
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    base = naming.build_name(args.code, int(version[1:]), 36, content, ts, 'html')
    html_path = out_dir / base
    csv_path = out_dir / (base[:-5] + '.csv')

    # 5) CSV
    if args.csv:
        cols = ['term', 'n', 'tot', 'org', 'adv', 'growth', 'new', 'orgRk', 'spRk', 'sb',
                'sbv', 'acq', 'status', 'brand', 'neg', 'ban', 'tol']
        with open(csv_path, 'w', newline='', encoding='utf-8-sig') as f:
            w = csv.DictWriter(f, fieldnames=cols)
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k, '') for k in cols})
        print(f'CSV  → {csv_path}')

    # 6) HTML
    if args.html:
        insight = {}
        if args.insight:
            insight = json.loads(Path(args.insight).read_text(encoding='utf-8'))
        kv = {
            'CODE': args.code, 'VERSION': version,
            'GENERATED': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'TARGET': args.target, 'PARENT': parent,
            'CHILD_N': child_n or '—', 'DIMS': dims or '未读取变体结构',
            'SNAPSHOT_TIME': fmt_stamp(dbx['last_updated']),
            'DBX_SOURCE': args.dbx, 'CSV_NAME': csv_path.name if args.csv else '未生成',
            'OURS_SOURCE': insight.get('ours_source')
            or f'本地我方关键词清单（{len(ours)} 词）',
            'KW_ALL': S['total_words'],
            'KW_ORG': dbx['counts'].get('organic', S['org_words']),
            'KW_ADV': dbx['counts'].get('advertising', S['sp_words']),
            'TRAFFIC_ALL': fmt_int(S['traffic']),
            'TRAFFIC_ORG_PCT': pct(S['traffic_org'], S['traffic']),
            'TRAFFIC_ADV_PCT': pct(S['traffic_adv'], S['traffic']),
            'COV_STRONG_PCT': pct(S['strong_t'], S['traffic']),
            'COV_STRONG_N': S['strong_n'], 'COV_STRONG_T': fmt_int(S['strong_t']),
            'COV_NONE_N': S['st_n']['NONE'], 'COV_NONE_T': fmt_int(S['st_t']['NONE']),
            'KPI_COV_CLS': 'bad' if S['traffic'] and S['strong_t'] / S['traffic'] < 0.4 else 'good',
            'CAND_N': S['cand_n'], 'CAND_T': fmt_int(S['cand_t']),
            'ORG_PAGE1': S['org_page1'], 'ORG_TOP10': S['org_top10'],
            'SP_N': S['sp_words'], 'SP_PAGE1': S['sp_page1'], 'SP_TOP10': S['sp_top10'],
            'SP_TRAFFIC': fmt_int(S['sp_traffic']),
            'SP_TRAFFIC_PCT': pct(S['sp_traffic'], S['traffic']),
            'SB_N': S['sb_words'], 'SBV_N': S['sbv_words'],
            'ONE_CHILD_N': S['one_child'],
            'BRAND_N': S['brand_n'], 'BRAND_T': fmt_int(S['brand_t']),
            'BRAND_PCT': pct(S['brand_t'], S['traffic']),
            'NEG_N': S['neg_n'], 'NEG_T': fmt_int(S['neg_t']),
            'BAN_N': S['ban_n'], 'BAN_T': fmt_int(S['ban_t']),
            'TOL_N': S['tol_n'], 'TOL_T': fmt_int(S['tol_t']),
            'TOL_CAND_N': S['tol_cand_n'], 'TOL_CAND_T': fmt_int(S['tol_cand_t']),
            'TOL_SCOPE': ' / '.join(f'<code>{w}</code>' for w in TOLERATED),
            'TOL_NOTE': TOLERATED_NOTE,
            'TOL_TABLE': word_table(tol_rows),
            'BAN_SCOPE': ' / '.join(f'<code>{w}</code>' for w in ban_words) or '无',
            'ALLOW_SCOPE': '防滑族 <code>slip resistant</code> / <code>non-slip</code> / '
                           '<code>grip</code> / <code>traction</code>；防泼水族 '
                           '<code>water resistant</code> / <code>water repellent</code>',
            'UP_N': S['up'], 'DOWN_N': S['down'], 'FLAT_N': S['flat'],
            'GROWTH_FLOOR': args.growth_floor,
            'WIDE_N': len(wide_rows),
            'PICK_N': len(picks),
            'PICK_TABLE': word_table(picks),
            'CAND_TABLE': word_table(cand),
            'BAN_TABLE': word_table(ban_rows),
            'NEG_TABLE': word_table(neg_rows),
            'TOP_TABLE': word_table(rows[:60]),
            'WIDE_TABLE': word_table(wide_rows),
            'STRUCT_ROWS': ''.join(
                f'<tr><td>{a}</td><td class="num">{b}</td><td>{c}</td></tr>' for a, b, c in [
                    ('有自然位', S['org_words'],
                     f'首页（≤50 名）{S["org_page1"]} 词；前 10 仅 {S["org_top10"]} 词'),
                    ('有 SP 广告位', S['sp_words'],
                     f'首页 {S["sp_page1"]} 词；前 10 {S["sp_top10"]} 词'),
                    ('有 SB 品牌广告位', S['sb_words'], '品牌广告位覆盖'),
                    ('有 SBV 品牌视频位', S['sbv_words'], '品牌视频位覆盖'),
                    ('无任何排名记录', S['no_rank'], '有词无位，属工具口径内的边缘词'),
                    ('零流量词', S['zero_traffic'], '有排名记录但流量为 0'),
                    ('仅 1 个子体覆盖', S['one_child'], '尾部极长、极分散'),
                    ('≥10 个子体覆盖', S['ge10_child'], '全系列共用词'),
                ]),
            'FAMILY_ROWS': ''.join(
                f'<tr><td>{esc(f["name"])}</td><td class="num">{f["n"]}</td>'
                f'<td class="num">{fmt_int(f["t"])}</td><td class="num">{fmt_int(f["adv"])}</td>'
                f'<td class="num">{f["pct"]:.1f}%</td></tr>' for f in fam),
            'COVER_ROWS': ''.join(
                f'<tr><td>{badge(k)}</td><td class="num">{S["st_n"][k]}</td>'
                f'<td class="num">{fmt_int(S["st_t"][k])}</td>'
                f'<td class="num">{pct(S["st_t"][k], S["traffic"])}</td></tr>'
                for k in STATE_ORDER),
            'FUNNEL_ROWS': ''.join(
                f'<tr class="{"last" if i == len(steps) - 1 else ""}"><td>{esc(n)}</td>'
                f'<td class="num">{c}</td><td class="num">{fmt_int(t)}</td></tr>'
                for i, (n, c, t) in enumerate(steps)),
            'SEASON_ROWS': ''.join(
                f'<tr><td>{esc(r["term"])}</td><td class="num">{fmt_int(r["tot"])}</td>'
                f'<td class="num {"ok" if r["new"] or r["growth"] > 0 else "risk"}">'
                f'{"由 0 起量" if r["new"] else format(r["growth"], "+.1f") + "%"}</td>'
                f'<td>{badge(r["status"])}</td><td>{tag_html(r)}</td></tr>'
                for r in season_rows(rows, args.growth_floor)),
            'NO_RANK_N': S['no_rank'],
        }
        # AI 注入段（缺省给数据版兜底，不得留空）
        kv.setdefault('CONCLUSION', '')
        kv['CONCLUSION'] = insight.get('conclusion') or default_conclusion(S, args)
        kv['FAMILY_NOTE'] = insight.get('family_note') or ''
        kv['COVER_NOTE'] = insight.get('cover_note') or ''
        kv['SEASON_NOTE'] = insight.get('season_note') or ''
        kv['JUDGEMENTS'] = insight.get('judgements') or ''
        kv['ACTIONS'] = insight.get('actions') or ''
        kv['RISKS'] = insight.get('risks') or default_risks()

        html = build_html({'kv': kv}, TPL.read_text(encoding='utf-8'))
        html_path.write_text(html, encoding='utf-8')
        print(f'HTML → {html_path}')

    # 7) 归档旧版：只保留本次生成的 html / csv，其余同名版本移入 历史文件/
    keep = {html_path.name} | ({csv_path.name} if args.csv else set())
    act = archive_except(out_dir, args.code, 36, keep, (content,))
    if act:
        print(f'归档旧版 {len(act)} 个 → 历史文件/')

    if args.out_json:
        p = out_dir / (base[:-5] + '.json')
        p.write_text(json.dumps({'stats': S, 'funnel': steps, 'families': fam,
                                 'rows': rows}, ensure_ascii=False, indent=1), encoding='utf-8')
        print(f'JSON → {p}')
    return 0


def archive_except(folder, code, instruction, keep_names, content_like):
    """把同产品同指令的旧版移入 历史文件/，但排除本次刚生成的 keep_names。

    为什么不直接用 ``naming.archive_old_versions``：它的语义是「保留最新一份」，
    在新文件尚未落盘时调用会把**旧版**误判为最新而留在根目录（2026-11-05 首跑踩到）。
    这里改成「按文件名排除」，与落盘顺序解耦。
    """
    sys.path.insert(0, str(HERE))
    import naming  # 局部导入：模块顶层不能依赖 main 里的 import
    folder = Path(folder)
    moved = []
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.name in keep_names:
            continue
        if naming.version_of(path.name, code, instruction, 'html|csv') is None:
            continue
        if content_like:
            c = naming.content_of(path.name, code, instruction, 'html|csv') or ''
            if not any(t in c for t in content_like):
                continue
        archive = folder / naming.ARCHIVE_DIRNAME
        archive.mkdir(exist_ok=True)
        target = archive / path.name
        if target.exists():
            target = archive / f'{path.stem}_dup{path.suffix}'
        try:
            path.rename(target)
            moved.append(str(target))
        except OSError as exc:
            print(f'归档失败（文件被占用？）：{path}  ({exc})')
    return moved


def season_rows(rows, floor):
    """幅度榜：先取有确定增幅的升降两端，再由 0 起量的词补位（否则 inf 会占满整表）。"""
    cand = [r for r in rows if r['tot'] >= floor]
    # 非品牌优先：品牌词的暴涨与我方无关，只能补位不能用它占榜
    plain = [r for r in cand if not r['brand']]
    up = sorted([r for r in plain if not r['new'] and r['growth'] > 0],
                key=lambda r: -r['growth'])[:8]
    down = sorted([r for r in plain if not r['new'] and r['growth'] < 0],
                  key=lambda r: r['growth'])[:6]
    fresh = sorted([r for r in plain if r['new']], key=lambda r: -r['tot'])[:4]
    brandfill = sorted([r for r in cand if r['brand'] and not r['new'] and r['growth'] > 0],
                       key=lambda r: -r['growth'])[:3]
    seen, out = set(), []
    for r in up + down + fresh + brandfill:
        if r['term'] in seen:
            continue
        seen.add(r['term'])
        out.append(r)
    return out


def default_conclusion(S, args):
    return (
        f'<ul>'
        f'<li>对标整链近 7 天覆盖 <b>{S["total_words"]} 个流量词</b>、'
        f'流量 <b>{fmt_int(S["traffic"])}</b>（自然 {pct(S["traffic_org"], S["traffic"])}'
        f' / 广告 {pct(S["traffic_adv"], S["traffic"])}）。</li>'
        f'<li>我方强覆盖（同形 + 近形）<b>{S["strong_n"]} 词 / {fmt_int(S["strong_t"])}</b>'
        f' = <b>{pct(S["strong_t"], S["traffic"])}</b>；'
        f'未投 <b>{S["st_n"]["NONE"]} 词 / {fmt_int(S["st_t"]["NONE"])}</b>。</li>'
        f'<li>四层筛后真正可争取 <b>{S["cand_n"]} 词 / {fmt_int(S["cand_t"])} 流量</b>。</li>'
        f'</ul>')


def default_risks():
    return ('<ul>'
            '<li>该接口只返回<b>近 7 天</b>快照，不支持历史日期，看不到旺季词盘变化。</li>'
            '<li>流量为工具估算<b>相对值</b>，不是官方搜索量，只可词间横向比较。</li>'
            '<li>拿不到对标的花费与 CPC，「广告打穿首页」只能描述结构，不能反推预算。</li>'
            '<li>词数与流量是<b>父体全部子体汇总</b>，不等于单一子体表现。</li>'
            '</ul>')


if __name__ == '__main__':
    sys.exit(main())
