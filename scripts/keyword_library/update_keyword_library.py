# -*- coding: utf-8 -*-
"""词库增量更新（651 指令 24 通用版）

把 `09_广告日志/01 词库管理/词库更新-来源文件/` 下**尚未处理过**的新文件，
按文件日期顺序合并进主库 `<Code>_初始词库.xlsx`；再用领星 MCP 拉回的补数
JSON 覆盖排名/实证字段，产出更新后的主库 + 一份变更记录。

用法（示例）：
  # 1) 只看有哪些新文件、会新增多少词（不写任何文件）
  python update_keyword_library.py --code {Code} \
      --lib "E:/.../09_广告日志/01 词库管理/{Code}_初始词库.xlsx" \
      --src-dir "E:/.../09_广告日志/01 词库管理/词库更新-来源文件" \
      --state "E:/.../09_广告日志/01 词库管理/.kwlib_update_state.json" \
      --dry-run

  # 2) 正式更新（可同时带领星补数）
  python update_keyword_library.py --code {Code} --lib ... --src-dir ... \
      --lx-json "_tmp/lx_kw_{Code}_20261102.json" \
      --target-acos 30 --breakeven-acos 51 --price 15.99

设计要点（写给下一个人）
  1. **只处理新文件**：以 MD5 为水位线，处理过的文件不会重复计算；水位线在
     `.kwlib_update_state.json`，可手工删除某条以重放。
  2. **数据列自动更新、决策列默认不动**：新文件带更新的搜索量/竞争/排名时覆盖
     数据列；`建议匹配/建议层级/优先级/建议动作/备注/自己表现/出单归属`属于
     已下过的判断，只输出「重判建议」对照，需 `--rejudge` 才改。
  3. **领星补数只写排名与实证**：领星 MCP 没有 ABA 接口，ABA 两列只能由来源文件
     自带列提供；脚本不推算、不冒充。
  4. 主库更新前先备份到同目录 `历史文件/`，写临时文件再复制（WPS 占用时另存）。
"""
import argparse
import collections
import csv
import datetime
import glob
import hashlib
import io
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import openpyxl

import kwlib as L
import build_keyword_library as B
from kwlib_translate import translate

# 表头 → kwlib row 字段（读旧库用；未列出的列读回时丢弃）
HDR2KEY = {
    '关键词': 'keyword',
    '类型': 'kind',            # 2026-11-02 新增：关键词 / 产品（ASIN）
    '中文释义': 'cn',
    '词主题': 'theme',
    '词长': 'wordn',
    '来源': 'source',
    '月搜索量': 'sv',
    '市场搜索量': 'sv',        # 2026-11-02 用户定：全站口径的搜索量加「市场」前缀（其余列不改）
    '对标月搜索量': 'sv',      # 旧版表头兼容，勿删
    '搜索量趋势%': 'sv_trend',
    '市场月出单': 'units',      # 旧版表头兼容，勿删
    '市场需求档': 'bench_tier',  # 旧版表头兼容，勿删
    '对标月出单': 'units',      # 旧版表头（46 列之前）兼容，勿删
    '对标月销量': 'units',      # 旧版表头（35 列之前）兼容，勿删
    '对标需求档': 'bench_tier',  # 旧版表头兼容，勿删
    'CPR': 'cpr',
    'CerebroIQ': 'iq',
    # 排名：2026-11-02 起本品 / 对标严格分列。旧表头的「自然排名/广告排名」当年写的是
    # **对标产品**排名（见 V002 建库记录遗留第 5 条），故旧表头一律映射到对标侧，不得回填到本品。
    '本品自然排名': 'rank_org',
    '本品广告排名': 'rank_ad',
    '对标自然排名': 'rank_org_bench',
    '对标广告排名': 'rank_ad_bench',
    '自然排名': 'rank_org_bench',
    '广告排名': 'rank_ad_bench',
    '竞品数': 'comp_num',
    '广告推广ASIN数': 'ad_asins',
    '标题密度': 'title_density',
    'ERP建议竞价': 'erp_bid',
    'H10建议出价': 'h10_bid',
    '综合建议Bid': 'sug_bid',
    '竞争强度': 'competition',
    '相关度': 'relevance',
    'ERP原标签': 'erp_tag',
    'ERP词标签': 'erp_tag',
    '建议匹配': 'm',
    '建议层级': 'l',
    '优先级': 'p',
    '出单归属': 'order_owner',
    '自己14天订单': 'perf_orders',
    '自己14天花费$': 'perf_spends',
    '自己14天ACOS%': 'perf_acos',
    '自己14天曝光': 'perf_impr',
    '自己14天点击': 'perf_clicks',
    '自己14天CPC$': 'perf_cpc',
    '自己14天CTR%': 'perf_ctr',
    '自己14天CVR%': 'perf_cvr',
    # ③对标 14 天（2026-11-02 起由对标产品搜索词报告填充，属**保留列**，更新不得清空）
    '对标14天曝光': 'bench_impr',
    '对标14天点击': 'bench_clicks',
    '对标14天出单': 'bench_orders',
    '对标14天CTR%': 'bench_ctr',
    '对标14天CVR%': 'bench_cvr',
    '对标14天销售$': 'bench_sales',
    '对标14天ACOS%': 'bench_acos',
    '自己表现': 'h',
    '建议动作': 'a',
    '备注': 'n',
    'ABA搜索频率排名': 'aba_rank',
    'ABA月搜索频次': 'aba_freq',
    # 投放标注（指令 25 回写；读旧表时这些列可能不存在，缺失即走 ROW_DEFAULTS）
    '投放状态': 'launch_state',
    '投放活动': 'launch_campaign',
    '投放广告组': 'launch_adgroup',
    '投放Bid$': 'launch_bid',
    '投放匹配': 'launch_match',
    '建投日期': 'launch_date',
    # 精准层排他锁（2026-11-02 用户要求）：填活动组号如 A-01，未选留空；
    # 填入即视为被该精准活动占用，挑词只从空值行选。**属用户标注，任何更新不得覆盖/清空**
    '所属精准活动': 'launch_owner',   # 旧名兼容读取
    '精准归属序号': 'launch_owner',   # 新名（2026-11-02 精简版 ⑤归属模块首列）
    '广告说明': 'owner_note',
    '词打标签': 'word_tag',
}

