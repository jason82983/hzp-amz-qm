# -*- coding: utf-8 -*-
"""指令 23 建库后回填「投放台账」——按线上关键词实体的真实状态盘点，不是新建回执。

与 mark_owner.py 的分工：
  · mark_owner.py = 新建成活动后，按计划把词标到 A-0N（状态一律「启用」、匹配一律「精准」）
  · 本脚本     = 盘点**既有**活动，一个词可能有多个实体（多活动/多位置），
                 按「在投 > 已建」选主记录，状态与匹配方式取真实值，绝不臆造。

写入七列：投放状态 / 投放活动 / 投放广告组 / 投放Bid$ / 投放匹配 / 建投日期 / 精准归属序号
精准归属只给「单词精准活动」（活动名 A-0N 且该活动去重词数 == 1），
多词混投的旧 A 层空壳活动不占排他锁（否则会误锁上百个未启用词）。

用法：
  backfill_launch_ledger.py --lib <主库.xlsx> --entities <kw_entities.json> [--dry] [--out 另存]
"""
import argparse
import json
import os
import re
import shutil
import sys
import time

import openpyxl

LAUNCH_COLS = ['投放状态', '投放活动', '投放广告组', '投放Bid$', '投放匹配', '建投日期']
OWNER_COL = '精准归属序号'
OWNER_RE = re.compile(r'(?<![\w])([A-E]-\d{2})(?![\w])')
MATCH_CN = {'exact': '精准', 'phrase': '词组', 'broad': '广泛'}
SP_DEPT = {'1': 'SP', '2': 'SB', '3': 'SD'}


def norm(s):
    return re.sub(r'\s+', ' ', (s or '').strip().lower())


def load_entities(path):
    rows = json.load(open(path, encoding='utf-8'))
    for r in rows:
        r['_kw'] = norm(r.get('keyword_text'))
    return [r for r in rows if r['_kw']]


