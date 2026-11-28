#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""指令 28 第二轮「下完后报告」取数与计算（通用，跨产品复用）。

职责
----
读 ABA 目录下该产品的全部周表 xlsx，现算走势指标，输出一份 **facts JSON**；
再合并 AI 写的 **narrative JSON**（结论/预算节奏/口径），产出可交给
``aba_trend_html.py`` 渲染的最终 JSON。

**分工是硬的**：数字全部由本脚本从 xlsx 现算，AI 只写文字，不得手抄任何数字。

用法
----
    # 1) 只出事实
    python aba_trend_stats.py --product-code {Code} --pro-id 52846 --out facts.json

    # 2) 合并 AI 的叙述，出最终 JSON
    python aba_trend_stats.py --product-code {Code} --pro-id 52846 \
        --narrative narr.json --out trend.json

narrative.json 必填键：``lead`` ``findings`` ``cadence`` ``rules`` ``caveats`` ``foot``
可选：``title`` ``kpi`` ``asin_note`` ``cadence_note``

数据源与口径
------------
* 排名＝ABA「搜索量排名」，**越小越热**。
* 峰值＝该自然年内排名最小的一周（并列取最早）。
* 同期对齐＝日历最近周（容差 ≤4 天），禁用「锚点前最近一周」。
* 月热度指数＝该月周排名均值 ÷ 该词最好月均值 × 100（100＝最热月）。
* 爬坡周数＝峰值周往前数，第一个「排名劣于峰值 ×1.5」的周。
* 「峰期一致」自动判定：2025 与 2026 峰值周相差 ≤7 天即为一致（可复现）。
* 排名与搜索量**非线性**，倍数只作位次倍数用，不得换算搜索量。
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import glob
import json
import os
import statistics
import sys
from pathlib import Path

PRODUCT_ROOTS = ("03_已上架产品", "00_OtherSPro")
BASE = Path(r"{PRODUCT_ROOT}")
ABA_SUBDIR = ("09_广告日志", "01 词库管理", "词aba排名-历年走势")

# 预算节奏的标准时间窗（与产品无关，只给「相对峰值位次倍数」）
PHASE_WINDOWS = [
    ("11/01-11/30", [("2024-11-01", "2024-11-30"), ("2025-11-01", "2025-11-30")]),
    ("12/10-12/31", [("2024-12-10", "2024-12-31"), ("2025-12-10", "2025-12-31")]),
    ("01/01-02/28", [("2025-01-01", "2025-02-28"), ("2026-01-01", "2026-02-28")]),
    ("03/01-04/30", [("2025-03-01", "2025-04-30"), ("2026-03-01", "2026-04-30")]),
    ("05/01-06/30", [("2025-05-01", "2025-06-30"), ("2026-05-01", "2026-06-30")]),
    ("07/01-07/25", [("2025-07-01", "2025-07-25"), ("2026-07-01", "2026-07-25")]),
    ("07/26-08/08", [("2025-07-26", "2025-08-08"), ("2026-07-26", "2026-08-08")]),
    ("08/09-09/19", [("2025-08-09", "2025-09-19"), ("2026-08-09", "2026-09-19")]),
    ("09/20-10/31", [("2025-09-20", "2025-10-31"), ("2026-09-20", "2026-10-31")]),
]


# ---------------------------------------------------------------- 目录
def find_root(code: str) -> Path:
    for parent in PRODUCT_ROOTS:
        base = BASE / parent
        if not base.exists():
            continue
        for name in os.listdir(base):
            if name.startswith(code + " ") or name == code:
                return base / name
    raise SystemExit(f"[ERR] 两个产品根下都找不到代码 {code} 的目录")


def aba_dir(root: Path) -> Path:
    d = root.joinpath(*ABA_SUBDIR)
    if not d.exists():
        raise SystemExit(f"[ERR] ABA 目录不存在：{d}（请先在 ABA 导出端下载周表）")
    return d


