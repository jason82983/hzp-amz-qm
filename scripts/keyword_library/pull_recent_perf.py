# -*- coding: utf-8 -*-
"""651 指令 25：近 N 天「全部搜索词」报告（按天统计，默认 14 天）→ 词库初始采集目录。

2026-11-02 改版（用户指定）：
  旧版 = 只拉「出单」搜索词/关键词，区间汇总；
  新版 = **拉窗口内全部搜索词（含零单）**，**逐日取数、按天统计**，天数可指定（默认 14）。

产物（全部落在 [Product Root]/09_广告日志/01 词库管理/初始采集-对标词库/）：

    <Code>_V###_搜索词_<N>天_<起>-<止>.csv        全量搜索词汇总（含零单，指令 23 的 ④ 权威输入）
    <Code>_V###_出单关键词_<N>天_<起>-<止>.csv    关键词层出单子集（指令 23 的 ③ 输入）
    <Code>_V###_出单ASIN形词_<N>天_<起>-<止>.csv  ASIN 形词（E 层商品投放素材）
    <Code>_V###_<N>天搜索词报告_<起>-<止>.md      含「逐日汇总」的完整报告
    _raw/日分_<起>-<止>/搜索词日分.csv             一行 = 一天 × 一个词
    _raw/日分_<起>-<止>/每日汇总.csv               一行 = 一天

用法：
    python pull_recent_perf.py --code {Code} --profile-id 9000000000000016 \
        --portfolio-ids 900000000000010 --auto-window --days 14 \
        --out-dir "E:/.../{Code} 示例靴类A/09_广告日志/01 词库管理/初始采集-对标词库"

    # 指定窗口
    python pull_recent_perf.py --code {Code} ... --start 2026-10-18 --end 2026-10-31

设计要点（写给下一个人）
  1. **必须逐日查**：区间查询只给窗口合计，拿不到「按天」分布；report_date 写成 `D - D`。
     **分页 length 上限 200**（300/500 会报 code 102「工具参数定义已更新」，是误导提示，不是参数名错）。
  2. **剔除汇总行**：领星每个报表都返回一行文本为空的合计行，不剔会让花费/订单翻倍。
  3. **行级去重**：唯一键 = 归一化词 + campaign_id + ad_group_id + keyword_id/target_id，
     分页边界重复行直接丢弃、不累加（按词累加会把 ASIN 形词花费虚增 33%）。
  4. **不再用 category=HasDeal**：要全量搜索词，出单与否一律本地按 orders>0 判定。
  5. **ASIN 形词单独成表**：^b0[0-9a-z]{8}$ 不进关键词词库，转 E 层商品投放素材。
  6. **派生指标全部现算**：CPC/ACOS/CTR/CVR 不采信接口自带比率列；分母为 0 留空，绝不补 0。
  7. **日分文件必须放 `_raw/` 子目录**：它也含「搜索词」列，会被 kwlib 判成 st 层与汇总件双计。
"""
import argparse
import datetime
import io
import os
import re
import sys
import unicodedata

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import pull_lx

ASIN_RE = re.compile(r'^b0[0-9a-z]{8}$')
FIELDS = ('orders', 'spends', 'sales', 'impressions', 'clicks')
VER_RE = re.compile(r'^%s_V(\d{3})_')
PERF_CSV_TAIL = 'CPC$,CTR%,CVR%,ACOS%'   # 四派生列硬要求（用户 2026-11-02）


# ---------------------------------------------------------------- 基础工具
def norm(s):
    """文本归一化：去乱码符、弯引号转直引号、NFKC、压缩空格、小写。"""
    if s is None:
        return ''
    s = str(s).replace('\ufffc', '').replace('\u200b', '')
    s = s.replace('\u2018', "'").replace('\u2019', "'")
    s = s.replace('\u201c', '"').replace('\u201d', '"')
    return ' '.join(unicodedata.normalize('NFKC', s).split()).strip().lower()


def _rows(d):
    data = d.get('data')
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ('list', 'data', 'rows'):
            v = data.get(k)
            if isinstance(v, list):
                return v
    return []


def _pick(row, text_field):
    for k in (text_field, 'query', 'keyword_text', 'key'):
        v = row.get(k)
        if v not in (None, ''):
            return str(v)
    return ''