# 允许被新来源/领星数据覆盖的「数据列」
DATA_KEYS = ('cn', 'theme', 'wordn', 'sv', 'sv_trend', 'units', 'bench_tier', 'cpr', 'iq',
             'rank_org', 'rank_ad', 'rank_org_bench', 'rank_ad_bench',
             'comp_num', 'ad_asins', 'title_density',
             'erp_bid', 'h10_bid', 'sug_bid', 'competition', 'relevance', 'erp_tag',
             'erp_tag_bench',
             'aba_rank', 'aba_freq')

# 决策列：默认保留主库值
DECIDE_KEYS = ('m', 'l', 'p', 'h', 'a', 'n', 'order_owner')

ROW_DEFAULTS = {
    'keyword': '', 'kind': '', 'cn': '', 'theme': '', 'wordtype': '', 'wordn': 0, 'source': '',
    'sv': 0.0, 'sv_erp': 0.0, 'sv_h10': 0.0, 'sv_trend': 0.0,
    'units': 0.0, 'bench_tier': '无', 'erp_cpr8': 0.0, 'iq': 0.0,
    'rank_org': 0.0, 'rank_ad': 0.0, 'rank_org_bench': 0.0, 'rank_ad_bench': 0.0,
    'comp_num': 0.0, 'ad_asins': None,
    'title_density': 0.0, 'cpr': 0.0, 'erp_bid': 0.0, 'erp_bid_lo': 0.0, 'erp_bid_hi': 0.0,
    'h10_bid': 0.0, 'h10_bid_lo': 0.0, 'h10_bid_hi': 0.0, 'sug_bid': 0.0,
    'competition': '', 'relevance': '', 'rel_reason': '', 'erp_tag': '', 'erp_tag_bench': '',
    'record_date': '',
    'perf_orders': 0.0, 'perf_spends': 0.0, 'perf_sales': 0.0, 'perf_src': '',
    'perf_impr': 0.0, 'perf_clicks': 0.0, 'perf_cpc': 0.0, 'perf_ctr': 0.0, 'perf_cvr': 0.0,
    # ③对标 14 天（对标产品搜索词报告）：数据列，但属保留列——只从旧库读回，不被新来源覆盖
    'bench_impr': 0.0, 'bench_clicks': 0.0, 'bench_orders': 0.0,
    'bench_ctr': None, 'bench_cvr': None, 'bench_acos': None,
    'bench_spends': 0.0, 'bench_sales': 0.0, 'bench_src_type': '',
    'order_owner': '都无', 'aba_rank': 0.0, 'aba_freq': 0.0,
    # 投放标注（指令 25 建广告后回写，是「词已投到哪」的唯一台账）
    'launch_state': '未投', 'launch_campaign': '', 'launch_adgroup': '',
    'launch_bid': None, 'launch_match': '', 'launch_date': '',
    # 精准层排他锁：''=未选可选；填了即被该精准活动占用
    'launch_owner': '', 'owner_note': '', 'word_tag': '',
    'm': '-', 'l': '不投', 'p': 'P3', 'h': '无出单', 'a': '', 'n': '',
}


# ---------------- 基础工具 ----------------

def nz(v, default=None):
    """空值归一：None / '' / 'nan' / 'NaN' / '-' / '—' 都算空"""
    if v is None:
        return default
    if isinstance(v, str):
        s = v.strip()
        if s in ('', '-', '—', 'nan', 'NaN', 'None', 'N/A', 'n/a'):
            return default
    return v


def md5_of(path, chunk=1 << 20):
    h = hashlib.md5()
    with open(path, 'rb') as fp:
        while True:
            b = fp.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


DATE_PAT = re.compile(r'(20\d{2})[-_.年]?(\d{1,2})[-_.月]?(\d{1,2})')


def file_date(path):
    """文件名里的日期优先（用户按日期命名），取不到用 mtime"""
    m = DATE_PAT.search(os.path.basename(path))
    if m:
        try:
            return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            pass
    return datetime.date.fromtimestamp(os.path.getmtime(path))


def _convert_xlsx(path, out_dir):
    """把 xlsx 来源转成 CSV（utf-8-sig）再走统一解析。返回 (csv_path, kind) 或 None。

    表头在前 5 行内定位；kind 由表头内容判断，与 kwlib._sniff_kind 同一套关键词。
    """
    try:
        wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws = wb[wb.sheetnames[0]]
        grid = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            grid.append([('' if v is None else str(v)) for v in row])
            if i >= 4:
                break
        wb.close()
        if not grid:
            return None
        hi = 0
        for i, row in enumerate(grid):
            if any(('关键词' in c) or ('搜索词' in c) for c in row):
                hi = i
                break
        hdr = grid[hi]
        joined = ' '.join(hdr)
        if '关键词英文' in joined:
            kind = 'erp'
        elif '关键词词组' in joined:
            kind = 'h10'
        elif '搜索词' in joined:
            kind = 'st'
        elif '关键词' in joined:
            kind = 'kw'
        else:
            return None
        os.makedirs(out_dir, exist_ok=True)
        dst = os.path.join(out_dir, os.path.splitext(os.path.basename(path))[0] + '.csv')
        wb2 = openpyxl.load_workbook(path, data_only=True, read_only=True)
        ws2 = wb2[wb2.sheetnames[0]]
        with io.open(dst, 'w', encoding='utf-8-sig', newline='') as fp:
            w = csv.writer(fp)
            for i, row in enumerate(ws2.iter_rows(values_only=True)):
                if i < hi:
                    continue
                w.writerow(['' if v is None else v for v in row])
        wb2.close()
        return dst, kind
    except Exception:
        return None


def read_state(path):
    if path and os.path.exists(path):
        try:
            with io.open(path, encoding='utf-8') as fp:
                return json.load(fp)
        except Exception:
            pass
    return {'code': '', 'processed': {}, 'last_run': '', 'last_total': 0}


def write_state(path, state):
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with io.open(path, 'w', encoding='utf-8') as fp:
        fp.write(json.dumps(state, ensure_ascii=False, indent=2))


