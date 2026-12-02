#!/usr/bin/env python3
"""651 指令 26：广告数据简报（只出产品级总览，不含活动/位置/层级明细）。

用法示例::

    python build_ad_brief.py \
        --product-code {Code} \
        --ad-json tmp/ads_20261101.json \
        --product-json tmp/product_20261101.json \
        --report-date 2026-11-01 \
        --target-acos 30

输入 JSON 兼容三种形态：
1. ``ad_campaign_report`` 的完整返回体 ``{"data": {"data": [...]}}``；
2. 单日活动行数组 ``[...]``；
3. 多日容器 ``[{"date": "2026-11-01", "payload": <上面任一形态>}, ...]``。

产品级 JSON 为 ``query_product_performance_asin_lists`` 的 ``data`` 部分；支持单日
``{"total_sum": {...}}`` 或按日映射 ``{"2026-11-01": {"total_sum": {...}}}``。

口径要点（与 SKILL 指令 26 一致）：
- 花费取活动行 ``spends``，不用 ``cost`` / ``costBudget``；
- 费用与订单按活动 ID 去重后求和，剔除 ``campaign_id`` 为空的汇总行；
- 比率一律先汇总分子分母再计算，不对活动比率取平均；
- ``acos`` / ``cpa`` 的 ``99999999`` 属哨兵值，视为不可计算；
- 只读：不调用任何写接口，只写本地 HTML。
"""

from __future__ import annotations

import argparse
import hashlib
import html as html_lib
import json
import re
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import naming  # noqa: E402

SENTINEL = 99999999
REPORT_SUBDIR = Path("06_SKILL分析报告") / "6-5-1_广告直操运营"
DEFAULT_TEMPLATE = Path(
    r"{PRODUCT_ROOT}\01_公共资料\04_广告基础\6-5-1_报告模板\6-5-1_指令26_广告数据简报模板.html"
)
# 模板唯一真源（公共资料·广告基础·6-5-1_报告模板）。禁止各产品复制自建副本。
# 渲染前强校验：缺占位符或缺版本标记一律报错，避免「模板被改过 / 用了旧副本」导致页面结构变形。
TEMPLATE_STAMP = "<!-- 651-TEMPLATE: 26 | v9"
REQUIRED_PLACEHOLDERS = (
    "PRODUCT_CODE", "REPORT_TITLE", "VERSION", "DATA_DATE", "GENERATED_AT", "HEADLINE",
    "PRICE_SECTION", "PLACEMENT_SECTION", "SEARCH_TERM_SECTION", "DAILY_SECTION", "GAP_ROWS",
)


def check_template(template_text: str, path: Path) -> None:
    """模板自检：结构占位符 + 版本标记。不通过直接抛错，不静默降级。"""
    if TEMPLATE_STAMP not in template_text:
        raise ValueError(
            f"模板缺少版本标记「{TEMPLATE_STAMP}」，可能是旧副本或被手工改动。\n"
            f"当前模板：{path}\n"
            f"请使用公共资料标准模板：{DEFAULT_TEMPLATE}"
        )
    missing = [name for name in REQUIRED_PLACEHOLDERS if "{{" + name + "}}" not in template_text]
    if missing:
        raise ValueError(f"模板结构不完整，缺少占位符：{missing}（模板 {path}）")


# ---------------------------------------------------------------- 文本渲染
_MD_BOLD = re.compile(r"\*\*(.+?)\*\*", re.S)
_MD_CODE = re.compile(r"`([^`]+)`")


def plain(text) -> str:
    """把 Markdown 记号去掉，留给 HTML 属性（title 里不能放标签）。"""
    out = _MD_BOLD.sub(r"\1", str(text or ""))
    return _MD_CODE.sub(r"\1", out)


def rich(text) -> str:
    """结论文本里的 **粗体** 与 `代码` 转成模板认的 <b> / <code>。

    模板只渲染 HTML，不解析 Markdown；不转换会让 ** 与反引号原样出现在页面上。
    已有 <b> 标签不受影响（本函数只处理成对星号与成对反引号）。
    """
    if not text:
        return "" if text is None else str(text)
    out = _MD_BOLD.sub(r"<b>\1</b>", str(text))
    return _MD_CODE.sub(r"<code>\1</code>", out)


# ---------------------------------------------------------------- 数值工具
def num(value) -> float:
    if value is None or value == "":
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def money(value) -> str:
    if value < 0:
        return f"-${abs(value):,.2f}"
    return f"${value:,.2f}"


def count(value) -> str:
    return f"{int(round(value)):,}"


def pct(numerator: float, denominator: float) -> str:
    if denominator <= 0:
        return "—"
    return f"{numerator / denominator * 100:.2f}%"


def ratio(value: float) -> str:
    return f"{value:.2f}" if value > 0 else "—"


def per_click(spend: float, clicks: float) -> str:
    if clicks <= 0:
        return "—"
    return money(spend / clicks)


def per_order(spend: float, orders: float) -> str:
    if orders <= 0:
        return "—"
    return money(spend / orders)


CN_NUM = "零一二三四五六七八九十"


def cn_no(n: int) -> str:
    return CN_NUM[n] if 0 <= n <= 10 else str(n)


# ---------------------------------------------------------------- 价格记录
PRICE_UNKNOWN = "未知"


def _pick_payable(price: float | None, text: str) -> float | None:
    """从优惠描述里推算实付价；无法判断返回 None（未知，不按 0 处理）。"""
    text = (text or "").strip()
    if not text or not price:
        return None
    paid = re.search(r"实付\s*\$?\s*([\d.]+)", text)
    if paid:
        try:
            return round(float(paid.group(1)), 2)
        except ValueError:
            return None
    if "未说明" in text or "未知" in text or "待确认" in text:
        return None
    if "无优惠" in text or text in {"无", "—", "-"}:
        return round(price, 2)
    # 「无（改前…实测…）」「无优惠价（listingPrice=null）」＝明确没有折扣/券，括号内是改前核对证据，
    # 不能因为证据文本里出现 19.99 / 21.99 这类数字就当成优惠去解析。
    # 2026-11-24 {Code} 实测：11-02 / 11-04 / 11-05 三条记录因该情形被判 None，导致 23 天价格段整体归「未知」。
    if re.match(r"^无\s*[（(]|^无优惠价", text):
        return round(price, 2)
    coupon = 0.0
    for pattern in (r"\$\s*([\d.]+)\s*(?:优惠券|券)", r"优惠券\s*\$?\s*([\d.]+)"):
        hit = re.search(pattern, text)
        if hit:
            coupon = float(hit.group(1))
            break
    pct_hit = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    pct_off = float(pct_hit.group(1)) if pct_hit else 0.0
    if pct_off <= 0 and coupon <= 0:
        return None if "优惠" not in text else round(price, 2)
    return round(max(price * (1 - pct_off / 100.0) - coupon, 0.0), 2)


def discount_label(text: str) -> tuple[str, str]:
    """把优惠原文压成短标签，返回 (短标签, 原文)。无法解析时返回「未说明」而不是「无优惠」。"""
    raw = (text or "").strip()
    if not raw:
        return "—", raw
    if "未说明" in raw or "未知" in raw or "待确认" in raw:
        return "未说明", raw
    if "无优惠" in raw:
        return "无优惠", raw
    # 同 _pick_payable：「无（…证据…）」「无优惠价（…）」一律判无优惠，
    # 避免证据文本中的“优惠”二字把标签抬成「有优惠」。
    if re.match(r"^无\s*[（(]|^无优惠价", raw):
        return "无优惠", raw
    parts: list[str] = []
    pct_hit = re.search(r"(\d+(?:\.\d+)?)\s*%", raw)
    coupon_hit = re.search(r"\$\s*([\d.]+)\s*(?:优惠券|券)", raw) or re.search(
        r"优惠券\s*\$?\s*([\d.]+)", raw
    )
    if pct_hit:
        parts.append(f"{float(pct_hit.group(1)):g}% off")
    if coupon_hit:
        parts.append(f"券 ${float(coupon_hit.group(1)):g}")
    if parts:
        return " + ".join(parts), raw
    return ("有优惠" if "优惠" in raw else "—"), raw


def load_price_records(path: Path) -> list[dict]:
    """解析「价格/优惠变动记录」txt；统一按日期降序，确保「新优先、旧回退」。

    {Code} 2026-11-05 实测两类格式坑：
    - 记录按时间追加会变成旧→新，需按日期降序，不能依赖文件书写顺序；
    - 「普通售价：$24.99 → $19.99」必须取箭头后的新价，不能取第一个数。
    """
    records: list[dict] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("─") or line.startswith("#"):
            continue
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 4:
            continue
        # 首格可能是「2026-11-25（北京 17:14 / 美东 04:14）」这类带时间说明的写法，
        # 严格 fullmatch 会把这类记录整条丢弃（2026-11-27 {Code} 实测：11-21 与 11-25 两条
        # 关键改价被跳过，3 天简报全部误归 11-20 的 $69.99 段）。改为取前 10 位日期。
        date_hit = re.match(r"(\d{4}-\d{2}-\d{2})", cells[0])
        if not date_hit:
            continue
        date_key = date_hit.group(1)
        price_cell = cells[2]
        candidates = re.findall(r"([\d,]+(?:\.\d+)?)", price_cell.replace("$", ""))
        if not candidates:
            continue
        # 箭头后的**第一个**数字才是新价：不能取 candidates[-1]，
        # 否则「挂牌 19.98 → 14.99，避开 17% 档」会把结尾的 17 当成价格
        # （2026-11-22 实测：11-18 行原价误读为 $17.00、11-22 行误读为 $5.00）。
        arrow = re.search(r"(?:→|->)\s*\$?\s*([\d,]+(?:\.\d+)?)", price_cell)
        if arrow:
            price_text = arrow.group(1)
        else:
            price_text = candidates[0]
        price = float(price_text.replace(",", ""))
        discount = cells[3]
        # 同一美国日可能有多条（盘中多次改价）。文件书写顺序不保证「新→旧」，
        # 也无从用行号判断，必须按行内动作时间（HH:MM）定序；
        # 否则 11-22 会取到 19.99（15:01）而不是日末的 22.49（22:50）。
        tm = re.search(r"(\d{1,2}):(\d{2})", line)
        minute = int(tm.group(1)) * 60 + int(tm.group(2)) if tm else -1
        records.append({
            "date": date_key,
            "scope": cells[1] if len(cells) > 1 else "",
            "price": price,
            "discount": discount,
            "payable": _pick_payable(price, discount),
            "reason": cells[4] if len(cells) > 4 else "",
            "source": cells[5] if len(cells) > 5 else "",
            "_minute": minute,
            "_seq": len(records),
        })
    records.sort(key=lambda r: (r["date"], r["_minute"], r["_seq"]), reverse=True)
    for record in records:
        record.pop("_minute", None)
        record.pop("_seq", None)
    return records


def effective_payable(records: list[dict], day: str) -> tuple[float | None, dict | None]:
    """某广告日当时有效的实付价：取 date<=day 的最新记录（records 已按日期降序）。"""
    for record in records:
        if record["date"] <= day:
            return record["payable"], record
    return None, None


