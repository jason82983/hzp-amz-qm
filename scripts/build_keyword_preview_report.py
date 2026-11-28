#!/usr/bin/env python3
"""Build the local 6-5-1 early exact-promotion keyword preview report."""

import argparse
import csv
import html
import math
import re
import shutil
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from html.parser import HTMLParser

import naming


def number(value):
    value = (value or "").strip()
    if not value or value.upper() == "DATA_NOT_AVAILABLE":
        return None
    try:
        return float(value.replace(",", ""))
    except ValueError:
        return None


def display(value):
    parsed = number(str(value)) if not isinstance(value, (int, float)) else value
    if parsed is None:
        return "—"
    return f"{int(parsed):,}" if float(parsed).is_integer() else f"{parsed:,.4f}"


def text(row, *names):
    for name in names:
        value = (row.get(name) or "").strip()
        if value:
            return value
    return ""


def resolve_l1(row, by_term):
    level = text(row, "Intent层级", "IntentLevel").upper()
    if level == "L1":
        return text(row, "精准泛词")
    parent = text(row, "所属L1层")
    if parent:
        return parent
    parent = text(row, "父精准泛词", "ParentIntentName")
    visited = set()
    while parent and parent not in visited:
        visited.add(parent)
        parent_row = by_term.get(parent)
        if not parent_row:
            return parent
        if text(parent_row, "Intent层级", "IntentLevel").upper() == "L1":
            return text(parent_row, "精准泛词") or parent
        parent = text(parent_row, "父精准泛词", "ParentIntentName")
    return parent


def copy_script(text_value):
    return html.escape(text_value, quote=True)


class SearchReportParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.rows = []
        self.row = None
        self.cell = None
        self.term = ""
        self.in_term = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "tr" and "data-report-date" in attrs:
            self.row = {"date": attrs["data-report-date"], "cells": []}
        elif self.row is not None and tag == "td":
            self.cell = ""
            self.row["cells"].append("")
        elif self.row is not None and tag == "span" and "term" in attrs.get("class", "").split():
            self.in_term = True

    def handle_data(self, data):
        if self.row is None:
            return
        if self.cell is not None:
            self.cell += data
            self.row["cells"][-1] = self.cell
        if self.in_term:
            self.term = data.strip()

    def handle_endtag(self, tag):
        if tag == "span" and self.in_term:
            self.in_term = False
        elif tag == "td":
            self.cell = None
        elif tag == "tr" and self.row is not None:
            self.row["term"] = self.term
            self.rows.append(self.row)
            self.row = None
            self.term = ""


def parse_search_report(path):
    parser = SearchReportParser()
    parser.feed(path.read_text(encoding="utf-8"))
    grouped = defaultdict(lambda: {"term": "", "clicks": 0, "spend": 0.0, "orders": 0, "sales": 0.0, "rows": 0})
    dates = []
    for row in parser.rows:
        cells = row["cells"]
        if len(cells) < 11 or not row["term"]:
            continue
        key = " ".join(row["term"].lower().split())
        item = grouped[key]
        item["term"] = row["term"].strip()
        item["clicks"] += int(number(cells[6]) or 0)
        item["spend"] += number(cells[7].replace("$", "")) or 0
        item["orders"] += int(number(cells[9]) or 0)
        item["sales"] += number(cells[10].replace("$", "")) or 0
        item["rows"] += 1
        dates.append(row["date"])
    return parser.rows, list(grouped.values()), (min(dates), max(dates)) if dates else ("未知", "未知")


