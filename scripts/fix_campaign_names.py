#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""指令 34 配套引擎：改完自动修正活动名（七段重算 → 只改不一致的）。

设计原则（与 SKILL.md「指令 34」硬规则一致，改动前请先读那一节）
------------------------------------------------------------------
1. **只自动修正「纯可复算段」**：尾缀数值 / 策略字母 / 启用比例。这三段完全由配置推出，
   算得出来就能改，不依赖任何人工判断。
2. **不动「语义段」**：打法名 / 对象名 / 位置段一律沿用原名，只输出告警。
   打法判档是历史数据结论、对象名是投放词族标签，配置改动不会让它们变；
   每次改名重判会让名称漂移、台账对不上。
3. **拿不到全量词 bid 就禁止猜**：尾缀保持原值并标 PARTIAL。
   领星 `ad_campaign_keyword_report` 只返回窗口内有数据的词，paused 活动的零曝光词拿不到。

用法
----
  # 干跑（默认，不写任何线上实体）：出修正计划 CSV
  python scripts/fix_campaign_names.py --snapshot live.json --keywords kw.json --out plan.csv

  # 真改：逐批走领星 put_campaigns_sp，改完自动回读当日报表验证
  python scripts/fix_campaign_names.py --snapshot live.json --keywords kw.json \
      --profile 9000000000000016 --apply

  # 只改某几个活动
  python scripts/fix_campaign_names.py ... --campaign-id 900000000000036

参数
----
  --snapshot     领星 `ad_campaign_report` 原始记录 JSON（list 或含 list/data 的对象）
  --keywords     关键词快照 JSON，可选；元素含 campaign_id / state|status / bid
  --portfolio    只处理该 portfolio_id
  --campaign-id  可重复，只处理指定活动
  --out          计划 CSV 路径（默认 fix_names_plan_<时间戳>.csv）
  --apply        真正写入（缺省干跑）
  --max-age      快照新鲜度阈值（分钟，默认 30）；超龄拒绝 --apply
  --force        快照超龄也照改（危险，需配合人工确认）

退出码：0 = 全部一致或已改完；1 = 有需修项但处于干跑；2 = 执行失败
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import sys
import time
from collections import defaultdict
from datetime import datetime

# --- 七段命名 --------------------------------------------------------------
# 2026-11-26 22:52 架构第 18 版（`ai架构思路 (4).md`，354 行 / 14,012 B / `343aefe46e4c`）定为现行唯一规范：
#   v18   = [D-]<前缀>.<层-序号>-<最高竞价><策略>-<自定名称>-<位置>-(<投放数>)[-<广告商品>]
#           例：PRD-05.A-01-2.00U-xxx-Top-(2/2)；广告商品段默认不写、写了放最末
# 三点硬变化：① 尾缀（最高竞价+策略）紧贴序号、排在自定名称之前；② 广告商品段从第 2 段
# 移到最末且默认不写；③ 最高竞价一律保留 2 位小数（2.00U，不再 2.0U）。
# 解析仍兼容 v16（22:43 曾用的 `…-style-pos-tail-(e/t)`）与 old/canon/alt 三种历史写法，
# 但**回写一律输出 v18 段序**；已写出的 scope（`.x.`）保留并移到末尾，删除须单独授权。
# 17:58 版曾按误版把「括号排在位置前」当新段序，20:09 更正版已反转；canon 与 old 的
# 段序其实一致，差别只在自定名是单段还是双段。三种写法都允许解析，且**回写时保持各自
# 原段序/原名段数**（规则更新 ≠ 线上写入授权，改名迁移须用户单独授权）。
# 位置段取值统一兼容 All/Top/Tp/Os/Pg：规则定义 `Tp`，线上历史实配为 `Top`，不自动改。
# 层级段按 8 层架构扩展为 A/B/C/D/E/SB/SBV/SD（20:09 更正版新增后三层）。