def build_price_segments(records: list[dict], daily: dict[str, dict],
                         fixed_cost: float | None = None,
                         commission: float = 0.15) -> list[dict]:
    """把每个广告日映射到当时有效的实付价，再按实付价分段汇总。

    fixed_cost：每单固定成本（产品成本 + 头程 + FBA 配送费，不含佣金）。
    传入后补「单件毛利 / 毛利率（平衡 ACOS）/ CPA / 段净利」；未传入时置 None，
    报告不渲染盈利列（向后兼容旧调用）。
    """
    if not records or not daily:
        return []
    buckets: dict[float | None, dict] = {}
    for day in sorted(daily):
        payable, record = effective_payable(records, day)
        key = payable
        bucket = buckets.setdefault(key, {
            "payable": payable,
            "price": record["price"] if record else None,
            "discounts": [],
            "days": [],
            "totals": {"impressions": 0.0, "clicks": 0.0, "spends": 0.0, "orders": 0.0, "sales": 0.0},
        })
        if record and record["discount"] not in bucket["discounts"]:
            bucket["discounts"].append(record["discount"])
        bucket["days"].append(day)
        for key2 in bucket["totals"]:
            bucket["totals"][key2] += daily[day]["totals"][key2]
    out = list(buckets.values())
    out.sort(key=lambda item: (item["payable"] is None, item["payable"] or 0.0))
    for item in out:
        t = item["totals"]
        pay = item["payable"]
        item["cpa"] = (t["spends"] / t["orders"]) if t["orders"] else None
        if pay is not None and fixed_cost is not None:
            profit = (1.0 - commission) * pay - fixed_cost
            item["profit_unit"] = profit
            item["margin"] = (profit / pay) if pay else None
            item["net"] = profit * t["orders"] - t["spends"]
            item["net_per_order"] = (item["net"] / t["orders"]) if t["orders"] else None
        else:
            item["profit_unit"] = None
            item["margin"] = None
            item["net"] = None
            item["net_per_order"] = None
    return out


# ---------------------------------------------------------------- 位置报告
PLACEMENT_LABELS = {
    "TOP OF SEARCH ON-AMAZON": "搜索结果顶部（Top）",
    "OTHER ON-AMAZON": "搜索结果其余位置（ROS）",
    "DETAIL PAGE ON-AMAZON": "商品详情页（PP）",
    "OFF AMAZON": "站外（Off-Amazon）",
}


def build_placement_rows(path: Path | None, portfolio_ids: set[str]) -> tuple[list[dict], list[str]]:
    gaps: list[str] = []
    if path is None:
        return [], gaps
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = _extract_rows(payload)
    buckets: dict[str, dict] = {}
    dropped_no_campaign = 0
    dropped_other_portfolio = 0
    for row in rows:
        if not str(row.get("campaign_id") or "").strip():
            dropped_no_campaign += 1
            continue
        pid = str(row.get("portfolio_id") or "").strip()
        if portfolio_ids and pid not in portfolio_ids:
            dropped_other_portfolio += 1
            continue
        key = str(row.get("placement") or "").strip() or "UNKNOWN"
        bucket = buckets.setdefault(key, {
            "placement": key,
            "totals": {"impressions": 0.0, "clicks": 0.0, "spends": 0.0, "orders": 0.0, "sales": 0.0},
        })
        for field in bucket["totals"]:
            bucket["totals"][field] += num(row.get(field))
    if dropped_no_campaign:
        gaps.append(f"位置报告剔除汇总行 {dropped_no_campaign} 行（campaign_id 为空）。")
    if dropped_other_portfolio:
        gaps.append(f"位置报告排除不属于本产品组合的行 {dropped_other_portfolio} 行。")
    order = list(PLACEMENT_LABELS)
    out = sorted(buckets.values(), key=lambda item: order.index(item["placement"]) if item["placement"] in order else 99)
    return out, gaps


# ---------------------------------------------------------------- 输入解析
def _extract_rows(payload) -> list[dict]:
    """从各种返回体中取出活动行数组。"""
    if isinstance(payload, list):
        if payload and isinstance(payload[0], dict) and "payload" in payload[0]:
            rows: list[dict] = []
            for item in payload:
                rows.extend(_extract_rows(item.get("payload")))
            return rows
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        data = payload.get("data", payload)
        if isinstance(data, dict):
            for key in ("data", "list", "rows"):
                inner = data.get(key)
                if isinstance(inner, list):
                    return [row for row in inner if isinstance(row, dict)]
        if isinstance(data, list):
            return [row for row in data if isinstance(row, dict)]
    raise ValueError("无法解析广告报表 JSON：期望广告活动行数组或领星返回体")