def render_empirical(candidates, by_keyword, source_name, row_count, date_range):
    body = []
    for rank, item in enumerate(candidates, 1):
        mapped = by_keyword.get(" ".join(item["term"].lower().split()))
        acos = item["spend"] / item["sales"] if item["sales"] > 0 else None
        body.append(
            "<tr>"
            f"<td>{rank}</td><td class='keyword'>{html.escape(item['term'])}</td>"
            f"<td>{html.escape(text(mapped or {}, '关键词中文') or '—')}</td>"
            f"<td>{html.escape(resolve_l1(mapped, {}) if mapped else '—')}</td>"
            f"<td>{item['clicks']}</td><td>{item['orders']}</td>"
            f"<td>${item['spend']:,.2f}</td><td>${item['sales']:,.2f}</td>"
            f"<td>{acos:.2%}</td><td>{item['rows']}</td></tr>"
        )
    if not body:
        body.append("<tr><td colspan='10'>没有满足 ≥5 点击且产生订单、并精确匹配 6-0-3 词库的实证候选。</td></tr>")
    return f"""
<h2>搜索词实绩候选（优先用于小预算精准验证）</h2>
<p class='sub'>来源：{html.escape(source_name)}；美国日期 {html.escape(date_range[0])} 至 {html.escape(date_range[1])}；报告明细 {row_count} 行。相同实际搜索词忽略大小写及多余空格合并，跨活动/匹配方式累加。</p>
<div class='table-wrap'><table><thead><tr><th>排序</th><th>实际搜索词</th><th>映射中文</th><th>所属L1</th><th>点击</th><th>订单</th><th>花费</th><th>销售额</th><th>汇总ACOS</th><th>来源行</th></tr></thead><tbody>{''.join(body)}</tbody></table></div>
<div class='note'><strong>实证筛选：</strong>至少5次点击且产生订单；按汇总 ACOS 升序、订单数降序、点击数降序。仅与 {Code} 产品本体及购买意图匹配的实际搜索词作为精准验证优先项。低样本、高ACOS或意图偏离词应降级/排除；历史表现不保证复现，历史 CPC 不作为基础 Bid。</div>"""


def render_section(title, subtitle, rows, color):
    keywords = "\n".join(row["keyword"] for row in rows)
    body = []
    for row in rows:
        body.append(
            "<tr>"
            f"<td>{row['rank']}</td>"
            f"<td class='keyword'>{html.escape(row['keyword'])}</td>"
            f"<td>{html.escape(row['keyword_cn'] or '—')}</td>"
            f"<td class='num'>{display(row['volume'])}</td>"
            f"<td class='num'>{display(row['competition'])}</td>"
            f"<td class='num'>{display(row['ratio'])}</td>"
            f"<td>{html.escape(row['l1'] or '—')}</td>"
            f"<td>{html.escape(row['intent'] or '—')} [{html.escape(row['intent_cn'] or '—')}]</td>"
            "</tr>"
        )
    return f"""
    <details class='tier {color}'>
      <summary class='tier-summary'><div class='tier-head'>
        <div><h2>{html.escape(title)}</h2><p>{html.escape(subtitle)}</p></div>
        <button class='copy' data-copy='{copy_script(keywords)}'>复制本级全部关键词</button>
      </div></summary>
      <div class='table-wrap'><table><thead><tr>
        <th>全局排名</th><th>关键词</th><th>中文</th><th>市场容量</th><th>竞争产品数</th>
        <th>供需比</th><th>所属L1</th><th>映射精准泛词</th>
      </tr></thead><tbody>{''.join(body)}</tbody></table></div>
    </details>"""