def _row_key(r, text):
    """行级唯一键：同一行在分页边界重复，但同词不同活动/广告组是不同行，必须都算。"""
    return (norm(text), r.get('campaign_id'), r.get('ad_group_id'),
            r.get('keyword_id') or r.get('target_id') or r.get('targeting_text') or '')


def fmt(v, nd=2, dash='—'):
    return dash if v is None else ('%.' + str(nd) + 'f') % v


def nz(v):
    """把 -0.00 这类负零归零，避免对账行出现 `$-0.00`。"""
    return 0.0 if abs(v) < 0.005 else v


def num(v):
    return '%g' % round(float(v), 4)


def derived(r):
    """派生指标。分母为 0 一律 None（CSV 留空、md 显示「—」）。"""
    return {'cpc': r['spends'] / r['clicks'] if r['clicks'] else None,
            'acos': r['spends'] / r['sales'] * 100 if r['sales'] else None,
            'ctr': r['clicks'] / r['impressions'] * 100 if r['impressions'] else None,
            'cvr': r['orders'] / r['clicks'] * 100 if r['clicks'] else None}


def blank():
    return {'orders': 0.0, 'spends': 0.0, 'sales': 0.0, 'impressions': 0.0, 'clicks': 0.0}


def add(dst, src):
    for f in FIELDS:
        dst[f] += src[f]


def summary(rows):
    s = blank()
    for r in rows:
        add(s, r)
    s['n'] = len(rows)
    d = derived(s)
    s.update(d)
    return s


# ---------------------------------------------------------------- 取数
def pull_day(tool_id, text_field, date_str, base, page_size=200, max_page=400, verbose=True):
    """单日拉取全部分页 → 剔汇总行 → 行级去重 → 按归一化词聚合。

    返回 (rows, total)：rows 每项含 key/raw/cn/metrics；total 为接口汇总行（用于对账）。
    """
    agg, order, seen = {}, [], set()
    total = None
    rng = '%s - %s' % (date_str, date_str)
    for page in range(1, max_page + 1):
        p = dict(base)
        p['report_date'] = rng
        p['page'] = page
        p['length'] = page_size
        # sort_field 只接受 spends/sales/orders/clicks/impressions 等（写 cost 会 140003 参数错误）
        p.setdefault('sort_field', 'orders' if tool_id.endswith('keyword_report') else 'spends')
        # 2026-11-02 接口改成必填 sort_field + sort_type，缺 sort_type 会报 code 102（误导为「参数定义已更新」）
        p.setdefault('sort_type', 'desc')
        rows = _rows(pull_lx.action(tool_id, p))
        if not rows:
            break
        for r in rows:
            raw = _pick(r, text_field)
            k = norm(raw)
            if not k:                       # 汇总行：只留作对账
                if total is None:
                    total = {f: pull_lx.num(r.get(f)) for f in FIELDS}
                continue
            rk = _row_key(r, raw)
            if rk in seen:
                continue
            seen.add(rk)
            if k not in agg:
                agg[k] = dict(key=k, raw=raw.strip(), cn='', **blank())
                order.append(k)
            a = agg[k]
            for f in FIELDS:
                a[f] += pull_lx.num(r.get(f))
            if not a['cn'] and r.get('localize_query'):
                a['cn'] = str(r['localize_query']).strip()
        if verbose:
            sys.stderr.write('  %s %s page %d -> %d rows (cum %d)\n'
                             % (date_str, tool_id, page, len(rows), len(agg)))
        if len(rows) < page_size:
            break
    return [agg[k] for k in order], total


def daterange(start, end):
    d = datetime.date.fromisoformat(start)
    e = datetime.date.fromisoformat(end)
    while d <= e:
        yield d.isoformat()
        d += datetime.timedelta(days=1)