def load_ad_days(path: Path) -> dict[str, list[dict]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    days: dict[str, list[dict]] = {}
    if isinstance(payload, list) and payload and isinstance(payload[0], dict) and "date" in payload[0]:
        for item in payload:
            days[str(item["date"])] = _extract_rows(item.get("payload"))
    else:
        days[""] = _extract_rows(payload)
    return days


def load_product_days(path: Path | None) -> dict[str, dict]:
    if path is None:
        return {}
    payload = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(payload, dict) and "total_sum" in payload:
        return {"": payload["total_sum"] or {}}
    if isinstance(payload, dict) and "data" in payload and isinstance(payload["data"], dict):
        inner = payload["data"]
        # 领星返回体可能再嵌一层 data（{"code":1,"data":{"data":{"total_sum":...}}}），
        # 只读 payload["data"] 会拿到空 total_sum，导致产品侧订单/销售额全部显示「—」。
        if "total_sum" not in inner and isinstance(inner.get("data"), dict):
            inner = inner["data"]
        return {"": inner.get("total_sum") or {}}
    if isinstance(payload, dict):
        out: dict[str, dict] = {}
        for key, value in payload.items():
            if isinstance(value, dict):
                out[key] = value.get("total_sum", value)
        return out
    raise ValueError("无法解析产品表现 JSON：期望包含 total_sum 的对象")


# ---------------------------------------------------------------- 聚合
def ad_type_mix(raw_days: dict[str, list[dict]], portfolio_ids: set[str],
                prefix: str | None) -> dict[str, dict]:
    """按 ads_type 汇总，用于解释「位置报告 ≠ 活动报表」是否为非 SP 广告所致。

    位置报告 ``get_sp_campaign_placement_report`` 只覆盖 SP（``ads_type='sp'``），
    SB/SD 活动有花费有订单但不会出现在位置表里，属口径差异而非数据缺失。
    """
    mix: dict[str, dict] = {}
    for rows in raw_days.values():
        for row in rows:
            if not str(row.get("campaign_id") or "").strip():
                continue
            if portfolio_ids:
                pid = str(row.get("portfolio_id") or "").strip()
                if pid not in portfolio_ids:
                    continue
            name = str(row.get("name") or "").strip()
            if prefix and not name.startswith(prefix):
                continue
            key = str(row.get("ads_type") or "sp").strip().lower()
            bucket = mix.setdefault(key, {"spends": 0.0, "orders": 0.0, "sales": 0.0, "names": set()})
            bucket["spends"] += num(row.get("spends"))
            bucket["orders"] += num(row.get("orders"))
            bucket["sales"] += num(row.get("sales"))
            if name:
                bucket["names"].add(name)
    return mix


def build_daily(rows: list[dict], portfolio_ids: set[str], prefix: str | None):
    seen: set[str] = set()
    kept: list[dict] = []
    dropped_summary = 0
    dropped_other_portfolio = 0
    dropped_other_prefix = 0
    for row in rows:
        campaign_id = str(row.get("campaign_id") or "").strip()
        if not campaign_id:
            dropped_summary += 1
            continue
        if campaign_id in seen:
            continue
        if portfolio_ids:
            pid = str(row.get("portfolio_id") or "").strip()
            if pid not in portfolio_ids:
                dropped_other_portfolio += 1
                continue
        if prefix and not str(row.get("name") or "").startswith(prefix):
            dropped_other_prefix += 1
            continue
        seen.add(campaign_id)
        kept.append(row)

    totals = {"impressions": 0.0, "clicks": 0.0, "spends": 0.0, "orders": 0.0, "sales": 0.0}
    budget_enabled = 0.0
    budget_missing = 0
    enabled = 0
    for row in kept:
        for key in totals:
            totals[key] += num(row.get(key))
        state = str(row.get("state") or "").lower()
        if state in {"enabled", "1", "true"}:
            enabled += 1
            budget = row.get("budget")
            if budget in (None, ""):
                budget_missing += 1
            else:
                budget_enabled += num(budget)

    return {
        "totals": totals,
        "campaigns": len(kept),
        "enabled": enabled,
        "budget_enabled": budget_enabled,
        "budget_missing": budget_missing,
        "dropped_summary": dropped_summary,
        "dropped_other_portfolio": dropped_other_portfolio,
        "dropped_other_prefix": dropped_other_prefix,
    }


def merge_days(daily: dict[str, dict]) -> dict:
    merged = {
        "totals": {"impressions": 0.0, "clicks": 0.0, "spends": 0.0, "orders": 0.0, "sales": 0.0},
        "campaigns": 0,
        "enabled": 0,
        "budget_enabled": 0.0,
        "budget_capacity": 0.0,
        "budget_missing": 0,
        "dropped_summary": 0,
        "dropped_other_portfolio": 0,
        "dropped_other_prefix": 0,
    }
    for day in daily.values():
        for key in merged["totals"]:
            merged["totals"][key] += day["totals"][key]
        merged["budget_capacity"] += day["budget_enabled"]
        merged["campaigns"] = max(merged["campaigns"], day["campaigns"])
        merged["enabled"] = max(merged["enabled"], day["enabled"])
        merged["budget_enabled"] = max(merged["budget_enabled"], day["budget_enabled"])
        merged["budget_missing"] += day["budget_missing"]
        merged["dropped_summary"] += day["dropped_summary"]
        merged["dropped_other_portfolio"] += day["dropped_other_portfolio"]
        merged["dropped_other_prefix"] += day["dropped_other_prefix"]
    return merged


def product_rollup(products: dict[str, dict]) -> dict:
    """产品口径按日累加（订单/销量/销售额可加；占比后续重算）。"""
    out = {
        "order_items": 0.0,
        "volume": 0.0,
        "amount": 0.0,
        "ad_order_quantity": 0.0,
        "ad_sales_amount": 0.0,
        "ad_spend": 0.0,
        "days": 0,
        "missing": not products,
    }
    for value in products.values():
        out["order_items"] += num(value.get("order_items"))
        out["volume"] += num(value.get("volume"))
        out["amount"] += num(value.get("amount"))
        out["ad_order_quantity"] += num(value.get("ad_order_quantity"))
        out["ad_sales_amount"] += num(value.get("ad_sales_amount"))
        out["ad_spend"] += num(value.get("spend"))
        out["days"] += 1
    return out


# ---------------------------------------------------------------- 渲染
def render_price_section(records: list[dict], segments: list[dict], heading: str,
                         fixed_cost: float | None = None,
                         commission: float = 0.15) -> str:
    if not segments:
        return ""
    total_spend = sum(item["totals"]["spends"] for item in segments) or 1.0
    total_orders = sum(item["totals"]["orders"] for item in segments)
    known = [item for item in segments if item["payable"] is not None]
    latest = records[0] if records else None
    best = min(known, key=lambda x: x["payable"]) if known else None
    worst = max(known, key=lambda x: x["payable"]) if known else None
    top_seg = max(segments, key=lambda x: x["totals"]["spends"])
    has_profit = any(item.get("profit_unit") is not None for item in segments)

    def kpi(label: str, value: str, sub: str = "") -> str:
        sub_html = f'<span class="kpi-sub">{sub}</span>' if sub else ""
        return (
            f'<div class="kpi"><span class="kpi-label">{label}</span>'
            f'<strong class="kpi-value">{value}</strong>{sub_html}</div>'
        )

    latest_value = money(latest["payable"]) if latest and latest["payable"] is not None else "—"
    latest_sub = (
        f'原价 {money(latest["price"])} · {discount_label(latest["discount"])[0]}'
        if latest else "无价格记录"
    )
    cards_list = [
        kpi("最新实付价", latest_value, latest_sub),
        kpi("期间最低实付", money(best["payable"]) if best else "—",
            f'{len(best["days"])} 天' if best else ""),
        kpi("期间最高实付", money(worst["payable"]) if worst else "—",
            f'{len(worst["days"])} 天' if worst else ""),
        kpi("价格段数", str(len(known)), "按实付价去重；未知价单列"),
        kpi("花费最集中", money(top_seg["payable"]) if top_seg["payable"] is not None else "未知",
            f'占花费 {top_seg["totals"]["spends"] / total_spend * 100:.1f}%'),
    ]
    kpi_cls = "kpis kpis-5"
    if has_profit:
        margins = [item["margin"] for item in known if item.get("margin") is not None]
        if margins:
            with_margin = [x for x in known if x.get("margin") is not None]
            lo = min(with_margin, key=lambda x: x["margin"])
            hi = max(with_margin, key=lambda x: x["margin"])
            cards_list.append(kpi(
                "平衡 ACOS 区间",
                f"{min(margins) * 100:.1f}%~{max(margins) * 100:.1f}%",
                f'最低 {money(lo["payable"])} / 最高 {money(hi["payable"])}',
            ))
        kpi_cls = "kpis kpis-6"
    cards = "".join(cards_list)

    body = []
    for item in segments:
        t = item["totals"]
        spend_share = t["spends"] / total_spend * 100
        order_share = (t["orders"] / total_orders * 100) if total_orders else 0.0
        pay_label = money(item["payable"]) if item["payable"] is not None else "未知"
        price_txt = money(item["price"]) if item["price"] else "—"
        raw_discounts = item["discounts"] or []
        short_labels: list[str] = []
        for text in raw_discounts:
            lb, _ = discount_label(text)
            if lb not in short_labels:
                short_labels.append(lb)
        discount_txt = "；".join(short_labels) if short_labels else "—"
        d_tip = html_lib.escape(plain("；".join(raw_discounts)), quote=True) if raw_discounts else ""
        profit_cells = ""
        if has_profit:
            pu = item.get("profit_unit")
            mg = item.get("margin")
            nt = item.get("net")
            net_color = "#1d6f4a" if (nt or 0) > 0 else ("#be123c" if (nt or 0) < 0 else "#8190a3")
            profit_cells = (
                f'<td class="num">{money(pu) if pu is not None else "—"}</td>'
                f'<td class="num">{(f"{mg * 100:.1f}%" if mg is not None else "—")}</td>'
                f'<td class="num" style="color:{net_color}">{money(nt) if nt is not None else "—"}</td>'
            )
        cpa_txt = money(item["cpa"]) if item.get("cpa") is not None else "—"
        body.append(
            "<tr>"
            f'<td><b>{pay_label}</b></td>'
            f"<td>{price_txt}</td>"
            f'<td style="text-align:left;white-space:normal" title="{d_tip}">{discount_txt}</td>'
            f'<td class="num">{len(item["days"])}</td>'
            f'<td class="num">{money(t["spends"])}</td>'
            f'<td class="num">{spend_share:.1f}%</td>'
            f'<td class="num">{count(t["orders"])}</td>'
            f'<td class="num">{order_share:.1f}%</td>'
            f'<td class="num">{pct(t["clicks"], t["impressions"])}</td>'
            f'<td class="num">{per_click(t["spends"], t["clicks"])}</td>'
            f'<td class="num">{money(t["spends"] / len(item["days"]))}</td>'
            f'<td class="num">{pct(t["orders"], t["clicks"])}</td>'
            f'<td class="num">{pct(t["spends"], t["sales"])}</td>'
            f'<td class="num">{cpa_txt}</td>'
            f"{profit_cells}"
            "</tr>"
        )

    # ---- 价格对比：以花费最集中的已知价段为基准
    compare_html = ""
    priced = [item for item in known if item["payable"] is not None]
    if len(priced) >= 2:
        base = max(priced, key=lambda x: x["totals"]["spends"])

        def _cvr(seg: dict):
            t = seg["totals"]
            return (t["orders"] / t["clicks"]) if t["clicks"] else None

        def _acos(seg: dict):
            t = seg["totals"]
            return (t["spends"] / t["sales"]) if t["sales"] else None

        def _diff(cur, ref, kind: str) -> str:
            """kind: cvr 正差为好；acos / usd 负差为好。"""
            if cur is None or ref is None:
                return '<span class="muted">—</span>'
            d = cur - ref
            if abs(d) < 1e-9:
                return '<span class="muted">持平</span>'
            better = d > 0 if kind == "cvr" else d < 0
            color = "#1d6f4a" if better else "#be123c"
            text = f"{d:+.2f}" if kind == "usd" else f"{d * 100:+.1f}pp"
            return f'<span style="color:{color};font-weight:600">{text}</span>'

        base_cvr, base_acos = _cvr(base), _acos(base)
        base_cpa, base_net = base.get("cpa"), base.get("net_per_order")

        cmp_rows = []
        for item in priced:
            cvr, acos, cpa = _cvr(item), _acos(item), item.get("cpa")
            gap = item["payable"] - base["payable"]
            gap_pct = (gap / base["payable"] * 100) if base["payable"] else 0.0
            gap_color = "#8190a3" if abs(gap) < 1e-9 else "#4a5a70"
            cells = [
                f'<td><b>{money(item["payable"])}</b></td>',
                f'<td class="num" style="color:{gap_color}">{gap:+.2f}（{gap_pct:+.1f}%）</td>',
                f'<td class="num">{(f"{cvr * 100:.2f}%" if cvr is not None else "—")}</td>',
                f'<td class="num">{_diff(cvr, base_cvr, "cvr")}</td>',
                f'<td class="num">{(f"{acos * 100:.2f}%" if acos is not None else "—")}</td>',
                f'<td class="num">{_diff(acos, base_acos, "acos")}</td>',
                f'<td class="num">{money(cpa) if cpa is not None else "—"}</td>',
                f'<td class="num">{_diff(cpa, base_cpa, "usd")}</td>',
            ]
            if has_profit:
                pu = item.get("profit_unit")
                cells.append(f'<td class="num">{money(pu) if pu is not None else "—"}</td>')
                cells.append(f'<td class="num">{_diff(item.get("net_per_order"), base_net, "usd")}</td>')
            cmp_rows.append("<tr>" + "".join(cells) + "</tr>")

        max_cvr = max([c for c in (_cvr(s) for s in priced) if c is not None] or [0.0]) or 1.0
        max_acos = max([a for a in (_acos(s) for s in priced) if a is not None] or [0.0]) or 1.0

        def _bar_row(label: str, sub: str, value, width_pct: float, color: str) -> str:
            fill = (
                f'<div style="width:{width_pct:.1f}%;background:{color};height:9px;border-radius:5px"></div>'
                if value is not None else ""
            )
            val_txt = f"{value * 100:.2f}%" if value is not None else "—"
            val_color = color if value is not None else "#8190a3"
            return (
                '<div style="display:flex;align-items:center;gap:9px;margin:5px 0;font-size:11px">'
                f'<span style="width:78px;font-weight:600;color:#23354e">{label}</span>'
                f'<span style="width:38px;color:#8190a3">{sub}</span>'
                '<div style="flex:1;background:#eef2f7;height:9px;border-radius:5px">' + fill + "</div>"
                f'<span style="width:58px;text-align:right;color:{val_color}">{val_txt}</span>'
                "</div>"
            )

        bars = []
        for item in priced:
            cvr, acos = _cvr(item), _acos(item)
            mark = ' <span style="font-size:10px;color:#2563eb">基准</span>' if item is base else ""
            bars.append(_bar_row(money(item["payable"]) + mark, "CVR", cvr,
                                 (cvr / max_cvr * 100) if cvr is not None else 0.0, "#7c3aed"))
            bars.append(_bar_row("", "ACOS", acos,
                                 (acos / max_acos * 100) if acos is not None else 0.0, "#be123c"))

        cmp_head = (
            "<th>实付价</th><th>价差 vs 基准</th><th>CVR</th><th>CVR 差</th>"
            "<th>ACOS</th><th>ACOS 差</th><th>CPA</th><th>CPA 差</th>"
        )
        if has_profit:
            cmp_head += "<th>单件毛利</th><th>每单净利差</th>"
        compare_html = (
            '  <h3 class="sub">价格对比：以 ' + money(base["payable"]) + " 段为基准（花费占比最高）</h3>\n"
            '  <p class="section-note">价差与各项差值均为「本段 − 基准段」；CVR 正差为好，ACOS / CPA 负差为好'
            "（绿＝改善，红＝恶化）。单件毛利 =（1 − 佣金率）× 实付价 − 每单固定成本。</p>\n"
            '  <div style="overflow:auto"><table><thead><tr>' + cmp_head + "</tr></thead><tbody>"
            + "".join(cmp_rows) + "</tbody></table></div>\n"
            '  <div style="margin-top:10px">' + "".join(bars) + "</div>\n"
        )

    record_rows = "".join(
        "<tr>"
        f'<td>{r["date"]}</td>'
        f'<td>{money(r["price"])}</td>'
        f'<td style="text-align:left;white-space:normal">{rich(r["discount"])}</td>'
        f'<td class="num">{money(r["payable"]) if r["payable"] is not None else "—"}</td>'
        f'<td style="text-align:left;white-space:normal;color:#8190a3">{rich(r["reason"]) or "—"}</td>'
        "</tr>"
        for r in records
    )
    more = f"（共 {len(records)} 条）" if len(records) > 14 else ""

    seg_head = (
        "<th>实付价</th><th>原价</th><th>优惠</th><th>天数</th><th>花费</th><th>花费占比</th>"
        "<th>广告单</th><th>单量占比</th><th>CTR</th><th>CPC</th><th>日均花费</th><th>CVR</th>"
        "<th>ACOS</th><th>CPA</th>"
    )
    if has_profit:
        seg_head += "<th>单件毛利</th><th>毛利率（平衡 ACOS）</th><th>段净利</th>"

    return (
        '<section class="section">\n'
        f"  <h2>{heading}</h2>\n"
        '  <p class="section-note">价格与优惠来自本产品「价格变动记录」；按美国日取当时有效价（新优先、旧回退），'
        "同一广告日只归入一个价格段，不跨段混算比率。</p>\n"
        f'  <div class="{kpi_cls}">{cards}</div>\n'
        '  <div style="overflow:auto;margin-top:12px"><table><thead><tr>'
        + seg_head +
        "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>\n"
        + compare_html +
        '  <p class="foot">实付价 = 原价 ×(1−折扣) − 优惠券金额；「未知」表示该日优惠状态未说明，'
        "其花费与单量不参与跨段比较。同一天存在多条记录时按当日最后一次变动（记录表靠前一条）归属，"
        "盘中改价的当日指标按日末价计。段净利 = 单件毛利 × 广告单 − 广告花费，只含广告单、不含自然单，"
        "属广告口径的边际损益，不等于整店净利。</p>\n"
        '  <details><summary>价格 / 优惠变动记录（新→旧）' + more + "</summary>\n"
        '  <div style="overflow:auto;margin-top:8px"><table><thead><tr>'
        "<th>美国日期</th><th>原价</th><th>优惠</th><th>实付价</th><th>原因</th>"
        "</tr></thead><tbody>" + record_rows + "</tbody></table></div>\n"
        "  </details>\n"
        "</section>"
    )


def render_placement_section(rows: list[dict], heading: str, day_count: int) -> str:
    if not rows:
        return ""
    total = {key: sum(r["totals"][key] for r in rows) for key in ("impressions", "clicks", "spends", "orders", "sales")}
    body = []
    for row in rows:
        t = row["totals"]
        label = PLACEMENT_LABELS.get(row["placement"], row["placement"])
        spend_share = t["spends"] / total["spends"] * 100 if total["spends"] else 0.0
        order_share = t["orders"] / total["orders"] * 100 if total["orders"] else 0.0
        body.append(
            "<tr>"
            f'<td><b>{label}</b></td>'
            f'<td class="num">{count(t["impressions"])}</td>'
            f'<td class="num">{count(t["clicks"])}</td>'
            f'<td class="num">{pct(t["clicks"], t["impressions"])}</td>'
            f'<td class="num">{money(t["spends"])}</td>'
            f'<td class="num">{spend_share:.1f}%</td>'
            f'<td class="num">{count(t["orders"])}</td>'
            f'<td class="num">{order_share:.1f}%</td>'
            f'<td class="num">{pct(t["orders"], t["clicks"])}</td>'
            f'<td class="num">{per_click(t["spends"], t["clicks"])}</td>'
            f'<td class="num">{pct(t["spends"], t["sales"])}</td>'
            "</tr>"
        )
    body.append(
        "<tr>"
        "<td><b>合计</b></td>"
        f'<td class="num"><b>{count(total["impressions"])}</b></td>'
        f'<td class="num"><b>{count(total["clicks"])}</b></td>'
        f'<td class="num"><b>{pct(total["clicks"], total["impressions"])}</b></td>'
        f'<td class="num"><b>{money(total["spends"])}</b></td>'
        '<td class="num"><b>100.0%</b></td>'
        f'<td class="num"><b>{count(total["orders"])}</b></td>'
        '<td class="num"><b>100.0%</b></td>'
        f'<td class="num"><b>{pct(total["orders"], total["clicks"])}</b></td>'
        f'<td class="num"><b>{per_click(total["spends"], total["clicks"])}</b></td>'
        f'<td class="num"><b>{pct(total["spends"], total["sales"])}</b></td>'
        "</tr>"
    )
    if total["spends"] > 0 and total["orders"] > 0 and total["clicks"] > 0:
        best = max(
            (r for r in rows if r["totals"]["sales"] > 0),
            key=lambda r: r["totals"]["sales"] / r["totals"]["spends"],
            default=None,
        )
        verdict = (
            f"按 ACOS 看表现最好的是 <b>{PLACEMENT_LABELS.get(best['placement'], best['placement'])}</b>"
            f"（ACOS {pct(best['totals']['spends'], best['totals']['sales'])}）。"
            if best else ""
        )
    else:
        verdict = ""
    return (
        '<section class="section">\n'
        f"  <h2>{heading}</h2>\n"
        '  <p class="section-note">取自领星 SP 广告位报告（真实曝光位置），仅出四类位置合计，'
        f"不下钻活动；统计 {day_count} 个美国自然日。</p>\n"
        '  <div style="overflow:auto"><table><thead><tr>'
        "<th>广告位</th><th>曝光</th><th>点击</th><th>CTR</th><th>花费</th><th>花费占比</th>"
        "<th>广告单</th><th>单量占比</th><th>CVR</th><th>CPC</th><th>ACOS</th>"
        "</tr></thead><tbody>" + "".join(body) + "</tbody></table></div>\n"
        f'  <p class="foot">{verdict}位置占比按花费与单量分别计算；'
        "比率为各位置自身分子分母现算，不对活动比率取平均。</p>\n"
        "</section>"
    )


def load_search_terms(path: Path) -> dict:
    """解析搜索词报表，按搜索词文本合并（同词多投放对象各成一行，必须求和）。
    支持：领星返回体 / 行数组 / {"summary":…, "rows":[…]}。
    """
    raw = json.loads(path.read_text(encoding="utf-8"))
    summary: dict | None = None
    rows: list = []
    if isinstance(raw, dict) and "rows" in raw:
        rows = raw.get("rows") or []
        summary = raw.get("summary")
    elif isinstance(raw, dict):
        payload = raw.get("data")
        if isinstance(payload, dict):
            rows = payload.get("data") or payload.get("list") or []
        elif isinstance(payload, list):
            rows = payload
    elif isinstance(raw, list):
        rows = raw

    merged: dict[str, dict] = {}
    seen_rows: set[tuple] = set()
    dup_rows = 0
    for row in rows or []:
        query = str(row.get("query") or "").strip()
        if not query:
            continue
        # 指纹必须带实体键：group_type=query 视图下同一搜索词会在多个活动/广告组
        # 各出一行且指标可能完全相同（如都只有 1 曝光 0 点击）。只按「词 + 指标」
        # 去重会把跨活动的真实行当成分页重复行误杀（{Code} 30 天实测丢 4 单 / $94.95）。
        # 逐活动拉取时原生 campaign_id 可能为 null，用调用侧注入的 _campaign_id 兜底。
        fingerprint = (
            query,
            str(row.get("campaign_id") or row.get("_campaign_id") or ""),
            str(row.get("ad_group_id") or ""),
            str(row.get("target_id") or ""),
            num(row.get("impressions")),
            num(row.get("clicks")),
            num(row.get("spends")),
            num(row.get("orders")),
            num(row.get("sales")),
        )
        if fingerprint in seen_rows:
            dup_rows += 1
            continue
        seen_rows.add(fingerprint)
        bucket = merged.setdefault(query, {
            "query": query,
            "cn": str(row.get("localize_query") or "").strip(),
            "impressions": 0.0,
            "clicks": 0.0,
            "spends": 0.0,
            "orders": 0.0,
            "sales": 0.0,
            "objects": set(),
            "sources": 0,
        })
        if not bucket["cn"]:
            bucket["cn"] = str(row.get("localize_query") or "").strip()
        bucket["impressions"] += num(row.get("impressions"))
        bucket["clicks"] += num(row.get("clicks"))
        bucket["spends"] += num(row.get("spends"))
        bucket["orders"] += num(row.get("orders"))
        bucket["sales"] += num(row.get("sales"))
        obj = str(row.get("ads_object") or "").strip()
        if obj:
            bucket["objects"].add(obj)
        bucket["sources"] += 1

    out = []
    for bucket in merged.values():
        bucket["ctr"] = bucket["clicks"] / bucket["impressions"] * 100 if bucket["impressions"] > 0 else None
        bucket["cpc"] = bucket["spends"] / bucket["clicks"] if bucket["clicks"] > 0 else None
        bucket["cvr"] = bucket["orders"] / bucket["clicks"] * 100 if bucket["clicks"] > 0 else None
        bucket["acos"] = bucket["spends"] / bucket["sales"] * 100 if bucket["sales"] > 0 else None
        out.append(bucket)
    out.sort(key=lambda x: (-x["orders"], -x["spends"]))
    return {"rows": out, "summary": summary, "dup_rows": dup_rows, "raw_rows": len(rows or [])}


# 接口 ads_object 只有 target / keyword 两种实际返回值，auto_target 从不出现：
# 亚马逊把「自动定位」（紧密/宽泛/同类/关联）与「ASIN 定投、品类定投」同归 Product Targeting，
# 领星全部标成 target。故 target 统一显示「综合」，禁止写成「自动+商品投放」或「商品投放」。
OBJECT_LABELS = {"target": "综合", "keyword": "关键词", "auto_target": "综合"}


def render_search_term_section(terms: dict | None, heading: str, ad_spend: float, ad_clicks: float) -> str:
    rows = (terms or {}).get("rows") or []
    if not rows:
        return ""

    def total(key: str) -> float:
        return sum(r[key] for r in rows)

    def row_cells(r: dict, with_judge: bool = False) -> str:
        cn = f'<span class="muted">{html_lib.escape(r["cn"])}</span>' if r["cn"] else ""
        obj = "、".join(sorted(OBJECT_LABELS.get(o, o) for o in r["objects"])) if r["objects"] else "—"
        cells = (
            "<tr>"
            f'<td style="text-align:left;white-space:normal"><b>{html_lib.escape(r["query"])}</b>'
            f'{cn and "<br>" + cn}</td>'
            f'<td class="muted" style="text-align:left;white-space:normal">{obj}</td>'
            f'<td class="num">{count(r["impressions"])}</td>'
            f'<td class="num">{count(r["clicks"])}</td>'
            f'<td class="num">{f"{r['ctr']:.2f}%" if r["ctr"] is not None else "—"}</td>'
            f'<td class="num">{money(r["cpc"]) if r["cpc"] else "—"}</td>'
            f'<td class="num">{money(r["spends"])}</td>'
        )
        if with_judge:
            if r["spends"] >= 10 or r["clicks"] >= 15:
                judge = '<span style="color:#b3261e">高耗无单 · 优先否词或降 Bid</span>'
            elif r["spends"] >= 5 or r["clicks"] >= 8:
                judge = "继续观察 · 未到止损线"
            else:
                judge = '<span class="muted">样本不足</span>'
            return cells + f'<td style="text-align:left;white-space:normal">{judge}</td></tr>'
        return (
            cells
            + f'<td class="num">{count(r["orders"])}</td>'
            + f'<td class="num">{f"{r["cvr"]:.2f}%" if r["cvr"] is not None else "—"}</td>'
            + f'<td class="num">{money(r["sales"])}</td>'
            + f'<td class="num">{f"{r["acos"]:.2f}%" if r["acos"] is not None else "—"}</td>'
            + "</tr>"
        )

    deal = [r for r in rows if r["orders"] > 0]
    no_deal = [r for r in rows if r["orders"] <= 0 and r["clicks"] > 0]
    no_click = [r for r in rows if r["clicks"] <= 0]
    deal_spend = sum(r["spends"] for r in deal)
    no_deal_spend = sum(r["spends"] for r in no_deal)
    all_spend = total("spends")
    all_sales = total("sales")
    all_clicks = total("clicks")
    deal_orders = sum(r["orders"] for r in deal)

    def kpi(label: str, value: str, sub: str = "") -> str:
        sub_html = f'<span class="kpi-sub">{sub}</span>' if sub else ""
        return (
            f'<div class="kpi"><span class="kpi-label">{label}</span>'
            f'<strong class="kpi-value">{value}</strong>{sub_html}</div>'
        )

    cards = "".join([
        kpi("出单词数", str(len(deal)), f"占可归因词 {pct(len(deal), len(rows))}"),
        kpi("出单词花费", money(deal_spend), f"占词级花费 {pct(deal_spend, all_spend)}"),
        kpi("出单词 ACOS", pct(deal_spend, sum(r["sales"] for r in deal)),
            f"全词 ACOS {pct(all_spend, all_sales)}"),
        kpi("零单词数", str(len(no_deal)), f"花费 {money(no_deal_spend)}"),
        kpi("零单词花费占比", pct(no_deal_spend, all_spend), f"点击 {count(sum(r['clicks'] for r in no_deal))} 次"),
        kpi("零点击词数", str(len(no_click)), f"曝光 {count(sum(r['impressions'] for r in no_click))}"),
    ])

    deal_sorted = sorted(deal, key=lambda r: (-r["orders"], -r["sales"]))
    deal_cap = 30
    deal_body = "".join(row_cells(r) for r in deal_sorted[:deal_cap])
    deal_more = (
        f"按订单降序 · 前 {deal_cap} / 共 {len(deal_sorted)} 个"
        if len(deal_sorted) > deal_cap else f"按订单降序 · 共 {len(deal_sorted)} 个"
    )

    no_deal_sorted = sorted(no_deal, key=lambda r: -r["spends"])
    nd_cap = 20
    nd_body = "".join(row_cells(r, with_judge=True) for r in no_deal_sorted[:nd_cap])
    nd_more = (
        f"按花费降序 · 前 {nd_cap} / 共 {len(no_deal_sorted)} 个"
        if len(no_deal_sorted) > nd_cap else f"按花费降序 · 共 {len(no_deal_sorted)} 个"
    )

    top_no_click = sorted(no_click, key=lambda r: -r["impressions"])[:5]
    no_click_line = "、".join(html_lib.escape(r["query"]) for r in top_no_click) or "—"

    top10_spend = sum(r["spends"] for r in no_deal_sorted[:10])
    rest = no_deal_sorted[10:]
    rest_avg = sum(r["spends"] for r in rest) / len(rest) if rest else 0.0
    spread_note = ""
    if rest:
        spread_note = (
            f"零单词花费高度分散：{len(no_deal_sorted)} 个零单词合计 {money(no_deal_spend)}，"
            f"花费最高的 10 个词占 {money(top10_spend)}（{pct(top10_spend, no_deal_spend)}），"
            f"其余 {len(rest)} 个词平均仅 {money(rest_avg)} ——说明主要问题在匹配结构吸词，"
            "不是个别词该不该否。"
        )

    deal_table = ""
    if deal:
        deal_table = (
            f'  <h3 class="sub">出单搜索词（{deal_more}）</h3>\n'
            '  <div style="overflow:auto"><table><thead><tr>'
            "<th>搜索词 / 中文</th><th>投放对象</th><th>曝光</th><th>点击</th><th>CTR</th>"
            "<th>CPC</th><th>花费</th><th>广告单</th><th>CVR</th><th>广告销售额</th><th>ACOS</th>"
            "</tr></thead><tbody>" + deal_body + "</tbody></table></div>\n"
        )
    nd_table = ""
    if no_deal:
        nd_table = (
            f'  <h3 class="sub">未出单搜索词（{nd_more}）</h3>\n'
            '  <div style="overflow:auto;margin-top:8px"><table><thead><tr>'
            "<th>搜索词 / 中文</th><th>投放对象</th><th>曝光</th><th>点击</th><th>CTR</th>"
            "<th>CPC</th><th>花费</th><th>判读</th>"
            "</tr></thead><tbody>" + nd_body + "</tbody></table></div>\n"
        )

    return (
        '<section class="section">\n'
        f"  <h2>{heading}</h2>\n"
        '  <p class="section-note">搜索词取自搜索词报表（以领星 <code>ad_campaign_search_term_report</code> 为口径基准），按搜索词文本合并'
        '（同一搜索词在不同投放对象下的多行相加），只统计能归因到具体搜索词的曝光与点击。'
        + (f"报表内完全重复的行已去重 {terms.get('dup_rows', 0)} 行。" if terms.get("dup_rows") else "")
        + "出单词＝广告订单 &gt; 0；未出单词＝有花费或点击但 0 单；零点击词单列。"
        "「投放对象」为接口 <code>ads_object</code> 原值映射：<code>target</code> 显示「综合」——接口把自动定位"
        "（紧密/宽泛/同类/关联）与 ASIN 定投、品类定投同归为 Product Targeting，本报表内无法再拆分，"
        "故统一显示「综合」，不按单一来源命名；<code>keyword</code> 显示「关键词」。</p>\n"
        f'  <div class="kpis kpis-6">{cards}</div>\n'
        + deal_table
        + nd_table
        + (
            '  <p class="foot">零点击词 '
            f"{len(no_click)} 个、曝光 {count(sum(r['impressions'] for r in no_click))} 次"
            + (f"（举例：{no_click_line}）。" if no_click else "——本次报表返回的搜索词全部至少 1 次点击，"
               "接口按「有点击」出词，纯曝光零点击词不在本表内，需另按曝光筛选单独拉取。")
            + "</p>\n"
        )
        + '  <p class="foot">词级「曝光」只覆盖搜索位可归因曝光，因此词级 CTR 不能与活动级 CTR 直接对比；'
        "CPC、CVR、ACOS 与活动级同口径，可直接比较。个别词出现 CVR &gt; 100%（订单多于点击）是"
        "亚马逊跨日归因所致，属归因口径而非数据错误。未出单词的 ACOS 无意义（销售额为 0），"
        "只看花费与点击量；判读阈值：花费 ≥$10 或点击 ≥15 视为高耗无单（优先否词或降 Bid），"
        "花费 ≥$5 或点击 ≥8 为继续观察，其余样本不足。" + spread_note
        + f"词级合计花费 {money(all_spend)}、点击 {count(all_clicks)}、"
        f"订单 {count(deal_orders)}，与活动报表（{money(ad_spend)} / {count(ad_clicks)} 点击）的差额"
        "来自搜索词归因覆盖不全与 SB/SD 不入该报表，属口径差异，不对平。"
        f"中文名为接口机译（西语词、品牌词常见误译），仅供快速识别，不作为投放依据。</p>\n"
        "</section>"
    )



def render(args, merged: dict, product: dict, daily: dict[str, dict], ad_days: list[str], gaps: list[str],
           price_records: list[dict] | None = None, price_segments: list[dict] | None = None,
           placement_rows: list[dict] | None = None,
           search_terms: dict | None = None,
           products: dict[str, dict] | None = None) -> str:
    # 逐日产品表现（按日期映射），供「自然单」列取值；缺省为空字典，逐日该列显示「—」。
    products = products or {}
    totals = merged["totals"]
    impressions = totals["impressions"]
    clicks = totals["clicks"]
    spends = totals["spends"]
    orders = totals["orders"]
    sales = totals["sales"]
    window_days = max(len(ad_days), 1)
    days = max(getattr(args, "launch_days", window_days), 1)
    days_label = str(days) if days == window_days else f"{days}（投放，窗口 {window_days}）"

    # 日内快照（统计日 = 美国当天、当日未结束）：预算执行率 = 花费 ÷ 全天容量必然极低，
    # 含义是「今天才过了几小时」而不是「没跑满」，必须置「—」，否则会被读成投放不足。
    intraday_hours = None
    if args.intraday_until and len(ad_days) == 1:
        try:
            _h, _m = (args.intraday_until.split(":") + ["0"])[:2]
            intraday_hours = int(_h) + int(_m) / 60.0
        except ValueError:
            intraday_hours = None
    intraday = intraday_hours is not None

    # 章节编号：一~三 固定，其余按实际启用情况顺延
    price_section = render_price_section(price_records or [], price_segments or [], "四、价格与优惠表现",
                                         fixed_cost=getattr(args, "fixed_cost", None),
                                         commission=getattr(args, "commission", 0.15))
    sec = 4 if price_section else 3
    placement_section = ""
    if placement_rows:
        sec += 1
        placement_section = render_placement_section(placement_rows, f"{cn_no(sec)}、位置表现", days)
    search_section = ""
    if (search_terms or {}).get("rows"):
        sec += 1
        search_section = render_search_term_section(
            search_terms, f"{cn_no(sec)}、出单搜索词与零单词", spends, clicks
        )
    daily_heading = ""
    if len(ad_days) > 1:
        sec += 1
        daily_heading = f"{cn_no(sec)}、逐日趋势"
    sec += 1
    gap_heading = f"{cn_no(sec)}、口径与数据缺口"

    acos_value = spends / sales * 100 if sales > 0 else None
    roas_value = sales / spends if spends > 0 else None
    tacos_value = spends / product["amount"] * 100 if product["amount"] > 0 else None
    budget_capacity = merged["budget_capacity"]
    budget_use = spends / budget_capacity * 100 if budget_capacity > 0 else None

    total_orders = product["order_items"]
    # 广告订单以**活动报表**为准（SKILL 口径：产品侧 ad_order_quantity 只作交叉核对、不覆盖）。
    # 2026-11-03 修：{Code} 11-02 产品侧回传广告单 1、活动报表 2，旧实现直接采用产品侧，导致
    # 自然单被高估 1 单（3 而非 2）、广告单占比 25% 而非 50%。差异本身写进缺口，不静默。
    ad_orders_product = orders if merged["campaigns"] else product["ad_order_quantity"]
    organic = total_orders - ad_orders_product if total_orders > 0 else None
    if organic is not None and organic < 0:
        gaps.append("产品总订单小于广告订单，自然单无法成立，已置为“—”；请核对父 ASIN 覆盖范围。")
        organic = None

    # 目标 ACOS 单位自适应：传 0.30（小数）与传 30（百分数）等价，内部统一按百分数比较，
    # 避免 acos_value 是百分数、target 是小数时永远判成「高于目标 0.3%」（2026-11-02 修）
    target_pct = args.target_acos
    if target_pct is not None and 0 < target_pct <= 1:
        target_pct = target_pct * 100
    if target_pct is None:
        verdict = ""
    elif acos_value is None:
        verdict = "；因广告销售额为 0 不可计算"
    elif acos_value <= target_pct:
        verdict = f"；优于目标 ACoS {target_pct:g}%（低 {target_pct - acos_value:.2f} 个百分点）"
    else:
        verdict = f"；高于目标 ACoS {target_pct:g}%（超 {acos_value - target_pct:.2f} 个百分点）"

    headline = (
        f"本期广告花费 <b>{money(spends)}</b>，带来 <b>{count(orders)}</b> 单、"
        f"<b>{money(sales)}</b> 广告销售额，ACOS <b>{f'{acos_value:.2f}%' if acos_value is not None else '—'}</b>"
        f"{verdict}。"
    )
    if product["days"] and total_orders > 0:
        headline += f"产品总单 <b>{count(total_orders)}</b>，广告单占比 <b>{pct(ad_orders_product, total_orders)}</b>。"
    elif product["days"]:
        headline += "产品表现返回总订单为 0，订单结构与占比不可计算。"
    else:
        headline += "产品表现数据未取得，订单结构、自然单与 TACOS 暂缺。"
    # 区间口径下「花费 ÷ 当前启用预算 × 天数」不是真实容量：领星只返回查询时的快照预算，
    # 不提供逐日历史预算，区间内改过预算就会得出 122% 这类失真值。此时置为「—」，不让它进 KPI。
    multi_day = len(ad_days) > 1
    if intraday:
        budget_use_text = "—"
        budget_use_sub = f"日内快照不可用：美国当日仅过 {intraday_hours:.1f} 小时"
    elif multi_day:
        budget_use_text, budget_use_sub = "—", "区间口径不可用：分母需逐日历史预算，接口只给当前快照"
    else:
        budget_use_text = f"{budget_use:.1f}%" if budget_use is not None else "—"
        budget_use_sub = f"{money(spends)} ÷ {money(budget_capacity)} 容量" if budget_capacity > 0 else "预算缺失"
    if budget_use is not None and budget_use < 60 and not multi_day and not intraday:
        headline += f" 预算执行率仅 {budget_use:.1f}%，花费未跑满容量，优先检查曝光与竞价竞争力。"

    if args.headline:
        headline = args.headline

    # 日内快照的标题前置声明：不放在最前面的话，读者第一眼看到的是「花费 $1.56、0 单」
    if intraday:
        headline = (
            f"<b>【日内快照】截至美东 {args.intraday_until}，美国 {ad_days[0]} 当日仅过 "
            f"{intraday_hours:.1f} 小时、尚未结束：</b>" + headline
        )

    k = {
        "K_IMPRESSIONS": count(impressions),
        "K_CLICKS": count(clicks),
        "K_CTR": pct(clicks, impressions),
        "K_CPC": per_click(spends, clicks),
        "K_CPC_SUB": f"{money(spends)} ÷ {count(clicks)} 点击",
        "K_AD_ORDERS": count(orders),
        "K_CVR": pct(orders, clicks),
        "K_SPEND": money(spends),
        "K_CPA": per_order(spends, orders),
        "K_CPA_SUB": f"{money(spends)} ÷ {count(orders)} 广告单",
        "K_ACOS": f"{acos_value:.2f}%" if acos_value is not None else "—",
        "K_ACOS_SUB": f"广告销售额 {money(sales)}",
        "K_AD_SALES": money(sales),
        "K_ROAS": ratio(roas_value) if roas_value is not None else "—",
        "K_ROAS_SUB": "广告销售额 ÷ 花费",
        "K_TACOS": f"{tacos_value:.2f}%" if tacos_value is not None else "—",
        "K_TACOS_SUB": "花费 ÷ 产品总销售额" if tacos_value is not None else "产品销售额缺失",
        "K_BUDGET_USE": budget_use_text,
        "K_BUDGET_SUB": budget_use_sub,
        "K_AVG_DAILY_SPEND": money(spends / days),
        "K_DAYS": days_label,
    }

    organic_orders = organic if organic is not None else 0.0
    o = {
        "O_TOTAL_ORDERS": count(total_orders) if total_orders > 0 else "—",
        "O_AD_ORDERS": count(ad_orders_product) if product["days"] else "—",
        "O_ORGANIC_ORDERS": count(organic_orders) if organic is not None else "—",
        "O_AD_SHARE": pct(ad_orders_product, total_orders) if total_orders > 0 else "—",
        "O_ORGANIC_SHARE": pct(organic_orders, total_orders) if organic is not None and total_orders > 0 else "—",
        "O_UNITS": count(product["volume"]) if product["days"] else "—",
        "O_TOTAL_SALES": money(product["amount"]) if product["days"] else "—",
        "O_AVG_PRICE": money(product["amount"] / total_orders) if total_orders > 0 else "—",
    }

    b = {
        "B_DAILY_BUDGET": money(merged["budget_enabled"]) if merged["budget_enabled"] > 0 else "—",
        "B_ALL_CAMPAIGNS": count(merged["campaigns"]),
        "B_ENABLED_CAMPAIGNS": count(merged["enabled"]),
        "B_DAYS": (f"{window_days}（窗口）/ {days}（投放）"
                   if days != window_days else str(window_days)),
        "B_CAPACITY": money(budget_capacity) if budget_capacity > 0 else "—",
    }

    # 逐日明细（单日不展开）
    if len(ad_days) > 1:
        rows_html = []
        has_price = bool(price_records)
        changed_days = 0
        missing_organic_days = 0
        negative_organic_days = 0
        for date in sorted(ad_days):
            day = daily[date]
            t = day["totals"]
            day_acos = f"{t['spends'] / t['sales'] * 100:.2f}%" if t["sales"] > 0 else "—"
            price_cells = ""
            if has_price:
                payable, prec = effective_payable(price_records or [], date)
                if prec is None:
                    price_cells = (
                        '<td class="num" title="当日之前无价格记录">未知</td>'
                        '<td class="num" title="当日之前无价格记录">未知</td>'
                        '<td class="num" title="当日之前无价格记录">未知</td>'
                    )
                else:
                    is_change = prec["date"] == date
                    if is_change:
                        changed_days += 1
                    d_label, d_full = discount_label(prec["discount"])
                    pay_txt = money(payable) if payable is not None else "未知"
                    tip = html_lib.escape(
                        plain(f'原价 ${prec["price"]:.2f}；优惠 {d_full}；实付 {pay_txt}'), quote=True
                    )
                    style = ' style="font-weight:600"' if is_change else ""
                    price_cells = (
                        f'<td class="num"{style} title="{tip}">{money(prec["price"])}</td>'
                        f'<td class="num"{style} title="{tip}">{d_label}</td>'
                        f'<td class="num"{style} title="{tip}">{pay_txt}{"*" if is_change else ""}</td>'
                    )
            day_product = products.get(date) if isinstance(products, dict) else None
            # 自然单 = 当日产品报表总订单 − 当日活动报表广告单（汇总级口径下延，不用产品侧 ad_order_quantity）
            organic_cell = "<td class='num' title='当日未取得产品表现数据，自然单不可计算'>—</td>"
            if isinstance(day_product, dict) and "order_items" in day_product:
                day_total_orders = num(day_product.get("order_items"))
                day_organic = day_total_orders - num(t["orders"])
                if day_organic < 0:
                    negative_organic_days += 1
                    organic_cell = "<td class='num' title='当日产品总订单小于活动报表广告单，口径待核'>—</td>"
                else:
                    organic_cell = (
                        f"<td class='num' title='总订单 {count(day_total_orders)} − 广告单 {count(t['orders'])}'>"
                        f"{count(day_organic)}</td>"
                    )
            else:
                missing_organic_days += 1
            rows_html.append(
                "<tr>"
                f"<td>{date}</td>"
                f"{price_cells}"
                f"<td class=\"num\">{count(t['impressions'])}</td>"
                f"<td class=\"num\">{count(t['clicks'])}</td>"
                f"<td class=\"num\">{pct(t['clicks'], t['impressions'])}</td>"
                f"<td class=\"num\">{per_click(t['spends'], t['clicks'])}</td>"
                f"<td class=\"num\">{count(t['orders'])}</td>"
                f"{organic_cell}"
                f"<td class=\"num\">{pct(t['orders'], t['clicks'])}</td>"
                f"<td class=\"num\">{money(t['spends'])}</td>"
                f"<td class=\"num\">{money(t['sales'])}</td>"
                f"<td class=\"num\">{day_acos}</td>"
                "</tr>"
            )
        price_head = "<th>原价</th><th>优惠</th><th>实付价</th>" if has_price else ""
        daily_note = "按美国自然日逐日取数；比率按当日分子分母重算，不做跨日平均。"
        if has_price:
            daily_note += (
                "价格三列取当日有效的价格记录（新优先、旧回退）：原价＝标价，"
                "优惠＝当时生效的折扣/券（短标签，悬停看原文），实付价＝原价×(1−折扣)−券额；"
                "带 <b>*</b> 为当日发生价格或优惠变动。"
            )
        daily_note += (
            "自然单＝当日产品总订单 − 当日活动报表广告单；缺当日产品数据或差值为负时显示「—」，不按 0 解读。"
        )
        if missing_organic_days:
            gaps.append(
                f"逐日趋势有 {missing_organic_days} 天未取得当日产品表现数据，该日「自然单」显示「—」，不得按 0 解读。"
            )
        if negative_organic_days:
            gaps.append(
                f"逐日趋势有 {negative_organic_days} 天产品总订单小于活动报表广告单，该日「自然单」显示「—」；"
                "请核对父 ASIN 覆盖范围与跨日归因。"
            )
        price_foot = ""
        if has_price:
            price_foot = (
                f"区间内价格/优惠变动 {changed_days} 次；"
                "同一实付价段内的指标可直接比较，跨段比较需注意转化基准不同。"
                "实付价显示「未知」的日期，表示该日优惠状态未在价格记录中说明，不按无优惠处理。"
            )
        daily_section = (
            '<section class="section">\n'
            f"  <h2>{daily_heading}</h2>\n"
            f'  <p class="section-note">{daily_note}</p>\n'
            '  <div style="overflow:auto"><table><thead><tr><th>美国统计日</th>'
            f"{price_head}<th>曝光</th><th>点击</th>"
            "<th>CTR</th><th>CPC</th><th>广告单</th><th>自然单</th><th>CVR</th><th>花费</th><th>广告销售额</th><th>ACOS</th>"
            "</tr></thead><tbody>" + "".join(rows_html) + "</tbody></table></div>\n"
            f'<p class="foot">逐日花费之和等于区间合计；预算容量按每日启用活动预算累加。{price_foot}</p>\n'
            "</section>"
        )
    else:
        daily_section = ""

    method_note = (
        f"广告数据取自活动报表 `ad_campaign_report` 口径（{', '.join(ad_days) or '未标注日期'}），"
        "按活动 ID 去重后汇总；花费字段为 `spends`，比率按分子分母先汇总再计算。"
        "产品数据取自 `query_product_performance_asin_lists` 父 ASIN 汇总，"
        "自然订单 = 总订单 − 广告归因订单，TACOS = 广告花费 ÷ 产品总销售额。"
        "预算仅统计当前 `enabled` 活动，是配置上限而非承诺花费。"
    )

    if not gaps:
        gaps = ["无重大缺口。"]
    gap_html = "".join(f"<li>{rich(item)}</li>" for item in gaps)

    values = {
        "PRODUCT_CODE": args.product_code,
        "VERSION": getattr(args, "version_label", "V001"),
        "REPORT_TITLE": f"广告数据简报 · {args.date_label}",
        "MARKETPLACE_NAME": args.marketplace,
        "DATE_MODE": args.date_mode,
        "DATA_DATE": args.date_label,
        "GENERATED_AT": f"{datetime.now():%Y-%m-%d %H:%M:%S} ({args.timezone_label})",
        "AD_SOURCE_NOTE": (
            f"{args.source_label} ad_campaign_report · {args.scope_label}"
            if args.source_label else f"领星 ad_campaign_report · {args.scope_label}"
        ),
        "PRODUCT_SOURCE_NOTE": (
            (f"{args.source_label} query_product_performance_asin_lists · 父体 {args.parent_asin or '未提供'}"
             if args.source_label else
             f"领星 query_product_performance_asin_lists · 父体 {args.parent_asin or '未提供'}")
            if product["days"] else "未取得（自然单与 TACOS 置空）"
        ),
        "HEADLINE": rich(headline),
        "PRICE_SECTION": price_section,
        "PLACEMENT_SECTION": placement_section,
        "SEARCH_TERM_SECTION": search_section,
        "DAILY_SECTION": daily_section,
        "GAP_SECTION_TITLE": gap_heading,
        "METHOD_NOTE": rich(method_note),
        "GAP_ROWS": gap_html,
        **k,
        **o,
        **b,
    }

    html = args.template.read_text(encoding="utf-8")
    check_template(html, args.template)
    for key, value in values.items():
        html = html.replace("{{" + key + "}}", str(value))

    leftover = sorted({part.split("}}")[0] + "}}" for part in html.split("{{")[1:] if "}}" in part})
    if leftover:
        raise ValueError(f"模板占位符未全部替换：{leftover}")
    return html


# ---------------------------------------------------------------- 归档
DATA_SOURCE_DIRNAME = "数据源"

# (argparse 属性名, 归档文件名, 来源接口说明) —— 顺序即目录内编号顺序
DATA_SOURCE_FILES: tuple[tuple[str, str, str], ...] = (
    ("ad_json", "01_活动报表.json", "ad_campaign_report（领星，按 profile_ids + report_date 拉取）"),
    ("product_json", "02_产品报表.json", "query_product_performance_asin_lists（领星，产品级订单与销售额）"),
    ("placement_json", "03_位置报告.json", "get_sp_campaign_placement_report（领星，仅覆盖 SP，SB/SD 不返回）"),
    ("search_term_json", "04_搜索词报告.json", "ad_campaign_search_term_report（领星，group_type=query，需分页拉全）"),
    ("price_file", "05_价格变动记录.txt", "本地人工维护文件，非接口数据"),
)


def sha256_prefix(path: Path, size: int = 12) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()[:size]


def archive_data_sources(
    args,
    output_dir: Path,
    report_path: Path,
    ad_days: list[str],
    totals: dict,
) -> Path:
    """把本次出报告实际用到的原始数据整体复制到「数据源/<报告名>/」，保证可追溯复算。

    - 目录随报告走：报告在活动目录根部，数据源就在其下的「数据源/」子文件夹里。
    - 目录名＝报告文件名（不含扩展名），与报告一一对应，不覆盖旧批次。
    - 同时写 `00_数据源说明.md`，记录来源接口、原始路径、字节数、SHA256 前 12 位与口径要点，
      用于事后核对「报告结论是用哪批数据算出来的」。
    """
    src_dir = output_dir / DATA_SOURCE_DIRNAME / report_path.stem
    src_dir.mkdir(parents=True, exist_ok=True)

    rows: list[tuple[str, str, Path, Path, int]] = []
    for attr, filename, api in DATA_SOURCE_FILES:
        raw = getattr(args, attr, None)
        if not raw:
            continue
        src = Path(raw)
        if not src.is_file():
            continue
        dst = src_dir / filename
        shutil.copy2(src, dst)
        rows.append((filename, api, src, dst, dst.stat().st_size))

    fetched_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines = [
        f"# 数据源说明 · {report_path.name}",
        "",
        f"- 产品代码：`{args.product_code}`　站点：`{args.marketplace}`",
        f"- 统计区间（美国自然日）：`{ad_days[0] if ad_days else '—'}` ~ `{ad_days[-1] if ad_days else '—'}`"
        f"（{len(ad_days)} 天）",
        f"- 数据归档时间：{fetched_at}",
        f"- 活动范围：组合 `{args.portfolio_ids or '—'}`，活动名前缀 `{args.prefix or '—'}`",
        f"- 报告合计（用于对账）：花费 {totals.get('spends', 0):.2f}、订单 {int(totals.get('orders', 0))}、"
        f"销售额 {totals.get('sales', 0):.2f}",
        "",
        "## 一、本批数据文件",
        "",
        "| 文件 | 来源接口 | 原始路径 | 字节 | SHA256(前12) |",
        "|---|---|---|---|---|",
    ]
    for filename, api, src, dst, size in rows:
        lines.append(f"| `{filename}` | {api} | `{src.resolve()}` | {size} | `{sha256_prefix(dst)}` |")
    if not rows:
        lines.append("| — | 未提供任何输入文件 | — | — | — |")

    lines += [
        "",
        "## 二、追溯与复算规则",
        "",
        "1. 本目录是**该报告唯一的数据出处**。要复核结论或重跑同版本，只允许用本目录内的文件，",
        "   禁止用新拉的数据替换旧文件——否则同一统计区间会算出不同结果且无法解释。",
        "2. 复算命令（在本目录内执行，路径按 `scripts/build_ad_brief.py` 实际位置调整）：",
        "",
        "```bash",
        # 空值条件项必须整行剔除，不能留空串：list 里插一个空字符串会在 ```bash 块中
        # 形成「反斜杠续行 + 空行」，照抄执行时命令在空行处截断，后续参数变成独立命令报错。
        *[_c for _c in (
            f"python build_ad_brief.py --product-code {args.product_code} \\",
            "  --ad-json 01_活动报表.json --product-json 02_产品报表.json \\",
            "  --placement-json 03_位置报告.json --search-term-json 04_搜索词报告.json \\",
            "  --price-file 05_价格变动记录.txt \\",
            # 不再用 '—' 占位：空值占位会被当作真实参数照抄，--prefix — 会把全部活动过滤掉
            (f"  --portfolio-ids {args.portfolio_ids} \\" if args.portfolio_ids else ""),
            (f"  --prefix {args.prefix} \\" if args.prefix else ""),
            (f"  --launch-date {args.launch_date} \\" if args.launch_date else ""),
            # 日内快照的截止时刻必须进复算命令，否则照抄重跑会得到「像完整日」的报告
            (f"  --intraday-until {args.intraday_until} \\" if args.intraday_until else ""),
            (f"  --target-acos {args.target_acos} \\" if args.target_acos is not None else ""),
            (f"  --parent-asin {args.parent_asin} \\" if args.parent_asin else ""),
            "  --dry-run",
        ) if _c],
        "```",
        (f"\n> **注意**：本报告另有 **{len(args.extra_gap)} 条人工口径说明**（Vine 批次剔除、区间指标失真等，"
         "见报告「口径与数据缺口」末尾）。这些说明不写进上面的复算命令以免命令过长，"
         "复算时须原样用 `--extra-gap` 补回，否则缺口章节会缺这几条。\n") if args.extra_gap else "",
        "3. SHA256 只取前 12 位用于快速比对；若文件被手工改动，指纹会变化，视为不可追溯。",
        "4. 缺项须在报告「口径与数据缺口」章节如实写出，不得用其他来源补齐冒充同口径。",
        "5. **产品报表若经过人工剔除（如 Vine 送测批次），本目录内必须另存接口原值并注明扣减明细**；"
        "只留剔除后的文件会让复算无法还原接口原貌，视为追溯不完整。",
        "",
        "## 三、已知口径要点",
        "",
        "- 活动报表：已剔除接口汇总行（`campaign_id` 为空的合计行）后才做聚合。",
        "- 位置报告：**只覆盖 SP**；SB/SD 活动永远不在其中，位置合计不等于总量属正常口径差异。",
        "- 搜索词报告：同一搜索词可能在多行返回（不同投放对象各一行）需按词求和；"
        "字段完全相同的重复行已去重，否则订单与销售额会翻倍。",
        "- 搜索词 `ads_object=target`：接口合并了自动定位与商品定投，报告统一显示「综合」，不再细分为"
        "「商品投放」或「自动投放」。",
        "- 价格记录：实付价＝原价×(1−折扣)−优惠券；同日多条记录取当日最后一次变动（日末价）。",
        "",
    ]
    (src_dir / "00_数据源说明.md").write_text("\n".join(lines), encoding="utf-8")
    return src_dir


def archive_previous(output_dir: Path, product_code: str, keep: Path) -> list[Path]:
    archive = output_dir / naming.ARCHIVE_DIRNAME
    # 数据源与报告同步归档：报告进「历史文件/」，其数据源进「数据源/历史文件/」，
    # 保证根部只留最新一版报告与最新一批数据，且两者始终一一对应。
    data_root = output_dir / DATA_SOURCE_DIRNAME
    data_archive = data_root / naming.ARCHIVE_DIRNAME
    moved: list[Path] = []
    pattern_new = naming.new_pattern(product_code, 26, "html")
    pattern_old = naming.legacy_pattern(product_code, 26, "html")
    for path in output_dir.iterdir():
        if not path.is_file() or path == keep:
            continue
        if pattern_new.fullmatch(path.name) or pattern_old.fullmatch(path.name):
            archive.mkdir(exist_ok=True)
            target = archive / path.name
            shutil.move(str(path), str(target))
            moved.append(target)
            src_dir = data_root / path.stem
            if src_dir.is_dir():
                data_archive.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src_dir), str(data_archive / path.stem))
    return moved


