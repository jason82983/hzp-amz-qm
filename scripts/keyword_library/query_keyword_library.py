# -*- coding: utf-8 -*-
"""词库子集查询器（省算力硬规则的落地工具）。

背景：词库主表是万行级（{Code} 实测 10,589 × 47 = 49.8 万单元格）。机器读文件只要 3 秒，
真正的成本是把明细搬进对话上下文（一次数十万 token）。因此**任何挑词/分析都必须先筛选、
只回传需要的行×列**，禁止整表读进对话。

用法：
  python query_keyword_library.py --xlsx <主库路径> [--sheet 初始词库] [筛选条件] [--cols 列1,列2] [--top N] [--sort sv|units|kw] [--out out.csv]

筛选条件（可叠加，AND 关系）：
  --p P0,P1            优先级（多值逗号分隔）
  --rel 高,核心         相关度
  --sv-min 1000        市场月搜索量下限
  --sv-max 50000       市场月搜索量上限
  --kw boots           关键词包含该子串（小写匹配）
  --owner-empty        只看「所属精准活动」为空的（挑未占用的词）
  --owner A-01         只看归属该活动的
  --ordered            只看自己已出单的（自己14天订单 > 0）

输出控制：
  --cols 关键词,市场月搜索量,优先级[,...]   只回传这些列（强烈建议用）
  --top 30             只回传前 N 行
  --count              只输出命中行数与聚合（不出明细，最省）
  --out out.csv        同时写 CSV

示例（挑下一批要投的宽头词）：
  python query_keyword_library.py --xlsx ... --p P0,P1 --owner-empty --cols 关键词,市场月搜索量,优先级,综合建议Bid,建议匹配 --top 40
"""
import argparse
import csv
import io
import os
import sys

import openpyxl

NUM_KEYS = ('市场月搜索量', '市场月出单', 'CPR', 'CerebroIQ', '综合建议Bid',
            '自己14天订单', '自己14天花费$', '自己14天曝光', '自己14天点击')


def to_num(v):
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--xlsx', required=True)
    ap.add_argument('--sheet', default='初始词库')
    ap.add_argument('--p', default='')
    ap.add_argument('--rel', default='')
    ap.add_argument('--sv-min', type=float, default=None)
    ap.add_argument('--sv-max', type=float, default=None)
    ap.add_argument('--kw', default='')
    ap.add_argument('--owner-empty', action='store_true')
    ap.add_argument('--owner', default='')
    ap.add_argument('--ordered', action='store_true')
    ap.add_argument('--cols', default='')
    ap.add_argument('--top', type=int, default=30)
    ap.add_argument('--sort', default='sv', choices=['sv', 'units', 'kw', 'none'])
    ap.add_argument('--count', action='store_true')
    ap.add_argument('--out', default='')
    a = ap.parse_args()

    wb = openpyxl.load_workbook(a.xlsx, read_only=True, data_only=True)
    ws = wb[a.sheet] if a.sheet in wb.sheetnames else wb[wb.sheetnames[0]]
    it = ws.iter_rows(values_only=True)
    hdr = [str(c) if c is not None else '' for c in next(it)]

    def idx(name):
        return hdr.index(name) if name in hdr else None

    i_kw, i_p, i_rel = idx('关键词'), idx('优先级'), idx('相关度')
    i_sv = idx('市场月搜索量') or idx('月搜索量')
    i_units, i_owner = idx('市场月出单'), idx('所属精准活动')
    i_ord = idx('自己14天订单')
    if i_kw is None:
        print('ERR: 未找到 关键词 列'); sys.exit(1)

    ps = [x.strip() for x in a.p.split(',') if x.strip()]
    rels = [x.strip() for x in a.rel.split(',') if x.strip()]

    rows = []
    total = 0
    for r in it:
        if r[i_kw] in (None, ''):
            continue
        total += 1
        if ps and str(r[i_p]) not in ps:
            continue
        if rels and i_rel is not None and str(r[i_rel]) not in rels:
            continue
        sv = to_num(r[i_sv]) if i_sv is not None else 0.0
        if a.sv_min is not None and sv < a.sv_min:
            continue
        if a.sv_max is not None and sv > a.sv_max:
            continue
        if a.kw and a.kw.lower() not in str(r[i_kw]).lower():
            continue
        if a.owner_empty and str(r[i_owner] or '') != '':
            continue
        if a.owner and str(r[i_owner] or '') != a.owner:
            continue
        if a.ordered and (i_ord is None or to_num(r[i_ord]) <= 0):
            continue
        rows.append(list(r))

    # 排序
    if a.sort == 'sv' and i_sv is not None:
        rows.sort(key=lambda r: -to_num(r[i_sv]))
    elif a.sort == 'units' and i_units is not None:
        rows.sort(key=lambda r: -to_num(r[i_units]))
    elif a.sort == 'kw':
        rows.sort(key=lambda r: str(r[i_kw]))

    hit = len(rows)
    sv_sum = sum(to_num(r[i_sv]) for r in rows) if i_sv is not None else 0.0

    print('# 表 %s | 总行 %d | 命中 %d 行 (%.1f%%) | 命中搜索量合计 %.0f'
          % (a.sheet, total, hit, (hit / total * 100 if total else 0), sv_sum))

    if a.count:
        agg = {}
        if i_p is not None:
            for r in rows:
                agg[str(r[i_p])] = agg.get(str(r[i_p]), 0) + 1
        print('# 优先级分布:', agg)
        if i_owner is not None:
            free = sum(1 for r in rows if str(r[i_owner] or '') == '')
            print('# 所属精准活动为空(可选): %d 行' % free)
        return

    cols = [c.strip() for c in a.cols.split(',') if c.strip()]
    sel = [c for c in cols if c in hdr] if cols else hdr
    unknown = [c for c in cols if c not in hdr]
    if unknown:
        print('# 警告: 忽略不存在的列', unknown, file=sys.stderr)
    coldix = [hdr.index(c) for c in sel]

    out = rows[:a.top] if a.top > 0 else rows
    print('\t'.join(sel))
    for r in out:
        print('\t'.join('' if r[j] is None else str(r[j]) for j in coldix))
    print('# 输出 %d/%d 行（--top %d）；未显示 %d 行'
          % (len(out), hit, a.top, max(0, hit - len(out))))

    if a.out:
        with io.open(a.out, 'w', encoding='utf-8-sig', newline='') as f:
            w = csv.writer(f)
            w.writerow(sel)
            for r in rows:
                w.writerow(['' if r[j] is None else r[j] for j in coldix])
        print('# CSV 已写:', a.out)


if __name__ == '__main__':
    main()