LAYER = r"(?P<layer>[A-E]|X|SBV|SB|SD)"  # 2026-11-25：补 X（622 第 9 层混合层），此前 X 层活动全判 UNPARSEABLE
POS = r"(?P<pos>All|Top|Tp|Os|Pg)"
# 2026-11-26：「没有 All 就是 All」——位置段整体可缺省，缺省即 All（新规不再写 -All-）。
POS_OPT = r"(?:-" + POS + r")?"
# 2026-11-24：scope 段改为可选——PRD-03 等产品的活动名无 `.x.`/`.b.` 中段（`PRD-03.A-05-…`），
# 旧正则强制要求 scope 会把这类活动全部判 UNPARSEABLE。
HEAD = r"^(?:(?P<dep>D)-)?(?P<prefix>[A-Za-z0-9]+)\.(?:(?P<scope>[bx])\.)?" + LAYER + r"-(?P<seq>\d{2})-"
TAIL_NOEND = r"(?P<tail>\d+(?:\.\d+)?)(?P<let>[GOU])"
TAIL = TAIL_NOEND + r"$"
# 2026-11-26 22:43 裁定 W220：新序——尾缀(最高竞价+策略) 在前、投放数括号收尾
TAIL_NEW = TAIL_NOEND + r"-\((?P<en>\d+)/(?P<tot>\d+)\)$"
# 2026-11-26 22:52 架构第 18 版：广告商品段（`.x.`）默认不写，写了放最末。
SCOPE_TAIL = r"(?:-(?P<scope2>[bx]))?$"

NAME_RE_V18 = re.compile(  # v18：架构第 18 版（现行唯一生成格式）——序号 → 尾缀 → 名称 → 位置 → 括号 [→ 商品]
    HEAD + TAIL_NOEND + r"-(?P<style>.+?)" + POS_OPT
    + r"-\((?P<en>\d+)/(?P<tot>\d+)\)" + SCOPE_TAIL
)

NAME_RE_V16 = re.compile(  # v16：架构第 16 版新序（尾缀前置、括号收尾），仅兼容解析、不再生成
    HEAD + r"(?P<style>.+?)" + POS_OPT + r"-" + TAIL_NEW
)

NAME_RE = re.compile(  # old：11-04 22:58 双段名（线上 PRD-01 现存 44 条）
    HEAD + r"(?P<style>[^-]+)-(?P<obj>[^-]+)" + POS_OPT
    + r"-\((?P<en>\d+)/(?P<tot>\d+)\)-" + TAIL
)

NAME_RE_CANON = re.compile(  # canon：20:09 更正版标准段序（单段 + 位置在括号前，位置段可省略）
    HEAD + r"(?P<style>.+?)" + POS_OPT
    + r"-\((?P<en>\d+)/(?P<tot>\d+)\)-" + TAIL
)

NAME_RE_ALT = re.compile(  # alt：17:43 误版段序（单段 + 括号在位置前），仅兼容不生成
    HEAD + r"(?P<style>.+?)-"
    + r"\((?P<en>\d+)/(?P<tot>\d+)\)" + POS_OPT + r"-" + TAIL
)

#: 竞价策略 → 名称字母 / 上限倍数。**固定竞价与只降低都是 ×1，提高和降低 ×2**。
STRATEGY = {
    "manual": ("G", 1.0),
    "legacyForSales": ("O", 1.0),
    "autoForSales": ("U", 2.0),
}

PLACEMENT_FIELDS = (
    ("Top", "placement_top"),
    ("OS", "placement_rest_of_search"),
    ("PP", "placement_product_page"),
    ("Pg", "placement_page"),
)

LIST_KEYS = ("list", "recordList", "records", "rows", "items", "data")


def rows_of(res, depth=0):
    """从领星任意嵌套返回里挖出记录数组。"""
    if depth > 4:
        return []
    if isinstance(res, list):
        return res
    if not isinstance(res, dict):
        return []
    for k in LIST_KEYS:
        v = res.get(k)
        if isinstance(v, list):
            return v
        if isinstance(v, dict):
            got = rows_of(v, depth + 1)
            if got:
                return got
    return []


def parse_name(name):
    """返回段字典 + `order`（old/canon/alt）。2026-11-07 20:09 更正版，见 NAME_RE 注释。

    双段名必须优先匹配：否则 canon 的单段 `style` 会把「打法-对象」吞成一段，
    回写时就会把线上 44 条旧名悄悄改成单段格式（属未授权的改名）。
    """
    s = (name or "").strip()
    # 2026-11-26 22:52：v18（第 18 版段序）优先；v16 与旧序三种写法兜底兼容。
    for rx, order in ((NAME_RE_V18, "v18"), (NAME_RE_V16, "v16"), (NAME_RE, "old"), (NAME_RE_CANON, "canon"), (NAME_RE_ALT, "alt")):
        m = rx.match(s)
        if m:
            d = m.groupdict()
            d["order"] = order
            d.setdefault("obj", "")  # canon/alt 无独立对象段，保持字段完整
            # 2026-11-26 22:52：广告商品段可能在最末（v18）或第 2 段（历史写法），统一收进 scope
            if d.get("scope2") and not d.get("scope"):
                d["scope"] = d["scope2"]
            # 2026-11-26：位置段缺省 = All（新规不写 -All-），no_pos 标记原名是否省略了该段
            d["no_pos"] = not bool(d.get("pos"))
            if d["no_pos"]:
                d["pos"] = "All"
            # old 双段名的 `obj` 会把位置词吞进去（`A-01-wallet chain-All-` → obj=All），
            # 这是 POS 段可选后新出现的歧义，须还原成「位置段」而非「省略位置」。
            if order == "old" and d["no_pos"] and (d.get("obj") or "") in ("All", "Top", "Tp", "Os", "Pg"):
                d["pos"] = d["obj"]
                d["obj"] = ""
                d["no_pos"] = False
            return d
    return None