# ---------------------------------------------------------------- 输出
def write_csv(path, header, rows, first, extra=None):
    """导出 CSV：6 数据列 + 四派生列（必需）+ 可选附加列。"""
    for col in PERF_CSV_TAIL.split(','):
        assert col in header, '导出表头必须包含 %s' % col
    with io.open(path, 'w', encoding='utf-8-sig', newline='') as f:
        f.write(header + '\n')
        for r in rows:
            d = derived(r)
            line = '%s,%d,%s,%s,%d,%d,%s,%s,%s,%s' % (
                '"%s"' % str(first(r)).replace('"', '""'), int(r['orders']),
                num(r['spends']), num(r['sales']), int(r['impressions']), int(r['clicks']),
                fmt(d['cpc'], 2, ''), fmt(d['ctr'], 2, ''),
                fmt(d['cvr'], 2, ''), fmt(d['acos'], 2, ''))
            if extra:
                line += ',' + extra(r)
            f.write(line + '\n')


def next_version(out_dir, code):
    """扫描采集目录（含历史文件/月报）取 <Code>_V###_ 最大号 +1，首跑 001。"""
    best = 0
    pat = re.compile(r'^%s_V(\d{3})_' % re.escape(code))
    for root, dirs, files in os.walk(out_dir):
        depth = os.path.relpath(root, out_dir).count(os.sep)
        if depth > 1:
            dirs[:] = []
            continue
        for fn in files:
            m = pat.match(fn)
            if m:
                best = max(best, int(m.group(1)))
    return 'V%03d' % (best + 1)


def row_md(text, r, extra=''):
    d = derived(r)
    return '| `%s` | %d | %s | %s | %d | %d | %s | %s | %s | %s |%s' % (
        str(text).replace('|', '\\|'), int(r['orders']), fmt(r['spends']), fmt(r['sales']),
        int(r['impressions']), int(r['clicks']), fmt(d['cpc']), fmt(d['acos'], 1),
        fmt(d['ctr']), fmt(d['cvr']), extra)


def hdr(label, tail=''):
    return ('| %s | 订单 | 花费$ | 销售额$ | 曝光量 | 点击量 | CPC | ACOS%% | CTR%% | CVR%% |%s\n'
            '|---|---|---|---|---|---|---|---|---|---|%s' % (label, tail, '---|' * tail.count('|')))


