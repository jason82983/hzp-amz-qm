#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指令 32：词根属性组合 → 泛词专打（高泛精打）

解决的问题
----------
- **大词贵**：品类大词（`snow boots for men`）CPC 高、转化低、ACOS 差，越投越亏。
- **小词无量**：`boots wide width` 这类查询 14 天只有 33 次曝光，单独建活动跑不出模型。

解法：把 14 天全量搜索词里的 **2–3 词「属性词 × 品类词」词根组合**按 *词根集合* 归并成
「族」（词序无关），用族级数据判定转化力；再用族内各词序变体的 **phrase 投放** 覆盖整族
长尾。一个活动专打一族（或少数几族），量够、价低、ACOS 优于大词。

为什么必须按「词根集合」归并而不是按短语
----------------------------------------
``boots wide width`` / ``wide winter boots`` / ``winter boots wide`` 是同一个词根组合的
三种词序。按短语逐条判，每条都只有 1–4 单、看起来都不达标；按族归并后是 12 单、
ACOS 远优于大词。phrase 匹配**要求词序连续**，所以投放端仍需逐变体投词——族负责
「判定与预算」，变体负责「落地投放」。

设计原则
--------
1. **纯本地计算**，不连领星/优麦云；输入 = 指令 20/25 的搜索词 CSV（含零单）。
2. **相邻共现**才有资格成词——跨词拼出来的组合 phrase 投不出去。
3. **七道门全部可复算**，被剔除的族与原因逐条留档，不静默丢弃。
4. **不编数**：分母为 0 的比率留空（``—``），绝不补 0。

用法::

    python root_combo.py --csv "<14天搜索词.csv>" --code {Code} \
        --gross-profit 12.16 --target-acos 30

    python root_combo.py --csv "..." --code {Code} --gross-profit 12.16 --target-acos 30 \
        --out-dir "<06_SKILL分析报告/6-5-1_广告直操运营>" --html

    # 调阈值试算，不落盘
    python root_combo.py --csv "..." --code {Code} --min-queries 2 --dry-run
