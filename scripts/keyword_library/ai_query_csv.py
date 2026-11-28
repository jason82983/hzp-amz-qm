#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指令 20 附属产物：生成「给 AI 查的」单表 CSV（一站式结论表）。

与另外两个 CSV 的分工（用户 2026-11-02 定）：
  ① `<Code>_V<NNN>_搜索词_14天_<起止>.csv`         —— 给词库脚本读（指令 23 的 ④），列名固定、不许多不许少
  ② `<Code>_V<NNN>_出单关键词_近14天_<起止>.csv`     —— 给词库脚本读（kw 层，指令 25 产出）
  ③ **本脚本产出 `<Code>_V<NNN>_搜索词AI查询表_14天_<起止>.csv`** —— 给人/给 AI 直接查：
     一行 = 一个搜索词的完整事实 + 派生指标 + 判定动作 + 判定依据，AI 读一行即可回答
     「这个词该不该继续投、加价还是降价、为什么」。

为什么单列一份而不是把列塞进 ①：① 的列名是词库脚本的读取契约（`搜索词/订单/花费$/销售额$/点击/曝光`），
增删列会破坏指令 23/24/25；且 ① 只承载「事实」，不承载「判断」，判断会随目标 ACoS 变化而失效。

★ 本文件**不是**词库采集源：文件名含 `AI查询`，kwlib.SKIP_FILE_TOKENS 会硬跳过，
   防止它与 ① 同窗口被当成两份搜索词层数据相加（双计）。

用法：
  python ai_query_csv.py --root "E:/…/PRD-06 雪地靴03" --code PRD-06 --window 20261019-20261101 --version V002
  # 可选：--target-acos 30 --breakeven-acos 36（缺省从产品卡读）