def fmt_money(x):
    """尾缀格式：**恒保留 2 位小数**（架构第 18 版 2026-11-26 22:52 明写「保留2位小数」）。

    2.0 → `2.00`、1.2 → `1.20`、1.15 → `1.15`；先去浮点噪声再四舍五入到 2 位，
    不再做去尾零（v16 及以前的 `2.0`／`1.2` 写法作废）。
    """
    return "%.2f" % round(x + 1e-9, 2)


def strategy_of(rec):
    """领星 ad_campaign_report 的 bidding 是 JSON 字符串，需兼容解析。"""
    b = rec.get("bidding")
    if isinstance(b, str):
        try:
            b = json.loads(b)
        except Exception:
            b = {}
    return (b or {}).get("strategy")


def placements_of(rec):
    """位置加价：先取 placement_* 扁平字段，再用 bidding.adjustments 覆盖（取较大值）。

    领星对「加价为 0」的位置不回传 adjustment 条目，故缺项按 0 处理；
    两种来源都可能不全，取 max 才不会低估上限。
    """
    out = {}
    for label, field in PLACEMENT_FIELDS:
        v = rec.get(field)
        try:
            out[label] = float(v) if v not in (None, "") else 0.0
        except (TypeError, ValueError):
            out[label] = 0.0
    b = rec.get("bidding")
    if isinstance(b, str):
        try:
            b = json.loads(b)
        except Exception:
            b = {}
    alias = {"placementTop": "Top", "placementRestOfSearch": "OS", "placementPage": "Pg",
             "placementProductPage": "PP"}
    for a in ((b or {}).get("adjustments") or []):
        lab = alias.get(a.get("predicate") or "")
        if not lab:
            continue
        try:
            pct = float(a.get("percentage") or 0)
        except (TypeError, ValueError):
            pct = 0.0
        out[lab] = max(out.get(lab, 0.0), pct)
    return out


def word_stats(kw_rows):
    """{campaign_id: {'total': n, 'enabled': m, 'max_bid': x}}，只统计 enabled 词的最高 bid。"""
    agg = defaultdict(lambda: {"total": 0, "enabled": 0, "max_bid": 0.0})
    for r in kw_rows:
        cid = str(r.get("campaign_id") or r.get("campaignId") or "")
        if not cid:
            continue
        a = agg[cid]
        a["total"] += 1
        state = str(r.get("state") or r.get("status") or "").lower()
        if state not in ("enabled", "active", "1"):
            continue
        a["enabled"] += 1
        try:
            bid = float(r.get("bid") or 0)
        except (TypeError, ValueError):
            bid = 0.0
        if bid > a["max_bid"]:
            a["max_bid"] = bid
    return agg


def is_managed(rec):
    """优麦云托管活动：永不改名、永不写。"""
    name = (rec.get("name") or "").upper()
    pf = (rec.get("portfolio_name") or "").upper()
    return name.startswith("YMY") or "YMY-" in name or pf.startswith("YMY")


