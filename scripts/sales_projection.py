#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""指令 30 · 销售推演计划（全局视角：库存 / 单位经济 / 需求份额 / 广告效率 → 净利）

把「这个品这一季能卖多少、能赚多少、靠什么路径」一次算清，产出十节固定结构 HTML。
**纯本地计算，不连任何接口**：所有输入由调用方（AI 读记忆卡/固定信息/04/对标文件）组装成
JSON 配置传进来，脚本只负责算与渲染，保证同一份配置任何时候重算结果一致。

用法
----
    python sales_projection.py --config PRD-01_sales.json            # 生成报告
    python sales_projection.py --config x.json --dry-run        # 只算不落盘
    python sales_projection.py --example > cfg.json             # 导出配置模板
    python sales_projection.py --config x.json --self-check     # 生成后跑检查（推荐）

产物
----
    <out_dir>/<Code>_V<NNN>_30_<content>_<YYYYMMDD_HHMMSS>.html
    <out_dir>/数据源/<报告名>/00_数据源说明.md      （非 dry-run）
    <out_dir>/数据源/<报告名>/01_推演参数.json      （非 dry-run，配置原样快照）
旧版按 naming.archive_old_versions 移入同目录 历史文件/。

**脚本自身的两条硬约束（历史事故）**
1. 千分位数字绝不进 JS：JS 里的数一律走 `*_RAW`（str 裸值）。`var a=1,868` 是语法错误，
   会让整段脚本静默失效（滑块全死、输出全为破折号）。`--self-check` 会拦。
2. 每个占位符必须有值：渲染后若仍有 `{{X}}` 残留直接抛错，不落盘。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import naming  # noqa: E402

TPL = Path(__file__).resolve().parent / "tpl" / "sales_projection.html"
CONTENT_LIKE = ("销售推演",)

TZ = "GMT+8"


# ---------------------------------------------------------------- 格式化小工具
def m(x) -> str:
    """金额（千分位，无符号决策）。"""
    return f"${x:,.0f}"


def sgn(x) -> str:
    """带符号金额：正数 +$1,234，负数 −$1,234。"""
    return ("+" if x >= 0 else "−") + f"${abs(x):,.0f}"


def d2(x) -> str:
    return f"${x:,.2f}"


def pct(x, nd=1) -> str:
    return f"{x * 100:.{nd}f}%"


# ---------------------------------------------------------------- 配置
def example_config() -> dict:
    """导出给调用方填空的模板（字段含义见 SKILL.md 指令 30）。"""
    return {
        "product": {"code": "XX", "name": "产品名", "asin": "", "store": "", "marketplace": "US"},
        "window": {"begin": "2026-11-04", "end": "2027-02-08"},
        "unit": {"landed": 20.0, "fba": 9.0, "commission": 0.15,
                 "price_now": 49.99, "price_top": 62.99,
                 "price_bands": [44.99, 49.99, 53.99, 57.99, 62.99]},
        "stock": {"total": 1000, "available": 500, "inbound": 300, "reserved": 200,
                  "inbound_eta": "12-10", "inbound_note": "MM-DD 发出、至今 N 天未签收",
                  "release_pct": 60, "store_months": 8, "store_fee": 0.30, "dump_price": 39.99},
        "efficiency": {"cpc": 1.5, "cvr": 0.036, "cpa_target": 15, "cpc_target": 1.0,
                       "budget_cap": 150, "budget_high": 210},
        "baseline": {"orders_nonvine": 60, "days": 22, "month": 10, "nat_actual_note": "22 天 9 单"},
        "benchmark": {"asin": "", "monthly": {"2025-11": 1000, "2025-12": 2000},
                      "peak_month": 12,
                      "sources": "卖家精灵（逐月销量）+ Keepa（价格/BSR）",
                      "elastic_note": "三种弹性下的最优价见上表。"},
        "plans": [
            {"name": "现状不改", "price": 49.99, "budget": 80, "cpa": 42, "nat": 116},
            {"name": "只加预算", "price": 49.99, "budget": 150, "cpa": 42, "nat": 116},
            {"name": "只治 CPA（不提价）", "price": 53.99, "budget": 150, "cpa": 15, "nat": 350},
            {"name": "价格 + 治 CPA", "price": 57.99, "budget": 150, "cpa": 15, "nat": 420},
            {"name": "上限口径（全期最高价）", "price": 62.99, "budget": 210, "cpa": 15, "nat": 550},
            {"name": "激进清仓", "price": 44.99, "budget": 150, "cpa": 18, "nat": 90},
        ],
        "exec_phases": [
            {"label": "11 月", "days": 27, "rate_month": 11, "price": 57.99, "cpa": 15, "nat_share": 0.30},
            {"label": "12 月", "days": 31, "rate_month": 12, "price": 62.99, "cpa": 15, "nat_share": 0.30},
            {"label": "1 月", "days": 31, "rate_month": 1, "price": 54.99, "cpa": 18, "nat_share": 0.30},
            {"label": "2 月", "days": 8, "rate_month": 2, "price": 49.99, "cpa": 15, "nat_share": 0.30},
        ],
        "phases": [
            {"name": "一期·诊断", "tag": "不动价格，只动效率", "span": "11-04 ~ 11-10", "days": 7,
             "price": "49.99", "budget": "120", "cpa": "42 → 33", "cls": "hot",
             "verify": "验收：每单广告费 ≤$33。<br>这段允许亏 {{T1_LOSS}}，封顶 {{T1_SPEND}} 广告费，是买诊断数据的钱。"},
            {"name": "二期·提价验证", "tag": "", "span": "11-11 ~ 11-20", "days": 10,
             "price": "57.99", "budget": "150", "cpa": "25", "cls": "",
             "verify": "验收：日销与 CVR 双达标。<br>止损：CVR 与日销跌破下限即退回原价。"},
            {"name": "三期·收割", "tag": "一年只有这一次", "span": "11-21 ~ 12-31", "days": 41,
             "price": "57.99 → 62.99", "budget": "210", "cpa": "15", "cls": "ok",
             "verify": "验收：峰值月日销达标。<br>跌破下限则回价并把预算降回上限内。"},
            {"name": "收尾", "tag": "", "span": "01-01 ~ 02-08", "days": 39,
             "price": "54.99 → 49.99", "budget": "120 → 60", "cpa": "18", "cls": "",
             "verify": "验收：月底剩货 ≤ 预定值。<br>超出部分不甩卖，转下一季。"},
        ],
        "demand_by_month": {"11": 405, "12": 837, "1": 527, "2": 128},
        "actions": ["补齐到仓日", "把每单广告费压到目标值", "评论阶梯", "提价与止损线", "预算授权", "剩货不甩卖"],
        "profile": [
            ["库存", "总 1,000 / 可售 500 / 在途 300", "可售是硬上限"],
            ["单位经济", "毛利 $X/双", "低于目标 ACoS 已亏"],
        ],
        "notes": {
            "stock_note": "", "start_note": "", "seasonal_note": "",
            "cpc_feasible": "已有出单词实测证明可达", "cvr_feasible": "需评论与页面配合",
        },
    }