"""
import argparse
import csv
import glob
import io
import json
import os
import re
import sys

COLUMNS = [
    '搜索词', '中文', '月搜索量', 'ABA排名',
    '曝光', '点击', '订单', '花费$', '销售额$',
    'CPC$', 'CTR%', 'CVR%', 'ACOS%', 'CPA$',
    '花费占比%', '订单占比%',
    '出单状态', '投放活动数', '含托管',
    '近7天订单', '最后出单日',
    '词库优先级', '词库相关度',
    '数据质量', '建议动作', '判定依据',
]

SHORT_RE = re.compile(r'^b0[0-9a-z]{8}$')


def num(v, d=0.0):
    if v is None:
        return d
    s = str(v).replace('$', '').replace(',', '').replace('%', '').strip()
    if not s:
        return d
    try:
        return float(s)
    except ValueError:
        return d


def pct(n, d):
    return round(n / d * 100.0, 2) if d else 0.0


def read_card_acos(root, code):
    """从产品卡读「目标 ACoS / 保本 ACoS」，读不到返回 (None, None)。"""
    tgt = be = None
    for p in glob.glob(os.path.join(root, '*_00_产品固定信息.md')):
        try:
            txt = io.open(p, encoding='utf-8').read()
        except Exception:
            continue
        m = re.search(r'目标\s*ACoS[^\n]*?(\d+(?:\.\d+)?)\s*%', txt, re.I)
        if m:
            tgt = float(m.group(1))
        m = re.search(r'保本\s*ACoS[^\n]*?(\d+(?:\.\d+)?)\s*%', txt, re.I)
        if m:
            be = float(m.group(1))
        break
    return tgt, be


def find_inputs(root, code, window):
    """定位 ①全量CSV 与 _raw 下窗口级 day_raw / all_agg。"""
    base = os.path.join(root, '09_广告日志', '01 词库管理', '初始采集-对标词库')
    pat = os.path.join(base, '%s_V*_搜索词_14天_%s.csv' % (code, window))
    csvs = sorted(glob.glob(pat), key=os.path.getmtime)
    src_csv = csvs[-1] if csvs else None
    raw_dir = os.path.join(base, '_raw', '14天_%s' % window)
    day = glob.glob(os.path.join(raw_dir, '*day_raw.json'))
    agg = glob.glob(os.path.join(raw_dir, '*all_agg.json'))
    return src_csv, (day[0] if day else None), (agg[0] if agg else None)


def load_daily(day_path):
    """返回 {query: {'last_order': 'YYYY-MM-DD', 'o7': n}}，窗口最后 7 天为近 7 天。

    兼容 `_raw` 的两种历史结构（各产品指令 20 实现版本不同）：
      A) dict{date: {query: {orders:…}}}   → 可算逐词「最后出单日 / 近7天订单」（PRD-06）
      B) list[{date, imp, clk, ord, …}]    → 只有日级汇总、无逐词，返回空（PRD-01 旧实现）
    结构 B 下 AI 表的这两列留空，属数据源限制，不是脚本错误。
    """
    if not day_path or not os.path.isfile(day_path):
        return {}
    data = json.load(open(day_path, encoding='utf-8'))
    if not isinstance(data, dict):
        print('[warn] day_raw 为日级汇总结构（无逐词日期），「近7天订单/最后出单日」留空：%s'
              % os.path.basename(day_path))
        return {}
    days = sorted(k for k in data if isinstance(k, str))
    if not days:
        return {}
    last7 = days[-7:]
    out = {}
    for d in days:
        if not isinstance(data.get(d), dict):
            continue
        for q, v in data[d].items():
            if not isinstance(v, dict):
                continue
            rec = out.setdefault(q, {'last_order': '', 'o7': 0.0})
            o = num(v.get('orders'))
            if o > 0:
                rec['last_order'] = d
            if d in last7:
                rec['o7'] += o
    return out


def classify(orders, clicks, spend, imp, acos, tgt, be):
    """返回 (数据质量, 建议动作, 判定依据)。阈值全部显式写进依据里，便于 AI 复述。"""
    if imp <= 0:
        quality = '零曝光'
    elif imp < 20:
        quality = '低曝光(<20)'
    elif clicks < 3:
        quality = '低点击(<3)'
    else:
        quality = '样本充足'

    if orders >= 1:
        if acos <= tgt:
            act = '加价-抢位'
            why = '%d单 ACOS %.1f%% ≤ 目标 %.0f%%，花费$%.2f 已跑正，可小幅提 bid 换更多单' % (
                orders, acos, tgt, spend)
        elif acos <= be:
            act = '维持'
            why = '%d单 ACOS %.1f%% 落在目标 %.0f%% ~ 保本 %.0f%% 之间，盈亏可控，维持当前 bid' % (
                orders, acos, tgt, be)
        else:
            act = '降价-控损'
            why = '%d单 ACOS %.1f%% > 保本 %.0f%%，每单亏损，需下调 bid 或降竞价策略' % (
                orders, acos, be)
        return quality, act, why

    # 零单 —— 顺序即优先级：先看钱，再看样本量。
    # 2026-11-02 修：原先把 `clicks<3` 放在最前，把 17 个「2 点击花 $5.28」的词
    # 误判成「样本不足」，掩盖了真实的高单价浪费，故「花费 ≥ $5」优先于样本量。
    if spend >= 5:
        return quality, '否定候选', '%d点击 0单 花费$%.2f（单次点击>$2.5），花费高压过样本量，优先否定或收紧匹配' % (
            clicks, spend)
    if clicks < 3:
        if imp >= 50 and clicks == 0:
            return quality, '观察-高曝光零点击', '%d曝光 0点击，位置/相关性问题非出价问题，先查匹配与主图' % imp
        return quality, '观察-样本不足', '%d曝光 %d点击 0单 花费$%.2f，样本不足以判死，再给一轮曝光' % (
            imp, clicks, spend)
    if spend >= 2:
        return quality, '降价或收紧匹配', '%d点击 0单 花费$%.2f，单次点击成本偏高，先降价再观察' % (clicks, spend)
    return quality, '观察-有量无单', '%d点击 0单 花费$%.2f，量已够但无转化，看落地页/价格匹配度' % (clicks, spend)


def fmt_date(d):
    if not d:
        return ''
    return d.replace('-', '')


def main():
    ap = argparse.ArgumentParser(description='生成指令 20 的 AI 查询版 CSV')
    ap.add_argument('--root', required=True, help='Product Root，如 E:/…/PRD-06 雪地靴03')
    ap.add_argument('--code', required=True)
    ap.add_argument('--window', required=True, help='YYYYMMDD-YYYYMMDD')
    ap.add_argument('--version', required=True, help='V001/V002…')
    ap.add_argument('--target-acos', type=float)
    ap.add_argument('--breakeven-acos', type=float)
    ap.add_argument('--src-csv')
    ap.add_argument('--out')
    a = ap.parse_args()

    src_csv = a.src_csv or find_inputs(a.root, a.code, a.window)[0]
    if not src_csv or not os.path.isfile(src_csv):
        sys.exit('[ERR] 找不到全量搜索词 CSV：%s' % src_csv)
    _, day_path, agg_path = find_inputs(a.root, a.code, a.window)

    tgt, be = a.target_acos, a.breakeven_acos
    ct, cb = read_card_acos(a.root, a.code)
    tgt = tgt if tgt is not None else (ct if ct is not None else 30.0)
    be = be if be is not None else (cb if cb is not None else tgt * 1.2)

    rows = list(csv.DictReader(io.open(src_csv, encoding='utf-8-sig')))
    if not rows:
        sys.exit('[ERR] 源 CSV 为空')

    daily = load_daily(day_path)
    total_sp = sum(num(r.get('花费$')) for r in rows)
    total_ord = sum(num(r.get('订单')) for r in rows)
    total_sal = sum(num(r.get('销售额$')) for r in rows)

    out_rows = []
    for r in rows:
        q = (r.get('搜索词') or '').strip()
        imp, clk = num(r.get('曝光')), num(r.get('点击'))
        o, sp, sa = num(r.get('订单')), num(r.get('花费$')), num(r.get('销售额$'))
        cpc = num(r.get('CPC$')) or (round(sp / clk, 2) if clk else 0.0)
        ctr, cvr = pct(clk, imp), pct(o, clk)
        acos = pct(sp, sa) if sa else (0.0 if not sp else 999.0)
        cpa = round(sp / o, 2) if o else ''
        d = daily.get(q, {})
        quality, act, why = classify(o, clk, sp, imp, acos, tgt, be)
        if SHORT_RE.match(q.lower()):
            why = 'ASIN 形词（商品页定向），' + why
        out_rows.append({
            '搜索词': q,
            '中文': r.get('中文', ''),
            '月搜索量': r.get('月搜索量', ''),
            'ABA排名': r.get('ABA排名', ''),
            '曝光': int(imp), '点击': int(clk), '订单': int(o),
            '花费$': round(sp, 2), '销售额$': round(sa, 2),
            'CPC$': cpc, 'CTR%': ctr, 'CVR%': cvr,
            'ACOS%': (round(acos, 2) if acos < 999 else ''),
            'CPA$': cpa,
            '花费占比%': pct(sp, total_sp), '订单占比%': pct(o, total_ord),
            '出单状态': r.get('出单状态', '出单' if o else '零单'),
            '投放活动数': r.get('投放活动数', ''),
            '含托管': r.get('含托管', ''),
            '近7天订单': int(d.get('o7', 0)),
            '最后出单日': fmt_date(d.get('last_order', '')),
            '词库优先级': r.get('词库优先级', ''),
            '词库相关度': r.get('词库相关度', ''),
            '数据质量': quality,
            '建议动作': act,
            '判定依据': why,
        })

    out_rows.sort(key=lambda x: (-x['花费$'], -x['曝光']))
    out = a.out or os.path.join(
        os.path.dirname(src_csv),
        '%s_%s_搜索词AI查询表_14天_%s.csv' % (a.code, a.version, a.window))
    with io.open(out, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        w.writerows(out_rows)

    # 自检：金额/订单必须与源一致，否则说明读列出错
    chk_sp = sum(x['花费$'] for x in out_rows)
    chk_ord = sum(x['订单'] for x in out_rows)
    chk_sal = sum(x['销售额$'] for x in out_rows)
    bad = []
    if abs(chk_sp - total_sp) > 0.02:
        bad.append('花费 %.2f vs %.2f' % (chk_sp, total_sp))
    if chk_ord != int(total_ord):
        bad.append('订单 %d vs %d' % (chk_ord, int(total_ord)))
    if abs(chk_sal - total_sal) > 0.02:
        bad.append('销售额 %.2f vs %.2f' % (chk_sal, total_sal))
    print('[out] %s' % out)
    print('[rows] %d  花费$%.2f  订单%d  销售额$%.2f  (目标ACoS %.0f%% / 保本 %.0f%%)'
          % (len(out_rows), chk_sp, chk_ord, chk_sal, tgt, be))
    print('[对账] %s' % ('OK 与源 CSV 完全一致' if not bad else 'MISMATCH: ' + '; '.join(bad)))
    acts = {}
    for x in out_rows:
        acts[x['建议动作']] = acts.get(x['建议动作'], 0) + 1
    print('[动作分布] ' + '  '.join('%s=%d' % kv for kv in sorted(acts.items(), key=lambda kv: -kv[1])))
    return 0 if not bad else 1


if __name__ == '__main__':
    sys.exit(main())