def build_row(rec, stats):
    """返回一条修正计划。"""
    name = (rec.get("name") or "").strip()
    cid = str(rec.get("campaign_id") or rec.get("campaignId") or "")
    row = {
        "campaign_id": cid,
        "old": name,
        "new": name,
        "segments": "",
        "strategy": strategy_of(rec) or "",
        "state": rec.get("state") or "",
        "budget": rec.get("budget") or rec.get("daily_budget") or "",
        "max_bid": "",
        "max_adj": "",
        "words": "",
        "verdict": "",
        "note": "",
    }

    if is_managed(rec):
        row["verdict"] = "LOCKED"
        row["note"] = "YMY- 托管活动，永不改名"
        return row

    seg = parse_name(name)
    if not seg:
        row["verdict"] = "UNPARSEABLE"
        row["note"] = "不是七段格式（旧名 / 测试活动），不动"
        return row

    strat = strategy_of(rec)
    if strat not in STRATEGY:
        row["verdict"] = "PARTIAL"
        row["note"] = "竞价策略字段缺失或非 SP 枚举（%s），不改字母" % (strat or "空")
        return row

    letter, mult = STRATEGY[strat]
    pcts = placements_of(rec)
    max_adj = max(pcts.values()) if pcts else 0.0
    row["max_adj"] = "%g" % max_adj

    st = stats.get(cid)
    changes = []
    name_total = int(seg["tot"])

    # --- 全量校验（最容易踩的一条，2026-11-05 PRD-01 干跑实测）：
    # 词快照常常是「窗口内有数据的词」而非全量，用它算总数会把 (2493/2493) 算成 (1095/1097)。
    # 判据：快照总数 < 名称里的总数 → 快照缺词 → 比例与最高 bid 都不可信，整体降级 PARTIAL。
    incomplete = bool(st) and st["total"] < name_total

    if not st or not st["max_bid"] or incomplete:
        if not st:
            why = "无词快照，尾缀与比例不可复算"
        elif not st["max_bid"]:
            why = "词快照里无 enabled bid，尾缀不可复算"
        else:
            why = "词快照不全（%d 词 < 名称里 %d 词），尾缀与比例均不可复算" % (st["total"], name_total)
        row["verdict"] = "PARTIAL"
        row["note"] = why + "，保持原值"
        if seg["let"] != letter:
            changes.append("策略字母 %s→%s" % (seg["let"], letter))
            row["new"] = name[: -len(seg["let"] + seg["tail"])] + fmt_money(float(seg["tail"])) + letter
            row["verdict"] = "FIX"
            row["note"] = why + "（仅改字母，数值沿用）"
        row["segments"] = "、".join(changes) or "无"
        return row

    cap = st["max_bid"] * (1 + max_adj / 100.0) * mult
    new_tail = fmt_money(cap)
    row["max_bid"] = "%g" % st["max_bid"]
    row["words"] = "%d/%d" % (st["enabled"], st["total"])

    if new_tail != fmt_money(float(seg["tail"])):
        changes.append("尾缀 %s%s→%s%s" % (seg["tail"], seg["let"], new_tail, letter))
    if seg["let"] != letter:
        changes.append("策略字母 %s→%s" % (seg["let"], letter))
    if st["enabled"] != int(seg["en"]) or st["total"] != int(seg["tot"]):
        changes.append(
            "启用比例 (%s/%s)→(%d/%d)" % (seg["en"], seg["tot"], st["enabled"], st["total"])
        )

    if not changes:
        row["verdict"] = "OK"
        row["note"] = "七段可复算部分与配置一致"
        return row

    # 2026-11-26 22:52（架构第 18 版）：回写统一 v18 段序——
    #   <前缀>.<层-序号>-<最高竞价><策略>-<自定名称>-<位置>-(<投放数>)[-<广告商品>]
    # 尾缀紧贴序号、自定名称在其后；广告商品段原名为 `.x.` 的保留并移到最末（删除须单独授权）；
    # 位置段为 All 时整段省略；`D-` 前缀原样保留；old 双段名把「打法-对象」合成一个名称段。
    pref = ("D-" if seg.get("dep") else "") + seg["prefix"]
    scope_seg = ("-" + seg["scope"]) if seg.get("scope") else ""
    # 2026-11-26 21:29「没有 All 就是 All」：显式写了 -All 的历史名，改名时一并去掉该段。
    pos_seg = "" if (seg.get("no_pos") or seg["pos"] == "All") else ("-" + seg["pos"])
    style_seg = seg["style"] if not seg.get("obj") else (seg["style"] + "-" + seg["obj"])
    row["new"] = "%s.%s-%s-%s%s-%s%s-(%d/%d)%s" % (
        pref, seg["layer"], seg["seq"], new_tail, letter,
        style_seg, pos_seg, st["enabled"], st["total"], scope_seg,
    )
    row["segments"] = "、".join(changes)
    row["verdict"] = "FIX"

    # --- 语义段告警（只提示，不自动改）
    warn = []
    if not seg.get("no_pos") and seg["pos"] != "All" and max_adj <= 15:
        warn.append("位置段写 %s 但最高加价仅 %g%%，疑似全位置同价→应为 All（新规可整段省略）" % (seg["pos"], max_adj))
    if not seg.get("no_pos") and seg["pos"] == "All" and max_adj >= 50:
        warn.append("位置段写 All 但最高加价 %g%%，若为专位拉满应写具体位置" % max_adj)
    if warn:
        row["note"] = "；".join(warn)
    return row