def load_config(path: Path) -> dict:
    cfg = json.loads(path.read_text(encoding="utf-8"))
    for key in ("product", "window", "unit", "stock", "efficiency", "benchmark"):
        if key not in cfg:
            raise SystemExit(f"配置缺 section: {key}")
    return cfg


# ---------------------------------------------------------------- 计算
class Model:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        u, s, e, b = cfg["unit"], cfg["stock"], cfg["efficiency"], cfg["benchmark"]
        self.code = cfg["product"]["code"]
        self.prod = cfg["product"].get("name", "")
        self.begin = date.fromisoformat(cfg["window"]["begin"])
        self.end = date.fromisoformat(cfg["window"]["end"])
        self.days = (self.end - self.begin).days + 1

        self.landed, self.fba, self.comm = float(u["landed"]), float(u["fba"]), float(u["commission"])
        self.price_now, self.price_top = float(u["price_now"]), float(u["price_top"])
        self.bands = [float(x) for x in u.get("price_bands") or [self.price_now, self.price_top]]

        self.stock = int(s["total"])
        self.avail, self.inbound, self.reserved = int(s["available"]), int(s["inbound"]), int(s["reserved"])

        self.cpc, self.cvr = float(e["cpc"]), float(e["cvr"])
        self.cpa_target = float(e.get("cpa_target", 15))
        self.cpc_target = float(e.get("cpc_target", 1.0))
        self.budget_cap = float(e.get("budget_cap", 150))
        self.budget_high = float(e.get("budget_high", 210))

        self.orders_nv = int(cfg["baseline"]["orders_nonvine"])
        self.base_days = int(cfg["baseline"]["days"])
        self.base_month = int(cfg["baseline"]["month"])

        self.bench_asin = b.get("asin", "")
        # 键一律 `YYYY-MM`：同一个月名在不同年份量差很大（如 10 月 184 vs 401），
        # 只留月号会在跨年时取错年份——PRD-01 实测把 2025-10 当成 2026-10，份额算成 0.459（真值 0.211）。
        self.monthly_raw = {str(k): float(v) for k, v in b["monthly"].items()}
        self.monthly = {self._month_of(k): float(v) for k, v in self.monthly_raw.items()}
        self.peak_month = int(b.get("peak_month") or
                              self._month_of(max(self.monthly_raw, key=self.monthly_raw.get)))
        self.month_days = {mm: self._days_in(mm) for mm in self.monthly}

    # -- 基础量
    @staticmethod
    def _month_of(key: str) -> int:
        return int(str(key).split("-")[-1])

    def _year_for(self, mm: int, baseline: bool = False) -> int:
        """该月号在本次推演里对应哪一年：窗口月取窗口年内，基准月取窗口前一个月所在年。"""
        if baseline:
            return self.begin.year if mm <= self.begin.month else self.begin.year - 1
        return self.begin.year if mm >= self.begin.month else self.begin.year + 1

    def rate(self, mm: int, baseline: bool = False) -> float:
        year = self._year_for(mm, baseline)
        key = f"{year}-{mm:02d}"
        if key in self.monthly_raw:
            return self.monthly_raw[key] / self._days_in(mm)
        # 回退：同月号（单年数据时仍可用），取第一个命中
        for k, v in self.monthly_raw.items():
            if self._month_of(k) == mm:
                return v / self._days_in(mm)
        raise KeyError(f"对标数据缺 {key}（或任意年份的 {mm} 月）")

    def _days_in(self, mm: int) -> int:
        for y in (self.begin.year - 1, self.begin.year, self.begin.year + 1):
            try:
                nxt = date(y + (mm // 12), mm % 12 + 1, 1)
                return (nxt - date(y, mm, 1)).days
            except ValueError:
                continue
        return 30

    def overlap_days(self, mm: int) -> int:
        """推演窗口落在该自然月的天数。"""
        total = 0
        for y in (self.begin.year, self.begin.year + 1):
            try:
                lo, hi = date(y, mm, 1), date(y + (mm // 12), mm % 12 + 1, 1)
            except ValueError:
                continue
            a, b = max(lo, self.begin), min(hi, self.end + __import__("datetime").timedelta(days=1))
            total += max(0, (b - a).days)
        return total

    @property
    def comp(self) -> float:
        return sum(self.rate(mm) * self.overlap_days(mm)
                   for mm in sorted(set(self.monthly)) if self.overlap_days(mm))

    @property
    def need_ratio(self) -> float:
        return self.stock / self.comp if self.comp else 0

    @property
    def our_rate(self) -> float:
        return self.orders_nv / self.base_days

    @property
    def our_ratio(self) -> float:
        return self.our_rate / self.rate(self.base_month, baseline=True)

    def g(self, p: float) -> float:
        return p * (1 - self.comm) - self.fba - self.landed

    @property
    def cpa_now(self) -> float:
        return self.cpc / self.cvr if self.cvr else 0

    # -- 打法表
    def plans(self) -> list[dict]:
        out = []
        for p in self.cfg["plans"]:
            price, budget, cpa, nat = float(p["price"]), float(p["budget"]), float(p["cpa"]), float(p["nat"])
            ad = min(budget * self.days / cpa, max(0.0, self.stock - nat))
            qty = ad + nat
            g = self.g(price)
            gross, spend = qty * g, ad * cpa
            out.append(dict(name=p["name"], price=price, budget=budget, cpa=cpa, nat=nat,
                            ad=ad, qty=qty, g=g, gross=gross, spend=spend, net=gross - spend))
        return out

    def staged(self) -> dict:
        ph = self.cfg["exec_phases"]
        weights = [self.rate(p["rate_month"]) * p["days"] for p in ph]
        wsum = sum(weights) or 1
        rows, tg, ts, tu = [], 0.0, 0.0, 0.0
        for p, w in zip(ph, weights):
            u = self.stock * w / wsum
            nat = u * float(p.get("nat_share", 0.30))
            ad = u - nat
            g = self.g(float(p["price"]))
            gross, spend = u * g, ad * float(p["cpa"])
            rows.append(dict(label=p["label"], days=p["days"], price=float(p["price"]), u=u, nat=nat,
                             ad=ad, g=g, gross=gross, spend=spend, cpa=float(p["cpa"])))
            tg += gross
            ts += spend
            tu += u
        return dict(rows=rows, units=tu, gross=tg, spend=ts, net=tg - ts,
                    ad=sum(r["ad"] for r in rows), nat=sum(r["nat"] for r in rows),
                    cpa_blend=(ts / sum(r["ad"] for r in rows)) if rows else 0)

    def by_name(self, key: str) -> dict:
        for p in self.plans():
            if key in p["name"]:
                return p
        return self.plans()[0]


# ---------------------------------------------------------------- 渲染片段
def rows_html(rows: list[str]) -> str:
    return "".join(rows)


def build_tables(M: Model, plan: list[dict], stg: dict) -> dict:
    G = M.g
    T = {}

    # 一、全局画像
    prof = []
    for row in M.cfg.get("profile", []):
        dim, now, verdict = (row + ["", ""])[:3]
        cls = "red" if "硬上限" in verdict or "亏" in verdict else ("amb" if "注意" in verdict else "")
        prof.append(f"<tr><td><b>{dim}</b></td><td>{now}</td>"
                    f"<td class=\"{'num ' + cls if cls else 'num'}\">{verdict}</td></tr>")
    T["TH_PROFILE"] = rows_html(prof)

    # 二、五道闸
    nat_need = sum(r["nat"] for r in stg["rows"])
    nat_rate = float(M.cfg.get("notes", {}).get("nat_actual")
                     or M.orders_nv * 0.15 / M.base_days)
    nat_now = nat_rate * M.days
    gates = [
        ("① 需求份额", f"{M.need_ratio:.3f} 倍对标", f"{M.our_ratio:.3f} 倍",
         f"{M.need_ratio / M.our_ratio:.2f}×" if M.our_ratio else "—", "对标同期销量 ÷ 我方同月实际"),
        ("② 每单广告费", f"&lt;{M.cpa_target:.0f}", d2(M.cpa_now),
         f"{M.cpa_now / M.cpa_target:.1f}×" if M.cpa_target else "—", "CPC ÷ CVR"),
        ("③ 日预算", m(M.budget_high), m(M.budget_cap),
         "需授权突破" if M.budget_high > M.budget_cap else "已在上限内", "广告单 × 每单广告费 ÷ 天数"),
        ("④ 自然单", f"{nat_need:,.0f} 双", f"{nat_now:,.0f} 双（折 {nat_rate:.2f}/天）",
         f"需 {nat_need / nat_now:.0f} 倍增长", "上一个月真实自然单 × 推演天数"),
        ("⑤ 库存到位", f"{M.stock:,} 双", f"可售 {M.avail:,}", f"缺 {M.stock - M.avail:,}",
         f"在途 {M.inbound:,} 待签收"),
    ]
    T["TH_GATE"] = rows_html(
        f"<tr><td><b>{a}</b></td><td>{b}</td><td class='num'>{c}</td>"
        f"<td class='num red'>{d}</td><td>{e}</td></tr>" for a, b, c, d, e in gates)

    # 三、阈值表
    th = []
    for p in M.bands:
        g = G(p)
        th.append(f"<tr><td>${p:.2f}</td><td class='num'>{d2(g)}</td><td class='num'>{pct(g / p)}</td>"
                  f"<td class='num'>{d2(g)}</td><td class='num'>{d2(g * M.cvr)}</td>"
                  f"<td class='num'>{d2(g * 0.07)}</td></tr>")
    T["TH_THRESHOLD"] = rows_html(th)

    # 四、价格 × CPA 网格
    cpas = [10, 15, 20, 25, 30, round(M.cpa_now)]
    grid = []
    for p in M.bands:
        g = G(p)
        gross = M.stock * g
        cells = []
        for c in cpas:
            net = gross - (M.stock - plan[0]["nat"]) * c
            cls = "grn" if net >= 0 else "red"
            cells.append(f"<td class='num'><span class='{cls}'>{sgn(net)}</span></td>")
        grid.append(f"<tr><td>${p:.2f}</td><td class='num'>{d2(g)}</td><td class='num'>{m(gross)}</td>"
                    + "".join(cells) + "</tr>")
    T["TH_GRID"] = rows_html(grid)

    # 四、自然单敏感
    nat_base = plan[4]["nat"] if len(plan) > 4 else sum(r["nat"] for r in stg["rows"])
    ns = []
    for nat in (round(nat_base * 0.36), round(nat_base * 0.64), round(nat_base), round(nat_base * 1.18)):
        ad = max(0, M.stock - nat)
        need = ad * M.cpa_target / M.days
        cls = " class='hot'" if need > M.budget_cap else ""
        ns.append(f"<tr{cls}><td class='num'>{nat}</td><td class='num'>{nat / M.days:.1f}</td>"
                  f"<td class='num'>{ad:,}</td><td class='num'><b>{m(need)}</b></td>"
                  f"<td class='num'>{m(ad * M.cpa_target)}</td></tr>")
    T["TH_NATSENS"] = rows_html(ns)
    T["NAT_LOW"] = f"{round(nat_base * 0.64):,}"

    # 四、弹性
    peak_units = M.rate(M.peak_month) * M._days_in(M.peak_month) * M.our_ratio
    el = []
    for p in [b for b in M.bands if b >= M.price_now]:
        g = G(p)
        row = [f"<tr><td>${p:.2f}</td><td class='num'>{d2(g)}</td>"]
        for e in (0.4, 1.0, 1.5):
            q = peak_units * (p / M.price_now) ** (-e)
            row.append(f"<td class='num'>{q:.0f}双 / {m(q * g)}</td>")
        el.append("".join(row) + "</tr>")
    T["TH_ELASTIC"] = rows_html(el)
    T["PEAK_UNITS"] = f"{peak_units:,.0f}"

    # 五、打法总账
    pr = []
    for x in plan:
        cls = ""
        if "现状" in x["name"]:
            cls = " class='hot'"
        pr.append(f"<tr{cls}><td>{x['name']}</td><td class='num'>${x['price']:.2f}</td>"
                  f"<td class='num'>{m(x['budget'])}</td><td class='num'>${x['cpa']:.0f}</td>"
                  f"<td class='num'>{x['ad']:,.0f}</td><td class='num'>{x['nat']:,.0f}</td>"
                  f"<td class='num'><b>{x['qty']:,.0f}</b></td><td class='num'>{m(x['gross'])}</td>"
                  f"<td class='num'>{m(x['spend'])}</td>"
                  f"<td class='num'><span class='{'grn' if x['net'] >= 0 else 'red'}'>{sgn(x['net'])}</span></td></tr>")
        if "上限口径" in x["name"]:
            pr.append(f"<tr class='ok'><td><b>分阶段执行（推荐）</b><br>"
                      f"<span class='muted' style='font-size:11px'>"
                      + " · ".join(f"{r['label']} ${r['price']:.2f}" for r in stg["rows"])
                      + f"</span></td><td class='num'>逐月</td><td class='num'>{m(M.budget_high)}</td>"
                      f"<td class='num'>${M.cpa_target:.0f}~18</td><td class='num'>{stg['ad']:,.0f}</td>"
                      f"<td class='num'>{stg['nat']:,.0f}</td><td class='num'><b>{stg['units']:,.0f}</b></td>"
                      f"<td class='num'>{m(stg['gross'])}</td><td class='num'>{m(stg['spend'])}</td>"
                      f"<td class='num'><span class='grn'>{sgn(stg['net'])}</span></td></tr>")
    T["TH_PLAN"] = rows_html(pr)

    # 五、分阶段明细
    sr = []
    for r in stg["rows"]:
        sr.append(f"<tr><td><b>{r['label']}</b></td><td class='num'>{r['days']}</td>"
                  f"<td class='num'>${r['price']:.2f}</td><td class='num'>{d2(r['g'])}</td>"
                  f"<td class='num'>{r['u']:,.0f}</td><td class='num'>{r['nat']:,.0f}</td>"
                  f"<td class='num'>{r['ad']:,.0f}</td><td class='num'>{m(r['spend'])}</td>"
                  f"<td class='num'>{m(r['gross'])}</td></tr>")
    sr.append(f"<tr class='total'><td colspan='4'><b>合计</b></td>"
              f"<td class='num'><b>{stg['units']:,.0f}</b></td><td class='num'>{stg['nat']:,.0f}</td>"
              f"<td class='num'>{stg['ad']:,.0f}</td><td class='num'><b>{m(stg['spend'])}</b></td>"
              f"<td class='num'><b>{m(stg['gross'])}</b></td></tr>")
    T["TH_STAGED"] = rows_html(sr)

    # 六、四段执行
    ph = []
    for p in M.cfg.get("phases", []):
        tag = (f"<br><span class='muted' style='font-size:11.5px'>{p['tag']}</span>"
               if p.get("tag") else "")
        ph.append(f"<tr class='{p.get('cls', '')}'><td><b>{p['name']}</b>{tag}</td>"
                  f"<td>{p['span']}</td><td class='num'>{p['days']}</td>"
                  f"<td class='num'>{p['price']}</td><td class='num'>{p['budget']}</td>"
                  f"<td class='num'>${p['cpa']}</td><td>{p['verify']}</td></tr>")
    T["TH_PHASE"] = rows_html(ph)

    # 七、库存滚动
    demand = {int(k): float(v) for k, v in M.cfg.get("demand_by_month", {}).items()}
    rel = float(M.cfg["stock"].get("release_pct", 60)) / 100
    inbound_by = {mm: 0.0 for mm in demand}
    if 12 in inbound_by:
        inbound_by[12] = M.inbound + M.reserved * rel
    if 1 in inbound_by:
        inbound_by[1] = M.reserved * (1 - rel)
    st, opening = [], M.avail
    for mm in sorted(demand):
        avail = opening + inbound_by.get(mm, 0)
        d = demand[mm]
        sold = min(d, avail)
        gap = max(0, d - avail)
        if avail >= d * 1.15:
            risk, cls = "低", "grn"
        elif avail >= d:
            risk, cls = "中", "amb"
        else:
            risk, cls = "高", "red"
        st.append(f"<tr><td>{mm} 月</td><td class='num'>{opening:,.0f}</td>"
                  f"<td class='num'>{inbound_by.get(mm, 0):,.0f}</td><td class='num'><b>{avail:,.0f}</b></td>"
                  f"<td class='num'>{d:,.0f}</td><td class='num'>{sold:,.0f}</td>"
                  f"<td class='num'>{('缺 ' + format(gap, ',.0f')) if gap else '—'}</td>"
                  f"<td class='num'><span class='{cls}'>{risk}</span></td></tr>")
        opening = avail - sold
    T["TH_STOCK"] = rows_html(st)

    # 七、剩货
    store_fee = float(M.cfg["stock"].get("store_fee", 0.30))
    store_months = int(M.cfg["stock"].get("store_months", 8))
    dump = float(M.cfg["stock"].get("dump_price", M.price_now - 10))
    dump_loss = G(M.price_now) - G(dump)
    lo = []
    for left in (300, 600, 1000, 1400):
        keep_cost = left * store_fee * store_months
        dump_cost = left * max(dump_loss, 0)
        cls = "" if left != 1000 else " class='ok'"
        lo.append(f"<tr{cls}><td>{left:,} 双</td><td class='num'>{m(keep_cost)}</td>"
                  f"<td class='num'>{m(dump_cost)}</td><td class='num grn'>{m(dump_cost - keep_cost)}</td></tr>")
    T["TH_LEFTOVER"] = rows_html(lo)
    T["DUMP_LOSS"] = d2(max(dump_loss, 0))

    # 八、行动清单
    T["ACT_LIST"] = "".join(f"<li>{a}</li>" for a in M.cfg.get("actions", []))
    return T


def _first_phase(M: "Model", G) -> dict:
    """一期（诊断期）的日预算、天数、目标 CPA 与封顶亏损。"""
    ph = (M.cfg.get("phases") or [{}])[0]
    days = int(ph.get("days", 7))
    budget = float(str(ph.get("budget", "120")).replace("$", ""))
    cpa_txt = str(ph.get("cpa", "0 → 33")).split("→")[-1].strip().replace("$", "")
    try:
        cpa1 = float(cpa_txt)
    except ValueError:
        cpa1 = 0.0
    spend = budget * days
    orders = spend / cpa1 if cpa1 else 0.0
    loss = spend - orders * G(M.price_now)
    return {
        "P1_CPA": d2(cpa1) if cpa1 else "—",
        "P1_DAYS": str(days),
        "T1_SPEND": m(spend),
        "T1_LOSS": sgn(-max(loss, 0.0)),
    }


def build_values(M: Model, plan: list[dict], stg: dict, ver: int) -> dict:
    G = M.g
    now = datetime.now()
    p1 = M.by_name("现状")
    p2 = M.by_name("只加预算")
    p3 = M.by_name("价格 + 治")
    ceil = M.by_name("上限口径")
    best = stg
    nat_base = plan[4]["nat"] if len(plan) > 4 else round(stg["nat"])
    cpa_ab = M.cpc_target / 0.07

    V = {
        # 页头
        "CODE": M.code, "PROD": M.prod,
        "ASIN": M.cfg["product"].get("asin", "—"),
        "STORE": M.cfg["product"].get("store", "—"),
        "MARKETPLACE": M.cfg["product"].get("marketplace", "US"),
        "VERSION": f"V{ver:03d}", "NOW": now.strftime("%Y-%m-%d %H:%M"), "TZ": TZ,
        "TARGET": f"{M.stock:,}",
        "BEGIN": M.begin.isoformat(), "END": M.end.isoformat(), "WINDOW_DAYS": str(M.days),
        "WINDOW_DAYS_RAW": str(M.days),
        "STOCK": f"{M.stock:,}", "STOCK_RAW": str(M.stock),
        "AVAIL": f"{M.avail:,}", "INBOUND": f"{M.inbound:,}", "RESERVED": f"{M.reserved:,}",
        "STOCK_NOTE": M.cfg.get("notes", {}).get("stock_note", ""),
        "BENCH_ASIN": M.bench_asin or "（未指定对标）",
        "COMP": f"{M.comp:,.0f}",
        "PRICE_NOW": f"{M.price_now:.2f}", "G_NOW": f"{G(M.price_now):.2f}",
        "PRICE_TOP": f"{M.price_top:.2f}", "G_TOP": f"{G(M.price_top):.2f}",
        "CPA_NOW": d2(M.cpa_now), "CPC_NOW": d2(M.cpc), "CVR_NOW": pct(M.cvr, 2),
        "CPA_MULT_NOW": f"{M.cpa_now / G(M.price_now):.1f}",
        "GAP_NOW": sgn(-(M.cpa_now - G(M.price_top))),

        # 结论
        "MOST_LIKELY": M.cfg.get("notes", {}).get("most_likely", "≈1,300 双"),
        "MOST_LIKELY_NOTE": M.cfg.get("notes", {}).get("most_likely_note", "概率带 50~60%"),
        "P_FULL": M.cfg.get("notes", {}).get("p_full", "15~20%"),
        "BEST_NET": sgn(best["net"]), "BEST_QTY": f"{best['units']:,.0f}",
        "BEST_SPEND": m(best["spend"]), "BEST_AD": f"{best['ad']:,.0f}",
        "BEST_NAME": M.cfg.get("notes", {}).get("best_name", "分阶段执行（推荐）"),
        "BEST_SUB": M.cfg.get("notes", {}).get("best_sub",
                                              f"逐月调价 · 日预算上限 {m(M.budget_high)} · 每单 {d2(M.cpa_target)}"),
        "BEST_SELLOUT": "卖完" if best["units"] >= M.stock * 0.98 else f"剩 {M.stock - best['units']:,.0f} 双",
        "CPA_TARGET": d2(M.cpa_target), "CPC_TARGET": d2(M.cpc_target),
        "CPA_AB": d2(cpa_ab), "CPA_ONLY_A": d2(M.cpc_target / M.cvr),
        "CPC_CAP_AT7": d2(G(M.price_top) * 0.07),
        "CPC_FEASIBLE": M.cfg.get("notes", {}).get("cpc_feasible", "已有出单词实测证明低 CPC 可达"),
        "CVR_FEASIBLE": M.cfg.get("notes", {}).get("cvr_feasible", "需评论与页面配合"),

        "STORE-D_NET": sgn(p1["net"]), "STORE-D_QTY": f"{p1['qty']:,.0f}",
        "STORE-D_LEFT": f"{max(0, M.stock - p1['qty']):,.0f}",
        "STORE-E_NET": sgn(p2["net"]), "STORE-E_QTY": f"{p2['qty']:,.0f}",
        "STORE-E_SPEND": m(p2["spend"]), "STORE-E_MORE": f"{p2['qty'] - p1['qty']:,.0f}",
        "DELTA_STORE-E_STORE-D_NET": m(abs(p2["net"] - p1["net"])),
        "CAP_NET": sgn(p3["net"]), "CAP_QTY": f"{p3['qty']:,.0f}",
        "CAP_SPEND": m(p3["spend"]), "PRICE_CAP_PLAN": f"{p3['price']:.2f}",
        "CEIL_NET": sgn(ceil["net"]), "CEIL_GAP": m(abs(ceil["net"] - best["net"])),
        "STG_NET": sgn(best["net"]),
        "DELTA_BEST_CAP_NET": sgn(best["net"] - p3["net"]),
        "DELTA_BEST_CAP_SPEND": m(best["spend"] - p3["spend"]),
        "DELTA_BEST_CAP_QTY": f"{best['units'] - p3['qty']:,.0f}",
        "CPA_BLEND": d2(stg["cpa_blend"]),

        # 闸门与比值
        "NEED_RATIO": f"{M.need_ratio:.3f}", "OUR_RATIO": f"{M.our_ratio:.3f}",
        "OUR_ORDERS": str(M.orders_nv),
        "RATIO_MULT": f"{M.need_ratio / M.our_ratio:.2f}" if M.our_ratio else "—",
        "RATIO_MID": f"{M.our_ratio * 1.5:.2f}~{M.our_ratio * 1.7:.2f}",
        "BUDGET_HIGH": m(M.budget_high), "BUDGET_CAP": m(M.budget_cap),

        # 自然单
        "NAT_BASE": f"{nat_base:,}", "NAT_DAILY": f"{nat_base / M.days:.1f}",
        "NAT_ACTUAL": M.cfg.get("notes", {}).get(
            "nat_actual", f"{M.orders_nv * 0.15 / M.base_days:.2f}"),
        "NAT_ACTUAL_NOTE": M.cfg["baseline"].get("nat_actual_note", f"{M.base_days} 天"),
        "NAT_MULT": f"{nat_base / max(M.orders_nv * 0.15, 1):.0f}",

        # 网格
        "GRID_A": "$10", "GRID_B": "$15", "GRID_C": "$20", "GRID_D": "$25",
        "GRID_E": "$30", "GRID_F": f"{d2(M.cpa_now)}",
        "GRID_TOP_B": sgn(M.stock * G(M.price_top) - (M.stock - nat_base) * 15),
        "GRID_SPREAD": m(abs(M.stock * G(M.price_top) - (M.stock - nat_base) * M.cpa_now
                             - (M.stock * G(M.price_top) - (M.stock - nat_base) * 15))) if False else
                       m(abs((M.stock - nat_base) * (M.cpa_now - 15))),
        "CPA_STEP": "$5",

        # 弹性与峰值
        "PEAK_SALES": f"{M.rate(M.peak_month) * M._days_in(M.peak_month):,.0f}",
        "ELASTIC_NOTE": M.cfg["benchmark"].get("elastic_note", "三种弹性下高价均优于低价。"),

        # 阶段（一期诊断的封顶亏损全部从配置推导，不写死）
        **_first_phase(M, G),

        # 库存
        "INBOUND_ETA": M.cfg["stock"].get("inbound_eta", "到仓日待确认"),
        "INBOUND_NOTE": M.cfg["stock"].get("inbound_note", "尚未签收"),
        "RELEASE_PCT": str(M.cfg["stock"].get("release_pct", 60)),
        "STORE_MONTHS": str(M.cfg["stock"].get("store_months", 8)),
        "STORE_FEE": f"${M.cfg['stock'].get('store_fee', 0.30):.2f}",
        "DUMP_PRICE": f"{M.cfg['stock'].get('dump_price', M.price_now - 10):.2f}",
        "SEASONAL_NOTE": M.cfg.get("notes", {}).get("seasonal_note", "该品类淡季仍有真实需求。"),

        # 单位经济与来源
        "LAND": f"{M.landed:.2f}", "LAND_RAW": str(M.landed),
        "FBA": f"{M.fba:.2f}", "FBA_RAW": str(M.fba),
        "COMM_PCT": pct(M.comm, 0), "COMM_RAW": str(M.comm),
        "SOURCES": M.cfg["benchmark"].get("sources", "本地对标文件 + 领星经营数据"),
        "START_NOTE": M.cfg.get("notes", {}).get("start_note", ""),

        # 滑块
        "SLIDER_P_MIN": f"{max(0, min(M.bands) - 5):.0f}",
        "SLIDER_P_MAX": f"{max(M.bands) + 5:.0f}",
        "SLIDER_P_DEF": f"{M.price_top:.2f}",
        "SLIDER_CPA_MAX": f"{max(50, round(M.cpa_now / 10) * 10):.0f}",
        "SLIDER_CPA_DEF": f"{M.cpa_target:.0f}",
        "SLIDER_B_MAX": f"{max(300, round(M.budget_high / 50) * 50 + 50):.0f}",
        "SLIDER_B_DEF": f"{M.budget_high:.0f}",
        "SLIDER_NAT_MAX": f"{max(900, round(nat_base * 1.5 / 10) * 10):.0f}",
        "SLIDER_NAT_DEF": f"{nat_base:.0f}",
    }
    return V


# ---------------------------------------------------------------- 校验
def check(html: str, js: str) -> list[str]:
    import re
    errs = []
    left = sorted(set(re.findall(r"\{\{([A-Z0-9_]+)\}\}", html)))
    if left:
        errs.append(f"占位符残留：{left}")
    for bad in ("None", "nan", "&lt;b&gt;"):
        if f">{bad}<" in html:
            errs.append(f"出现 {bad}")
    # JS 里禁止千分位数字（var a=1,868 → SyntaxError）
    for line in js.splitlines():
        if re.search(r"=\s*\d{1,3},\d{3}", line):
            errs.append(f"JS 数字带千分位：{line.strip()[:70]}")
    if html.count("<table") != html.count("</table>"):
        errs.append("table 标签不闭合")
    if html.count("<tr") != html.count("</tr>"):
        errs.append("tr 标签不闭合")
    return errs


def node_check(js: str) -> str:
    """有 node 就跑语法检查（+桩 DOM 试算），没有就跳过。"""
    import subprocess
    import tempfile
    if not shutil.which("node"):
        return "skip: 无 node，仅做正则校验"
    with tempfile.TemporaryDirectory() as td:
        f = Path(td) / "s.js"
        f.write_text(js, encoding="utf-8")
        r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
        if r.returncode != 0:
            return "FAIL: " + (r.stderr.strip().splitlines() or [""])[0]
        harness = Path(td) / "h.js"
        js_path = json.dumps(str(f).replace("\\", "/"))
        harness.write_text(
            "const fs=require('fs');const els={};"
            "global.document={getElementById:id=>els[id]||(els[id]={value:'15',textContent:'',"
            "innerHTML:'',style:{},addEventListener(){}})};"
            "eval(fs.readFileSync(" + js_path + ",'utf8'));"
            "const out=[];"
            "['44.99','49.99','57.99','62.99'].forEach(p=>{els.p.value=p;"
            "els.cpa.value='15';els.b.value='200';els.nat.value='400';calc();"
            "out.push(p+'->'+els.on.textContent)});"
            "console.log(out.join(' | '));",
            encoding="utf-8")
        r2 = subprocess.run(["node", str(harness)], capture_output=True, text=True)
        if r2.returncode != 0:
            return "FAIL(运行): " + (r2.stderr.strip().splitlines() or [""])[0]
        return "ok: " + r2.stdout.strip()


# ---------------------------------------------------------------- 归档
def archive_sources(out_dir: Path, report: Path, cfg: dict, cfg_path: Path) -> Path:
    import hashlib
    base = out_dir / "数据源" / report.stem
    old = out_dir / "数据源" / "历史文件"
    if base.exists():
        old.mkdir(parents=True, exist_ok=True)
        shutil.move(str(base), str(old / base.name))
    base.mkdir(parents=True, exist_ok=True)
    shutil.copy2(cfg_path, base / "01_推演参数.json")
    raw = (base / "01_推演参数.json").read_bytes()
    lines = [
        f"# {report.stem} · 数据源说明",
        "",
        f"- 生成时间：{datetime.now():%Y-%m-%d %H:%M}（{TZ}）",
        f"- 产品：{cfg['product']['code']} {cfg['product'].get('name', '')}",
        f"- 推演窗口：{cfg['window']['begin']} → {cfg['window']['end']}",
        f"- 对标：{cfg['benchmark'].get('asin') or '未指定'}",
        "",
        "| 文件 | 来源 | 字节 | SHA256前12 |",
        "|---|---|---|---|",
        f"| 01_推演参数.json | 调用方组装的配置（原样快照） | {len(raw)} | "
        f"{hashlib.sha256(raw).hexdigest()[:12]} |",
        "",
        "## 复算命令",
        "",
        "```bash",
        f"python scripts/sales_projection.py --config 01_推演参数.json "
        f"--out-dir \"{out_dir}\" --dry-run",
        "```",
        "",
        "## 口径要点",
        "",
        "1. 每单广告费 CPA = CPC ÷ CVR；判该不该加钱只看 CPA 与每双毛利的大小，不看 ACoS。",
        "2. 需求份额 = 我方上一个月非 Vine 实单日速 ÷ 对标同日速；卖完要求 = 库存 ÷ 对标窗口内总量。",
        "3. 分阶段执行的销量按对标同期逐月日速加权分配，合计等于全部库存（不是按预算倒推）。",
        "4. 库存滚动：期初可用 − 已卖 + 当月到仓/释放；可售与在途、预留分开列，预留不计入可卖除非配置里释放。",
        "5. 一切比率按合计分子÷分母重算，不对行级比率求平均；分母为 0 显示「—」。",
        "",
    ]
    (base / "00_数据源说明.md").write_text("\n".join(lines), encoding="utf-8")
    return base


# ---------------------------------------------------------------- 主流程
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="指令 30 销售推演计划")
    ap.add_argument("--config", help="参数 JSON 路径")
    ap.add_argument("--example", action="store_true", help="打印配置模板")
    ap.add_argument("--out-dir", help="输出目录（默认读配置 out_dir 或当前目录）")
    ap.add_argument("--dry-run", action="store_true", help="只算不落盘、不归档")
    ap.add_argument("--self-check", action="store_true", help="渲染后跑占位符/JS 校验")
    args = ap.parse_args(argv)

    if args.example:
        print(json.dumps(example_config(), ensure_ascii=False, indent=2))
        return 0
    if not args.config:
        raise SystemExit("需要 --config 或 --example")

    cfg_path = Path(args.config).expanduser().resolve()
    cfg = load_config(cfg_path)
    out_dir = Path(args.out_dir or cfg.get("out_dir") or ".").expanduser()
    M = Model(cfg)
    plan, stg = M.plans(), M.staged()

    ver = naming.next_version([out_dir], M.code, 30, "html", content_like=CONTENT_LIKE)
    T = build_tables(M, plan, stg)
    V = build_values(M, plan, stg, ver)
    V.update(T)

    tpl = TPL.read_text(encoding="utf-8")
    html = tpl
    # 两轮替换：表体（如 phases[].verify）里可能还嵌着别的占位符，一轮替换不干净。
    for _ in range(3):
        before = html
        for k, v in V.items():
            html = html.replace("{{" + k + "}}", str(v))
        if html == before:
            break

    js_start = html.find("<script>")
    js = html[js_start + 8: html.find("</script>")] if js_start >= 0 else ""

    errs = check(html, js)
    if args.self_check:
        msg = node_check(js)
        print(f"[self-check] node: {msg}")
        if msg.startswith("FAIL"):
            errs.append(msg)
    if errs:
        for e in errs:
            print("[ERR]", e)
        print("未落盘（有校验错误）")
        return 2

    print(f"code={M.code} window={M.days}d stock={M.stock} comp={M.comp:,.0f} "
          f"need_ratio={M.need_ratio:.3f} our_ratio={M.our_ratio:.3f}")
    for x in plan:
        print(f"  {x['name']:<20} price ${x['price']:>6.2f} cpa ${x['cpa']:>3.0f} "
              f"qty {x['qty']:>6,.0f} net {sgn(x['net']):>10}")
    print(f"  {'分阶段执行':<20} price 逐月     cpa ${stg['cpa_blend']:>3.0f} "
          f"qty {stg['units']:>6,.0f} net {sgn(stg['net']):>10}")

    name = naming.build_name(M.code, ver, 30, f"销售推演计划_窗口{M.begin:%Y%m%d}-{M.end:%Y%m%d}")
    report = out_dir / name
    if args.dry_run:
        print(f"[dry-run] 未落盘，拟输出：{report}")
        return 0

    out_dir.mkdir(parents=True, exist_ok=True)
    report.write_text(html, encoding="utf-8")
    naming.archive_old_versions([out_dir], M.code, 30, "html", content_like=CONTENT_LIKE, keep=name)
    src = archive_sources(out_dir, report, cfg, cfg_path)
    print(f"OUT: {report}")
    print(f"SRC: {src}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