# ---------------------------------------------------------------- 解析
def parse_aba(directory: Path) -> dict:
    """按文件内「搜索词」列识别词（导出端会截断长词文件名，不能按文件名）。"""
    import openpyxl

    files = sorted(glob.glob(str(directory / "US-ABA*.xlsx")))
    if not files:
        raise SystemExit(f"[ERR] {directory} 下没有 US-ABA*.xlsx")
    words, titles = {}, {}
    for f in files:
        wb = openpyxl.load_workbook(f, data_only=True)
        ws = wb[wb.sheetnames[0]]
        rows = list(ws.iter_rows(values_only=True))
        hdr = [str(c or "") for c in rows[0]]
        i = {h: j for j, h in enumerate(hdr)}
        need = ["搜索词", "开始日期", "搜索量排名"]
        miss = [x for x in need if x not in i]
        if miss:
            raise SystemExit(f"[ERR] {os.path.basename(f)} 缺列 {miss}")
        series = []
        for r in rows[1:]:
            if not r or not r[i["搜索词"]]:
                continue
            for n in (1, 2, 3):
                a = r[i.get(f"#{n} 商品")]
                if a and a not in titles:
                    titles[a] = str(r[i.get(f"#{n} 商品标题")] or "")
            series.append({
                "start": str(r[i["开始日期"]])[:10],
                "end": str(r[i["结束日期"]])[:10] if "结束日期" in i else "",
                "rank": float(r[i["搜索量排名"]] or 0),
                "t3": r[i.get("最新前三商品总点击份额")],
                "a1": r[i.get("#1 商品")], "a2": r[i.get("#2 商品")], "a3": r[i.get("#3 商品")],
            })
        kw = str(rows[1][i["搜索词"]]).strip().lower()
        series.sort(key=lambda x: x["start"])
        words[kw] = series
    return {"words": words, "titles": titles, "files": files}


def guess_family(kw: str) -> str:
    if "wallet" in kw:
        return "钱包链"
    if "belt" in kw:
        return "腰带链"
    if "for men" in kw:
        return "长尾变体"
    if "pocket" in kw:
        return "相邻支线"
    if "pant" in kw or "jean" in kw or "trouser" in kw:
        return "骨架"
    return "其他"


# ---------------------------------------------------------------- ERP
def load_pool(pro_id: int | None) -> dict:
    """取 ERP 词池的 月搜/自然排名/广告排名。缺凭证时返回空字典，不阻断主流程。"""
    if not pro_id:
        return {}
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from rank_monitor import connect  # 复用同一套连接（密码只走环境变量）
    except Exception:
        return {}
    try:
        cn, _ = connect()
    except SystemExit:
        return {}
    try:
        cur = cn.cursor()
        cur.execute("SELECT [Keyword],[SearchVolume30],[MASKED-TOKEN-023],[RankOra],[RankAdv] "
                    "FROM [Amazon].[dbo].[PickPwKView] WHERE [ProId]=? AND [AmzSiteNo]=1", pro_id)
        out = {}
        for r in cur.fetchall():
            out[(r[0] or "").strip().lower()] = {
                "vol": int(r[1] or 0), "growth": float(r[2] or 0),
                "ora": int(r[3] or 0), "adv": int(r[4] or 0)}
        return out
    except Exception:
        return {}
    finally:
        try:
            cn.close()
        except Exception:
            pass


# ---------------------------------------------------------------- 计算
def _peak(series, y0, y1):
    v = [x for x in series if f"{y0}-01-01" <= x["start"] <= f"{y1}-12-31"]
    return min(v, key=lambda x: x["rank"]) if v else None


def _at(series, day: str, win: int = 4):
    t = dt.date.fromisoformat(day)
    v = [x for x in series if abs((dt.date.fromisoformat(x["start"]) - t).days) <= win]
    return min(v, key=lambda x: abs((dt.date.fromisoformat(x["start"]) - t).days)) if v else None