# ---------------- 扫描待处理文件 ----------------

def scan_new_files(src_dir, state):
    """返回 (待处理文件列表, 已处理跳过列表)。递归子目录，跳过 Office 临时文件。"""
    new, seen = [], []
    if not src_dir or not os.path.isdir(src_dir):
        return new, seen
    done = state.get('processed') or {}
    for root, dirs, files in os.walk(src_dir):
        dirs[:] = [d for d in dirs if d not in ('历史文件', '历史', '.build')]
        for fn in files:
            if fn.startswith('~$') or fn.startswith('.'):
                continue
            p = os.path.join(root, fn)
            rel = os.path.relpath(p, src_dir)
            ext = os.path.splitext(fn)[1].lower()
            if ext in ('.xlsx', '.xlsm'):
                conv = _convert_xlsx(p, os.path.join(src_dir, '.build'))
                if not conv:
                    continue
                rd, kind = conv
            else:
                kind = L._sniff_kind(p)
                if not kind:
                    continue
                rd = p
            rec = {'path': rd, 'src': p, 'rel': rel, 'kind': kind,
                   'size': os.path.getsize(p), 'date': file_date(p)}
            rec['md5'] = md5_of(p)
            old = done.get(rel)
            if old and old.get('md5') == rec['md5']:
                seen.append(rec)
            else:
                new.append(rec)
    new.sort(key=lambda r: (r['date'], r['rel']))
    return new, seen


# ---------------- 逐文件读原始行并合并 ----------------

def _key_of_row(row, kind):
    """取行内关键词列（各来源列名不同）"""
    cands = ('关键词英文', '关键词词组', 'keyword', 'search_term', '搜索词', '关键词', 'query')
    for c in cands:
        if c in row:
            v = nz(row.get(c))
            if v:
                return L.clean(v)
    return ''


def read_raw(path, kind):
    """读单个来源文件为 {norm_keyword: raw_row}；不复制解析规则，只复用 kwlib 的读法。"""
    out = {}
    if kind == 'erp':
        txt = L._read_text(path)
        lines = [l for l in txt.split('\n') if l.strip()]
        if not lines:
            return out
        hdr = lines[0].rstrip('\r').split('\t')
        for l in lines[1:]:
            row = dict(zip(hdr, l.rstrip('\r').split('\t')))
            k = _key_of_row(row, kind)
            if k:
                out[k] = row
        return out
    if kind == 'h10':
        with io.open(path, encoding='utf-8-sig', errors='replace') as fp:
            for row in csv.DictReader(fp):
                k = _key_of_row(row, kind)
                if k:
                    out[k] = row
        return out
    # kw / st：出单关键词 / 搜索词 CSV（编码按 utf-8-sig → gbk 探测，国内导出常见 GBK）
    for row in csv.DictReader(io.StringIO(L._read_text(path))):
        k = _key_of_row(row, kind)
        if k:
            out[k] = row
    return out


def merge_raw(files):
    """按文件日期升序合并：后到的行覆盖先到的行（新数据盖旧数据）

    2026-11-02：ERP「排名范围」导出分两池 —— 本品（own_erp，写本品排名 + ERP词标签）
    与对标（erp，写对标排名）。沿用同一 read_raw 解析器，只在归类时分流，
    否则本品 mtime 更新会把对标排名整列覆盖掉（{Code} V002 就是这么错的）。
    """
    merged = {k: {} for k in ('erp', 'own_erp', 'h10', 'kw', 'st')}
    stats = collections.Counter()
    for f in files:
        rows = read_raw(f['path'], f['kind'])
        kind = f['kind']
        if kind == 'erp' and L.is_own_erp_file(f['path']):
            kind = 'own_erp'
            print('   [own_erp] 本品 ERP：%s' % os.path.basename(f['path']))
        merged[kind].update(rows)
        stats[kind] += len(rows)
        f['nrows'] = len(rows)
    return merged, stats


def dump_merged(merged, tmp_dir):
    """把合并结果写成 kwlib 能读的临时文件，返回 {erp/h10/kw/st: path}"""
    os.makedirs(tmp_dir, exist_ok=True)
    paths = {}
    for kind in ('erp', 'own_erp', 'h10', 'kw', 'st'):
        rows = merged[kind]
        if not rows:
            continue
        if kind in ('erp', 'own_erp'):
            hdr = []
            for r in rows.values():
                for c in r:
                    if c not in hdr:
                        hdr.append(c)
            p = os.path.join(tmp_dir, '_merge_%s.xls' % kind)
            with io.open(p, 'w', encoding='utf-8-sig', newline='') as fp:
                fp.write('\t'.join(hdr) + '\n')
                for r in rows.values():
                    fp.write('\t'.join(str(r.get(c, '') or '') for c in hdr) + '\n')
        else:
            p = os.path.join(tmp_dir, '_merge_%s.csv' % kind)
            hdr = []
            for r in rows.values():
                for c in r:
                    if c not in hdr:
                        hdr.append(c)
            with io.open(p, 'w', encoding='utf-8-sig', newline='') as fp:
                w = csv.DictWriter(fp, fieldnames=hdr, extrasaction='ignore')
                w.writeheader()
                for r in rows.values():
                    w.writerow({c: (r.get(c) or '') for c in hdr})
        paths[kind] = p
    return paths


# ---------------- 读主库 ----------------