# --- 领星写入与回读 --------------------------------------------------------

def _lx():
    sk = os.path.join(os.path.dirname(os.path.abspath(__file__)), "keyword_library")
    sys.path.insert(0, sk)
    import pull_lx as P

    P.init()
    return P


def _act(P, tool, params, tries=4):
    for i in range(tries):
        try:
            r = P._action_once(tool, params)
            if r:
                return r
        except Exception as e:  # noqa: BLE001
            print("   retry %d %s" % (i, str(e)[:90]))
            time.sleep(2 * (i + 1))
    return None


def apply_renames(rows, profile):
    """逐批改名，返回 [(campaign_id, code, msg)]。只传 campaignId + name。"""
    P = _lx()
    todo = [r for r in rows if r["verdict"] == "FIX"]
    results = []
    for i in range(0, len(todo), 10):
        batch = todo[i:i + 10]
        payload = {
            "profile_id": profile,
            "api_version": "adsV1",
            "module_name": "Mcp",
            "one_more": 0,
            "api_method": "put_campaigns",
            "ad_type": "sp",
            "api_params": {"campaigns": [{"campaignId": r["campaign_id"], "name": r["new"]} for r in batch]},
        }
        print("=== 改名批次 %d-%d ===" % (i + 1, i + len(batch)))
        raw = _act(P, "put_campaigns_sp", payload)
        got = rows_of(raw)
        by_id = {}
        for x in got:
            cid = str(x.get("campaignId") or "")
            by_id[cid] = (
                str(x.get("code") or "").upper(),
                str(x.get("description") or x.get("message") or "")[:80],
            )
        for r in batch:
            code, msg = by_id.get(r["campaign_id"], ("MISSING", "响应中无该活动"))
            results.append((r["campaign_id"], r["new"], code, msg))
            print("  %-18s %-9s %s" % (r["campaign_id"], code, msg if code != "SUCCESS" else ""))
        time.sleep(1)
    return results


def verify_report(profile, date_str, expect):
    """改名验证只认领星 ad_campaign_report 当日 name（优麦云 campaignName 是 T-1 快照）。"""
    P = _lx()
    live = {}
    for page in range(1, 6):
        raw = _act(P, "ad_campaign_report", {
            "report_date": "%s - %s" % (date_str, date_str),
            "profile_ids": [profile], "page": page, "length": 200,
            "sort_field": "spends", "sort_type": "desc",
        })
        lst = rows_of(raw)
        if not lst:
            break
        for r in lst:
            cid = str(r.get("campaign_id") or "")
            if cid:
                live[cid] = (r.get("name") or "").strip()
        if len(lst) < 200:
            break
    bad = [(cid, want, live.get(cid)) for cid, want in expect.items() if live.get(cid) != want]
    return len(expect) - len(bad), bad, live


# --- 主流程 ----------------------------------------------------------------