# ---------------------------------------------------------------- 主流程
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--code', required=True)
    ap.add_argument('--name', default='')
    ap.add_argument('--profile-id', required=True)
    ap.add_argument('--portfolio-ids', default='')
    ap.add_argument('--campaign-ids', default='')
    ap.add_argument('--start'); ap.add_argument('--end')
    ap.add_argument('--days', '--window', dest='days', type=int, default=14,
                    help='统计天数，默认 14（配合 --auto-window 或只给 --end 使用）')
    ap.add_argument('--auto-window', action='store_true')
    ap.add_argument('--out-dir', required=True)
    ap.add_argument('--store', default='')
    ap.add_argument('--sid', default='')
    ap.add_argument('--campaign-count', default='')
    ap.add_argument('--no-keyword', action='store_true', help='跳过关词层报表（只出搜索词）')
    ap.add_argument('--dry-run', action='store_true')
    a = ap.parse_args()

    if not a.end:
        if not (a.auto_window or a.start):
            ap.error('必须给 --start/--end，或 --end + --days，或加 --auto-window')
        # 北京时间减 1 天 ≈ 美国站最近一个完整自然日（保守口径，绝不含美国当天）
        a.end = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
    if not a.start:
        a.start = (datetime.date.fromisoformat(a.end)
                   - datetime.timedelta(days=a.days - 1)).isoformat()
    days = (datetime.date.fromisoformat(a.end) - datetime.date.fromisoformat(a.start)).days + 1
    if days != a.days:
        sys.stderr.write('窗口实际 %d 天（参数 %d 天），按实际窗口执行\n' % (days, a.days))
        a.days = days

    tag = '%s-%s' % (a.start.replace('-', ''), a.end.replace('-', ''))
    base = {'profile_ids': [a.profile_id]}
    if a.portfolio_ids:
        base['portfolio_id'] = [x.strip() for x in a.portfolio_ids.split(',') if x.strip()]
    st_base = dict(base, group_type='query', search_type='query', with_translation=1)
    # 关键词报表必须按文本聚合（默认 keyword_id 会把同词多投放拆成多行），sort_field/sort_type 也已改为必填
    kw_base = dict(base, group_type='keyword_text')

    sys.stderr.write('窗口 %s ~ %s（%d 天，逐日取数）\n' % (a.start, a.end, a.days))

    day_rows, day_tot, daily = [], {}, []
    kw_day_rows = []
    for d in daterange(a.start, a.end):
        rows, total = pull_day('ad_campaign_search_term_report', 'query', d, st_base)
        day_tot[d] = total
        s = summary(rows)
        s['date'] = d
        s['won'] = len([r for r in rows if r['orders'] > 0])
        daily.append(s)
        for r in rows:
            day_rows.append(dict(r, date=d))
        if not a.no_keyword:
            kws, _ = pull_day('ad_campaign_keyword_report', 'keyword_text', d, kw_base, verbose=False)
            for r in kws:
                kw_day_rows.append(dict(r, date=d))

    # ---- 汇总层（跨天按词合并）
    def merge(rows_with_date):
        acc, order = {}, []
        for r in rows_with_date:
            k = r['key']
            if k not in acc:
                acc[k] = dict(r, **blank(), order_days=0, last_order='')
                acc[k]['orders'] = 0.0
                order.append(k)
            t = acc[k]
            add(t, r)
            if r['orders'] > 0:
                t['order_days'] += 1
                t['last_order'] = max(t['last_order'], r['date'])
        return [acc[k] for k in order]

    st_all = merge(day_rows)
    kw_all = merge(kw_day_rows)
    asin_rows = [r for r in st_all if ASIN_RE.match(r['key'])]
    st_rows = [r for r in st_all if not ASIN_RE.match(r['key'])]
    srt = lambda rs: sorted(rs, key=lambda r: (-r['orders'], -r['spends']))
    st_rows, kw_rows, asin_rows = srt(st_rows), srt(kw_all), srt(asin_rows)
    kw_won = [r for r in kw_rows if r['orders'] > 0]

    S, K, A = summary(st_rows), summary(kw_won), summary(asin_rows)
    print('搜索词 %d（有单 %d，有单天数≥1）/ 关键词 %d（有单 %d）/ ASIN形词 %d（有单 %d）' % (
        len(st_rows), len([r for r in st_rows if r['orders'] > 0]),
        len(kw_rows), len(kw_won), len(asin_rows),
        len([r for r in asin_rows if r['orders'] > 0])))
    if a.dry_run:
        print('[dry-run] 未写文件')
        return

    os.makedirs(a.out_dir, exist_ok=True)
    ver = next_version(a.out_dir, a.code)
    ddir = os.path.join(a.out_dir, '_raw', '日分_%s' % tag)   # 必须放 _raw：避免被 kwlib 当 st 层双计
    os.makedirs(ddir, exist_ok=True)

    f_st = '%s_%s_搜索词_%d天_%s.csv' % (a.code, ver, a.days, tag)
    f_kw = '%s_%s_出单关键词_%d天_%s.csv' % (a.code, ver, a.days, tag)
    f_as = '%s_%s_出单ASIN形词_%d天_%s.csv' % (a.code, ver, a.days, tag)
    f_md = '%s_%s_%d天搜索词报告_%s.md' % (a.code, ver, a.days, tag)

    # 1) 全量搜索词汇总（含零单，指令 23 的 ④）
    write_csv(os.path.join(a.out_dir, f_st),
              '搜索词,订单,花费$,销售额$,曝光量,点击量,' + PERF_CSV_TAIL + ',有单天数,最后出单日',
              st_rows, lambda r: r['raw'],
              extra=lambda r: '%d,%s' % (r['order_days'], r['last_order'] or ''))
    # 2) 关键词层出单子集（指令 23 的 ③）
    write_csv(os.path.join(a.out_dir, f_kw),
              '关键词,订单,花费$,销售额$,曝光量,点击量,' + PERF_CSV_TAIL,
              kw_won, lambda r: r['raw'])
    # 3) ASIN 形词
    with io.open(os.path.join(a.out_dir, f_as), 'w', encoding='utf-8-sig', newline='') as f:
        f.write('ASIN,原始搜索词,订单,花费$,销售额$,曝光量,点击量,' + PERF_CSV_TAIL + '\n')
        for r in asin_rows:
            d = derived(r)
            f.write('%s,%s,%d,%s,%s,%d,%d,%s,%s,%s,%s\n' % (
                r['key'].upper(), r['raw'], int(r['orders']), num(r['spends']), num(r['sales']),
                int(r['impressions']), int(r['clicks']), fmt(d['cpc'], 2, ''),
                fmt(d['ctr'], 2, ''), fmt(d['cvr'], 2, ''), fmt(d['acos'], 2, '')))

    # 4) 日分文件（放 _raw/日分_<窗口>/）
    with io.open(os.path.join(ddir, '搜索词日分.csv'), 'w', encoding='utf-8-sig', newline='') as f:
        f.write('日期,搜索词,订单,花费$,销售额$,曝光量,点击量,' + PERF_CSV_TAIL + '\n')
        for r in sorted(day_rows, key=lambda r: (r['date'], -r['spends'])):
            d = derived(r)
            f.write('%s,"%s",%d,%s,%s,%d,%d,%s,%s,%s,%s\n' % (
                r['date'], str(r['raw']).replace('"', '""'), int(r['orders']),
                num(r['spends']), num(r['sales']), int(r['impressions']), int(r['clicks']),
                fmt(d['cpc'], 2, ''), fmt(d['ctr'], 2, ''), fmt(d['cvr'], 2, ''),
                fmt(d['acos'], 2, '')))
    with io.open(os.path.join(ddir, '每日汇总.csv'), 'w', encoding='utf-8-sig', newline='') as f:
        f.write('日期,搜索词数,有单词数,曝光量,点击量,花费$,销售额$,订单,CPC$,CTR%,CVR%,ACOS%\n')
        for s in daily:
            d = derived(s)
            f.write('%s,%d,%d,%d,%d,%s,%s,%d,%s,%s,%s,%s\n' % (
                s['date'], s['n'], s['won'], int(s['impressions']), int(s['clicks']),
                num(s['spends']), num(s['sales']), int(s['orders']),
                fmt(d['cpc'], 2, ''), fmt(d['ctr'], 2, ''),
                fmt(d['cvr'], 2, ''), fmt(d['acos'], 2, '')))

    # 5) 汇总 md
    L = ['# %s 近 %d 天广告搜索词报告（按天统计）\n' % (a.code, a.days),
         '> **由 651 指令 25 自动生成**，作为词库初始采集源文件（全量搜索词含零单）。',
         '> 生成时间：%s（本地时区）\n' % datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
         '## 一、统计口径\n', '| 项目 | 值 |', '|---|---|',
         '| 统计窗口 | **%s ~ %s（美国站 %d 个完整自然日，逐日取数）** |' % (a.start, a.end, a.days),
         '| 纳入范围 | %s |' % (('%s 全部 %s 个活动' % (a.code, a.campaign_count)) if a.campaign_count
                                else '%s 全部现役广告组合并集' % a.code),
         '| Portfolio ID | %s |' % (a.portfolio_ids.replace(',', ' / ') or '—'),
         '| 店铺 / profile | %s / sid %s / profile_id %s |' % (a.store or '—', a.sid or '—', a.profile_id),
         '| 数据来源 | 领星 MCP `ad_campaign_search_term_report`、`ad_campaign_keyword_report`（**逐日单日查询**） |',
         '| 词范围 | **全部搜索词，含零单**（不再用 `category=HasDeal` 过滤，出单与否本地按 orders>0 判） |',
         '| 去重规则 | 行级唯一键 = 归一化词 + campaign_id + ad_group_id + keyword_id/target_id；分页边界重复行丢弃不累加 |',
         '| 派生指标 | CPC=花费÷点击、ACOS=花费÷销售额、CTR=点击÷曝光、CVR=订单÷点击，**全部现算**，分母 0 留空 |',
         '| 跨产品取数 | **禁止**。本文件仅含 %s 数据 |\n' % a.code,
         '## 二、逐日汇总（按天统计）\n',
         '| 日期 | 搜索词数 | 有单词数 | 曝光量 | 点击量 | 花费$ | 订单 | 销售额$ | CPC | CVR% | ACOS% |',
         '|---|---|---|---|---|---|---|---|---|---|---|']
    for s in daily:
        d = derived(s)
        L.append('| %s | %d | %d | %d | %d | %s | %d | %s | %s | %s | %s |' % (
            s['date'], s['n'], s['won'], int(s['impressions']), int(s['clicks']),
            fmt(s['spends']), int(s['orders']), fmt(s['sales']),
            fmt(d['cpc']), fmt(d['cvr']), fmt(d['acos'], 1)))
    T = summary(st_rows + asin_rows)      # 合计＝搜索词层 + ASIN 形词层，口径与对账一致
    L.append('| **合计（去重后）** | %d | %d | %d | %d | **%s** | **%d** | **%s** | %s | %s | %s |' % (
        T['n'], len([r for r in st_rows + asin_rows if r['orders'] > 0]),
        int(T['impressions']), int(T['clicks']), fmt(T['spends']),
        int(T['orders']), fmt(T['sales']),
        fmt(T['cpc']), fmt(T['cvr']), fmt(T['acos'], 1)))

    # 趋势要点
    cost_days = sorted([s for s in daily if s['spends'] > 0], key=lambda s: -s['spends'])
    L += ['', '**按天要点**：',
          '- 花费最高日：%s（$%s / %d 单 / %d 词有单）' % (
              (cost_days[0]['date'], fmt(cost_days[0]['spends']), int(cost_days[0]['orders']),
               cost_days[0]['won']) if cost_days else ('—', '—', 0, 0)),
          '- 零单日：%s' % (', '.join(s['date'] for s in daily if s['orders'] == 0) or '无'),
          '- 花费前 3 日占比：%s' % (
              ('%.1f%%' % (sum(s['spends'] for s in cost_days[:3]) /
                           (S['spends'] + A['spends']) * 100)
               if (S['spends'] + A['spends']) else '—')),
          '- 全窗口有单搜索词 %d 个，其中出单 ≥2 天 %d 个\n' % (
              len([r for r in st_rows if r['orders'] > 0]),
              len([r for r in st_rows if r['order_days'] >= 2]))]

    L += ['## 三、窗口总览\n',
          '| 层 | 词数 | 订单 | 花费$ | 销售额$ | 曝光量 | 点击量 | CPC | ACOS% | CTR% | CVR% |',
          '|---|---|---|---|---|---|---|---|---|---|---|']
    for name, s in [('搜索词（已剔 ASIN 形词）', S), ('关键词（仅出单，对应 ③ CSV）', K), ('ASIN形词', A)]:
        L.append('| %s | %d | %d | %s | %s | %d | %d | %s | %s | %s | %s |' % (
            name, s['n'], int(s['orders']), fmt(s['spends']), fmt(s['sales']),
            int(s['impressions']), int(s['clicks']), fmt(s['cpc']), fmt(s['acos'], 1),
            fmt(s['ctr']), fmt(s['cvr'])))

    if day_tot:
        t_o = sum((v or {}).get('orders', 0) for v in day_tot.values())
        t_s = sum((v or {}).get('spends', 0) for v in day_tot.values())
        t_sale = sum((v or {}).get('sales', 0) for v in day_tot.values())
        L += ['', '**对账（防漏）**：接口逐日汇总行合计 %d 单 / $%s / 销售额 $%s；'
              '本报告逐词聚合（搜索词 + ASIN 形词）%d 单 / $%s / 销售额 $%s，差 %d 单 / $%s。'
              '订单数必须一致，不一致即有整行遗漏须重取；花费差额属报表口径差（无搜索词可归的花费），'
              '**不得用差额反推或补进任何词**。\n' % (
                  t_o, fmt(t_s), fmt(t_sale), S['orders'] + A['orders'],
                  fmt(S['spends'] + A['spends']), fmt(S['sales'] + A['sales']),
                  int(nz(t_o - S['orders'] - A['orders'])),
                  fmt(nz(t_s - S['spends'] - A['spends'])))]

    won = [r for r in st_rows if r['orders'] > 0]
    L += ['## 四、有出单的搜索词（%d 词）\n' % len(won),
          '> **已被市场验证的真实成交词**，词库优先级最高；出单但 ACOS 高的词优先做降价处理而非直接否定。\n',
          hdr('搜索词', ' 有单天数 | 最后出单日 |')]
    L += [row_md(r['raw'], r, ' %d | %s |' % (r['order_days'], r['last_order'] or '—')) for r in won] + ['']

    zero = sorted([r for r in st_rows if r['orders'] == 0 and r['spends'] >= 3], key=lambda r: -r['spends'])
    L += ['## 五、高花费零成交搜索词（花费 ≥ $3，%d 词，列前 40）\n' % len(zero),
          '> **否词候选第一来源**。点击 ≥5 且 CTR 正常却零单 → 多半是相关性或 Listing 问题，先别一刀切否定。\n',
          hdr('搜索词')]
    L += [row_md(r['raw'], r) for r in zero[:40]] + ['']

    hi = sorted([r for r in st_rows if r['clicks'] == 0 and r['impressions'] >= 200],
                key=lambda r: -r['impressions'])
    L += ['## 六、高曝光零点击搜索词（曝光 ≥ 200 且 0 点击，%d 词，列前 30）\n' % len(hi)]
    if hi:
        L += ['> 曝光高却零点击 → 相关性 / 主图 / 价格 三选一，否定前先确认是否同类目。\n',
              hdr('搜索词')]
        L += [row_md(r['raw'], r) for r in hi[:30]] + ['']
    else:
        # 硬规则（SKILL.md 指令 26 同款）：接口按「有点击」出词，0 词 ≠ 没有零点击词。
        L += ['> **本窗口 0 词不代表没有零点击词**：`ad_campaign_search_term_report` 只按「有点击」出词，'
              '纯曝光零点击的搜索词不会出现在本报表里。要拿零点击词，必须另按曝光维度筛选拉取，'
              '**不得把这一节读成「没有零点击词」**。\n']

    L += ['## 七、关键词层有出单词（%d 词）\n' % len(kw_won),
          '> 关键词层是**投放实体**，搜索词层是**用户实际输入**；两层词形不同但指向同一需求，建库按归一化词合并。\n',
          hdr('关键词')]
    L += [row_md(r['raw'], r) for r in kw_won] + ['']

    awon = [r for r in asin_rows if r['orders'] > 0]
    L += ['## 八、ASIN 形词（%d 个，其中 %d 个有出单）\n' % (len(asin_rows), len(awon)),
          '> 由自动/商品投放触发，**不进关键词词库**，转 **E 层商品投放**素材。\n']
    if awon:
        L += ['**有出单**\n', hdr('ASIN')]
        L += [row_md(r['key'].upper(), r) for r in awon] + ['']
    L += ['**其余花费 TOP 20**\n', hdr('ASIN')]
    L += [row_md(r['key'].upper(), r) for r in [x for x in asin_rows if x['orders'] == 0][:20]]

    L += ['', '---\n', '## 九、文件清单\n', '| 文件 | 用途 | 说明 |', '|---|---|---|',
          '| `%s` | 指令 23 的 ④ 权威输入 | 全量搜索词 %d 词（含零单），10 列 + 有单天数/最后出单日 |' % (f_st, len(st_rows)),
          '| `%s` | 指令 23 的 ③ 输入 | 关键词层出单 %d 词 |' % (f_kw, len(kw_won)),
          '| `%s` | E 层商品投放素材 | %d 个 ASIN |' % (f_as, len(asin_rows)),
          '| `_raw/日分_%s/搜索词日分.csv` | 按天统计明细 | 一行 = 一天 × 一个词，%d 行 |' % (tag, len(day_rows)),
          '| `_raw/日分_%s/每日汇总.csv` | 按天汇总 | 一行 = 一天，%d 行 |' % (tag, len(daily)), '',
          '> 日分文件刻意放在 `_raw/` 下：它同样含「搜索词」列，若留在顶层会被建库脚本判成搜索词层源文件，与汇总件重复相加（双计）。',
          '> ①②（ERP 排名范围、H10 Cerebro）仍需手工导出放入本目录，脚本无法代劳。',
          '> 同窗口/重叠窗口的搜索词层 CSV 只能保留一份，旧件请移入 `历史文件/`。']

    io.open(os.path.join(a.out_dir, f_md), 'w', encoding='utf-8').write('\n'.join(L))
    print('版本 %s，已写入 %s' % (ver, a.out_dir))
    for f in (f_st, f_kw, f_as, f_md):
        print('  -', f)
    print('  - _raw/日分_%s/(搜索词日分.csv, 每日汇总.csv)' % tag)


if __name__ == '__main__':
    main()