def read_lib(path):
    """读主库「初始词库」页 → [row dict]；按表头名映射，缺列补默认值。"""
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb['初始词库'] if '初始词库' in wb.sheetnames else wb[wb.sheetnames[0]]
    hdr = [nz(c.value) for c in ws[1]]
    rows = []
    for r in ws.iter_rows(min_row=2, values_only=True):
        if not r or not nz(r[1] if len(r) > 1 else None):
            continue
        row = dict(ROW_DEFAULTS)
        for name, val in zip(hdr, r):
            key = HDR2KEY.get(name)
            if not key:
                continue
            v = nz(val)
            if key in ('wordn',):
                row[key] = int(v or 0)
            elif key in ('sv', 'units', 'cpr', 'iq', 'rank_org', 'rank_ad',
                         'rank_org_bench', 'rank_ad_bench', 'comp_num',
                         'title_density', 'erp_bid', 'h10_bid', 'sug_bid', 'perf_orders',
                         'perf_spends', 'perf_impr', 'perf_clicks', 'perf_cpc', 'perf_ctr',
                         'perf_cvr', 'aba_rank', 'aba_freq'):
                row[key] = float(v or 0)
            elif key == 'perf_acos':
                # ACOS 列是小数，回推销售额（表里不存销售额）
                try:
                    acos = float(v or 0)
                except Exception:
                    acos = 0.0
                sp = row.get('perf_spends') or 0.0
                row['perf_sales'] = (sp / acos) if acos > 0 else 0.0
            elif key == 'sv_trend':
                row[key] = float(v or 0) * 100
            elif key == 'ad_asins':
                row[key] = None if v is None else float(v)
            else:
                row[key] = v if v is not None else ''
        row['sv_trend'] = row.get('sv_trend') or 0.0
        if not row.get('wordn'):
            row['wordn'] = len(str(row.get('keyword') or '').split())
        row['order_owner'] = row.get('order_owner') or L.owner_label(
            row.get('perf_orders') or 0, row.get('units') or 0)
        rows.append(row)
    wb.close()
    return rows


# ---------------- 合并新旧 ----------------

def apply_launch(rows, launch):
    """指令 25 建广告后回写标注：把「词投到了哪个活动/广告组、出了多少 Bid」写进主库。

    只写标注六列，绝不动判定列（优先级 / 建议层级 / 建议匹配 / 建议动作 / 备注）——
    已投 ≠ 该提优先级，投放结果由后续指令 24 拉表现后再评。
    返回 [(keyword, old_state, new_state), ...] 供变更记录逐条留痕。
    """
    changed = []
    items = (launch or {}).get('items') or []
    if not items:
        return changed
    idx = {}
    for r in rows:
        idx.setdefault((r['keyword'] or '').strip().lower(), r)
    today = datetime.date.today().strftime('%Y-%m-%d')
    for it in items:
        k = (it.get('keyword') or '').strip().lower()
        r = idx.get(k)
        if not r:
            continue
        old = r.get('launch_state') or '未投'
        r['launch_state'] = it.get('state') or '已建-无位置'
        r['launch_campaign'] = it.get('campaign') or ''
        r['launch_adgroup'] = it.get('adgroup') or ''
        if nz(it.get('bid')) is not None:
            r['launch_bid'] = L.num(it.get('bid'))
        r['launch_match'] = it.get('match') or ''
        r['launch_date'] = it.get('date') or today
        changed.append((r['keyword'], old, r['launch_state']))
    return changed


def apply_lx(rows, lx, window_days):
    """领星补数：只写排名与自己侧实证，不动 ABA（除非 json 明确给，且标注来源）"""
    hit = collections.Counter()
    kws = (lx or {}).get('keywords') or {}
    if not kws:
        return hit
    idx = {r['keyword']: r for r in rows}
    for k, d in kws.items():
        r = idx.get(L.clean(k))
        if not r:
            hit['miss'] += 1
            continue
        if nz(d.get('rank_org')) is not None:
            r['rank_org'] = L.num(d.get('rank_org'))
            hit['rank_org'] += 1
        if nz(d.get('rank_ad')) is not None:
            r['rank_ad'] = L.num(d.get('rank_ad'))
            hit['rank_ad'] += 1
        # ABA：只在 json 明确带来源且给了值时才写（领星 MCP 目前无此接口）
        if nz(d.get('aba_rank')) is not None:
            r['aba_rank'] = L.num(d.get('aba_rank'))
            hit['aba_rank'] += 1
        if nz(d.get('aba_freq')) is not None:
            r['aba_freq'] = L.num(d.get('aba_freq'))
            hit['aba_freq'] += 1
        # 实证四件套：必须 14 天窗口，否则不覆盖（表头口径是「自己14天」）
        if any(nz(d.get(k2)) is not None for k2 in ('orders', 'spends', 'sales',
                                                    'clicks', 'impr', 'impressions')):
            if window_days and int(window_days) != 14:
                hit['perf_rejected'] += 1
            else:
                r['perf_orders'] = L.num(d.get('orders'))
                r['perf_spends'] = L.num(d.get('spends'))
                r['perf_sales'] = L.num(d.get('sales'))
                r['perf_clicks'] = L.num(d.get('clicks'))
                r['perf_impr'] = L.num(d.get('impr') if nz(d.get('impr')) is not None
                                       else d.get('impressions'))
                pm = L.perf_derive(r['perf_orders'], r['perf_clicks'], r['perf_impr'],
                                   r['perf_spends'], r['perf_sales'])
                r['perf_cpc'], r['perf_ctr'], r['perf_cvr'] = pm['cpc'], pm['ctr'], pm['cvr']
                r['perf_src'] = (lx or {}).get('source') or '领星'
                r['order_owner'] = L.owner_label(r['perf_orders'], r.get('units') or 0)
                r['h'] = hist_label(r['perf_orders'], r['perf_spends'], r['perf_sales'])
                hit['perf'] += 1
        hit['hit'] += 1
    return hit


def hist_label(orders, spends, sales):
    if orders <= 0:
        return '无出单'
    if not sales:
        return '有单无额'
    acos = spends / sales * 100
    if acos <= L.TARGET_ACOS / 2:
        return '高效'
    if acos <= L.TARGET_ACOS:
        return '达标'
    if acos <= L.BREAKEVEN_ACOS:
        return '超目标未亏'
    return '亏损'