def snapshot_age_minutes(rows):
    best = None
    for r in rows:
        for field in ("updated_at", "update_ex_at"):
            v = r.get(field)
            if not v:
                continue
            try:
                t = datetime.strptime(str(v)[:19], "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if best is None or t > best:
                best = t
    if not best:
        return None
    return (datetime.now() - best).total_seconds() / 60.0


def main():
    ap = argparse.ArgumentParser(description="指令 34：改完自动修正活动名（七段重算）")
    ap.add_argument("--snapshot", required=True, help="领星 ad_campaign_report 原始 JSON")
    ap.add_argument("--keywords", default=None, help="关键词快照 JSON（可选）")
    ap.add_argument("--portfolio", default=None, help="只处理该 portfolio_id")
    ap.add_argument("--campaign-id", action="append", default=None, help="只处理指定活动，可重复")
    ap.add_argument("--out", default=None, help="计划 CSV 输出路径")
    ap.add_argument("--profile", default=None, help="领星 profile_id（--apply 必填）")
    ap.add_argument("--apply", action="store_true", help="真正写入（缺省干跑）")
    ap.add_argument("--max-age", type=float, default=30.0, help="快照新鲜度阈值分钟（默认 30）")
    ap.add_argument("--force", action="store_true", help="快照超龄也照改")
    ap.add_argument("--include-paused", action="store_true",
                    help="连 paused 一起修（默认只改 enabled，铁律 L3；仅在用户明说含暂停时使用）")
    args = ap.parse_args()

    with open(args.snapshot, encoding="utf-8") as f:
        rows = rows_of(json.load(f))
    if not rows:
        print("快照为空：%s" % args.snapshot)
        return 2

    if args.portfolio:
        rows = [r for r in rows if str(r.get("portfolio_id")) == str(args.portfolio)]
    if args.campaign_id:
        want = {str(x) for x in args.campaign_id}
        rows = [r for r in rows if str(r.get("campaign_id")) in want]

    # 铁律 L3（2026-11-22）：改活动默认只改 enabled，paused 连改名也不动。
    if not args.include_paused:
        skipped = [r for r in rows if str(r.get("state") or "").lower() != "enabled"]
        if skipped:
            print("按铁律 L3 跳过非 enabled 活动 %d 个（确需连暂停一起修加 --include-paused）" % len(skipped))
        rows = [r for r in rows if str(r.get("state") or "").lower() == "enabled"]

    kw_rows = []
    if args.keywords:
        with open(args.keywords, encoding="utf-8") as f:
            kw_rows = rows_of(json.load(f))
    stats = word_stats(kw_rows)

    age = snapshot_age_minutes(rows) if "--apply" else snapshot_age_minutes(rows)
    if age is not None:
        print("快照最新 updated_at 距今 %.1f 分钟" % age)
        if args.apply and age > args.max_age and not args.force:
            print("✗ 快照超龄（> %.0f 分钟）拒绝写入；先重拉 ad_campaign_report，或加 --force" % args.max_age)
            return 2

    plan = [build_row(r, stats) for r in rows]
    counts = defaultdict(int)
    for p in plan:
        counts[p["verdict"]] += 1

    print("\n%-18s %-4s %-10s %-12s %s" % ("campaign_id", "判定", "最高bid", "尾缀", "变动 / 备注"))
    for p in plan:
        if p["verdict"] == "OK":
            continue
        print("%-18s %-6s %-10s %-12s %s" % (
            p["campaign_id"], p["verdict"], p["max_bid"] or "-",
            "%s → %s" % (p["old"][-12:], p["new"][-12:]) if p["new"] != p["old"] else "不动",
            p["segments"] if p["verdict"] == "FIX" else p["note"]))
    print("\n汇总：" + " · ".join("%s %d" % (k, counts[k]) for k in
                                 ("OK", "FIX", "PARTIAL", "UNPARSEABLE", "LOCKED") if counts[k]))

    out = args.out or "fix_names_plan_%s.csv" % datetime.now().strftime("%Y%m%d_%H%M%S")
    with open(out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["campaign_id", "现名", "目标名", "变动段", "策略", "状态", "日预算",
                    "最高bid", "最高加价%", "词启/总", "判定", "备注"])
        for p in plan:
            w.writerow([p["campaign_id"], p["old"], p["new"], p["segments"], p["strategy"],
                        p["state"], p["budget"], p["max_bid"], p["max_adj"], p["words"],
                        p["verdict"], p["note"]])
    print("计划已写入 %s" % out)

    todo = [p for p in plan if p["verdict"] == "FIX"]
    if not todo:
        return 0
    if not args.apply:
        print("\n干跑结束：%d 个待改，未写入。确认后加 --profile <id> --apply" % len(todo))
        return 1
    if not args.profile:
        print("✗ --apply 需要 --profile")
        return 2

    results = apply_renames(plan, args.profile)
    ok_n = sum(1 for _, _, code, _ in results if code == "SUCCESS")
    print("\n写入：成功 %d / %d" % (ok_n, len(results)))

    today = datetime.now().strftime("%Y-%m-%d")
    expect = {p["campaign_id"]: p["new"] for p in plan if p["verdict"] == "FIX"}
    ok_v, bad, _ = verify_report(args.profile, today, expect)
    print("回读验证（领星 %s 当日报表）：一致 %d / %d" % (today, ok_v, len(expect)))
    for cid, want, got in bad:
        print("  ✗ %-18s 期望 %s ｜ 实际 %s" % (cid, want, got))
    return 0 if ok_v == len(expect) else 2


if __name__ == "__main__":
    sys.exit(main())