def main() -> int:
    parser = argparse.ArgumentParser(description="生成 651 指令 26 广告数据简报")
    parser.add_argument("--product-code", required=True)
    parser.add_argument("--ad-json", required=True, type=Path)
    parser.add_argument("--product-json", type=Path)
    parser.add_argument("--report-date", help="单日 YYYY-MM-DD；目标统计日")
    parser.add_argument("--data-date", help="单日 JSON 内数据的实际美国日期，用于与 report-date 对账")
    parser.add_argument("--launch-date", help="推广起始日 YYYY-MM-DD；区间版日均/位置日均按「起始日→统计结束日」计算")
    parser.add_argument("--marketplace", default="US")
    parser.add_argument("--parent-asin", default="")
    parser.add_argument("--portfolio-ids", default="", help="逗号分隔，仅纳入这些组合")
    parser.add_argument("--prefix", default="", help="活动名前缀二次过滤")
    parser.add_argument("--target-acos", type=float)
    parser.add_argument("--price-file", type=Path, help="价格/优惠变动记录 txt，用于价格段归因")
    parser.add_argument("--fixed-cost", type=float, default=None,
                        help="每单固定成本（产品成本+头程+FBA配送费，不含佣金，美元）；传入后价格段渲染毛利与段净利")
    parser.add_argument("--commission", type=float, default=0.15,
                        help="平台佣金率，默认 0.15；仅配合 --fixed-cost 使用")
    parser.add_argument("--placement-json", type=Path, help="get_sp_campaign_placement_report 返回体或行数组")
    parser.add_argument(
        "--search-term-json", type=Path,
        help="ad_campaign_search_term_report 返回体/行数组/{\"summary\",\"rows\"}，用于出单搜索词章节",
    )
    parser.add_argument("--scope-label", default="全部组合")
    parser.add_argument(
        "--source-label", default="",
        help="数据源名称覆盖（如 SellerSpace）。留空时沿用「领星」文案；"
             "仅用于领星不可用、改用其他同口径取数通道时，保证报告页头不虚标来源。")
    parser.add_argument("--template", type=Path, default=DEFAULT_TEMPLATE)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--product-root", type=Path)
    parser.add_argument("--headline", default="")
    parser.add_argument(
        "--extra-gap", action="append", default=[], metavar="文本",
        help="追加到「口径与数据缺口」的自定义说明，可重复。"
             "用于登记无法从接口自动推断的剔除/例外（如 Vine 送测批次、口径人工修正），"
             "保证报告正文留痕而不是只在对话里口头说明。")
    parser.add_argument(
        "--intraday-until", default="", metavar="HH:MM",
        help="日内快照截止时刻（美东时钟，如 06:31）。默认统计日改为「美国当天」后，"
             "美国当日必然未结束，传本参数即启用日内模式：标题加【日内快照】前缀、"
             "缺口写入「数据仍在回传、量级不可与完整日对比」，文件名追加 _日内快照。"
             "仅单日口径生效，区间口径忽略。")
    parser.add_argument("--timezone-label", default="Asia/Shanghai")
    parser.add_argument("--dry-run", action="store_true", help="只渲染到临时目录，不归档")
    args = parser.parse_args()

    if not args.template.exists():
        print(f"模板不存在：{args.template}", file=sys.stderr)
        return 2

    portfolio_ids = {x.strip() for x in args.portfolio_ids.split(",") if x.strip()}
    raw_days = load_ad_days(args.ad_json)
    if list(raw_days) == [""]:
        if not args.report_date:
            print("广告 JSON 未带日期，必须提供 --report-date", file=sys.stderr)
            return 2
        data_date = (args.data_date or args.report_date).strip()
        raw_days = {data_date: raw_days[""]}
    ad_days = sorted(raw_days)
    args.launch_days = len(ad_days)
    if args.launch_date:
        _ld = datetime.strptime(args.launch_date, "%Y-%m-%d").date()
        _start = datetime.strptime(ad_days[0], "%Y-%m-%d").date()
        _end = datetime.strptime(ad_days[-1], "%Y-%m-%d").date()
        _eff_start = max(_ld, _start)
        args.launch_days = max((_end - _eff_start).days + 1, 1)
    if args.report_date and re.fullmatch(r"\d{4}-\d{2}-\d{2}", args.report_date.strip()):
        expected = {args.report_date.strip()}
        if set(ad_days) != expected:
            print(
                f"统计日与数据日不一致：report_date={sorted(expected)}，数据实际日期={ad_days}；"
                "不得用别日数据冒充目标日期，请先核对接口返回。",
                file=sys.stderr,
            )
            return 2
    args.date_label = f"{ad_days[0]} 至 {ad_days[-1]}" if len(ad_days) > 1 else ad_days[0]
    args.date_mode = "区间" if len(ad_days) > 1 else "单日"

    daily = {date: build_daily(rows, portfolio_ids, args.prefix or None) for date, rows in raw_days.items()}
    merged = merge_days(daily)
    products = load_product_days(args.product_json)
    product = product_rollup(products)

    gaps: list[str] = []
    if args.launch_date and args.launch_days < len(ad_days):
        gaps.append(
            f"窗口共 {len(ad_days)} 天，推广起始日 {args.launch_date}，实际投放 {args.launch_days} 天；"
            f"日均花费、位置日均与预算天数按 {args.launch_days} 天口径计算。"
            f"窗口早于开推日的 {len(ad_days) - args.launch_days} 天为「尚未开推」，不是零活动异常。"
        )
    if args.report_date and not args.data_date:
        gaps.append(
            "单日数据未单独提供 `--data-date`：数据日按 `--report-date` 记录，接口返回的统计日仍需另行核验。"
        )
    if merged["dropped_summary"]:
        gaps.append(f"已剔除接口返回的汇总行 {merged['dropped_summary']} 行（campaign_id 为空），避免重复计数。")
    if merged["dropped_other_portfolio"]:
        gaps.append(f"已排除不在本次组合白名单内的活动 {merged['dropped_other_portfolio']} 个。")
    if merged["dropped_other_prefix"]:
        gaps.append(f"已排除活动名前缀不匹配的活动 {merged['dropped_other_prefix']} 个。")
    if merged["campaigns"] == 0:
        gaps.append("本次范围内没有任何活动返回，广告指标全部为 0；请核对 profile、组合与日期。")
    if merged["budget_missing"]:
        gaps.append(f"有 {merged['budget_missing']} 个启用活动的预算字段为空，预算容量偏低。")
    _cap = merged["budget_capacity"]
    _use = merged["totals"]["spends"] / _cap * 100 if _cap > 0 else None
    if _use is not None and len(ad_days) > 1:
        gaps.append(
            f"**区间口径下不计算预算执行率**（KPI 卡显示「—」）：分母只能用「当前启用活动日预算合计 "
            f"{money(_cap)} × {len(ad_days)} 天」，而领星只返回查询当时的预算快照、不提供逐日历史预算，"
            f"区间内一旦调过预算，这个算法就会得出 {_use:.1f}% 这一类的失真值，既不是当日跑量效率、"
            "也不是区间真实容量执行率。请改用日均花费作为参照。"
        )
    elif _use is not None and _use > 100:
        gaps.append(
            f"预算执行率 {_use:.1f}% 超过 100%：报告日花费 {money(merged['totals']['spends'])} 高于**当前**启用活动的日预算合计 "
            f"{money(_cap)}。原因是报告日之后有活动被暂停或预算被下调，而当日花费按历史值计入。"
            "该比率只反映「当前配置 vs 当日花费」，不是当日真实跑量效率，判读时不要据此断定超预算投放。"
        )
    if not product["days"]:
        gaps.append("未提供产品表现数据：总订单、自然单、TACOS、笔单价显示为“—”，不得按 0 解读。")
    elif product["order_items"] <= 0:
        gaps.append("产品表现返回的总订单为 0，自然单与广告单占比不可计算。")
    if product["days"] and abs(product["ad_order_quantity"] - merged["totals"]["orders"]) >= 1:
        gaps.append(
            f"广告订单口径差异：活动报表 {count(merged['totals']['orders'])} 单、产品表现回传 "
            f"{count(product['ad_order_quantity'])} 单，差异可能来自 SB/SD 或跨日归因窗口。"
            f"本报告的自然单与广告单占比**按活动报表口径**计算（自然单 = 总单 − 活动报表广告单），"
            f"若改用产品表现口径，自然单会相差 {abs(merged['totals']['orders'] - product['ad_order_quantity']):.0f} 单；两值并列，不对平。"
        )
    if product["days"] and product["ad_spend"] <= 0 < merged["totals"]["spends"]:
        # 领星产品表现有时不回 `spend` 字段（回 0/null）。此时「产品表现 $0.00」不是真实花费，
        # 若照旧写成「花费口径差异」，会被误读成「产品侧没花钱」——只说明缺字段，不做对平。
        gaps.append(
            "产品表现未返回广告花费字段（`spend` 为空/0），**广告花费一律以活动报表 "
            f"{money(merged['totals']['spends'])} 为准**，两侧不对平；这不代表产品侧没有广告花费。"
        )
    elif product["days"] and abs(product["ad_spend"] - merged["totals"]["spends"]) >= 1:
        gaps.append(
            f"广告花费口径差异：活动报表 {money(merged['totals']['spends'])}、产品表现 {money(product['ad_spend'])}。"
        )

    # 价格段（按美国日把当天花费/订单归入当时有效实付价）
    price_records: list[dict] = []
    price_segments: list[dict] = []
    if args.price_file:
        if not args.price_file.exists():
            print(f"价格记录不存在：{args.price_file}", file=sys.stderr)
            return 2
        price_records = load_price_records(args.price_file)
        price_segments = build_price_segments(price_records, daily,
                                              fixed_cost=args.fixed_cost,
                                              commission=args.commission)
        if args.fixed_cost is None:
            gaps.append("未传 --fixed-cost，价格段不渲染单件毛利 / 毛利率 / 段净利；价格对比只有量价维度、没有盈利维度。")
        unknown_days = [d for d in ad_days if effective_payable(price_records, d)[0] is None]
        if unknown_days:
            gaps.append(
                f"价格记录中 {'、'.join(unknown_days)} 的优惠状态未说明，这些日期归入「未知」价格段，不参与价格对比。"
            )
        if len(ad_days) <= 1:
            gaps.append("单日口径下价格只有一个段，价格对比请改用区间报告；本日数据仅标注当日有效价。")
        missing_days = [d for d in ad_days if effective_payable(price_records, d)[1] is None]
        if missing_days:
            gaps.append(f"价格记录最早覆盖日为 {price_records[-1]['date']}，{len(missing_days)} 个更早日期无价格来源。")
    else:
        # 2026-11-02 补：此前未传价格文件时静默跳过整节，缺口里也不留痕，容易被误读成「本产品没有价格维度」
        gaps.append(
            "未提供价格变动记录（`--price-file`）：价格/优惠分段一节整体未生成，"
            "逐日趋势也缺「原价 / 优惠 / 实付价」三列；价格维度结论缺失，价格对比请补价格记录后重跑。"
        )

    # 非 SP 广告（SB/SD）：位置报告只覆盖 SP，需单独说明口径
    type_mix = ad_type_mix(raw_days, portfolio_ids, args.prefix or None)
    non_sp = {
        key: val for key, val in type_mix.items()
        if key != "sp" and (val["spends"] > 0 or val["orders"] > 0)
    }
    non_sp_note = ""
    if non_sp:
        detail = "；".join(
            f"{'、'.join(sorted(val['names'])) or '未命名活动'}（{key}）{money(val['spends'])}、"
            f"{count(val['orders'])} 单、{money(val['sales'])}"
            for key, val in sorted(non_sp.items())
        )
        non_sp_note = (
            "位置报告 `get_sp_campaign_placement_report` 只覆盖 SP，活动报表中另有 "
            f"{detail}，属非 SP 广告（SB/SD），不进入位置表，是口径差异而非数据缺失。"
        )

    # 位置表现
    placement_rows: list[dict] = []
    if args.placement_json:
        if not args.placement_json.exists():
            print(f"位置报告不存在：{args.placement_json}", file=sys.stderr)
            return 2
        placement_rows, placement_gaps = build_placement_rows(args.placement_json, portfolio_ids)
        gaps.extend(placement_gaps)
        if placement_rows:
            if non_sp_note:
                gaps.append(non_sp_note)
            place_spend = sum(r["totals"]["spends"] for r in placement_rows)
            if abs(place_spend - merged["totals"]["spends"]) >= 1:
                tail = "；差额与非 SP 广告口径差异一致。" if non_sp else ""
                gaps.append(
                    f"位置报告花费 {money(place_spend)} 与活动报表 {money(merged['totals']['spends'])} "
                    f"差 {money(merged['totals']['spends'] - place_spend)}，位置表按位置报告自身口径呈现，不对平{tail}"
                )
        else:
            gaps.append("位置报告已提供但过滤后无有效行，位置表缺省；不得用活动名标签推断位置。")

    # 搜索词
    search_terms: dict | None = None
    if args.search_term_json:
        if not args.search_term_json.exists():
            print(f"搜索词报表不存在：{args.search_term_json}", file=sys.stderr)
            return 2
        search_terms = load_search_terms(args.search_term_json)
        if not search_terms["rows"]:
            gaps.append("搜索词报表已提供但无有效行，出单词章节缺省；不得用关键词投放表反推搜索词。")
            search_terms = None
        else:
            st_rows = search_terms["rows"]
            st_deal = [r for r in st_rows if r["orders"] > 0]
            st_spend = sum(r["spends"] for r in st_rows)
            st_clicks = sum(r["clicks"] for r in st_rows)
            st_orders = sum(r["orders"] for r in st_rows)
            _t = merged["totals"]
            _same = (abs(st_spend - _t["spends"]) < 0.01
                     and st_clicks == _t["clicks"] and st_orders == _t["orders"])
            if _same:
                gaps.append(
                    f"搜索词报表 {len(st_rows)} 个唯一搜索词、{len(st_deal)} 个出单词，"
                    f"词级花费 {money(st_spend)} / 点击 {count(st_clicks)} / 订单 {count(st_orders)}，"
                    "与该期间活动报表**完全一致**，可作为本次取数的对账锚点"
                    "（说明 portfolio 过滤正确、分页无重复、词级未被其他产品混入）。"
                )
            else:
                gaps.append(
                    f"搜索词报表 {len(st_rows)} 个唯一搜索词、{len(st_deal)} 个出单词，"
                    f"词级花费 {money(st_spend)} / 点击 {count(st_clicks)} / 订单 {count(st_orders)}；"
                    f"与该期间活动报表（{money(_t['spends'])} / "
                    f"{count(_t['clicks'])} 点击 / {count(_t['orders'])} 单）存在差额。"
                    "**先查拉取参数再谈口径**：`ad_campaign_search_term_report` 若漏传 `portfolio_id`（数组形式），"
                    "会返回整店搜索词、混入其他产品，表现为词级花费明显高于活动报表；过滤正确时两者应完全一致。"
                    "确认数据干净后仍有差额，才归因于词级「曝光」只覆盖搜索位可归因曝光、SB/SD 不入该报表。"
                )

    # 人工口径例外（Vine 批次剔除、跨日归因修正等）：放在最后一组，保证不被脚本自动缺口淹没
    for note in args.extra_gap:
        if note and note.strip():
            gaps.append(note.strip())

    # 日内快照：默认统计日改为「美国当天」后，美东当天必然未结束（美东当日结束时北京已是次日 13:00），
    # 数据随美国当天推进持续回传，此时任何量级比较都会得出错误结论，必须写死在缺口里。
    intraday = bool(args.intraday_until) and len(ad_days) == 1
    if intraday:
        try:
            _hh, _mm = (args.intraday_until.split(":") + ["0"])[:2]
            _hours = int(_hh) + int(_mm) / 60.0
        except ValueError:
            print(f"--intraday-until 格式应为 HH:MM，收到：{args.intraday_until}", file=sys.stderr)
            return 2
        _remain = 24.0 - _hours
        gaps.append(
            f"**本报告为日内快照，不是完整日**：截止美东 {args.intraday_until}，"
            f"美国 {ad_days[0]} 当日仅过 {_hours:.1f} 小时、还差 {_remain:.1f} 小时结束。"
            "广告数据随当日推进滚动回传，花费/曝光/点击/订单只代表已过时段，"
            "**绝对量不得与完整日比较，也不得据此判 CPA、ACOS、预算执行率是否达标**；"
            "订单尤其如此——美国消费者下单高峰在下午至晚间（美东 12:00 之后），凌晨时段的订单数近乎不代表全天。"
        )
        if _hours < 12:
            gaps.append(
                f"当日已过 {_hours:.1f} 小时、尚不足半天：若要判读效果，请等美东当日结束"
                "（北京次日 13:00 之后）出完整日，或明确说「前一完整日」取美国前一天。"
            )

    # 取号提前到渲染之前：正文页头必须写出「指令 26 + 版本号」四要素，
    # 否则文件被转发/改名后无法自证身份（SKILL 四要素硬规则）。
    output_dir = args.output_dir
    if output_dir is None:
        if args.product_root is None:
            print("必须提供 --output-dir 或 --product-root", file=sys.stderr)
            return 2
        output_dir = args.product_root / REPORT_SUBDIR
    output_dir.mkdir(parents=True, exist_ok=True)
    version = naming.next_version([output_dir], args.product_code, 26, "html")
    args.version_label = f"V{version:03d}"

    try:
        html = render(args, merged, product, daily, ad_days, gaps,
                      price_records=price_records, price_segments=price_segments,
                      placement_rows=placement_rows, search_terms=search_terms,
                      products=products)
    except ValueError as exc:
        print(f"渲染失败：{exc}", file=sys.stderr)
        return 2

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    # 文件名必须同时含版本号与统计日期：统计日期=数据口径，末尾时间戳=生成时刻，两者不可混淆
    span = naming.stat_span(ad_days)
    content = f"广告数据简报_{args.marketplace}"
    # 日内快照必须在文件名上就能与完整日区分，否则同一天两份报告靠版本号猜
    if args.intraday_until and len(ad_days) == 1:
        content = f"{content}_日内快照"
    if span:
        content = f"{content}_统计日期{span}"
    name = naming.build_name(args.product_code, version, 26, content, stamp, "html")
    if args.dry_run:
        # dry-run 只渲染到临时目录：此前直接写正式目录，跑两次就吃掉两个 V 号，
        # 且正式目录里会留下「看起来像交付物」的测试报告（{Code} 首跑踩过）。
        target = Path(tempfile.mkdtemp(prefix=f"brief_dry_{args.product_code}_")) / name
    else:
        target = output_dir / name
    target.write_text(html, encoding="utf-8")

    moved = [] if args.dry_run else archive_previous(output_dir, args.product_code, target)
    data_dir = None
    if not args.dry_run:
        data_dir = archive_data_sources(args, output_dir, target, ad_days, merged["totals"])
    print(json.dumps({
        "file": str(target),
        "data_source": str(data_dir) if data_dir else None,
        "version": f"V{version:03d}",
        "days": ad_days,
        "campaigns": merged["campaigns"],
        "enabled": merged["enabled"],
        "spend": round(merged["totals"]["spends"], 2),
        "orders": int(merged["totals"]["orders"]),
        "sales": round(merged["totals"]["sales"], 2),
        "archived": [str(p) for p in moved],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