def merge_into_lib(old_rows, new_rows, rejudge=False):
    """新来源词并入主库。返回 (rows, stat)"""
    idx = {r['keyword']: r for r in old_rows}
    stat = {
        'added': [], 'updated': [], 'changed_relevance': [], 'rejudge_suggest': [],
        'keep_decide': 0,
    }
    for nr in new_rows:
        k = nr['keyword']
        cur = idx.get(k)
        if cur is None:
            nr2 = dict(ROW_DEFAULTS)
            nr2.update(nr)
            m, l, p, h, a, n = L.decide(nr2)
            nr2.update({'m': m, 'l': l, 'p': p, 'h': h, 'a': a, 'n': n})
            if not nr2.get('cn') or re.search(r'[a-zA-Z]{2,}', nr2.get('cn') or ''):
                nr2['cn'] = 'ASIN 型号' if nr2['relevance'] == 'ASIN' else translate(k)
            nr2['order_owner'] = L.owner_label(nr2.get('perf_orders') or 0, nr2.get('units') or 0)
            idx[k] = nr2
            stat['added'].append(nr2)
            continue
        # 已有词：数据列有值才覆盖
        # 关键防坑：来源文件通常只带部分字段（如 H10 无自然排名、ERP 无竞品数），
        # 缺字段在 kwlib 里会落成 0 / 「数据缺失」。若照搬覆盖，会把主库已有的
        # 排名、竞争强度洗成 0。故：数值 0 与「数据缺失」一律视为「本次未提供」跳过。
        diff = []
        old_rel = cur.get('relevance')
        for key in DATA_KEYS:
            nv = nr.get(key)
            if nz(nv) is None:
                continue
            if isinstance(nv, bool):
                continue
            if isinstance(nv, (int, float)) and float(nv) == 0:
                continue
            if isinstance(nv, str) and nv in ('数据缺失', '未知', '无'):
                continue
            ov = cur.get(key)
            if isinstance(nv, float) or isinstance(ov, float):
                if abs(float(nv or 0) - float(ov or 0)) > 1e-9:
                    diff.append((key, ov, nv))
            elif nv != ov:
                diff.append((key, ov, nv))
            cur[key] = nv
        if nr.get('perf_orders') or nr.get('perf_spends') or nr.get('perf_sales'):
            for key in ('perf_orders', 'perf_spends', 'perf_sales'):
                cur[key] = nr.get(key) or 0
            cur['h'] = hist_label(cur['perf_orders'], cur['perf_spends'], cur['perf_sales'])
            cur['order_owner'] = L.owner_label(cur['perf_orders'], cur.get('units') or 0)
        if cur.get('relevance') != old_rel:
            stat['changed_relevance'].append((k, old_rel, cur.get('relevance')))
        if diff:
            stat['updated'].append((cur, diff))
        # 重判建议：数据变了 → 用同一套 decide 再判一次，与主库决策对照
        m, l, p, h, a, n = L.decide(cur)
        if rejudge:
            if (m, l, p) != (cur.get('m'), cur.get('l'), cur.get('p')):
                stat['rejudge_suggest'].append((k, (cur.get('m'), cur.get('l'), cur.get('p')),
                                                (m, l, p), '已应用'))
            cur.update({'m': m, 'l': l, 'p': p, 'h': h, 'a': a, 'n': n})
        elif (m, l, p) != (cur.get('m'), cur.get('l'), cur.get('p')):
            stat['rejudge_suggest'].append((k, (cur.get('m'), cur.get('l'), cur.get('p')),
                                            (m, l, p), '待确认'))
        else:
            stat['keep_decide'] += 1
    return list(idx.values()), stat


# ---------------- 变更记录 ----------------