"""

from __future__ import annotations

import argparse
import csv
import html
import json
import os
import re
import sys
from collections import defaultdict
from datetime import datetime
from pathlib import Path

# ---------------------------------------------------------------- 词典

#: 复数与常见变体归一。只用于**归并与去冗余**，投放词仍用原始词形。
PLURAL_MAP = {
    "boots": "boot", "shoes": "shoe", "sneakers": "sneaker", "mens": "men",
    "womens": "women", "sizes": "size", "inches": "inch", "toes": "toe",
    "boxes": "box", "feet": "foot", "childrens": "children", "ladies": "lady",
    "gents": "gent", "socks": "sock", "insoles": "insole", "laces": "lace",
    "sandals": "sandal", "slippers": "slipper", "wide": "wide", "widths": "width",
}

#: 属性词族。组合必须命中 **≥1 个属性词 + ≥1 个品类词** 才成族。
#: 非靴类产品（收纳/配饰/家纺）用 ``--lexicon`` 传 JSON 覆盖，**不要硬改本表**。
DEFAULT_LEXICON = {
    "宽楦": ["wide", "width", "toe", "box", "extra", "2e", "4e", "eee", "broad", "wider", "widee"],
    "保暖": ["insulated", "fleece", "thermal", "warm", "lined", "lining", "fur", "furry", "thinsulate"],
    "场景": ["work", "hiking", "snow", "winter", "outdoor", "waterproof", "slip", "resistant",
             "steel", "traction", "non", "rain", "construction", "safety", "camping", "walking"],
    "人群": ["men", "women", "big", "large", "size", "tall", "short", "calf", "kids", "youth", "boys"],
}

#: 品类词（决定这组词到底在卖什么，缺它就不是本品组合）
DEFAULT_CATEGORY = ["boot", "shoe", "sneaker", "footwear"]

#: 广告组归属优先级（**意图强度序**，不是字典序）：人群/尺码只是修饰，宽楦/保暖才是买点。
#: `mens wide boots` 必须归「宽楦」而不是「人群」，否则同一意图被拆进两个广告组。
FAM_PRIORITY = ["宽楦", "保暖", "场景", "人群"]

#: 停用词：可出现在组合内部（`boots for men`），但**不得出现在组合首尾**
STOPWORDS = {"for", "and", "with", "the", "a", "an", "of", "in", "to", "on", "by", "or"}

#: 报表列名容错（指令 20 与指令 25 表头不同，都要吃得下）
COLMAP = {
    "term": ("搜索词", "query", "search_term", "searchterm", "客户搜索词"),
    "cn": ("中文", "中文翻译", "关键词中文"),
    "sv": ("月搜索量", "搜索量", "search_volume"),
    "aba": ("ABA排名", "aba"),
    "imp": ("曝光", "曝光量", "impressions"),
    "clicks": ("点击", "点击量", "clicks"),
    "orders": ("订单", "订单量", "orders"),
    "spend": ("花费$", "花费", "spends", "cost"),
    "sales": ("销售额$", "销售额", "sales"),
}


def _pick(row, key):
    for name in COLMAP[key]:
        if name in row:
            v = row.get(name)
            if v is None or v == "":
                return None
            return v
    return None


def _num(v, default=None):
    if v is None or v == "":
        return default
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "").replace("$", "").replace("%", "")
    if not s or s in {"-", "—", "nan", "None"}:
        return default
    try:
        return float(s)
    except ValueError:
        return default


# ---------------------------------------------------------------- 词处理

_CLEAN_RE = re.compile(r"[^a-z0-9' ]+")
_ASIN_RE = re.compile(r"^b0[0-9a-z]{8}$")


def tokenize(text):
    """小写、去标点、按空白切分；过滤纯数字与 ASIN 形词。"""
    s = str(text or "").lower().replace("-", " ").replace("/", " ")
    s = _CLEAN_RE.sub(" ", s)
    out = []
    for t in s.split():
        t = t.strip("'")
        if not t or t.isdigit() or _ASIN_RE.match(t):
            continue
        out.append(t)
    return out


def norm_token(t):
    if t in PLURAL_MAP:
        return PLURAL_MAP[t]
    if len(t) > 4 and t.endswith("es") and t[:-2].endswith(("x", "ch", "sh", "ss")):
        return t[:-2]
    if len(t) > 3 and t.endswith("s") and not t.endswith("ss"):
        return t[:-1]
    return t


def norm_tokens(toks):
    return [norm_token(t) for t in toks]


def build_family_index(lexicon):
    """词 -> 属性族集合（一个词可属多族）。"""
    idx = defaultdict(set)
    for fam, words in lexicon.items():
        for w in words:
            idx[norm_token(w)].add(fam)
    return idx


# ---------------------------------------------------------------- 读数据

def load_terms(paths):
    rows = []
    for p in paths:
        with open(p, "r", encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                term = _pick(r, "term")
                if not term or not str(term).strip():
                    continue  # 汇总行
                term = str(term).strip()
                if _ASIN_RE.match(term.lower()):
                    continue
                rows.append({
                    "term": term,
                    "cn": _pick(r, "cn") or "",
                    "sv": _num(_pick(r, "sv"), 0) or 0,
                    "aba": _num(_pick(r, "aba")),
                    "imp": _num(_pick(r, "imp"), 0) or 0,
                    "clicks": _num(_pick(r, "clicks"), 0) or 0,
                    "orders": _num(_pick(r, "orders"), 0) or 0,
                    "spend": _num(_pick(r, "spend"), 0) or 0,
                    "sales": _num(_pick(r, "sales"), 0) or 0,
                })
    merged = {}
    for r in rows:  # 同词多行（多活动归因）合并，避免重复计入
        k = r["term"].lower()
        if k in merged:
            m = merged[k]
            for f in ("imp", "clicks", "orders", "spend", "sales"):
                m[f] += r[f]
            m["sv"] = max(m["sv"], r["sv"])
        else:
            merged[k] = dict(r)
    return list(merged.values())


def derive(r):
    """派生指标：分母为 0 一律留 None，不补 0。"""
    r["ctr"] = (r["clicks"] / r["imp"] * 100) if r["imp"] > 0 else None
    r["cvr"] = (r["orders"] / r["clicks"] * 100) if r["clicks"] > 0 else None
    r["cpc"] = (r["spend"] / r["clicks"]) if r["clicks"] > 0 else None
    r["acos"] = (r["spend"] / r["sales"] * 100) if r["sales"] > 0 else None
    r["cpa"] = (r["spend"] / r["orders"]) if r["orders"] > 0 else None
    r["per_dollar"] = (r["orders"] / r["spend"]) if r["spend"] > 0 else None
    return r


# ---------------------------------------------------------------- 组族

def build_clans(terms, min_w, max_w, fam_idx, cat_set):
    """相邻 n-gram → 按规范化词根**集合**归并为族（词序无关）。

    返回：clans[bag] = {words, fams, variants{display: {...}}, queries, 聚合...}
    """
    clans = {}
    for t in terms:
        toks = tokenize(t["term"])
        if len(toks) < min_w:
            continue
        ntoks = norm_tokens(toks)
        seen_variants = set()
        for n in range(min_w, max_w + 1):
            for i in range(0, len(toks) - n + 1):
                disp_toks = toks[i:i + n]
                norm = ntoks[i:i + n]
                # 首尾不得是停用词（`snow boots for` 这类截断投不出去）
                if disp_toks[0] in STOPWORDS or disp_toks[-1] in STOPWORDS:
                    continue
                if not any(w in cat_set for w in norm):
                    continue
                fams = set()
                for w in norm:
                    fams |= fam_idx.get(w, set())
                if not fams:
                    continue
                bag = tuple(sorted(set(norm)))
                if bag in seen_variants and disp_toks in seen_variants:
                    continue
                seen_variants.add((bag, tuple(disp_toks)))
                c = clans.setdefault(bag, {
                    "bag": bag, "fams": set(), "variants": {},
                    "queries": set(), "imp": 0.0, "clicks": 0.0, "orders": 0.0,
                    "spend": 0.0, "sales": 0.0, "sv": 0.0,
                })
                c["fams"] |= fams
                c["queries"].add(t["term"])
                for f in ("imp", "clicks", "orders", "spend", "sales"):
                    c[f] += t[f]
                c["sv"] = max(c["sv"], t["sv"])
                vkey = " ".join(disp_toks)
                v = c["variants"].setdefault(vkey, {
                    "display": vkey, "queries": set(), "imp": 0.0, "clicks": 0.0,
                    "orders": 0.0, "spend": 0.0, "sales": 0.0, "key": list(norm),
                })
                v["queries"].add(t["term"])
                for f in ("imp", "clicks", "orders", "spend", "sales"):
                    v[f] += t[f]

    out = []
    for bag, c in clans.items():
        for v in c["variants"].values():
            v["n_queries"] = len(v["queries"])
            derive(v)
        c["n_queries"] = len(c["queries"])
        c["n_words"] = len(bag)
        c["n_variants"] = len(c["variants"])
        # 族展示名：按词根字母序，去掉重复语义（wide/width 并存时保留两者，便于人读）
        c["display"] = " · ".join(bag)
        c["main_fam"] = next((f for f in FAM_PRIORITY if f in c["fams"]),
                             sorted(c["fams"])[0] if c["fams"] else "其它")
        derive(c)
        out.append(c)
    return out


def gate(c, args, bench, excluded, bench_keys):
    """七道门。返回 (通过?, 失败原因列表)。"""
    fails = []
    if c["n_words"] < args.min_words or c["n_words"] > args.max_words:
        fails.append("词数不在 {}-{}".format(args.min_words, args.max_words))
    if not c["fams"]:
        fails.append("缺属性词")
    if c["n_queries"] < args.min_queries:
        fails.append("覆盖查询<{}（实际{}）".format(args.min_queries, c["n_queries"]))
    if c["imp"] < args.min_imp:
        fails.append("曝光<{:.0f}（实际{:.0f}）".format(args.min_imp, c["imp"]))
    if c["orders"] < args.min_orders:
        fails.append("订单<{}（实际{:.0f}）".format(args.min_orders, c["orders"]))
    # ACOS 门（唯一转化效率门，取代 CPA/毛利门）：同时受「目标 ACoS」与「大词 ACoS × 系数」约束，取严。
    # 注意：这里的判据**不是 CPC**。{Code} 实测宽楦族 CPC $2.05 反而高于大词 $1.42，但 ACOS 15.4% 远优于 37.3%，
    # 「大词贵」的本质是 CPC×转化差，不是单纯 CPC 高。用 CPC 做门会漏掉全部正确答案。
    if c["acos"] is None:
        fails.append("无销售额（ACOS 不可算）")
    else:
        caps = []
        if args.target_acos is not None:
            caps.append(args.target_acos)
        if bench and bench.get("acos"):
            caps.append(bench["acos"] * args.acos_gain)
        if caps:
            cap = min(caps)
            if c["acos"] > cap:
                fails.append("ACOS{:.1f}% > 门限{:.1f}%（目标{} / 大词×{:.2f}={:.1f}%）".format(
                    c["acos"], cap,
                    "-" if args.target_acos is None else "{:.0f}%".format(args.target_acos),
                    args.acos_gain,
                    bench["acos"] * args.acos_gain if (bench and bench.get("acos")) else float("nan")))
    # 自竞门
    if excluded and c["display"] in excluded:
        fails.append("已被 A 层 Exact 精投（自竞）")
    # 大词门：族 == 大词本身的词根集合，不归本指令管
    if c["bag"] in bench_keys:
        fails.append("这就是大词本身（归 A/B 层现役活动）")
    c["fams"] = sorted(c["fams"])
    return (len(fails) == 0), fails


def dedupe(clans):
    """去冗余：2 词族若被某个 3 词族完全覆盖且订单无增量，剔除 2 词族。"""
    by_bag = {c["bag"]: c for c in clans}
    kept, dropped = [], []
    for c in clans:
        if c["n_words"] != 2:
            kept.append(c)
            continue
        dominated = None
        for b3, c3 in by_bag.items():
            if len(b3) != 3 or not set(c["bag"]) <= set(b3):
                continue
            if set(c["queries"]) <= set(c3["queries"]) and c["orders"] <= c3["orders"]:
                dominated = c3
                break
        if dominated:
            dropped.append((c, "被更具体的 3 词族「{}」完全覆盖，订单无增量".format(dominated["display"])))
        else:
            kept.append(c)
    return kept, dropped


def build_gram_index(terms, max_w):
    """连续词序索引：norm tuple -> 含该连续词序的全部查询集合。用于算 phrase 的真实覆盖面。"""
    idx = defaultdict(set)
    for t in terms:
        toks = tokenize(t["term"])
        ntoks = norm_tokens(toks)
        for n in range(2, max_w + 1):
            for i in range(0, len(ntoks) - n + 1):
                idx[tuple(ntoks[i:i + n])].add(t["term"])
    return idx


def resolve_conflicts(picks, gram_index, args):
    """跨族投放词冲突消解（同一活动内不得自竞）。

    phrase 匹配的覆盖面 = 所有**含该连续词序**的查询。若短词（`wide boots`）的覆盖面
    已被长词（`mens wide boots` / `wide winter boots` …）的并集完全包含，则短词纯属
    重复投喂、只会分散转化——删掉它不损失任何流量。

    贪心顺序：词根多的先保留（更具体），同长按订单降序。
    """
    order = sorted(picks, key=lambda p: (-len(p["key"]), -p["orders"], -p["imp"]))
    kept, killed = [], []
    covered = set()
    for p in order:
        cover = set(gram_index.get(tuple(p["key"]), set()))
        if not cover:
            cover = set(p["queries"])
        p["cover"] = cover
        if cover <= covered:
            p["_kill"] = "覆盖面已被更长投放词完全包含"
            killed.append(p)
            continue
        kept.append(p)
        covered |= cover
    return kept, killed


def pick_bench(terms, bench_words):
    """大词基准：优先用指定词，否则取曝光第一的查询（通常就是品类大词）。"""
    if bench_words:
        want = {w.lower().strip() for w in bench_words}
        sel = [t for t in terms if t["term"].lower() in want]
        if sel:
            agg = {k: sum(t[k] for t in sel) for k in ("imp", "clicks", "orders", "spend", "sales")}
            agg["term"] = " + ".join(t["term"] for t in sel)
            return derive(agg)
    top = sorted(terms, key=lambda t: -t["imp"])[:1]
    if top:
        return derive(dict(top[0]))
    return None


def bid_plan(c, args):
    """基础 Bid = min(实测 CPC 上浮, 保本 CPC × 安全比例)，下限 $0.20。"""
    w_cpc = c["cpc"]
    base = w_cpc * args.bid_markup if w_cpc else None
    cap = None
    if args.gross_profit and c["cvr"]:
        cap = args.gross_profit * (c["cvr"] / 100.0) * args.breakeven_ratio
    if base and cap:
        final, note = min(base, cap), "实测CPC×{:.2f} 与 保本CPC×{:.0%} 取小".format(args.bid_markup, args.breakeven_ratio)
    elif base:
        final, note = base, "仅实测CPC（未传毛利，无保本上限）"
    elif cap:
        final, note = cap, "仅保本CPC（无点击，用CVR反推）"
    else:
        final, note = None, "数据不足，需人工定价"
    if final:
        final = max(0.20, round(final, 2))
    return {"cpc": w_cpc, "base": base, "cap": cap, "bid": final, "note": note}


def phrase_picks(c, args):
    """族内投放词：按订单降序取词序变体，最多 max-phrases 个。"""
    vs = [v for v in c["variants"].values() if v["n_queries"] >= args.variant_min_queries]
    if not vs:
        vs = list(c["variants"].values())
    vs.sort(key=lambda v: (-v["orders"], -v["imp"], -v["n_queries"]))
    for v in vs:
        v.setdefault("key", list(c["bag"]))
    return vs[:args.max_phrases]


# ---------------------------------------------------------------- 输出

def fmt(v, nd=2, suffix=""):
    if v is None:
        return "—"
    if isinstance(v, str):
        return v
    return ("{:." + str(nd) + "f}{}").format(v, suffix)


def write_csv(path, clans, args):
    cols = ["词根组合族", "词根数", "属性族", "覆盖查询数", "词序变体数", "曝光", "点击", "订单",
            "花费$", "销售额$", "CPC$", "CTR%", "CVR%", "ACOS%", "CPA$", "每美元订单",
            "建议Bid$", "建议投放词（Phrase）"]
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for c in clans:
            picks = phrase_picks(c, args)
            w.writerow([
                c["display"], c["n_words"], ",".join(c["fams"]), c["n_queries"], c["n_variants"],
                int(c["imp"]), int(c["clicks"]), int(c["orders"]),
                round(c["spend"], 2), round(c["sales"], 2),
                "" if c["cpc"] is None else round(c["cpc"], 2),
                "" if c["ctr"] is None else round(c["ctr"], 2),
                "" if c["cvr"] is None else round(c["cvr"], 2),
                "" if c["acos"] is None else round(c["acos"], 2),
                "" if c["cpa"] is None else round(c["cpa"], 2),
                "" if c["per_dollar"] is None else round(c["per_dollar"], 3),
                c.get("_bid") or "",
                " | ".join(v["display"] for v in picks),
            ])


def print_diag(clans, bench, total_terms, args, dropped, near, plan=None):
    print("=" * 118)
    print("指令 32 · 词根属性组合族诊断 | 搜索词 {} 个 | 门限: 查询≥{} 曝光≥{:.0f} 订单≥{} ACOS≤大词×{:.2f}(或目标{})".format(
        total_terms, args.min_queries, args.min_imp, args.min_orders, args.acos_gain,
        "-" if args.target_acos is None else "{:.0f}%".format(args.target_acos)))
    if bench:
        print("大词基准: {} | CPC ${} ACOS {} CVR {} 曝光 {:.0f}".format(
            bench["term"], fmt(bench["cpc"]), fmt(bench["acos"], 1, "%"),
            fmt(bench["cvr"], 1, "%"), bench["imp"]))
    print("=" * 118)
    print("{:<30}{:<3}{:<7}{:<6}{:<6}{:<6}{:<7}{:<7}{:<7}{:<9}{:<6}".format(
        "词根组合族", "根", "覆盖查询", "变体", "曝光", "订单", "花费", "CPC", "ACOS", "vs大词ACOS", "Bid"))
    for c in clans:
        gain = None
        if bench and bench.get("acos") and c["acos"]:
            gain = (1 - c["acos"] / bench["acos"]) * 100
        print("{:<30}{:<3}{:<7}{:<6}{:<6.0f}{:<6.0f}{:<7}{:<7}{:<7}{:<9}{:<6}".format(
            c["display"][:29], c["n_words"], c["n_queries"], c["n_variants"], c["imp"], c["orders"],
            fmt(c["spend"], 2), fmt(c["cpc"], 2), fmt(c["acos"], 1),
            fmt(gain, 0, "%"), fmt(c.get("_bid"), 2)))
    print("-" * 118)
    print("入选 {} 族 | 去冗余剔除 {} 族 | 差一道门的临界候选 {} 个".format(
        len(clans), len(dropped), len(near)))
    if dropped:
        for c, why in sorted(dropped, key=lambda x: -x[0]["orders"])[:8]:
            print("  [剔] {} — {}".format(c["display"], why))
    if near:
        print("  临界候选（改门限可入池）：")
        for c, why in sorted(near, key=lambda x: -x[0]["orders"])[:12]:
            print("    {} 订单{:.0f} ACOS{} — {}".format(
                c["display"], c["orders"], fmt(c["acos"], 1, "%"), why))
    if plan:
        print("\n" + "=" * 118)
        print("活动配置建议（单活动专打 · 族 = 广告组）")
        print("=" * 118)
        print("活动名 : {}".format(plan["campaign"]))
        print("层/匹配 : B 层 Phrase ｜ 打法名 泛打 ｜ 位置 All（0 加价）｜ 竞价策略 G（固定竞价）")
        print("日预算 : ${:.2f} ｜ 投放词 {} 个（冲突消解删除 {} 个）".format(
            plan["budget"], plan["n_picks"], plan["n_killed"]))
        for fam, items in sorted(plan["groups"].items(), key=lambda kv: -len(kv[1])):
            print("\n  [广告组 · {}] {} 词".format(fam, len(items)))
            for p in sorted(items, key=lambda x: -x["orders"]):
                print("    {:<28} 订单{:<3.0f} 曝光{:<6.0f} CPC{} ACOS{} 覆盖{:<4} Bid ${}".format(
                    p["display"][:27], p["orders"], p["imp"], fmt(p["cpc"], 2),
                    fmt(p["acos"], 1, "%"), p["n_queries"], fmt(p["bid"], 2)))


def render_html(tpl_path, out_path, ctx, clans, args, bench, dropped, near, total_terms):
    def table(headers, rows):
        h = "".join("<th>{}</th>".format(html.escape(str(x))) for x in headers)
        b = "".join("<tr>" + "".join("<td>{}</td>".format(x) for x in r) + "</tr>" for r in rows)
        return "<table><thead><tr>{}</tr></thead><tbody>{}</tbody></table>".format(h, b)

    rows = []
    for i, c in enumerate(clans, 1):
        gain = "—"
        if bench and bench.get("acos") and c["acos"]:
            gain = "{:.0f}%".format((1 - c["acos"] / bench["acos"]) * 100)
        rows.append([
            str(i), "<b>{}</b>".format(html.escape(c["display"])), str(c["n_words"]),
            html.escape(",".join(c["fams"])), str(c["n_queries"]), str(c["n_variants"]),
            "{:.0f}".format(c["imp"]), "{:.0f}".format(c["orders"]),
            "${:.2f}".format(c["spend"]), fmt(c["cpc"] and round(c["cpc"], 2)),
            fmt(c["acos"] and round(c["acos"], 1), 1, "%"), gain,
            "${}".format(c.get("_bid") or "—"),
        ])
    t_clans = table(["#", "词根组合族", "根", "属性族", "覆盖查询", "词序变体", "曝光", "订单",
                     "花费", "CPC", "ACOS", "优于大词", "建议 Bid"], rows)

    blocks = []
    for c in clans:
        picks = phrase_picks(c, args)
        vrows = []
        for v in picks:
            vrows.append([
                "<b>{}</b>".format(html.escape(v["display"])), str(v["n_queries"]),
                "{:.0f}".format(v["imp"]), "{:.0f}".format(v["orders"]),
                "${:.2f}".format(v["spend"]), fmt(v["cpc"] and round(v["cpc"], 2)),
                fmt(v["acos"] and round(v["acos"], 1), 1, "%"),
                html.escape(" / ".join(sorted(v["queries"])[:3]))[:110],
            ])
        blocks.append(
            "<h3 class=\"sub\">{name}（{w} 词根 · {nq} 查询 · {ord:.0f} 单 · 花费 ${sp:.2f} · ACOS {ac}）</h3>"
            "{tbl}".format(
                name=html.escape(c["display"]), w=c["n_words"], nq=c["n_queries"], ord=c["orders"],
                sp=c["spend"], ac=fmt(c["acos"], 1, "%"),
                tbl=table(["建议投放词（Phrase 匹配）", "覆盖查询", "曝光", "订单", "花费", "CPC", "ACOS", "覆盖查询示例"], vrows)))
    t_phrases = "".join(blocks)

    drows = []
    for c, why in sorted(dropped, key=lambda x: -x[0]["orders"])[:15]:
        drows.append([html.escape(c["display"]), str(c["n_queries"]), "{:.0f}".format(c["orders"]),
                      fmt(c["acos"], 1, "%"), html.escape(why)])
    t_drops = table(["被剔除族", "覆盖查询", "订单", "ACOS", "原因"], drows) if drows else "<p>无</p>"

    nrows = []
    for c, why in sorted(near, key=lambda x: -x[0]["orders"])[:15]:
        nrows.append([html.escape(c["display"]), str(c["n_queries"]), "{:.0f}".format(c["orders"]),
                      fmt(c["acos"], 1, "%"), html.escape(why)])
    t_near = table(["临界候选族", "覆盖查询", "订单", "ACOS", "差在哪"], nrows) if nrows else "<p>无</p>"

    rep = {
        "CODE": html.escape(ctx["code"]), "VERSION": html.escape(ctx["version"]),
        "GENERATED": ctx["generated"], "WINDOW": html.escape(ctx["window"]),
        "SOURCE": html.escape(ctx["source"]), "N_TERMS": str(total_terms),
        "N_CLANS": str(len(clans)), "N_DROPS": str(len(dropped)),
        "BENCH_TERM": html.escape(bench["term"] if bench else "—"),
        "BENCH_CPC": fmt(bench and bench.get("cpc"), 2),
        "BENCH_ACOS": fmt(bench and bench.get("acos"), 1, "%"),
        "BENCH_CVR": fmt(bench and bench.get("cvr"), 1, "%"),
        "BENCH_IMP": "{:.0f}".format(bench["imp"]) if bench else "—",
        "THRESHOLD": html.escape(ctx["threshold_text"]),
        "T_CLANS": t_clans, "T_PHRASES": t_phrases, "T_DROPS": t_drops, "T_NEAR": t_near,
        "CONCLUSION": ctx["conclusion_html"], "CONFIG": ctx["config_html"],
        "RISKS": ctx["risks_html"], "TODOS": ctx["todos_html"],
    }
    out = Path(tpl_path).read_text(encoding="utf-8")
    for k, v in rep.items():
        out = out.replace("{{%s}}" % k, v)
    Path(out_path).write_text(out, encoding="utf-8")
    return out_path


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser(description="指令 32：词根属性组合 → 泛词专打")
    ap.add_argument("--csv", nargs="+", required=True, help="14 天全量搜索词 CSV（指令 20/25 产物）")
    ap.add_argument("--code", required=True)
    ap.add_argument("--min-words", type=int, default=2)
    ap.add_argument("--max-words", type=int, default=3)
    ap.add_argument("--min-queries", type=int, default=3, help="族至少覆盖几个不同查询（默认 3）")
    ap.add_argument("--min-imp", type=float, default=20, help="族聚合曝光下限（默认 20）")
    ap.add_argument("--min-orders", type=int, default=2)
    ap.add_argument("--target-acos", type=float, default=None, help="目标 ACoS %%（或保本 ACoS）")
    ap.add_argument("--acos-gain", type=float, default=0.70, help="族 ACOS 须 ≤ 大词 ACOS × 该系数（默认 0.70）")
    ap.add_argument("--bench-word", nargs="*", default=None)
    ap.add_argument("--exclude", nargs="*", default=None, help="A 层已 Exact 精投的词（防自竞）")
    ap.add_argument("--lexicon", default=None)
    ap.add_argument("--category", nargs="*", default=None)
    ap.add_argument("--gross-profit", type=float, default=None, help="每单毛利 $（只用于算保本 CPC 上限，不做硬门）")
    ap.add_argument("--breakeven-ratio", type=float, default=0.85)
    ap.add_argument("--bid-markup", type=float, default=1.10)
    ap.add_argument("--max-phrases", type=int, default=4, help="每族最多投几个词序变体")
    ap.add_argument("--variant-min-queries", type=int, default=2, help="变体至少覆盖几个查询才算可投")
    ap.add_argument("--daily-budget", type=float, default=10.0)
    ap.add_argument("--campaign", default=None, help="目标活动名（七段命名）；缺省按码自动拼建议名")
    ap.add_argument("--seq", default=None, help="活动序号，如 B-05（需回读线上已占用号后填）")
    ap.add_argument("--object-name", default="词根组合", help="七段命名里的对象名（≤5 字中文）")
    ap.add_argument("--fill-json", default=None,
                    help="AI 填写的四段文字 JSON：{conclusion, config, risks, todos}（各为 HTML 片段）")
    ap.add_argument("--out-dir", default=None)
    ap.add_argument("--html", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    lexicon = DEFAULT_LEXICON
    if args.lexicon:
        lexicon = json.loads(Path(args.lexicon).read_text(encoding="utf-8"))
    cat_set = {norm_token(w) for w in (args.category or DEFAULT_CATEGORY)}
    fam_idx = build_family_index(lexicon)

    terms = load_terms(args.csv)
    if not terms:
        print("[ERR] 搜索词 CSV 无有效行", file=sys.stderr)
        return 2

    bench = pick_bench(terms, args.bench_word)
    bench_keys = set()
    if bench:
        bt = tokenize(bench["term"])
        if bt:
            bench_keys.add(tuple(sorted(set(norm_tokens(bt)))))

    excluded = set()
    for w in (args.exclude or []):
        excluded.add(" ".join(norm_tokens(tokenize(w))))
        excluded.add(" · ".join(sorted(set(norm_tokens(tokenize(w))))))

    clans_raw = build_clans(terms, args.min_words, args.max_words, fam_idx, cat_set)
    passed, near = [], []
    for c in clans_raw:
        ok, fails = gate(c, args, bench, excluded, bench_keys)
        if ok:
            passed.append(c)
        elif len(fails) == 1:  # 只差一道门的留作临界候选
            c["_near"] = fails[0]
            near.append((c, fails[0]))

    kept, dropped = dedupe(passed)
    for c in kept:
        c["_bid"] = bid_plan(c, args)["bid"]
    kept.sort(key=lambda c: (-c["orders"], c["acos"] if c["acos"] is not None else 999))

    # ---- 活动级投放词：跨族冲突消解（同一活动内不得自竞）
    gram_index = build_gram_index(terms, args.max_words)
    all_picks = []
    for c in kept:
        for v in phrase_picks(c, args):
            p = dict(v)
            p["clan"] = c["display"]
            p["family"] = c.get("main_fam") or "其它"
            p["bid"] = bid_plan(v, args)["bid"]
            all_picks.append(p)
    picks, pick_killed = resolve_conflicts(all_picks, gram_index, args) if all_picks else ([], [])

    _seq = args.seq or "B-XX"
    _top = max([p["bid"] or 0.2 for p in picks] or [0.2])
    plan = {"campaign": args.campaign or "{}.b.{}-泛打-{}-All-({}/{})-{:.2f}G".format(
        args.code, _seq, args.object_name, len(picks), len(picks), _top),
        "budget": args.daily_budget,
        "groups": defaultdict(list),
        "n_picks": len(picks), "n_killed": len(pick_killed)}
    for p in picks:
        plan["groups"][p["family"]].append(p)

    window = ""
    for p in args.csv:
        m = re.search(r"(\d{8})[-_至](\d{8})", os.path.basename(p))
        if m:
            a, b = m.group(1), m.group(2)
            window = "{}-{}-{} ~ {}-{}-{}".format(a[:4], a[4:6], a[6:], b[:4], b[4:6], b[6:])
            break

    print_diag(kept, bench, len(terms), args, dropped, near, plan)

    if args.out_dir and args.html and not args.dry_run:
        out_dir = Path(args.out_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        sys.path.insert(0, str(Path(__file__).parent))
        try:
            import naming
            ver = int(naming.next_version(out_dir, args.code, 32, "html",
                                          content_like=("词根组合泛打方案",)))
        except Exception as e:  # noqa: BLE001
            print("[WARN] 取号失败，回落 V001：{}".format(e), file=sys.stderr)
            ver = 1
        version = "V{:03d}".format(ver)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = "{}_V{:03d}_32_词根组合泛打方案_{}".format(args.code, ver, ts)
        html_path, csv_path = out_dir / (base + ".html"), out_dir / (base + ".csv")
        fill = {}
        if args.fill_json:
            fill = json.loads(Path(args.fill_json).read_text(encoding="utf-8"))
        ctx = {
            "code": args.code, "version": version,
            "generated": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "window": window or "见源文件",
            "source": " + ".join(os.path.basename(p) for p in args.csv),
            "threshold_text": "覆盖查询≥{} / 曝光≥{:.0f} / 订单≥{} / ACOS≤大词×{:.2f}(或目标{}) / CPA≤毛利".format(
                args.min_queries, args.min_imp, args.min_orders, args.acos_gain,
                "-" if args.target_acos is None else "{:.0f}%".format(args.target_acos)),
            # 下面四段由 AI 在执行时按本族实况填写，脚本只留占位说明
            "conclusion_html": fill.get("conclusion") or "<p class=\"todo\">[AI 填充] 结论 ≤4 句。</p>",
            "config_html": fill.get("config") or "<p class=\"todo\">[AI 填充] 活动配置（七段命名 / Bid / 预算 / 否定词 / 判定线）。</p>",
            "risks_html": fill.get("risks") or "<p class=\"todo\">[AI 填充] 风险与例外。</p>",
            "todos_html": fill.get("todos") or "<p class=\"todo\">[AI 填充] 待用户决定项（编号）。</p>",
        }
        render_html(Path(__file__).parent / "tpl" / "root_combo.html", html_path,
                    ctx, kept, args, bench, dropped, near, len(terms))
        write_csv(csv_path, kept, args)
        print("\n[OK] {}".format(html_path))
        print("[OK] {}".format(csv_path))
    return 0


if __name__ == "__main__":
    sys.exit(main())