def pick(ents):
    """每词选一条主记录：(在投, 词启用, 建投日期, 更新日期) 降序。"""
    def key(r):
        live = 1 if (r.get('campaign_state') == 'enabled' and r.get('state') == 'enabled') else 0
        on = 1 if r.get('state') == 'enabled' else 0
        return (live, on, str(r.get('creation_date') or ''), str(r.get('last_updated_date') or ''))
    return max(ents, key=key)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--lib', required=True)
    ap.add_argument('--entities', required=True)
    ap.add_argument('--dry', action='store_true')
    ap.add_argument('--out', default='')
    a = ap.parse_args()

    ents = load_entities(a.entities)
    by = {}
    for r in ents:
        by.setdefault(r['_kw'], []).append(r)

    # 活动 → 去重词数（判「单词精准活动」用）
    camp_words = {}
    # 活动 → 该活动下的匹配方式集合（2026-11-03 PRD-08 首建新增）
    camp_match = {}
    for r in ents:
        cname = r.get('campaign_name') or ''
        camp_words.setdefault(cname, set()).add(r['_kw'])
        camp_match.setdefault(cname, set()).add(str(r.get('match_type') or '').lower())

    wb = openpyxl.load_workbook(a.lib)
    ws = wb['初始词库']
    hdr = {c.value: c.column for c in ws[1]}
    miss_hdr = [c for c in LAUNCH_COLS + [OWNER_COL] if c not in hdr]
    if miss_hdr:
        sys.exit('主库缺列：%s（先按 42 列版重建）' % miss_hdr)

    hit = miss = 0
    stat = {}
    picked = {}          # 词 → 主记录
    for row in range(2, ws.max_row + 1):
        k = norm(ws.cell(row=row, column=hdr['关键词']).value)
        group = by.get(k)
        if not group:
            miss += 1
            continue
        hit += 1
        r = pick(group)
        picked[row] = r
        live = r.get('campaign_state') == 'enabled' and r.get('state') == 'enabled'
        ws.cell(row=row, column=hdr['投放状态']).value = '启用' if live else '暂停'
        ws.cell(row=row, column=hdr['投放活动']).value = r.get('campaign_name')
        ws.cell(row=row, column=hdr['投放广告组']).value = r.get('ad_group_name')
        try:
            ws.cell(row=row, column=hdr['投放Bid$']).value = float(r.get('bid') or 0) or None
        except (TypeError, ValueError):
            ws.cell(row=row, column=hdr['投放Bid$']).value = None
        ws.cell(row=row, column=hdr['投放匹配']).value = MATCH_CN.get(
            str(r.get('match_type') or '').lower(), r.get('match_type'))
        cd = str(r.get('creation_date') or '')
        ws.cell(row=row, column=hdr['建投日期']).value = cd[:10] or None
        stat['启用' if live else '暂停'] = stat.get('启用' if live else '暂停', 0) + 1

    # ---- 精准归属：只认「单词活动」，同号冲突按 SP-A-0N-EX 优先，一组只留一词 ----
    # PRD-04 实测坑：旧位置活动 `PRD-04.1.A-03-Top/Os`（skull chain）与新建
    # `PRD-04.1.SP-A-03-EX`（chain wallets for men）同号，两词都标 A-03 会破坏排他锁。
    cand = {}            # 号 → [(优先分, 建投日, 词, 活动名)]
    for k, group in by.items():
        for c in group:
            cname = c.get('campaign_name') or ''
            m = OWNER_RE.search(cname)
            if not m or len(camp_words.get(cname, ())) != 1:
                continue
            # 2026-11-03 PRD-08 首建修：PRD-08 命名里 C-0N 是「广泛层」编号、B-0N 是「词组层」编号，
            # 与精准归属序号同形。`PRD-08.u.C-02-Pg-RA` 恰好只挂 1 个词，原规则会把广泛层
            # 误判成「单词精准活动」并锁死该词归属。补一道匹配方式闸：归属候选必须**全精准匹配**。
            if not camp_match.get(cname) or camp_match[cname] != {'exact'}:
                continue
            score = 1 if re.search(r'\.SP-[A-E]-\d{2}-[A-Z]{2}', cname) else 0
            cand.setdefault(m.group(1), []).append(
                (score, str(c.get('creation_date') or ''), k, cname))
    owner_map = {}
    conflicts = []
    for code, lst in cand.items():
        lst.sort(reverse=True)
        # 同一号下若不同词，只保留优先级最高者，其余记为冲突不写入
        win = lst[0]
        owner_map[win[2]] = code
        for other in lst[1:]:
            if other[2] != win[2]:
                conflicts.append('%s：%s(%s) 占用，%s(%s) 未写' % (
                    code, win[2], win[3][:34], other[2], other[3][:34]))
    for row, r in picked.items():
        k = norm(r.get('keyword_text'))
        if k in owner_map:
            ws.cell(row=row, column=hdr[OWNER_COL]).value = owner_map[k]

    print('主库 %d 行 ｜ 命中实体 %d ｜ 未命中 %d ｜ 状态 %s' % (
        ws.max_row - 1, hit, miss, stat))
    print('精准归属回填 %d 词：%s' % (len(owner_map), sorted(set(owner_map.values()))))
    for c in conflicts:
        print('  [归属冲突] %s' % c)

    if a.dry:
        print('DRY-RUN：不写文件')
        return

    if a.out:
        wb.save(a.out)
        print('OUT = %s' % a.out)
    else:
        tmp = a.lib + '.tmp%d.xlsx' % int(time.time())
        wb.save(tmp)
        try:
            shutil.copyfile(tmp, a.lib)
            os.remove(tmp)
            print('WROTE = %s' % a.lib)
        except PermissionError:
            alt = a.lib.replace('.xlsx', '_副本_%s.xlsx' % time.strftime('%Y%m%d_%H%M%S'))
            shutil.move(tmp, alt)
            print('!! 主库被 Excel/WPS 占用，已另存：%s' % alt)


if __name__ == '__main__':
    main()