def write_changelog(path, cfg, new_files, skipped, stat, before, after, lxhit, src_stats):
    def cnt(rows, key):
        return collections.Counter(r.get(key) for r in rows)

    order = {'P0': 0, 'P1': 1, 'P2': 2, 'P3': 3, '剔除': 4}
    L_ = []
    A = L_.append
    A('# %s 词库增量更新记录' % cfg['code'])
    A('')
    A('| 项 | 值 |')
    A('|---|---|')
    A('| 产品 | %s %s |' % (cfg['code'], cfg.get('name') or ''))
    A('| 执行时间 | %s |' % cfg['run_at'])
    A('| 主库文件 | `%s` |' % cfg['lib'])
    A('| 来源目录 | `%s` |' % cfg['src_dir'])
    A('| 处理新文件 | %d 个 |' % len(new_files))
    A('| 已处理跳过 | %d 个 |' % len(skipped))
    A('| 领星补数 | %s |' % (cfg.get('lx_json') or '本次未调用'))
    A('| 词库属性 | **持续维护记录，不归档**；每次更新在本目录留一份 md |')
    A('')

    A('## 一、本次处理的来源文件（按文件日期升序）')
    A('')
    if new_files:
        A('| 序号 | 文件 | 类型 | 文件日期 | 词数 | MD5 前 8 |')
        A('|---|---|---|---|---|---|')
        for i, f in enumerate(new_files, 1):
            A('| %d | `%s` | %s | %s | %d | `%s` |' % (
                i, f['rel'], f['kind'], f['date'], f.get('nrows', 0), f['md5'][:8]))
    else:
        A('_本次没有新文件（水位线内全部已处理）。_')
    A('')
    if src_stats:
        A('合并后各源词数：' + '｜'.join('%s %d' % (k, v) for k, v in src_stats.items()))
        A('')

    A('## 二、总量变化')
    A('')
    A('| 指标 | 更新前 | 更新后 | 变化 |')
    A('|---|---|---|---|')
    for label, key in [('总词数', None), ('P0', 'P0'), ('P1', 'P1'), ('P2', 'P2'),
                       ('P3', 'P3'), ('剔除', '剔除')]:
        if key is None:
            b, a = len(before), len(after)
        else:
            b, a = cnt(before, 'p')[key], cnt(after, 'p')[key]
        d = a - b
        A('| %s | %d | %d | %s |' % (label, b, a, ('+%d' % d) if d > 0 else ('%d' % d)))
    A('')
    A('新增 %d 词｜数据被刷新 %d 词｜相关度变化 %d 词' % (
        len(stat['added']), len(stat['updated']), len(stat['changed_relevance'])))
    A('')

    A('## 三、新增词（最多列 80 条，按搜索量降序）')
    A('')
    if stat['added']:
        add = sorted(stat['added'], key=lambda r: (-(r.get('sv') or 0), order.get(r.get('p'), 9)))
        A('| # | 关键词 | 中文 | 月搜索量 | 相关度 | 优先级 | 建议层级 | 建议动作 |')
        A('|---|---|---|---|---|---|---|---|')
        for i, r in enumerate(add[:80], 1):
            A('| %d | %s | %s | %s | %s | %s | %s | %s |' % (
                i, r['keyword'], r.get('cn') or '', ('%d' % (r.get('sv') or 0)),
                r.get('relevance') or '', r.get('p') or '', r.get('l') or '', r.get('a') or ''))
        if len(add) > 80:
            A('')
            A('_另有 %d 条未列出，见主库筛「来源」含本次日期。_' % (len(add) - 80))
        A('')
        A('新增词优先级分布：' + '｜'.join('%s %d' % (p, cnt(stat['added'], 'p')[p])
                                   for p in ('P0', 'P1', 'P2', 'P3', '剔除')))
    else:
        A('_无新增词。_')
    A('')

    A('## 四、数据被刷新的既有词（最多列 40 条）')
    A('')
    if stat['updated']:
        A('> 只改数据列（搜索量/竞争/排名/竞价/中文等），**决策列保持主库原值**。')
        A('')
        A('| # | 关键词 | 变化字段 | 变更 |')
        A('|---|---|---|---|')
        for i, (r, diff) in enumerate(stat['updated'][:40], 1):
            short = '、'.join(d[0] for d in diff[:6])
            detail = '；'.join('%s %s→%s' % (d[0], fmt(d[1]), fmt(d[2])) for d in diff[:3])
            A('| %d | %s | %s | %s |' % (i, r['keyword'], short, detail))
        if len(stat['updated']) > 40:
            A('')
            A('_另有 %d 条未列出。_' % (len(stat['updated']) - 40))
    else:
        A('_无。_')
    A('')

    A('## 五、相关度变化')
    A('')
    if stat['changed_relevance']:
        A('| 关键词 | 原相关度 | 新相关度 |')
        A('|---|---|---|')
        for k, o, n in stat['changed_relevance'][:60]:
            A('| %s | %s | %s |' % (k, o, n))
    else:
        A('_无。_')
    A('')

    A('## 六、重判建议（数据变了，但决策列没自动改）')
    A('')
    if stat['rejudge_suggest']:
        A('> 默认不动决策列，避免冲掉已下过的判断。需要按新数据重判时，加 `--rejudge` 重跑。')
        A('')
        A('| # | 关键词 | 原判定（匹配/层级/优先级） | 若重判为 | 状态 |')
        A('|---|---|---|---|---|')
        for i, (k, o, n, st) in enumerate(stat['rejudge_suggest'][:60], 1):
            A('| %d | %s | %s / %s / %s | %s / %s / %s | %s |' % (
                i, k, o[0], o[1], o[2], n[0], n[1], n[2], st))
        if len(stat['rejudge_suggest']) > 60:
            A('')
            A('_另有 %d 条未列出。_' % (len(stat['rejudge_suggest']) - 60))
    else:
        A('_无（本次数据变化未影响任何词的判定档位）。_')
    A('')

    A('## 七、领星补数')
    A('')
    if lxhit:
        A('| 项 | 命中数 |')
        A('|---|---|')
        for k, label in [('hit', '匹配到词库'), ('rank_org', '自然排名'), ('rank_ad', '广告排名'),
                         ('aba_rank', 'ABA 排名'), ('aba_freq', 'ABA 频次'),
                         ('perf', '自己侧 14 天实证'), ('perf_rejected', '实证被拒（窗口≠14天）'),
                         ('miss', '词库中不存在')]:
            if lxhit.get(k):
                A('| %s | %d |' % (label, lxhit[k]))
        A('')
        A('> **ABA 能力边界**：领星 MCP 当前无 ABA 搜索频率排名接口（2026-11-02 穷举核验），'
          'ABA 两列只能由来源文件自带列提供。自然/广告排名来自领星「关键词排名监控」，'
          '需该词已在监控列表内，否则为空。')
    else:
        A('_本次未调用领星补数。_')
    A('')

    A('## 八、水位线与下次执行')
    A('')
    A('本次已登记 %d 个文件的 MD5 到水位线，下次同名同内容文件自动跳过。'
      '重放某个文件请从状态文件删除对应条目。' % len(new_files))
    A('')
    os.makedirs(os.path.dirname(path) or '.', exist_ok=True)
    with io.open(path, 'w', encoding='utf-8') as fp:
        fp.write('\n'.join(L_) + '\n')
    return path


def fmt(v):
    if isinstance(v, float):
        if abs(v - round(v)) < 1e-9:
            return '{:,}'.format(int(round(v)))
        return '%.2f' % v
    return str(v) if v is not None else ''


# ---------------- 主流程 ----------------

