# -*- coding: utf-8 -*-
"""指令 23/25 词库归属回填：把已建投的精准活动写回主表台账。

用法（--map 传 JSON，值是「活动序号」或「活动完整名」）：
  python mark_owner.py --lib <主库.xlsx> --map '{"wallet chain":"A-01", ...}'
  额外可传 --campaign-json <rebuild_state.json 同构>，自动补：投放活动/广告组/Bid/匹配/日期

规则：
  · 只写「精准归属序号 / 投放状态 / 投放活动 / 投放广告组 / 投放Bid$ / 投放匹配 / 建投日期」七列
  · 已归属**其它**活动的词默认拒绝覆盖（排他锁），需 --force
  · 主库未匹配到的词单列回报，不静默丢弃
  · 写回后保存格式（列宽/冻结/条件格式/筛选取值）不动
"""
import argparse, json, os, re, shutil, sys, time

import openpyxl

OWNER = "精准归属序号"
LAUNCH_COLS = ["投放状态", "投放活动", "投放广告组", "投放Bid$", "投放匹配", "建投日期"]


def norm(s):
    s = str(s or "").strip().lower()
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"')
    s = re.sub(r"\s+", " ", s)
    return s.strip(" ,.;:!?")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--lib", required=True)
    ap.add_argument("--map", required=True, help='JSON: {"keyword": "A-01"|"完整活动名"}')
    ap.add_argument("--campaign-json", help="含 campaigns{code:{id,name,custom,budget,kws}} 的 JSON")
    ap.add_argument("--date", default=time.strftime("%Y-%m-%d"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--out", help="另存为新文件（原库被占用时用）；命名须沿用同一版本号，"
                                  "如 {Code}_V001_初始词库_含A01-A07归属_20261102_134100_副本_<时间戳>.xlsx")
    a = ap.parse_args()

    mp = json.loads(a.map)
    camp = {}
    if a.campaign_json and os.path.exists(a.campaign_json):
        st = json.load(open(a.campaign_json, encoding="utf-8"))
        camp = st.get("campaigns") or st

    def resolve(v):
        """值可为 A-0N 或完整活动名；返回 (序号, 活动名, 广告组名, 每组Bid字典, 预算)"""
        if v in camp:
            info = camp[v]
            return v, info["name"], info.get("custom", ""), {k: b for k, b in info["kws"]}, info.get("budget")
        m = re.search(r"([A-E]-\d{2,3})", str(v))
        code = m.group(1) if m else str(v)
        if code in camp:
            info = camp[code]
            return code, info["name"], info.get("custom", ""), {k: b for k, b in info["kws"]}, info.get("budget")
        return code, str(v), "", {}, None

    wb = openpyxl.load_workbook(a.lib)
    ws = wb["初始词库"] if "初始词库" in wb.sheetnames else wb.worksheets[0]
    hdr = {}
    for c in ws[1]:
        if c.value is not None:
            hdr[str(c.value).strip()] = c.column
    for need in [OWNER] + LAUNCH_COLS:
        if need not in hdr:
            print(f"[ERR] 缺少列：{need}"); return 2

    kw_col = hdr.get("关键词") or hdr.get("keyword")
    if not kw_col:
        print("[ERR] 缺少「关键词」列"); return 2

    written, skipped_owner, notfound = 0, [], []
    hits = set()
    for row in range(2, ws.max_row + 1):
        k = ws.cell(row=row, column=kw_col).value
        if k is None:
            continue
        key = norm(k)
        if key not in {norm(x) for x in mp}:
            continue
        raw = mp[[x for x in mp if norm(x) == key][0]]
        code, cname, gname, bids, budget = resolve(raw)
        cur = ws.cell(row=row, column=hdr[OWNER]).value
        if cur and str(cur).strip() and str(cur).strip() != code and not a.force:
            skipped_owner.append((k, cur, code)); continue
        if not a.dry:
            ws.cell(row=row, column=hdr[OWNER]).value = code
            ws.cell(row=row, column=hdr["投放状态"]).value = "启用"
            ws.cell(row=row, column=hdr["投放活动"]).value = cname
            ws.cell(row=row, column=hdr["投放广告组"]).value = gname
            bid = None
            for bk, bv in bids.items():
                if norm(bk) == key:
                    bid = bv; break
            ws.cell(row=row, column=hdr["投放Bid$"]).value = bid
            ws.cell(row=row, column=hdr["投放匹配"]).value = "精准"
            ws.cell(row=row, column=hdr["建投日期"]).value = a.date
        written += 1
        hits.add(key)

    notfound = [x for x in mp if norm(x) not in hits]
    if not a.dry:
        target = a.out or a.lib
        if target == a.lib:
            bak = a.lib + f".bak_{time.strftime('%Y%m%d_%H%M%S')}"
            shutil.copyfile(a.lib, bak)
            print(f"[备份] {bak}")
        wb.save(target)
        print(f"[保存] {target}")
    print(f"[写入] {written} 词　[跳过-已归属其它活动] {len(skipped_owner)}　[主库未匹配] {len(notfound)}")
    for x in skipped_owner:
        print("  SKIP", x)
    for x in notfound:
        print("  MISS", x)
    return 0


if __name__ == "__main__":
    sys.exit(main())