def render_missing(rows):
    if not rows:
        return ""
    body = []
    for row in rows:
        body.append(
            "<tr>"
            f"<td>{html.escape(row['keyword'])}</td>"
            f"<td>{html.escape(row['keyword_cn'] or '—')}</td>"
            f"<td class='num'>{display(row['volume'])}</td>"
            f"<td class='num'>{display(row['competition'])}</td>"
            f"<td class='num'>{display(row['ratio'])}</td>"
            f"<td>{html.escape(row['l1'] or '—')}</td>"
            "</tr>"
        )
    return f"""
    <details class='missing'><summary>数据缺失、未参与排序的关键词（{len(rows)}条）</summary>
    <div class='table-wrap'><table><thead><tr><th>关键词</th><th>中文</th><th>市场容量</th><th>竞争产品数</th><th>供需比</th><th>所属L1</th></tr></thead>
    <tbody>{''.join(body)}</tbody></table></div></details>"""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--product-code", required=True)
    parser.add_argument("--mapping", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--search-report", type=Path)
    parser.add_argument("--timestamp", default=datetime.now().strftime("%Y%m%d_%H%M%S"))
    args = parser.parse_args()

    args.output_dir.mkdir(parents=True, exist_ok=True)
    history = args.output_dir / "历史文件"
    history.mkdir(exist_ok=True)
    new_pat = naming.new_pattern(args.product_code, 3, "html")
    old_pat = naming.legacy_pattern(args.product_code, 3, "html")
    old_files = [p for p in args.output_dir.glob("*推荐前期精准推广预判词*.html")
                 if p.is_file() and (new_pat.fullmatch(p.name) or old_pat.fullmatch(p.name)
                                     or (args.product_code.lower() in p.name.lower() and "推荐前期精准推广预判词" in p.name))]
    for path in old_files:
        target = history / path.name
        if target.exists():
            raise FileExistsError(f"历史文件已存在，停止以避免覆盖：{target}")
        shutil.move(str(path), str(target))

    sequence = naming.next_version([args.output_dir], args.product_code, 3, "html")
    filename = naming.build_name(args.product_code, sequence, 3, "推荐前期精准推广预判词", args.timestamp, "html")
    output = args.output_dir / filename

    with args.mapping.open("r", encoding="utf-8-sig", newline="") as stream:
        source = list(csv.DictReader(stream))
    by_term = {text(row, "精准泛词"): row for row in source if text(row, "精准泛词")}
    by_keyword = {" ".join(text(row, "关键词英文", "词", "Keyword").lower().split()): row for row in source if text(row, "关键词英文", "词", "Keyword")}
    report_rows, search_terms, date_range = parse_search_report(args.search_report) if args.search_report else ([], [], ("未提供", "未提供"))
    empirical = [item for item in search_terms if item["clicks"] >= 5 and item["orders"] > 0]
    empirical.sort(key=lambda item: (item["spend"] / item["sales"] if item["sales"] else float("inf"), -item["orders"], -item["clicks"]))
    if args.search_report:
        empirical = [item for item in empirical if " ".join(item["term"].lower().split()) in by_keyword]
    volume_rows = [row for row in source if (number(text(row, "市场容量")) or -1) >= 1000]
    missing_source = [row for row in volume_rows if number(text(row, "供需比")) is None or number(text(row, "竞争产品数")) is None]
    ranked_source = [row for row in volume_rows if row not in missing_source]
    ranked_source.sort(key=lambda row: (-number(text(row, "供需比")), -number(text(row, "市场容量")), number(text(row, "竞争产品数"))))

    ranked = []
    for rank, row in enumerate(ranked_source, start=1):
        ranked.append({
            "rank": rank,
            "keyword": text(row, "关键词英文", "词", "Keyword"),
            "keyword_cn": text(row, "关键词中文", "中文"),
            "volume": text(row, "市场容量"),
            "competition": text(row, "竞争产品数"),
            "ratio": text(row, "供需比"),
            "l1": resolve_l1(row, by_term),
            "intent": text(row, "精准泛词"),
            "intent_cn": text(row, "精准泛词中文"),
        })
    first_cut = math.ceil(len(ranked) * 0.25)
    second_cut = math.ceil(len(ranked) * 0.50)
    sections = [
        ("优先预判", f"候选池全局排名 1–{first_cut}，前25%相对优先", ranked[:first_cut], "priority"),
        ("次优先", f"候选池全局排名 {first_cut + 1}–{second_cut}，25%–50%相对次优先", ranked[first_cut:second_cut], "secondary"),
        ("观察候选", f"候选池全局排名 {second_cut + 1}–{len(ranked)}，50%之后观察", ranked[second_cut:], "observe"),
    ]
    missing = []
    for row in missing_source:
        missing.append({
            "keyword": text(row, "关键词英文", "词", "Keyword"),
            "keyword_cn": text(row, "关键词中文", "中文"),
            "volume": text(row, "市场容量"),
            "competition": text(row, "竞争产品数"),
            "ratio": text(row, "供需比"),
            "l1": resolve_l1(row, by_term),
        })

    sections_html = "".join(render_section(*section) for section in sections)
    title = f"{args.product_code} 推荐前期精准推广预判词 · {args.timestamp}"
    document = f"""<!doctype html>
<html lang='zh-CN'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>
<title>{html.escape(title)}</title><style>
:root{{--ink:#182230;--muted:#66758a;--line:#dce4ee;--bg:#f4f7fb;--blue:#2463eb}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 "Segoe UI","Microsoft YaHei",Arial,sans-serif}}
main{{max-width:1440px;margin:30px auto;padding:0 20px 48px}}h1{{font-size:30px;margin:0 0 4px}}.sub{{color:var(--muted);margin:0 0 18px}}
.facts{{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:18px 0}}.fact{{background:#fff;border:1px solid var(--line);border-radius:10px;padding:12px 14px}}.fact strong{{display:block;font-size:22px}}.fact span{{color:var(--muted);font-size:13px}}
.tier,.missing{{background:#fff;border:1px solid var(--line);border-radius:12px;margin:14px 0;overflow:hidden}}.tier-summary{{list-style:none;cursor:pointer}}.tier-summary::-webkit-details-marker{{display:none}}.tier-summary:before{{content:"＋";position:absolute;margin:17px 0 0 18px;color:var(--blue);font-size:20px}}.tier[open] .tier-summary:before{{content:"−"}}.tier-head{{display:flex;align-items:center;gap:14px;padding:16px 18px 16px 48px;border-left:5px solid var(--blue)}}.tier-head>div{{flex:1}}h2{{margin:0;font-size:21px}}.tier-head p{{margin:3px 0 0;color:var(--muted)}}.priority .tier-head{{border-color:#16804a}}.secondary .tier-head{{border-color:#c0841a}}.observe .tier-head{{border-color:#66758a}}
.controls{{display:flex;gap:8px;margin:12px 0}}.control{{border:1px solid var(--line);border-radius:8px;background:#fff;color:#33485f;padding:8px 12px;cursor:pointer}}.control:hover{{background:#f0f4fa}}
.copy{{border:0;border-radius:8px;background:#eaf0ff;color:#174fc2;padding:9px 13px;cursor:pointer;white-space:nowrap}}.copy:hover{{background:#dce7ff}}
.table-wrap{{overflow:auto}}table{{width:100%;border-collapse:collapse;min-width:980px}}th,td{{padding:8px 12px;text-align:left;border-top:1px solid #edf1f6;vertical-align:top}}th{{background:#f8faff;color:#53647a;font-size:13px;position:sticky;top:0}}td.keyword{{font-weight:650}}.num{{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}}.missing summary{{cursor:pointer;padding:14px 18px;font-weight:650}}.missing .table-wrap{{padding:0 0 8px}}
.note{{background:#fff;border:1px dashed #bdc9d8;border-radius:10px;padding:13px 16px;color:#4e6078;margin:16px 0}}@media(max-width:760px){{main{{margin:18px auto;padding:0 12px 30px}}h1{{font-size:24px}}.facts{{grid-template-columns:repeat(2,1fr)}}.tier-head{{align-items:flex-start;flex-direction:column}}.copy{{width:100%}}}}
</style></head><body><main>
<h1>{html.escape(title)}</h1><p class='sub'>来源：{html.escape(args.mapping.name)}；{html.escape(args.search_report.name if args.search_report else '未指定搜索词报告')}。</p>
<div class='facts'><div class='fact'><strong>{len(source):,}</strong><span>映射关键词总数</span></div><div class='fact'><strong>{len(search_terms):,}</strong><span>搜索词唯一词数</span></div><div class='fact'><strong>{len(empirical):,}</strong><span>精确映射实证候选</span></div><div class='fact'><strong>{len(volume_rows):,}</strong><span>市场容量 ≥1,000</span></div></div>
{render_empirical(empirical, by_keyword, args.search_report.name if args.search_report else '未提供', len(report_rows), date_range) if args.search_report else '<div class="note">未提供搜索词实绩；本报告仅含市场容量预筛。</div>'}
<div class='note'><strong>判断口径：</strong>供需比为相对竞争轻重信号，按供需比降序、市场容量降序、竞争产品数升序排列。前25%为优先预判，25%–50%为次优先，其余为观察候选；相对层级不代表转化率、CPC或实际投放难度保证。该报告是词池预判，不是广告创建授权。</div>
<div class='controls'><button class='control' data-action='expand'>全部展开</button><button class='control' data-action='collapse'>全部收起</button></div>
{sections_html}{render_missing(missing)}
<script>document.querySelectorAll('.control').forEach(button=>button.addEventListener('click',()=>{{document.querySelectorAll('.tier').forEach(section=>section.open=button.dataset.action==='expand')}}));document.querySelectorAll('.copy').forEach(button=>button.addEventListener('click',async event=>{{event.preventDefault();event.stopPropagation();const text=button.dataset.copy;try{{await navigator.clipboard.writeText(text);button.textContent='已复制 '+text.split('\\n').length+' 个关键词'}}catch(e){{button.textContent='复制失败，请手动选择'}}setTimeout(()=>button.textContent='复制本级全部关键词',2500)}}));</script>
</main></body></html>"""
    output.write_text(document, encoding="utf-8")
    print(f"created: {output}")
    print(f"sequence={sequence:03d}; mapping_rows={len(source)}; search_detail_rows={len(report_rows)}; unique_search_terms={len(search_terms)}; empirical_exact_candidates={len(empirical)}; volume_ge_1000={len(volume_rows)}; ranked={len(ranked)}; missing_excluded={len(missing)}")
    print(f"tiers={first_cut},{second_cut - first_cut},{len(ranked) - second_cut}")


if __name__ == "__main__":
    main()