def compute(parsed: dict, pool: dict, own_asins=()) -> dict:
    words = parsed["words"]
    spans = sorted({(s[0]["start"], s[-1]["start"]) for s in words.values()})
    last_week = max(x[1] for x in spans)
    first_week = min(x[0] for x in spans)
    today = last_week
    ly_day = (dt.date.fromisoformat(today) - dt.timedelta(days=364)).isoformat()

    rows = []
    for kw, s in words.items():
        p24, p25, p26 = _peak(s, 2024, 2024), _peak(s, 2025, 2025), _peak(s, 2026, 2026)
        cur, ly = _at(s, today), _at(s, ly_day)

        def md_gap(a, b):
            """跨年份只比月日（原始日期差会被 365 天污染）。"""
            if not a or not b:
                return 999
            da, db = dt.date.fromisoformat(a["start"]), dt.date.fromisoformat(b["start"])
            ra, rb = da.replace(year=2000), db.replace(year=2000)
            d = abs((ra - rb).days)
            return min(d, 365 - d)
        stable = md_gap(p25, p26) <= 7

        mrank = {}
        for y in (2025, 2026):
            for m in range(1, 13):
                v = [x["rank"] for x in s if x["start"][:7] == f"{y}-{m:02d}"]
                if v:
                    mrank[f"{y}-{m:02d}"] = sum(v) / len(v)
        best = min(mrank.values()) if mrank else None
        idx = {k: round(best / v * 100) for k, v in mrank.items()} if best else {}

        ramp = None
        if p26:
            pos = next(i for i, x in enumerate(s) if x["start"] == p26["start"])
            for back in range(0, 27):
                j = pos - back
                if j < 0 or s[j]["start"][:4] != "2026":
                    break
                if s[j]["rank"] > p26["rank"] * 1.5:
                    ramp = max(0, back - 1)
                    break
            if ramp is None:
                ramp = 0

        rec = [x for x in s if x["start"] >= "2025-10-01"]
        t3 = [x["t3"] for x in rec if x["t3"]]
        p = pool.get(kw, {})
        rows.append({
            "kw": kw,
            "family": guess_family(kw),
            "stable": stable,
            "vol": p.get("vol"), "growth": p.get("growth"),
            "ora": p.get("ora"), "adv": p.get("adv"),
            "peak24": [p24["start"][5:], int(p24["rank"])] if p24 else None,
            "peak25": [p25["start"][5:], int(p25["rank"])] if p25 else None,
            "peak26": [p26["start"][5:], int(p26["rank"])] if p26 else None,
            "cur": [cur["start"], int(cur["rank"])] if cur else None,
            "ly": [ly["start"], int(ly["rank"])] if ly else None,
            "yoy": round(cur["rank"] / ly["rank"], 2) if cur and ly and ly["rank"] else None,
            "vs_peak": round(cur["rank"] / p26["rank"], 2) if cur and p26 and p26["rank"] else None,
            "ramp": ramp,
            "t3": round(sum(t3) / len(t3), 1) if t3 else None,
            "idx": idx,
        })

    # 排序：按 2026 峰值时间，再按峰值排名
    rows.sort(key=lambda r: (r["peak26"][0] if r["peak26"] else "99", r["peak26"][1] if r["peak26"] else 9e9))

    # 逐周实况（最后一年）
    year = today[:4]
    weeks = sorted({x["start"] for x in words[[k for k in words][0]] if x["start"].startswith(year)})
    weekly = {}
    for kw, s in words.items():
        m = {x["start"]: x["rank"] for x in s}
        weekly[kw] = [int(m[w]) if w in m else None for w in weeks]

    # 高亮：骨架词命中当年最小值的周 = 峰值周；当年最差 2 周 = 冷段
    sk = [r for r in rows if r["stable"]] or rows
    peak_hits = collections.Counter()
    for r in sk:
        if not r["peak26"]:
            continue
        pos = next((i for i, w in enumerate(weeks) if w[5:] == r["peak26"][0]), None)
        if pos is not None:
            peak_hits[weeks[pos]] += 1
    peak_weeks = sorted(w for w, c in peak_hits.most_common(3) if c >= max(1, len(sk) // 2))

    # 冷段 = 骨架词「周排名 ÷ 各自当年峰值」中位倍数最大的两周
    ratio = collections.defaultdict(list)
    for r in sk:
        base = r["peak26"][1] if r["peak26"] else None
        if not base:
            continue
        for i, w in enumerate(weeks):
            v = weekly[r["kw"]][i]
            if v:
                ratio[w].append(v / base)
    worst2 = sorted(((w, statistics.median(v)) for w, v in ratio.items()),
                    key=lambda x: -x[1])[:2]
    cold_weeks = sorted(w for w, _ in worst2)
    cold_ratio = {w: round(m, 2) for w, m in worst2}

    # 集中度
    cov = collections.Counter()
    asin_words = collections.defaultdict(set)
    for kw, s in words.items():
        for x in s:
            if x["start"] < "2025-10-01":
                continue
            for f in ("a1", "a2", "a3"):
                if x[f]:
                    cov[x[f]] += 1
                    asin_words[x[f]].add(kw)
    asins = [{"asin": a, "n": c, "words": len(asin_words[a]),
              "title": parsed["titles"].get(a, "")[:110]} for a, c in cov.most_common(8)]

    # 阶段倍数（骨架词中位）
    rel = {}
    for tag, wins in PHASE_WINDOWS:
        mult = []
        for r in sk:
            s = words[r["kw"]]
            pk = next((x for x in [r["peak26"]] if x), None)
            base = pk[1] if pk else None
            if not base:
                continue
            vals = [x["rank"] for x in s for a, b in wins if a <= x["start"] <= b]
            if vals:
                mult.append((sum(vals) / len(vals)) / base)
        rel[tag] = round(statistics.median(mult), 2) if mult else None

    yoy_rows = []
    for r in rows:
        y = r["yoy"]
        if y is None:
            read = "无去年同周数据"
        elif y < 0.9:
            read = "今年明显更热"
        elif y < 0.95:
            read = "今年略热"
        elif y <= 1.15:
            read = "基本持平"
        elif y <= 1.4:
            read = "今年偏冷"
        else:
            read = "今年明显变冷"
        yoy_rows.append({"kw": r["kw"], "cur": r["cur"][1] if r["cur"] else None,
                         "ly": r["ly"][1] if r["ly"] else None, "yoy": y, "read": read})

    return {
        "words": rows, "weeks": weeks, "weekly": weekly,
        "highlight": {"peak": peak_weeks, "cold": cold_weeks, "now": today,
                      "cold_ratio": cold_ratio},
        "asins": asins, "asin_total": len(cov),
        "own": {a: cov.get(a, 0) for a in own_asins},
        "yoy_rows": yoy_rows,
        "rel_by_window": rel,
        "span": (first_week, words[[k for k in words][0]][-1]["end"] or today),
        "n_weeks": len(words[[k for k in words][0]]),
        "n_files": len(parsed["files"]),
        "today": today,
    }


REQUIRED = ("lead", "findings", "cadence", "rules", "caveats", "foot")


def merge(facts: dict, narr: dict, code: str, ts: str, ver: int) -> dict:
    miss = [k for k in REQUIRED if not narr.get(k)]
    if miss:
        raise SystemExit(f"[ERR] narrative 缺必填键：{miss}")
    cad = []
    for item in narr["cadence"]:
        w = item.get("window", "")
        if w not in facts["rel_by_window"]:
            raise SystemExit(f"[ERR] cadence 里的时间窗 {w!r} 不在标准窗内：{list(facts['rel_by_window'])}")
        cand = dict(item)
        cand["rel"] = f"{facts['rel_by_window'][w]:.2f}×"
        cad.append(cand)
    out = {
        "meta": {
            "code": code, "ver": ver,
            "title": narr.get("title") or f"{code}｜ABA 十词走势与季节归属",
            "product": narr.get("product") or code,
            "market": narr.get("market", "US"),
            "window": f"{facts['span'][0]} ~ {facts['span'][1]}（{facts['n_weeks']} 周/词）",
            "source_n": f"{facts['n_files']} 份 ABA 周表 + ERP 排名快照",
            "now": ts,
        },
        "lead": narr["lead"],
        "kpi": narr.get("kpi") or [],
        "findings": narr["findings"],
        "peaks": facts["words"],
        "monthly": [{"kw": r["kw"], "idx": r["idx"]} for r in facts["words"]],
        "weeks": facts["weeks"], "weekly": facts["weekly"], "highlight": facts["highlight"],
        "yoy_rows": facts["yoy_rows"],
        "ramps": [{"kw": r["kw"], "peak26": r["peak26"], "ramp": r["ramp"],
                   "ramp_note": r.get("ramp_note", "")} for r in facts["words"] if r["stable"]],
        "asins": facts["asins"], "own": facts["own"], "asin_total": facts["asin_total"],
        "asin_note": narr.get("asin_note", ""),
        "cadence": cad, "cadence_note": narr.get("cadence_note", ""),
        "rules": narr["rules"], "caveats": narr["caveats"], "foot": narr["foot"],
    }
    return out


def main():
    ap = argparse.ArgumentParser(description="指令 28 走势报告取数（通用）")
    ap.add_argument("--product-code", required=True)
    ap.add_argument("--pro-id", type=int, default=None, help="ERP 产品编号；不给则不取月搜/自然排名")
    ap.add_argument("--dir", default=None, help="ABA 目录，缺省按产品根拼")
    ap.add_argument("--narrative", default=None, help="AI 写的叙述 JSON；给了才合并出最终文件")
    ap.add_argument("--own-asin", action="append", default=[],
                    help="本品/父 ASIN，可重复；用于统计「我们进前三几次」")
    ap.add_argument("--ver", type=int, default=1, help="仅用于 meta 显示，取号请走 naming.py")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    root = find_root(args.product_code)
    directory = Path(args.dir) if args.dir else aba_dir(root)
    parsed = parse_aba(directory)
    pool = load_pool(args.pro_id)
    facts = compute(parsed, pool, tuple(args.own_asin))
    facts["product_root"] = str(root)
    facts["aba_dir"] = str(directory)

    ts = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    if args.narrative:
        narr = json.loads(Path(args.narrative).read_text(encoding="utf-8"))
        out = merge(facts, narr, args.product_code, ts, args.ver)
        Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[ok] 最终 JSON -> {args.out}  (词 {len(out['peaks'])} / 周 {len(out['weeks'])})")
    else:
        Path(args.out).write_text(json.dumps(facts, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"[ok] 事实 JSON -> {args.out}  (文件 {facts['n_files']} / 词 {len(facts['words'])} / 周 {facts['n_weeks']})")
        print("[hint] 下一步：写 narrative.json（lead/findings/cadence/rules/caveats/foot），再 --narrative 合并")
    print(f"[stamp] {stamp}")


if __name__ == "__main__":
    main()