def main(argv=None):
    ap = argparse.ArgumentParser(description='651 指令 24：词库增量更新')
    ap.add_argument('--code', required=True, help='产品代码，如 {Code}')
    ap.add_argument('--name', default='', help='产品简称（元数据）')
    ap.add_argument('--lib', required=True, help='主库 xlsx，或直接传 09_广告日志/01 词库管理 目录'
                                                 '（传目录时自动取 <Code>_V###_初始词库*.xlsx 中版本号最大的那份）')
    ap.add_argument('--src-dir', required=True, help='增量来源目录：09_广告日志/01 词库管理/词库更新-来源文件')
    ap.add_argument('--state', default='', help='水位线 json；缺省 <src-dir 上级>/.kwlib_update_state.json')
    ap.add_argument('--log-dir', default='', help='变更记录输出目录；缺省 <src-dir 上级>/03 词库更新记录')
    ap.add_argument('--profile', default='', help='产品画像 JSON；缺省 profiles/<Code>.json')
    ap.add_argument('--lx-json', default='', help='领星补数 JSON（由 MCP 拉取后落盘）')
    ap.add_argument('--lx-target-json', default='',
                    help='领星商品投放（竞品 ASIN）表现 JSON，由 pull_lx.py targets 产出')
    ap.add_argument('--launch-json', default='',
                    help='建广告回写标注 JSON：{"items":[{"keyword":..,"campaign":..,"adgroup":..,'
                         '"bid":..,"match":..,"date":..,"state":..}]}；给了就只做标注回写')
    ap.add_argument('--price', type=float, default=0.0)
    ap.add_argument('--target-acos', type=float, default=30.0)
    ap.add_argument('--breakeven-acos', type=float, default=51.0)
    ap.add_argument('--rejudge', action='store_true', help='按新数据重判决策列（默认不动）')
    ap.add_argument('--dry-run', action='store_true', help='只统计不写文件')
    args = ap.parse_args(argv)

    run_at = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    os.makedirs(os.path.dirname(os.path.abspath(args.lib)) or '.', exist_ok=True)
    parent = os.path.dirname(os.path.abspath(args.src_dir))
    state_path = args.state or os.path.join(parent, '.kwlib_update_state.json')
    log_dir = args.log_dir or os.path.join(parent, '03 词库更新记录')

    # 1) 画像与口径
    profile = args.profile
    if not profile:
        cand = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'profiles', '%s.json' % args.code)
        if os.path.exists(cand):
            profile = cand
    if profile and os.path.exists(profile):
        L.apply_profile(profile)
        print('PROFILE = %s' % profile)
    else:
        print('PROFILE = (通用兜底规则)')
    L.TARGET_ACOS = float(args.target_acos)
    L.BREAKEVEN_ACOS = float(args.breakeven_acos)

    # 2) 水位线内新文件
    state = read_state(state_path)
    new_files, skipped = scan_new_files(args.src_dir, state)
    print('新文件 %d 个 ｜ 已处理跳过 %d 个' % (len(new_files), len(skipped)))
    for f in new_files:
        print('  + [%s] %s  (%s)' % (f['kind'], f['rel'], f['date']))

    # 3) 主库（--lib 可传目录：2026-11-02 起产物名带时间戳，传目录时自动取最新那份）
    if os.path.isdir(args.lib):
        # 2026-11-02 起产物名带版本号 <Code>_V001_初始词库_…：优先取 V 号最大的那份；
        # 目录里只有无版本号的历史命名时，回退到「mtime 最新」。
        pat = re.compile(r'^%s_V(\d{3})_初始词库' % re.escape(args.code or ''))
        cand = [p for p in glob.glob(os.path.join(args.lib, '%s_*初始词库*.xlsx' % (args.code or '*')))
                if not os.path.basename(p).startswith('~$')]
        if not cand:
            print('!! 目录里没有主库：%s' % args.lib)
            return 2
        vers = [(int(pat.match(os.path.basename(p)).group(1)), p) for p in cand
                if pat.match(os.path.basename(p))]
        if vers:
            args.lib = max(vers)[1]
            print('主库自动取最高版本：%s' % os.path.basename(args.lib))
        else:
            args.lib = max(cand, key=os.path.getmtime)
            print('主库自动取最新（无版本号命名）：%s' % os.path.basename(args.lib))
    if not os.path.exists(args.lib):
        print('!! 主库不存在：%s' % args.lib)
        print('   先跑指令 23 建初始词库，再用本指令增量更新。')
        return 2
    before = read_lib(args.lib)
    print('主库现有 %d 词' % len(before))

    # 没有新来源文件时，只要给了 --lx-json 或 --launch-json 就仍可单独跑「领星补数」/「建投标注」；
    # 三者都没有才直接退出。此前这里一律 return，导致「本周没有新文件」时连排名都刷不了。
    has_lx = bool(args.lx_json) and os.path.exists(args.lx_json)
    has_launch = bool(args.launch_json) and os.path.exists(args.launch_json)
    if not new_files and not has_lx and not has_launch:
        print('没有新文件，也没有领星补数或建投标注；无需更新。如需重放，删除水位线里对应条目后重跑。')
        return 0

    # 4) 合并来源 → 交 kwlib 判定（无新文件则跳过，只做领星补数）
    tmp_dir = os.path.join(log_dir, '.build_%s' % datetime.datetime.now().strftime('%Y%m%d_%H%M%S'))
    rows = before
    src_stats = {}
    stat = {'added': [], 'updated': [], 'changed_relevance': [],
            'rejudge_suggest': [], 'keep_decide': 0}
    if new_files:
        merged, src_stats = merge_raw(new_files)
        paths = dump_merged(merged, tmp_dir)
        L.configure(src_dir=tmp_dir, out_dir=os.path.dirname(args.lib),
                    erp=paths.get('erp', ''), own_erp=paths.get('own_erp', ''),
                    h10=paths.get('h10', ''),
                    kw_csv=paths.get('kw', ''), st_csv=paths.get('st', ''),
                    target_acos=args.target_acos, breakeven_acos=args.breakeven_acos)
        new_rows = L.build_rows()
        print('本次来源合并后 %d 词（erp %d / own_erp %d / h10 %d / kw %d / st %d）' % (
            len(new_rows), src_stats.get('erp', 0), src_stats.get('own_erp', 0),
            src_stats.get('h10', 0),
            src_stats.get('kw', 0), src_stats.get('st', 0)))

        # 5) 并入主库
        rows, stat = merge_into_lib(before, new_rows, rejudge=args.rejudge)
    else:
        print('本次无新来源文件，只做领星补数。')

    # 6) 领星补数
    lxhit = collections.Counter()
    window_days = None
    if args.lx_json and os.path.exists(args.lx_json):
        with io.open(args.lx_json, encoding='utf-8') as fp:
            lx = json.load(fp)
        window_days = lx.get('window_days')
        lxhit = apply_lx(rows, lx, window_days)
        print('领星补数：匹配 %d ｜ 自然排名 %d ｜ 广告排名 %d ｜ 实证 %d ｜ ABA %d' % (
            lxhit.get('hit', 0), lxhit.get('rank_org', 0), lxhit.get('rank_ad', 0),
            lxhit.get('perf', 0), lxhit.get('aba_rank', 0) + lxhit.get('aba_freq', 0)))
    elif args.lx_json:
        print('!! 补数文件不存在：%s（本次跳过）' % args.lx_json)

    # 6a) 对标 ASIN 表现（可选；没给就沿用主库里已有的页数据，不删页）
    bench_targets = {}
    if args.lx_target_json and os.path.exists(args.lx_target_json):
        try:
            with io.open(args.lx_target_json, encoding='utf-8') as fp:
                bench_targets = (json.load(fp) or {}).get('targets') or {}
            print('对标ASIN表现：%d 个竞品' % len(bench_targets))
        except Exception as e:
            print('!! 读取 --lx-target-json 失败：%s' % e)

    # 6b) 建投标注（指令 25 建完广告后回写）
    launch_changed = []
    if has_launch:
        with io.open(args.launch_json, encoding='utf-8') as fp:
            launch = json.load(fp)
        launch_changed = apply_launch(rows, launch)
        print('建投标注：%d 词（%s）' % (
            len(launch_changed),
            '、'.join('%s %s→%s' % c for c in launch_changed[:5]) or '无'))
    elif args.launch_json:
        print('!! 建投标注文件不存在：%s（本次跳过）' % args.launch_json)

    # 7) 排序 + 写库
    # 5b) 类型与对标 14 天补齐（2026-11-02 新增列，旧库无值；缺失即按规则补，避免写表 KeyError）
    for r in rows:
        if not r.get('kind'):
            r['kind'] = L.kind_of(r.get('keyword'))
        for k in ('bench_impr', 'bench_clicks', 'bench_orders', 'bench_spends', 'bench_sales'):
            v = r.get(k)
            try:
                if v is None or v == '' or (isinstance(v, str) and not v.strip()):
                    r[k] = 0.0
            except Exception:
                r[k] = 0.0
        for k in ('bench_ctr', 'bench_cvr', 'bench_acos'):
            r.setdefault(k, None)
        r.setdefault('bench_src_type', '')

    order = {'P0': 0, 'P1': 1, 'P2': 2, 'P3': 3, '剔除': 4}
    # 2026-11-02 用户定：主表默认按「月搜索量」降序，剔除词垫底（与指令 23 建库同口径）
    rows.sort(key=lambda r: (r.get('p') == '剔除', -(r.get('sv') or 0),
                             order.get(r.get('p'), 9), r['keyword']))

    print('更新后 %d 词 ｜ 新增 %d ｜ 刷新 %d ｜ 重判建议 %d' % (
        len(rows), len(stat['added']), len(stat['updated']), len(stat['rejudge_suggest'])))
    for p in ('P0', 'P1', 'P2', 'P3', '剔除'):
        a = sum(1 for r in rows if r.get('p') == p)
        b = sum(1 for r in before if r.get('p') == p)
        print('  %-4s %4d → %4d' % (p, b, a))

    if args.dry_run:
        print('DRY-RUN：不写主库、不写记录、不推进水位线')
        shutil.rmtree(tmp_dir, ignore_errors=True)
        return 0

    # 8) 备份 → 写临时 → 覆盖
    bak_dir = os.path.join(os.path.dirname(os.path.abspath(args.lib)), '历史文件')
    os.makedirs(bak_dir, exist_ok=True)
    ts = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    # 备份名刻意不带 V 号：历史文件/ 里带 V 的文件会被当成正式版本参与版本号递增，会跳号
    bak = os.path.join(bak_dir, '%s_初始词库_bak_%s.xlsx' % (args.code, ts))
    shutil.copyfile(args.lib, bak)
    print('备份 = %s' % bak)

    B.CFG.update({
        'code': args.code, 'name': args.name, 'asin': '',
        'price': args.price, 'target_acos': args.target_acos,
        'breakeven_acos': args.breakeven_acos, 'cvr': 0.10,
        'perf_window': '', 'src_note': '指令 24 增量更新（%s）' % run_at,
        'gen_date': datetime.date.today().strftime('%Y-%m-%d'),
        'out': args.lib, 'alt': args.lib, 'tmp': '',
        'bench_targets': bench_targets,
    })
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws1 = B.write_sheet(wb, '初始词库', rows, tab_color='C00000')
    B.add_validation(ws1, ws1.max_row)
    # 2026-11-02 用户定：单表制。对标出单词 / P0 / P1 / 剔除 四个分页一律不生成，
    # 增量更新后也要保持「只有一张数据表」，否则会与指令 23 的产出结构不一致。
    if bench_targets:
        B.write_bench_asin_sheet(wb, bench_targets)
    try:
        B.build_summary(wb, rows)
        B.build_readme(wb, rows)
    except Exception as e:
        print('!! 统计看板/字段说明生成失败（主表已可用）：%s' % e)
    wb.properties.title = '%s 词库（指令 24 更新）' % args.code
    wb.properties.creator = '651 广告 AI'

    tmp_xlsx = os.path.join(os.path.dirname(os.path.abspath(args.lib)), '.build', '_update.xlsx')
    os.makedirs(os.path.dirname(tmp_xlsx), exist_ok=True)
    wb.save(tmp_xlsx)
    try:
        shutil.copyfile(tmp_xlsx, args.lib)
        print('LIB = %s' % args.lib)
    except PermissionError:
        alt = os.path.join(os.path.dirname(args.lib), '%s_初始词库_更新未落库_%s.xlsx' % (args.code, ts))
        shutil.copyfile(tmp_xlsx, alt)
        print('!! 主库被 WPS/Excel 占用，已另存：%s' % alt)

    # 9) 变更记录 + 水位线
    log_path = os.path.join(log_dir, '%s_词库更新_%s.md' % (args.code, ts))
    write_changelog(log_path, {
        'code': args.code, 'name': args.name, 'run_at': run_at, 'lib': args.lib,
        'src_dir': args.src_dir, 'lx_json': args.lx_json,
    }, new_files, skipped, stat, before, rows, lxhit, src_stats)
    print('LOG = %s' % log_path)

    for f in new_files:
        state['processed'][f['rel']] = {
            'md5': f['md5'], 'size': f['size'], 'kind': f['kind'],
            'date': str(f['date']), 'at': run_at,
        }
    state['code'] = args.code
    state['last_run'] = run_at
    state['last_total'] = len(rows)
    state['last_counts'] = {p: sum(1 for r in rows if r.get('p') == p)
                            for p in ('P0', 'P1', 'P2', 'P3', '剔除')}
    write_state(state_path, state)
    print('STATE = %s（已登记 %d 个文件）' % (state_path, len(new_files)))

    shutil.rmtree(tmp_dir, ignore_errors=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
