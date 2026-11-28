#!/usr/bin/env python3
"""Build local A/B/C/D ad-content files from a product's 6-0-3 CSV exports."""

import argparse
import csv
from datetime import datetime
import html
import json
import math
import os
import re
import shutil
import tempfile
from pathlib import Path
from html.parser import HTMLParser

import naming


def read_csv(path):
    with path.open("r", encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def number(value):
    value = (value or "").strip()
    if not value or value.upper() in {"DATA_NOT_AVAILABLE", "N/A", "NA", "-"}:
        return None
    return float(value)


def volume_tier(value):
    if value is None:
        return "缺失"
    if value >= 10000:
        return f"{int(value // 10000)}w"
    if value >= 1000:
        return f"{int(value // 1000)}k"
    if value >= 100:
        return f"{int(value // 100)}b"
    return str(int(value))


def write_if_safe(path, content, overwrite=False):
    encoded = content.encode("utf-8-sig")
    existed = path.exists()
    if existed:
        if path.read_bytes() == encoded:
            return "unchanged"
        if not overwrite:
            raise FileExistsError(f"已有文件内容与本次生成不同，未覆盖：{path}")
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.stem}-", suffix=path.suffix, dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
        os.replace(temp_name, path)
    except Exception:
        if os.path.exists(temp_name):
            os.remove(temp_name)
        raise
    return "overwritten" if existed else "created"


def versioned_output_identity(data_dir, product_code, instruction, exts="txt|html"):
    """版本号按「产品代码+指令+交付类型」递增；同时扫活动目录根部与 历史文件/，兼容旧命名。"""
    version = naming.next_version([data_dir], product_code, instruction, exts)
    return (version, datetime.now().strftime("%Y%m%d_%H%M%S"))


def instruction_output_identity(data_dir, product_code, instruction):
    return versioned_output_identity(data_dir, product_code, instruction, "html")


def archive_previous_outputs(data_dir, product_code, layers):
    selected = set(layers)
    legacy_pattern = re.compile(rf"^{re.escape(product_code)}_([ABCD])层_广告活动内容\.(?:txt|html)$")
    versioned_pattern = re.compile(
        rf"^(?:6-5-1_{re.escape(product_code)}_(?:2_)?\d{{3,}}|{re.escape(product_code)}_V\d{{3,}}_2)"
        rf"_([ABCD])层_广告活动内容_\d{{8}}_\d{{6}}\.(?:txt|html)$"
    )
    previous = []
    for path in data_dir.iterdir():
        if not path.is_file():
            continue
        match = legacy_pattern.fullmatch(path.name) or versioned_pattern.fullmatch(path.name)
        if match and match.group(1) in selected:
            previous.append(path)
    if not previous:
        return None
    archive_dir = data_dir / "历史文件"
    collisions = [archive_dir / path.name for path in previous if (archive_dir / path.name).exists()]
    if collisions:
        raise FileExistsError("归档目标已存在，未移动旧文件：" + ", ".join(map(str, collisions)))
    archive_dir.mkdir(exist_ok=True)
    for path in previous:
        shutil.move(str(path), str(archive_dir / path.name))
    return archive_dir


def archive_previous_prediction_reports(data_dir, product_code):
    prefix = f"6-5-1_{product_code}_"
    pattern = re.compile(
        rf"^(?:{re.escape(prefix)}(?:\d{{3,}}_|3_\d{{3,}}_)|{re.escape(product_code)}_V\d{{3,}}_3_)"
        rf"推荐前期精准推广预判词_\d{{8}}_\d{{6}}\.html$"
    )
    previous = [path for path in data_dir.iterdir() if path.is_file() and pattern.fullmatch(path.name)]
    if not previous:
        return None
    archive_dir = data_dir / "历史文件"
    collisions = [archive_dir / path.name for path in previous if (archive_dir / path.name).exists()]
    if collisions:
        raise FileExistsError("预判报告归档目标已存在，未移动旧文件：" + ", ".join(map(str, collisions)))
    archive_dir.mkdir(exist_ok=True)
    for path in previous:
        shutil.move(str(path), str(archive_dir / path.name))
    return archive_dir


def migrate_existing_outputs(source_dir, output_dir, product_code):
    legacy_pattern = re.compile(rf"^{re.escape(product_code)}_[AC]层_广告活动内容\.(?:txt|html)$")
    versioned_pattern = re.compile(
        rf"^(?:6-5-1_{re.escape(product_code)}_\d{{3,}}_.+|{re.escape(product_code)}_V\d{{3,}}_\d{{1,3}}_.+)"
        rf"_\d{{8}}_\d{{6}}\.(?:txt|html)$"
    )
    sources = []
    for folder in (source_dir, source_dir / "历史文件"):
        if not folder.exists():
            continue
        for path in folder.iterdir():
            if path.is_file() and (legacy_pattern.fullmatch(path.name) or versioned_pattern.fullmatch(path.name)):
                target_folder = output_dir / "历史文件" if folder.name == "历史文件" else output_dir
                sources.append((path, target_folder / path.name))
    collisions = [target for _, target in sources if target.exists()]
    if collisions:
        raise FileExistsError("已有同名 6-5-1 输出文件，未迁移任何文件：" + ", ".join(map(str, collisions)))
    for source, target in sources:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(target))
    return sources


def read_search_term_report(path):
    class ReportParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.rows, self.row, self.cell = [], None, None
            self.in_tbody = False
            self.in_term = False
            self.term_text = []

        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == "tbody":
                self.in_tbody = True
            elif self.in_tbody and tag == "tr":
                self.row = []
            elif self.in_tbody and tag == "td":
                self.cell, self.in_term = [], False
                self.term_text = []
            elif self.cell is not None and tag == "div" and "term" in attrs.get("class", "").split():
                self.in_term = True

        def handle_endtag(self, tag):
            if tag == "div" and self.in_term:
                self.in_term = False
            elif tag == "td" and self.cell is not None:
                self.row.append((" ".join("".join(self.cell).split()), "".join(self.term_text).strip()))
                self.cell = None
            elif tag == "tr" and self.row is not None:
                self.rows.append(self.row)
                self.row = None
            elif tag == "tbody":
                self.in_tbody = False

        def handle_data(self, data):
            if self.cell is not None:
                self.cell.append(data)
                if self.in_term:
                    self.term_text.append(data)

    parser = ReportParser()
    parser.feed(path.read_text(encoding="utf-8"))

    def numeric(cell):
        match = re.search(r"[-\d,.]+", cell.replace("$", ""))
        return float(match.group().replace(",", "")) if match else 0.0

    grouped = {}
    for cells in parser.rows:
        if len(cells) < 15 or not cells[0][1]:
            continue
        term = cells[0][1].casefold()
        row = grouped.setdefault(term, {"term": cells[0][1], "clicks": 0, "cost": 0.0, "orders": 0,
                                         "sales": 0.0, "impressions": 0, "search_volume": cells[4][0], "sources": set()})
        row["clicks"] += numeric(cells[6][0])
        row["cost"] += numeric(cells[7][0])
        row["orders"] += numeric(cells[9][0])
        row["sales"] += numeric(cells[10][0])
        row["impressions"] += numeric(cells[5][0])
        source = cells[3][0]
        match = re.search(r"(exact|phrase|broad)", source, re.IGNORECASE)
        row["sources"].add(match.group(1).lower() if match else ("自动投放" if "自动投放" in source else "其他"))
    recommendations = [row for row in grouped.values() if row["orders"] > 0 and row["clicks"] >= 5]
    recommendations.sort(key=lambda row: (row["cost"] / row["sales"] if row["sales"] else 999, -row["orders"], -row["clicks"]))
    return recommendations, len(parser.rows)


def recommended_keywords_from_report(path):
    source = path.read_text(encoding="utf-8-sig")
    match = re.search(r"<h2>搜索词报告：前期实证候选</h2>.*?<tbody>\s*<tr>\s*<td>(.*?)</td>", source, re.DOTALL)
    if not match:
        raise ValueError(f"预判报告中没有可识别的首选搜索词：{path}")
    keyword = html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
    if not keyword:
        raise ValueError(f"预判报告首选词为空：{path}")
    return {keyword.casefold(): keyword}


def resolve_prelaunch_selection(mapping, summary, keywords):
    if not keywords:
        return set(), set()
    roots = {
        (row.get("第1层精准泛词") or row.get("精准泛词") or "").strip()
        for row in summary
        if (row.get("IntentLevel") or row.get("层级") or "").strip().upper() == "L1"
    }
    by_term = {(row.get("精准泛词") or "").strip(): row for row in summary if (row.get("精准泛词") or "").strip()}
    root_by_term = {}
    for term, row in by_term.items():
        level = (row.get("IntentLevel") or row.get("层级") or "").strip().upper()
        parent = (row.get("ParentIntentName") or row.get("父精准泛词") or "").strip()
        seen = set()
        while term not in roots and parent and parent not in roots and parent not in seen:
            seen.add(parent)
            parent_row = by_term.get(parent)
            parent = ((parent_row.get("ParentIntentName") or parent_row.get("父精准泛词") or "").strip()
                      if parent_row else "")
        root_by_term[term] = term if level == "L1" and term in roots else (parent if parent in roots else "")
    matched, enabled_roots = set(), set()
    for row in mapping:
        keyword = (row.get("关键词英文") or row.get("词") or row.get("Keyword") or "").strip()
        folded = keyword.casefold()
        if folded not in keywords:
            continue
        assigned = (row.get("精准泛词") or "").strip()
        root = root_by_term.get(assigned)
        if not root:
            raise ValueError(f"预判词无法映射到唯一 L1 意图市场：{keyword}")
        matched.add(folded)
        enabled_roots.add(root)
    missing = set(keywords) - matched
    if missing:
        raise ValueError("预判词未出现在 6-0-3 关键词映射中，未启用任何关键词：" + ", ".join(sorted(missing)))
    return matched, enabled_roots


def search_term_table(rows):
    if not rows:
        return '<section class="rule">指定搜索词报告中未找到同时满足至少5次点击和至少1单的搜索词。</section>'
    body = "".join(
        '<tr><td>{}</td><td>{}</td><td>{:,.0f}</td><td>{:,.0f}</td><td>${:,.2f}</td><td>${:,.2f}</td><td>{:.1f}%</td><td>{}</td></tr>'.format(
            html.escape(row["term"]), html.escape(row["search_volume"] or "—"), row["clicks"], row["orders"], row["cost"], row["sales"],
            row["cost"] / row["sales"] * 100 if row["sales"] else 0,
            html.escape("、".join(sorted(row["sources"])))
        ) for row in rows[:15]
    )
    return ('<h2>搜索词报告：前期实证候选</h2><div class="table-wrap"><table><thead><tr>'
            '<th>真实搜索词（建议精准验证）</th><th>匹配搜索量</th><th>点击</th><th>订单</th>'
            '<th>花费</th><th>销售额</th><th>汇总 ACOS</th><th>历史来源匹配</th>'
            f'</tr></thead><tbody>{body}</tbody></table></div>')


def exact_prediction_document(product_code, source_name, rows, missing_score_count, search_terms=None,
                              search_report_name=None, search_row_count=0):
    count = len(rows)
    priority_count = (count + 3) // 4
    second_tier_end = (count + 1) // 2
    tiers = [
        ("priority", "优先预判", 1, priority_count),
        ("secondary", "次优先", priority_count + 1, second_tier_end),
        ("watch", "观察候选", second_tier_end + 1, count),
    ]
    sections = []
    for index, row in enumerate(rows, start=1):
        tier_key = "priority" if index <= priority_count else ("secondary" if index <= second_tier_end else "watch")
        row["_rank"] = index
        row["_tier"] = tier_key
    for tier_key, tier_name, first_rank, last_rank in tiers:
        tier_rows = [row for row in rows if row["_tier"] == tier_key]
        if not tier_rows:
            continue
        body_rows = []
        for row in tier_rows:
            body_rows.append(
                '<tr><td>{}</td><td data-copy-keyword="{}"><strong>{}</strong></td>'
                '<td>{}</td><td class="num">{}</td><td class="num">{}</td><td class="num">{:.4f}</td>'
                '<td>{}</td><td>{}</td></tr>'.format(
                    row["_rank"], html.escape(row["keyword"], quote=True), html.escape(row["keyword"]),
                    html.escape(row["translation"] or "—"), f"{row['volume']:,.0f}",
                    f"{row['competition']:,.0f}", row["ratio"], html.escape(row["l1"] or "—"), html.escape(row["intent"] or "—"),
                )
            )
        sections.append(
            '<details class="tier-section tier-section-{}" data-tier="{}">'
            '<summary class="tier-heading"><div><h2>{}</h2><span>{} 个词 · 总排序 {}–{}</span></div>'
            '<span class="toggle-hint">点击展开</span></summary>'
            '<div class="tier-tools"><button class="copy-tier" type="button">复制本级全部关键词</button>'
            '<span class="copy-status" aria-live="polite"></span></div>'
            '<div class="table-wrap"><table><thead><tr><th>总排序</th><th>精准关键词</th><th>中文</th>'
            '<th>搜索量</th><th>竞争产品数</th><th>供需比</th><th>所属L1</th><th>精准泛词</th></tr></thead>'
            '<tbody>{}</tbody></table></div></details>'.format(
                tier_key, tier_key, tier_name, len(tier_rows), first_rank, last_rank, "".join(body_rows)
            )
        )
    primary = search_terms[0] if search_terms else None
    primary_text = (
        f'首选前期精准验证词为“{html.escape(primary["term"])}”：{primary["clicks"]:.0f}次点击、'
        f'{primary["orders"]:.0f}单、花费${primary["cost"]:.2f}、销售${primary["sales"]:.2f}，'
        f'汇总 ACOS {primary["cost"] / primary["sales"] * 100:.1f}%。' if primary and primary["sales"] else
        '指定报告未提供足够的搜索词转化证据；应先按6-0-3市场相关性小预算验证。'
    )
    return f'''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(product_code)} 前期精准推广预判词</title><style>
:root{{--ink:#182230;--muted:#68788e;--line:#dce4ee;--blue:#2463eb;--bg:#f4f7fb}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 "Segoe UI","Microsoft YaHei",Arial,sans-serif}}
main{{max-width:1320px;margin:28px auto;padding:0 20px 48px}}h1{{font-size:28px;margin:0 0 8px}}.sub{{color:var(--muted);margin:0 0 18px}}
.rule{{background:#fff;border:1px solid var(--line);border-radius:10px;padding:14px 18px;margin:16px 0 20px}}.rule b{{color:var(--blue)}}
.tier-section{{background:#fff;border:1px solid var(--line);border-radius:12px;margin:18px 0;overflow:hidden}}.tier-heading{{display:flex;align-items:center;gap:14px;padding:14px 18px;background:#fff;cursor:pointer;list-style:none}}.tier-heading::-webkit-details-marker{{display:none}}.tier-heading:before{{content:"＋";color:var(--blue);width:20px}}.tier-section[open] .tier-heading:before{{content:"−"}}.tier-heading div{{flex:1}}.tier-heading h2{{display:inline-block;margin:0 10px 0 0;font-size:19px}}.tier-heading span{{font-size:13px;color:var(--muted)}}.tier-section-priority{{border-left:5px solid #2463eb}}.tier-section-secondary{{border-left:5px solid #16804a}}.tier-section-watch{{border-left:5px solid #8994a3}}.tier-tools{{padding:10px 18px;display:flex;align-items:center;gap:12px;background:#fff}}
.copy-tier{{border:0;border-radius:8px;background:#eaf0ff;color:#174fc2;font-size:14px;padding:9px 13px;cursor:pointer;white-space:nowrap}}.copy-tier:hover{{background:#dce7ff}}.copy-status{{font-size:13px;color:#16804a;min-width:90px}}.toggle-all{{border:0;border-radius:8px;background:#eaf0ff;color:#174fc2;font-size:14px;padding:9px 13px;cursor:pointer;margin:0 8px 12px 0}}
.table-wrap{{overflow:auto;background:#fff;border:1px solid var(--line);border-radius:10px}}table{{width:100%;border-collapse:collapse;min-width:980px}}th,td{{padding:10px 12px;border-bottom:1px solid #edf1f6;text-align:left;vertical-align:top}}th{{position:sticky;top:0;background:#f8faff;color:#53647a;font-size:13px;white-space:nowrap}}td.num{{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}}td strong{{color:var(--blue)}}.note{{font-size:13px;color:var(--muted);margin-top:14px}}
@media(max-width:700px){{main{{margin:18px auto;padding:0 10px 28px}}h1{{font-size:22px}}.tier-heading{{flex-wrap:wrap;padding:12px}}.tier-heading div{{flex-basis:100%}}.copy-tier,.toggle-all{{font-size:12px}}}}
</style></head><body><main><h1>{html.escape(product_code)}｜前期精准推广预判词</h1>
<p class="sub">来源：{html.escape(source_name)} · 精准词映射记录 {count} 条 · 搜索量门槛：≥1,000 · 指令前缀：3</p>
<section class="rule"><b>前期判断</b>：先看近14天搜索词报告中有至少5次点击且产生订单的真实搜索词，按汇总 ACOS 从低到高排序；它是已投放账户的历史转化线索，不等于新建精确词的保证。{primary_text}候选词须结合产品相关性与 6-0-3 市场映射，不能仅凭低样本订单纳入。{f'搜索词来源：{html.escape(search_report_name or "")}；共解析 {search_row_count} 行。' if search_terms is not None else ''}</section>
{search_term_table(search_terms or []) if search_terms is not None else ''}
<section class="rule"><b>市场补充候选口径</b>：筛选市场搜索量≥1,000的映射词，再按源表“供需比”从高到低排序（高供需比作为相对竞争较轻的信号）；同分时依次优先搜索量高、竞争产品数低。按排序分区：前 25% 为“优先预判”，接下来 25% 为“次优先”，其余为“观察候选”。每个分区均可单独复制关键词，复制内容只有英文关键词且每词一行。缺少供需比或竞争产品数的 {missing_score_count} 条记录不纳入排序。</section>
<button class="toggle-all" type="button" data-open="true">全部展开</button><button class="toggle-all" type="button" data-open="false">全部收起</button>
{''.join(sections)}
<p class="note">搜索词数据日期以来源报告为准；多活动中相同用户搜索词已合并，ACOS 按总花费÷总销售额计算。建议先将首选词作为唯一精准测试词；基础 Bid 待产品目标或本轮实时核验确认，不因历史搜索词 CPC 直接提高基础 Bid。关键词默认仍暂停，需要时由你手动开启。后续再依据曝光、点击、订单、ACOS和搜索词相关性逐词决定是否继续。市场补充区是基于 6-0-3 供需指标的相对预筛，不构成转化或CPC保证。只生成本地预判HTML，无任何广告账户写入。</p>
</main><script>
document.querySelectorAll('.copy-tier').forEach(button=>button.addEventListener('click',async()=>{{
 const section=button.closest('.tier-section');
 const text=[...section.querySelectorAll('[data-copy-keyword]')].map(cell=>cell.dataset.copyKeyword).join('\\n');
 const status=section.querySelector('.copy-status');
 try{{
  if(navigator.clipboard&&window.isSecureContext)await navigator.clipboard.writeText(text);
  else{{const area=document.createElement('textarea');area.value=text;area.style.position='fixed';area.style.opacity='0';document.body.appendChild(area);area.select();const ok=document.execCommand('copy');area.remove();if(!ok)throw new Error('copy failed')}}
  status.textContent=`已复制 ${{text.split('\\n').length}} 个关键词`;
 }}catch(error){{status.textContent='复制失败，请手动选择关键词'}}
 setTimeout(()=>{{status.textContent=''}},3000)
}}));
document.querySelectorAll('.toggle-all').forEach(button=>button.addEventListener('click',()=>{{
 document.querySelectorAll('.tier-section').forEach(section=>section.open=button.dataset.open==='true');
}}));
</script></body></html>'''


def find_pair(data_dir):
    mapping_pattern = re.compile(r"^6-0-3_(.+)_关键词Intent映射_(.+)\.csv$")
    summary_pattern = re.compile(r"^6-0-3_(.+)_精准泛词汇总_(.+)\.csv$")
    mappings, summaries = {}, {}
    for path in data_dir.glob("6-0-3_*_关键词Intent映射_*.csv"):
        match = mapping_pattern.fullmatch(path.name)
        if match:
            mappings[(match.group(1), match.group(2))] = path
    for path in data_dir.glob("6-0-3_*_精准泛词汇总_*.csv"):
        match = summary_pattern.fullmatch(path.name)
        if match:
            summaries[(match.group(1), match.group(2))] = path
    common = sorted(set(mappings) & set(summaries))
    if not common:
        raise FileNotFoundError("找不到日期/批次匹配的 6-0-3 Intent映射与精准泛词汇总 CSV")
    key = max(common, key=lambda pair: (pair[1], pair[0]))
    return mappings[key], summaries[key]


def load_layers(path, l1_by_code):
    if not path:
        return {code: "C-01" for code in l1_by_code}
    rows = read_csv(Path(path))
    if not rows or "IntentCode" not in rows[0] or "C层" not in rows[0]:
        raise ValueError("C分层文件必须含 IntentCode、C层 两列")
    assignment = {}
    for row in rows:
        code = (row.get("IntentCode") or "").strip()
        layer = (row.get("C层") or "").strip().upper()
        if code not in l1_by_code or code in assignment or not re.fullmatch(r"C-\d{2}", layer):
            raise ValueError(f"C分层文件存在未知/重复 IntentCode 或非法层级：{code!r}, {layer!r}")
        assignment[code] = layer
    if set(assignment) != set(l1_by_code):
        missing = sorted(set(l1_by_code) - set(assignment))
        raise ValueError(f"C分层未完整覆盖 L1 IntentCode：{', '.join(missing)}")
    by_layer = {}
    for code, layer in assignment.items():
        by_layer.setdefault(layer, set()).add(code)
    code_sets = list(by_layer.values())
    for i, first in enumerate(code_sets):
        for second in code_sets[i + 1:]:
            if first & second:
                raise ValueError("C层市场池存在交集")
    return assignment


def groups_for_layer(groups, label=None, enabled_keywords=None):
    enabled_keywords = {keyword.casefold() for keyword in (enabled_keywords or set())}
    lines = []
    if label:
        lines.append(f"广告层级：{label}")
        lines.append("")
    for group_name, terms in groups:
        enabled = [term[0] for term in terms if term[0].casefold() in enabled_keywords]
        lines.extend([f"广告组名称：{group_name}", "广告组状态：ENABLED",
                      f"关键词状态：{len(enabled)} 个 ENABLED，其余 PAUSED", "广告组关键词："])
        lines.extend(f"{term[0]}\t{'ENABLED' if term[0].casefold() in enabled_keywords else 'PAUSED'}" for term in terms)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def exceeds_word_limit(keyword):
    return len(keyword.split()) > 10


def display_number(value):
    parsed = value if isinstance(value, (int, float)) else number(value)
    return f"{int(parsed):,}" if parsed is not None else "—"


def sum_term_volumes(terms, field_index):
    volumes = []
    for term in terms:
        value = term[field_index]
        if value is None or value == "—":
            return None
        volumes.append(number(str(value).replace(",", "")))
    return sum(volumes) if volumes else None


def html_document(title, groups, subtitle, show_direct_total=False, show_root_intent=False, enabled_keywords=None):
    enabled_keywords = {keyword.casefold() for keyword in (enabled_keywords or set())}
    cards = []
    prepositions = {"about", "above", "across", "after", "against", "along", "among", "around", "as", "at", "before", "behind", "below", "beneath", "beside", "between", "beyond", "by", "despite", "down", "during", "for", "from", "in", "inside", "into", "near", "of", "off", "on", "onto", "out", "outside", "over", "past", "through", "throughout", "to", "toward", "under", "underneath", "until", "up", "upon", "with", "within", "without"}
    for group_name, terms, layer, group_volume in groups:
        rows = []
        market_name = group_name.split("-", 2)[-1]
        market_words = {word.casefold() for word in re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?", market_name)}
        for index, term in enumerate(terms, start=1):
            if show_direct_total:
                keyword, translation, direct, total, level = term
                indent = "keyword-child" if level == "L2" else "keyword-parent"
                marker = '<span class="tree-marker">↳</span> ' if level == "L2" else ""
                values = (display_number(direct), display_number(total))
                root_cell = ""
            else:
                if show_root_intent:
                    keyword, translation, volume, root, root_translation, assigned_intent, assigned_translation = term
                    root_cell = f'<td class="intent-col">{html.escape(assigned_intent) if assigned_intent else "—"} [{html.escape(assigned_translation) if assigned_translation else "—"}]</td>'
                else:
                    keyword, translation, volume = term
                    root_cell = ""
                indent, marker = "", ""
                values = (volume if volume else "—",)
            cells = "".join(f'<td class="volume">{html.escape(value)}</td>' for value in values)
            keyword_html = html.escape(keyword)
            if show_root_intent:
                keyword_html = "".join(
                    f'<span class="market-term">{html.escape(piece)}</span>' if piece.casefold() in market_words
                    else f'<span class="preposition">{html.escape(piece)}</span>' if piece.casefold() in prepositions
                    else f'<strong>{html.escape(piece)}</strong>' if re.fullmatch(r"[A-Za-z]+(?:'[A-Za-z]+)?", piece)
                    else html.escape(piece)
                    for piece in re.findall(r"[A-Za-z]+(?:'[A-Za-z]+)?|[^A-Za-z]+", keyword)
                )
            rows.append(
                '<tr><td class="row-no">{}</td><td class="keyword {}" data-copy-keyword="{}">{}{}</td>'
                '<td class="translation">{}</td>{}{}<td>{}</td></tr>'.format(
                    index, indent, html.escape(keyword, quote=True), marker,
                    keyword_html, html.escape(translation) if translation else "—", cells, root_cell,
                    "ENABLED" if keyword.casefold() in enabled_keywords else "PAUSED",
                )
            )
        label = f"<span class=\"layer\">{html.escape(layer)}</span>" if layer else ""
        volume_headers = "<th>直接搜索量</th><th>总搜索量</th>" if show_direct_total else "<th>搜索量</th>"
        keyword_header = "精准泛词" if show_direct_total else "关键词"
        root_header = "<th>所属精准泛词</th>" if show_root_intent else ""
        cards.append(
            '<details class="group" data-group-name="{}"><summary><span class="group-title">{}{}'
            '<small>广告组 ENABLED · {} 个词 · 总搜索量 {}</small></span><button class="copy" data-copy-type="group" type="button">'
            '复制广告组名称</button><button class="copy" data-copy-type="keywords" type="button">'
            '复制本组关键词</button><span class="copy-status" aria-live="polite"></span>'
            '</summary><div class="table-wrap"><table><thead><tr><th class="row-no">序号</th><th>{}</th>'
            '<th>中文翻译</th>{}{}<th>关键词状态</th></tr></thead><tbody>{}</tbody></table>'
            '</div></details>'.format(html.escape(group_name, quote=True), label, html.escape(group_name), len(terms), display_number(group_volume), keyword_header, volume_headers, root_header, "".join(rows))
        )
    return '''<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title><style>
:root{{--ink:#182230;--muted:#65758b;--line:#dce4ee;--blue:#2463eb;--bg:#f4f7fb}}
td.keyword strong{{color:#2463eb;font-weight:700}}td.keyword .market-term{{color:var(--muted);font-weight:400}}td.keyword .preposition{{color:var(--ink);font-weight:400}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 "Segoe UI","Microsoft YaHei",Arial,sans-serif}}
main{{max-width:1120px;margin:36px auto;padding:0 22px 48px}}h1{{font-size:30px;margin:0 0 6px}}.sub{{color:var(--muted);margin:0 0 24px}}
.group{{background:#fff;border:1px solid var(--line);border-radius:12px;margin:12px 0;overflow:hidden;box-shadow:0 2px 8px #14213d08}}
summary{{list-style:none;display:flex;align-items:center;gap:14px;padding:15px 18px;cursor:pointer;min-height:64px}}summary::-webkit-details-marker{{display:none}}
.group-title{{font-weight:700;font-size:18px;flex:1}}.group-title small{{font-size:13px;font-weight:400;color:var(--muted);margin-left:10px;white-space:nowrap}}
.group-title:before{{content:"＋";color:var(--blue);display:inline-block;width:24px}}.group[open] .group-title:before{{content:"−"}}
.copy{{border:0;border-radius:8px;background:#eaf0ff;color:#174fc2;font-size:14px;padding:9px 13px;cursor:pointer;white-space:nowrap}}.copy:hover{{background:#dce7ff}}.copy-status{{font-size:13px;color:#16804a;min-width:90px}}.layer{{display:inline-block;margin-right:8px;color:#6d55b5;font-size:13px}}
.table-wrap{{overflow:auto;border-top:1px solid var(--line)}}table{{width:100%;border-collapse:collapse}}th,td{{text-align:left;padding:9px 16px;border-bottom:1px solid #edf1f6;vertical-align:top}}th{{background:#f8faff;color:#53647a;font-size:13px}}.row-no{{width:58px;text-align:center;color:var(--muted);font-variant-numeric:tabular-nums}}td.keyword{{font-weight:600;min-width:280px}}td.keyword-child{{padding-left:40px;font-weight:500}}.tree-marker{{color:#9aa8ba;margin-right:5px}}.volume{{white-space:nowrap;text-align:right;font-variant-numeric:tabular-nums}}td.intent-col{{font-size:12px;max-width:220px;white-space:normal;overflow-wrap:anywhere;word-break:break-word;color:var(--muted)}}th:last-child{{text-align:right}}
@media(max-width:700px){{main{{margin:20px auto;padding:0 12px 32px}}h1{{font-size:24px}}summary{{gap:8px;padding:12px}}.group-title{{font-size:16px}}.group-title small{{display:block;margin:3px 0 0 24px}}.copy{{font-size:12px;padding:8px}}.copy-status{{min-width:0}}th,td{{padding:8px 10px}}}}
</style></head><body><main><h1>{title}</h1><p class="sub">{subtitle} 默认折叠。复制按钮仅复制本组英文关键词，每个关键词以换行分隔。</p>
{cards}</main><script>
document.querySelectorAll('.copy').forEach(button=>button.addEventListener('click',async event=>{{
 event.preventDefault();event.stopPropagation();const detail=button.closest('details');
 const groupCopy=button.dataset.copyType==='group';
 const text=groupCopy?detail.dataset.groupName:[...detail.querySelectorAll('[data-copy-keyword]')].map(cell=>cell.dataset.copyKeyword).join('\\n');
 const status=detail.querySelector('.copy-status');try{{
 if(navigator.clipboard&&window.isSecureContext)await navigator.clipboard.writeText(text);
 else{{const area=document.createElement('textarea');area.value=text;area.style.position='fixed';area.style.opacity='0';document.body.appendChild(area);area.select();const ok=document.execCommand('copy');area.remove();if(!ok)throw new Error('copy failed')}}
 status.textContent=groupCopy?'已复制广告组名称':`已复制 ${{text.split('\\n').length}} 个关键词`;
 }}catch(error){{status.textContent='复制失败，请手动选择关键词'}}setTimeout(()=>{{status.textContent=''}},3000)
}}));</script></body></html>'''.format(
        title=html.escape(title), subtitle=html.escape(subtitle), cards="\n".join(cards)
    )


def initial_abc_preview(product_code, campaign_prefix, mapping, summary, mapping_name, summary_name,
                        enabled_skus=None, all_skus=None, sku_count=None, base_bid=None, daily_budget=None,
                        enabled_exact_keywords=None, enabled_c_roots=None, base_bid_02=None,
                        enable_all_keywords=False, bid_cap=None, d02_all_targets=False,
                        layer_budgets=None, total_budget=None, competitor_asins=None):
    """Build one local preview containing all nine A/B/C placement campaigns."""

    def placement_bid(placement_pct):
        """基础 Bid 保持不变；仅当 基础 Bid ×(1+加价) 超过 bid_cap 时才压缩该位置加价，不超不动。
        返回 (基础 Bid, 实际加价百分比, 展示文案)。"""
        if base_bid is None:
            return None, placement_pct, "待产品目标确认"
        effective = base_bid * (100 + placement_pct) / 100
        if bid_cap is not None and effective > bid_cap + 1e-9:
            capped_pct = max(0, min(placement_pct, math.floor((bid_cap / base_bid - 1) * 100 + 1e-9)))
            effective = base_bid * (100 + capped_pct) / 100
            return base_bid, capped_pct, (f"${base_bid:.2f}（原 +{placement_pct}% 超上限，压为 +{capped_pct}% → "
                                          f"最高 ${effective:.2f}，不超过 ${bid_cap:.2f}）")
        return base_bid, placement_pct, f"${base_bid:.2f}（+{placement_pct}% → 最高 ${effective:.2f}）"
    l1_rows = [r for r in summary if (r.get("IntentLevel") or r.get("层级") or "").strip().upper() == "L1"]
    l1_rows.sort(key=lambda r: number(r.get("总搜索量")) or -1, reverse=True)
    roots = {}
    for i, row in enumerate(l1_rows, 1):
        root = (row.get("第1层精准泛词") or row.get("精准泛词") or "").strip()
        if not root or root in roots:
            raise ValueError("L1 精准泛词缺失或重复")
        roots[root] = (row, i, f"{i:02d}-{volume_tier(number(row.get('总搜索量')))}-{root}")
    by_term = {(r.get("精准泛词") or "").strip(): r for r in summary if (r.get("精准泛词") or "").strip()}
    if len(by_term) != len(summary):
        raise ValueError("精准泛词汇总中存在空词或重复词")
    root_by_term = {}
    for term, row in by_term.items():
        level = (row.get("IntentLevel") or row.get("层级") or "").strip().upper()
        parent = (row.get("ParentIntentName") or row.get("父精准泛词") or "").strip()
        seen = set()
        while term not in roots and parent and parent not in roots and parent not in seen:
            seen.add(parent)
            parent_row = by_term.get(parent)
            parent = ((parent_row.get("ParentIntentName") or parent_row.get("父精准泛词") or "").strip()
                      if parent_row else "")
        root = term if level == "L1" else (parent if parent in roots else "")
        if not root or (level == "L1" and term not in roots):
            raise ValueError(f"精准泛词无法沿父子关系归入 L1：{term}")
        root_by_term[term] = root

    exact, broad = ({root: [] for root in roots} for _ in range(2))
    enabled_exact_keywords = {keyword.casefold() for keyword in (enabled_exact_keywords or set())}
    enabled_c_roots = set(enabled_c_roots or set())
    for r in summary:
        term = (r.get("精准泛词") or "").strip()
        level = (r.get("IntentLevel") or r.get("层级") or "").strip().upper()
        root = root_by_term.get(term, "")
        if root not in roots or level not in {"L1", "L2", "L3"}:
            raise ValueError(f"泛词缺少唯一 L1 归属或层级：{term}")
        broad[root].append((term, r.get("中文名称") or r.get("精准泛词中文") or r.get("中文") or "", level,
                            number(r.get("总搜索量")), r.get("IntentCode") or ""))
    for r in mapping:
        keyword = (r.get("关键词英文") or r.get("词") or r.get("Keyword") or "").strip()
        assigned = (r.get("精准泛词") or "").strip()
        intent = by_term.get(assigned)
        root = root_by_term.get(assigned, "") if intent else ""
        if not keyword or root not in roots:
            raise ValueError(f"精准关键词缺少唯一 L1 归属：{r.get('Id', '')}")
        exact[root].append((keyword, r.get("关键词中文") or r.get("中文") or "", assigned,
                            number(r.get("市场容量")), r.get("PrimaryIntentCode") or ""))
    if sum(map(len, exact.values())) != len(mapping) or sum(map(len, broad.values())) != len(summary):
        raise ValueError("存在未归组词，停止生成")

    campaigns = []  # (name, html)

    def fmt_money(value):
        cents = round(value * 100) / 100
        if abs(cents * 10 - round(cents * 10)) < 1e-9:
            return f"{cents:.1f}"
        return f"{cents:.2f}"

    def placement_bid(placement_pct):
        """基础 Bid 保持不变；仅当 基础 Bid ×(1+加价) 超过 bid_cap 时才压缩该位置加价，不超不动。
        返回 (基础 Bid, 实际加价百分比, 展示文案)。"""
        if base_bid is None:
            return None, placement_pct, "待产品目标确认"
        effective = base_bid * (100 + placement_pct) / 100
        if bid_cap is not None and effective > bid_cap + 1e-9:
            capped_pct = max(0, min(placement_pct, math.floor((bid_cap / base_bid - 1) * 100 + 1e-9)))
            effective = base_bid * (100 + capped_pct) / 100
            return base_bid, capped_pct, (f"${base_bid:.2f}（原 +{placement_pct}% 超上限，压为 +{capped_pct}% → "
                                          f"最高 ${effective:.2f}，不超过 ${bid_cap:.2f}）")
        return base_bid, placement_pct, f"${base_bid:.2f}（+{placement_pct}% → 最高 ${effective:.2f}）"

    layer_budgets = dict(layer_budgets or {})

    def layer_budget(layer):
        return layer_budgets.get(layer, daily_budget)

    def budget_text(layer):
        value = layer_budget(layer)
        if value is not None:
            return f"${value:.2f}/日"
        if layer == "E":
            return "未分配（E 层待竞品清单，不占预算）"
        return "$10/日（Skill人工新建默认值，待核对）"

    budget_label = f"${daily_budget:.2f}/日" if daily_budget is not None else "$10/日（Skill人工新建默认值，待核对）"

    def keyword_campaign(layer, match, pool, seq, placement, placement_pct, source_label):
        """A/B/C 层关键词活动：seq=01-<位置> 或 01-All（不限位置）。"""
        cards, count, enabled_count = [], 0, 0
        for root, (l1row, _, standard_name) in roots.items():
            terms = pool[root]
            if not terms:
                continue
            group_name = f"PH-{standard_name}" if layer == "B" else standard_name
            count += len(terms)
            body = []
            for n, (kw, cn, intent_or_level, volume, intent_code) in enumerate(terms, 1):
                is_enabled = (enable_all_keywords
                              or (layer == "A" and kw.casefold() in enabled_exact_keywords)
                              or (layer == "C" and root in enabled_c_roots))
                enabled_count += 1 if is_enabled else 0
                body.append('<tr><td>{}</td><td class="kw" data-kw="{}">{}</td><td>{}</td><td>{}</td><td>{}</td><td>{}</td><td><b>{}</b></td></tr>'.format(
                    n, html.escape(kw, quote=True), html.escape(kw), html.escape(cn or "—"),
                    html.escape(intent_or_level or "—"), display_number(volume), html.escape(intent_code or "—"),
                    "ENABLED" if is_enabled else "PAUSED"))
            cards.append('<details class="group"><summary><b>{}</b><small>广告组 ENABLED · {} 词 · L1总搜索量 {}</small><button class="copy-name">复制组名</button><button class="copy-kw">复制关键词</button><i></i></summary><table><thead><tr><th>#</th><th>关键词</th><th>中文</th><th>层级/映射Intent</th><th>搜索量</th><th>IntentCode</th><th>关键词状态</th></tr></thead><tbody>{}</tbody></table></details>'.format(
                html.escape(group_name), len(terms), display_number(l1row.get("总搜索量")), "".join(body)))
        bid, pct_used, bid_label = placement_bid(placement_pct)
        max_bid = (bid or 0) * (100 + pct_used) / 100
        ratio = int(round(enabled_count / count * 100)) if count else 0
        base_name = f"{campaign_prefix}{layer}-{seq}"
        name = f"{base_name}-{ratio}%({enabled_count}/{count})-{fmt_money(max_bid)}" if count else base_name
        place_note = ("无位置加价（0%，-All 不限位置） · 动态竞价：提高和降低（升降全开）" if placement == "无位置"
                      else f"{placement} +{pct_used}%")
        status_note = ("A/B/C 全部关键词 ENABLED（CPC 已设上限，按用户要求全量开启）"
                       if enable_all_keywords else "部分关键词 ENABLED，其余 PAUSED（需逐词手动开启）")
        campaigns.append((name,
            f'<details class="campaign"><summary><b>{html.escape(name)}</b><span>{layer} / {placement} · {len(cards)} 广告组 · {count} 关键词</span></summary>'
            f'<div class="settings">Campaign ENABLED · 广告组 ENABLED · {status_note} · Match: {match} · 基础 Bid: {bid_label} · 日预算: {budget_text(layer)} · {place_note} · 来源: {source_label}</div>'
            f'{"".join(cards)}</details>'))

    auto_targets = (
        ("Close match", "紧密匹配", "Enabled"),
        ("Loose match", "宽泛匹配", "Paused"),
        ("Substitutes", "替代商品", "Paused"),
        ("Complements", "互补商品", "Paused"),
    )

    def auto_campaign(seq, placement, placement_pct, layer_label="D"):
        """D 层自动投放活动：D-01-<位置> / D-01-All（不限位置）。"""
        all_on = d02_all_targets and placement == "无位置"
        active_targets = tuple((en, cn, "Enabled" if all_on or s == "Enabled" else s) for en, cn, s in auto_targets)
        _, pct_used, bid_label = placement_bid(placement_pct)
        bid_value = base_bid if placement != "无位置" else (base_bid_02 if base_bid_02 is not None else base_bid)
        if placement == "无位置" and base_bid_02 is not None:
            bid_label = f"${base_bid_02:.2f}（-All 不限位置统一 Bid）"
        max_bid = (bid_value or 0) * (100 + pct_used) / 100
        enabled_n = sum(1 for _, _, s in active_targets if s == "Enabled")
        total_n = len(active_targets)
        ratio = int(round(enabled_n / total_n * 100))
        base_name = f"{campaign_prefix}D-{seq}"
        name = f"{base_name}-{ratio}%({enabled_n}/{total_n})-{fmt_money(max_bid)}"
        rows = "".join(f'<tr><td>{html.escape(en)}</td><td>{html.escape(cn)}</td><td><b>{s}</b></td></tr>'
                       for en, cn, s in active_targets)
        target_note = ('<small>自动投放 · 四种自动 Target 全部开启</small></summary>' if all_on
                       else '<small>自动投放 · 仅紧密匹配开启</small></summary>')
        group = ('<details class="group"><summary><b>D-' + seq + '-Auto</b>' + target_note +
                 '<table><thead><tr><th>自动投放 Target</th><th>中文</th><th>预览状态</th></tr></thead>'
                 f'<tbody>{rows}</tbody></table></details>')
        place_note = ("无位置加价（0%，-All 不限位置） · 动态竞价：提高和降低（升降全开）" if placement == "无位置"
                      else f"{placement} +{pct_used}%")
        place_label = "不限位置（-All）" if placement == "无位置" else placement
        campaigns.append((name,
            f'<details class="campaign"><summary><b>{html.escape(name)}</b><span>{layer_label} / {place_label} · 1 自动广告组 · 4 种自动Target</span></summary>'
            f'<div class="settings">Campaign ENABLED · 自动广告组 ENABLED · Targeting: Automatic · 基础 Bid: {bid_label} · 日预算: {budget_text('D')} · {place_note}</div>{group}</details>'))

    for layer, match, pool, source_label in (("A", "Exact", exact, "关键词Intent映射"),
                                             ("B", "Phrase", broad, "精准泛词汇总"),
                                             ("C", "Broad", broad, "精准泛词汇总")):
        for placement, pct in (("Top", 300), ("Os", 200), ("Pg", 100)):
            keyword_campaign(layer, match, pool, f"01-{placement}", placement, pct, source_label)
        keyword_campaign(layer, match, pool, "01-All", "无位置", 0, source_label)

    for placement, pct in (("Top", 300), ("Os", 200), ("Pg", 100)):
        auto_campaign(f"01-{placement}", placement, pct)
    auto_campaign("01-All", "无位置", 0)

    # E 层（竞品商品投放）：按价位分广告组；无清单时只列结构占位
    competitor_asins = list(competitor_asins or [])
    band_meta = (("LOW", "低价带 <$10"), ("MID", "中价带 $10-19.99"), ("HIGH", "高价带 ≥$20"))
    band_groups = {b: [x for x in competitor_asins if x.get("band") == b] for b, _ in band_meta}
    for seq, placement, pct in (("01-Top", "Top", 300), ("01-Os", "Os", 200), ("01-Pg", "Pg", 100), ("01-All", "无位置", 0)):
        _, pct_used, bid_label = placement_bid(pct)
        place_note = "无位置加价（0%，-All 不限位置） · 动态竞价：提高和降低（升降全开）" if placement == "无位置" else f"{placement} +{pct_used}%"
        place_label = "不限位置（-All）" if placement == "无位置" else placement
        base_name = f"{campaign_prefix}E-{seq}"
        if competitor_asins:
            # 名称后缀：启用 ASIN 数 / 池内总数
            enabled_n = len(competitor_asins)
            total_n = len(competitor_asins)
            max_bid = (base_bid or 0) * (100 + pct_used) / 100
            name = f"{base_name}-{int(round(enabled_n/total_n*100))}%({enabled_n}/{total_n})-{fmt_money(max_bid)}"
            groups_html = []
            for b, label in band_meta:
                rows_items = band_groups.get(b) or []
                if not rows_items:
                    continue
                body = "".join(
                    f'<tr><td>{i}</td><td class="kw" data-asin="{html.escape(x["asin"])}">{html.escape(x["asin"])}</td>'
                    f'<td>{html.escape((x.get("title") or "")[:60])}</td><td>{html.escape(x.get("price") or "—")}</td>'
                    f'<td>{html.escape(x.get("rating") or "—")}</td><td>{html.escape(x.get("reviews") or "—")}</td>'
                    f'<td><b>ENABLED</b></td></tr>'
                    for i, x in enumerate(rows_items, 1))
                groups_html.append(
                    f'<details class="group"><summary><b>E-PT-{b}</b><small>{label} · {len(rows_items)} 个 ASIN</small>'
                    '<button class="copy-name">复制组名</button><button class="copy-asin">复制 ASIN</button><i></i></summary>'
                    '<table><thead><tr><th>#</th><th>竞品 ASIN</th><th>标题（截断）</th><th>价格</th><th>评分</th><th>评论数</th><th>状态</th></tr></thead>'
                    f'<tbody>{body}</tbody></table></details>')
            campaigns.append((name,
                f'<details class="campaign"><summary><b>{html.escape(name)}</b><span>E / {place_label} · {len(groups_html)} 商品投放组 · {len(competitor_asins)} 个竞品 ASIN</span></summary>'
                f'<div class="settings">Campaign ENABLED · 商品广告组 ENABLED · Targeting: Product（竞品 ASIN）· 按价位分 {len(groups_html)} 组 · 基础 Bid: {bid_label} · 日预算: {budget_text("E")} · {place_note}</div>'
                f'{"".join(groups_html)}</details>'))
        else:
            name = base_name
            group = ('<details class="group"><summary><b>E-' + seq + '-PT</b>'
                     '<small>商品投放 · 竞品 ASIN 待补充</small></summary>'
                     '<table><thead><tr><th>投放对象</th><th>说明</th><th>预览状态</th></tr></thead>'
                     '<tbody><tr><td>竞品 ASIN / 品类</td><td>待竞品清单核验（不生成空投放）</td><td><b>待补充</b></td></tr></tbody></table></details>')
            campaigns.append((name,
                f'<details class="campaign"><summary><b>{html.escape(name)}</b><span>E / {place_label} · 1 商品投放组 · 竞品 ASIN 待补充</span></summary>'
                f'<div class="settings">Campaign ENABLED（结构占位） · 商品广告组 ENABLED · Targeting: Product（竞品 ASIN） · 基础 Bid: {bid_label} · 日预算: {budget_text("E")} · {place_note} · 名称后缀待启用竞品确定后按规则补</div>{group}</details>'))

    enabled_skus = set(enabled_skus or [])
    all_skus = list(all_skus or [])
    if all_skus:
        sku_rows = "".join(f"<li><code>{html.escape(sku)}</code>：{'启用' if sku in enabled_skus else '暂停'}</li>" for sku in all_skus)
    else:
        sku_rows = "".join(f"<li><code>{html.escape(sku)}</code>：启用</li>" for sku in sorted(enabled_skus))
        unknown_count = max(0, (sku_count or 0) - len(enabled_skus))
        if unknown_count:
            sku_rows += f"<li>其余 {unknown_count} 个子 SKU：按产品规则暂停（具体 SKU 名称待清单核验）</li>"
        elif not sku_rows:
            sku_rows = "<li>具体 SKU 清单及启停规则待从产品档案/推广目标核验</li>"
        if sku_count is None:
            sku_rows += "<li>完整变体总数及剩余 SKU 状态：待产品资料核验</li>"
    if base_bid is None:
        bid_summary = "待产品目标确认"
    elif bid_cap is not None:
        top_pct = min(300, max(0, math.floor((bid_cap / base_bid - 1) * 100 + 1e-9)))
        top_eff = base_bid * (100 + top_pct) / 100
        bid_summary = (f"${base_bid:.2f}（Top +{top_pct}% → ${top_eff:.2f} / Os +200% → ${base_bid*3:.2f} / "
                       f"Pg +100% → ${base_bid*2:.2f}；最高有效出价均不超过 ${bid_cap:.2f}），仅超限位置压缩加价")
    else:
        bid_summary = f"${base_bid:.2f}"
    if layer_budgets:
        breakdown = " / ".join(f"{k} 层 ${v:.2f}×4" for k, v in sorted(layer_budgets.items()))
        computed = sum(v * 4 for v in layer_budgets.values())
        budget_summary = (f"{breakdown} = ${computed:.2f}/日"
                          + (f"（目标总预算 ${total_budget:.2f}）" if total_budget is not None else ""))
    else:
        budget_summary = f"${daily_budget:.2f}/日/活动" if daily_budget is not None else "$10/日/活动（Skill人工新建默认值，待核对）"
    sku_total = len(all_skus) or sku_count
    sku_summary = f"每组加入当前完整的 {sku_total} 个变体SKU" if sku_total is not None else "每组加入产品当前完整变体SKU"
    kw_group_count = sum(bool(v) for v in exact.values()) * 4 + sum(bool(v) for v in broad.values()) * 8
    total_groups = kw_group_count + 4 + 4
    bid_02_summary = f"${base_bid_02:.2f}" if base_bid_02 is not None else (f"${base_bid:.2f}（沿用产品基础 Bid，-All 专用 Bid 待确认）" if base_bid is not None else "待产品目标确认")
    keyword_rule_note = ("A/B/C 全部关键词默认 ENABLED（CPC 已设上限，按用户要求全量开启）。"
                         if enable_all_keywords else
                         "预判首选词对应的 A Exact 词及其 L1 意图市场内的 C Broad 词默认 ENABLED；其他 A/B/C 词默认 PAUSED。")
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{product_code} A/B/C/D层初建广告预览</title><style>
body{{margin:0;background:#f3f6fa;color:#1b2a3d;font:15px/1.6 "Microsoft YaHei",Arial,sans-serif}}main{{max-width:1250px;margin:24px auto;padding:0 18px 50px}}h1{{font-size:27px}}.card,.campaign,.group{{background:white;border:1px solid #dbe4ee;border-radius:10px;margin:10px 0;padding:12px 15px}}.alert{{background:#fff8e9;border-left:4px solid #d6942c;padding:12px;margin:14px 0}}summary{{cursor:pointer;display:flex;align-items:center;gap:12px;list-style:none}}summary::-webkit-details-marker{{display:none}}.campaign>summary b{{font-size:17px}}.campaign>summary span,.group small{{margin-left:auto;color:#68788c}}.campaign>summary:before{{content:"＋";color:#2159a6}}.campaign[open]>summary:before{{content:"−"}}.settings{{color:#2159a6;background:#edf3ff;padding:8px;margin:10px 0}}table{{border-collapse:collapse;width:100%;margin-top:8px}}td,th{{text-align:left;padding:6px 9px;border-top:1px solid #edf1f6}}th{{background:#f7f9fc}}.kw{{font-weight:600;color:#214f91}}button{{border:0;border-radius:6px;padding:7px 9px;color:#174fc2;background:#eaf0ff;cursor:pointer}}i{{font-style:normal;color:#16804a}}code{{font-family:Consolas,monospace}}@media(max-width:700px){{main{{padding:0 10px}}summary{{flex-wrap:wrap}}}}</style></head><body><main>
<h1>{product_code}｜A/B/C/D层初建广告预览</h1><p>Campaign 前缀：<code>{html.escape(campaign_prefix)}</code> · 本地生成：{datetime.now():%Y-%m-%d %H:%M:%S}</p>
<div class="alert"><b>本地预览，不写入线上。</b>不调用领星 MCP；新建 Campaign 与广告组默认 ENABLED。{keyword_rule_note}D 层自动活动仅 Close match 默认 ENABLED；A/B/C 的 -All 为关键词投放（非自动）。显示的是初建候选状态，线上现有实体及执行前资格仍待核验。</div>
<section class="card"><h2>结构总览</h2><p>20 个 Campaign（按名称正序展示，其中 16 个可执行、4 个 E 层结构占位）：任意位置×4 活动（`-01-Top/-Os/-Pg/-All`）：A/B/C 三层各按 Top/Os/Pg 三位置建 9 个手动活动 + 各 1 个 `-01-All` 不限位置活动；D 层自动投放 D-01 × Top/Os/Pg + D-01-All 不限位置共 4 个；E 层竞品 4 个为结构占位（竞品 ASIN 待补充，不生成空投放）。全部 Campaign 与广告组默认 ENABLED。{keyword_rule_note}A Exact 用 {len(mapping)} 个实际搜索关键词；B Phrase、C Broad 各用 {len(summary)} 个完整精准泛词（L1/L2/L3）；A/B/C 按 L1 建组，共 {total_groups} 个广告组。</p><p>活动名称后缀统一为 <code>-启用比例%(启用数/总数)-最高竞价</code>（有自定义名称时写在括号内分子分母之后，无则省略），最高竞价 = 基础 Bid ×(1+位置加价)。含位置层基础 Bid {bid_summary}；`-All` 无位置加价；`-All` 的 D 活动 Bid {bid_02_summary}；预算 {budget_summary}，执行前复核。</p><p>{sku_summary}；启用名单按产品推广目标确定，其他 SKU 暂停：</p><ul>{sku_rows}</ul><p>来源：{html.escape(mapping_name)}（A）；{html.escape(summary_name)}（B/C）。组名按 L1 总搜索量降序；B 组名加 PH-。E 层竞品清单缺失为已知缺口，不猜测 ASIN。</p></section>
<button id="expand" type="button">全部展开</button> <button id="collapse" type="button">全部收起</button>{''.join(html_text for _, html_text in sorted(campaigns, key=lambda pair: pair[0]))}<p>复制按钮：复制广告组名称或本组英文关键词。活动按名称正序排列；所有活动/组/词均默认折叠。</p></main><script>
document.querySelectorAll('.copy-name,.copy-kw').forEach(b=>b.onclick=async e=>{{e.preventDefault();e.stopPropagation();let d=b.closest('.group'),t=b.classList.contains('copy-name')?d.querySelector('b').textContent:[...d.querySelectorAll('[data-kw]')].map(x=>x.dataset.kw).join('\\n');try{{if(navigator.clipboard&&window.isSecureContext)await navigator.clipboard.writeText(t);else{{let a=document.createElement('textarea');a.value=t;document.body.appendChild(a);a.select();let ok=document.execCommand('copy');a.remove();if(!ok)throw new Error('copy failed')}}d.querySelector('i').textContent='已复制'}}catch{{d.querySelector('i').textContent='复制失败'}}}});
document.getElementById('expand').onclick=()=>document.querySelectorAll('details').forEach(x=>x.open=true);document.getElementById('collapse').onclick=()=>document.querySelectorAll('details').forEach(x=>x.open=false);</script></body></html>'''


def archive_previous_abc_previews(output_dir, product_code):
    pattern = re.compile(
        rf"^(?:6-5-1_{re.escape(product_code)}_(?:6_)?\d{{3,}}_|{re.escape(product_code)}_V\d{{3,}}_6_)"
        rf"ABC(?:D)?层初建广告预览_\d{{8}}_\d{{6}}\.html$"
    )
    previous = [p for p in output_dir.iterdir() if p.is_file() and pattern.fullmatch(p.name)]
    if not previous:
        return None
    archive_dir = output_dir / "历史文件"
    collisions = [archive_dir / p.name for p in previous if (archive_dir / p.name).exists()]
    if collisions:
        raise FileExistsError("历史归档中已存在同名 ABC 预览，未移动旧文件：" + ", ".join(map(str, collisions)))
    archive_dir.mkdir(exist_ok=True)
    for path in previous:
        shutil.move(str(path), str(archive_dir / path.name))
    return archive_dir


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--product-code", required=True)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--task", choices=["ad-files", "prelaunch-exact-prediction", "initial-abc-preview"], default="ad-files")
    parser.add_argument("--mapping", type=Path)
    parser.add_argument("--summary", type=Path)
    parser.add_argument("--search-term-report", type=Path)
    parser.add_argument("--c-layer-map", type=Path)
    parser.add_argument("--campaign-prefix")
    parser.add_argument("--prelaunch-prediction-report", type=Path)
    parser.add_argument("--enabled-a-keyword", action="append", default=[])
    parser.add_argument("--enabled-sku", action="append", default=[])
    parser.add_argument("--all-sku", action="append", default=[])
    parser.add_argument("--sku-count", type=int)
    parser.add_argument("--base-bid", type=float)
    parser.add_argument("--bid-cap", type=float,
                        help="单位置最高有效出价上限（基础 Bid ×(1+位置加价) 不得超过该值）；给出时逐位置反推基础 Bid")
    parser.add_argument("--base-bid-02", type=float, help="-All（不限位置活动，脚本参数名沿用历史）统一基础 Bid；缺省沿用 --base-bid")
    parser.add_argument("--d02-all-targets", action="store_true",
                        help="D-01-All（不限位置自动活动）四种自动 Target 全部 ENABLED")
    parser.add_argument("--enable-all-keywords", action="store_true",
                        help="A/B/C 全部关键词默认 ENABLED（用于 CPC 已设上限、需全量开启的场景）")
    parser.add_argument("--daily-budget", type=float)
    for _layer in ("A", "B", "C", "D", "E"):
        parser.add_argument(f"--budget-{_layer.lower()}", type=float, help=f"{_layer} 层单活动日预算")
    parser.add_argument("--total-budget", type=float, help="产品日广告日总预算（用于核对分层预算合计）")
    parser.add_argument("--competitor-json", type=Path, help="竞品 ASIN 清单 JSON（含 asin/price/rating/reviews/title/band）")
    parser.add_argument("--layers", nargs="+", choices=["A", "B", "C", "D"], default=["A", "B", "C", "D"])
    parser.add_argument("--overwrite", action="store_true", help="允许覆盖已有输出；仅在用户明确要求更新时使用")
    args = parser.parse_args()
    data_dir = args.data_dir
    mapping_path, summary_path = find_pair(data_dir) if not (args.mapping and args.summary) else (args.mapping, args.summary)
    mapping, summary = read_csv(mapping_path), read_csv(summary_path)
    selected_keywords = recommended_keywords_from_report(args.prelaunch_prediction_report) if args.prelaunch_prediction_report else {}
    selected_keywords.update({keyword.casefold(): keyword for keyword in args.enabled_a_keyword})
    enabled_exact_keywords, enabled_c_roots = resolve_prelaunch_selection(mapping, summary, selected_keywords)
    output_dir = data_dir.parent / "6-5-1_广告直操运营"
    output_dir.mkdir(parents=True, exist_ok=True)
    if args.task == "initial-abc-preview":
        if not args.campaign_prefix:
            parser.error("--task initial-abc-preview requires --campaign-prefix from the product profile")
        archive_previous_abc_previews(output_dir, args.product_code)
        sequence, timestamp = versioned_output_identity(output_dir, args.product_code, 6)
        report = output_dir / naming.build_name(args.product_code, sequence, 6, "ABCD层初建广告预览", timestamp, "html")
        document = initial_abc_preview(args.product_code, args.campaign_prefix, mapping, summary,
                                       mapping_path.name, summary_path.name, args.enabled_sku,
                                       args.all_sku, args.sku_count, args.base_bid, args.daily_budget,
                                       enabled_exact_keywords, enabled_c_roots, args.base_bid_02,
                                       args.enable_all_keywords, args.bid_cap, args.d02_all_targets,
                                       {k: v for k, v in (("A", args.budget_a), ("B", args.budget_b),
                                                          ("C", args.budget_c), ("D", args.budget_d),
                                                          ("E", args.budget_e)) if v is not None},
                                       args.total_budget,
                                       json.loads(args.competitor_json.read_text(encoding="utf-8")) if args.competitor_json else None)
        print(f"{write_if_safe(report, document, overwrite=args.overwrite)}: {report}")
        print(f"Campaigns=16 (9 A/B/C placement + 3 D-01 placement + 4 baseline Auto in A/B/C/D-All); "
              f"Exact keywords={len(mapping)}; B/C broad-term source={len(summary)}; "
              f"keywords={'ALL_ENABLED' if args.enable_all_keywords else 'default'}; "
              f"bid_cap={args.bid_cap if args.bid_cap is not None else 'none'}")
        return
    migrated = migrate_existing_outputs(data_dir, output_dir, args.product_code)
    if migrated:
        print(f"Migrated previous generated files: {len(migrated)} into {output_dir}")
    if args.task == "prelaunch-exact-prediction":
        sequence, timestamp = instruction_output_identity(output_dir, args.product_code, 3)
        candidates, missing_score_count = [], 0
        for row in mapping:
            keyword = (row.get("词") or row.get("Keyword") or row.get("关键词英文") or "").strip()
            try:
                volume = number(row.get("市场容量"))
            except ValueError:
                volume = None
            if not keyword or volume is None or volume < 1000:
                continue
            try:
                competition = number(row.get("竞争产品数"))
                ratio = number(row.get("供需比"))
            except ValueError:
                competition, ratio = None, None
            if competition is None or ratio is None:
                missing_score_count += 1
                continue
            candidates.append({
                "keyword": keyword,
                "translation": (row.get("中文") or row.get("关键词中文") or "").strip(),
                "volume": volume,
                "competition": competition,
                "ratio": ratio,
                "l1": (row.get("所属L1层") or "").strip(),
                "intent": (row.get("精准泛词") or "").strip(),
            })
        candidates.sort(key=lambda row: (-row["ratio"], -row["volume"], row["competition"], row["keyword"].casefold()))
        if not candidates:
            raise ValueError("没有搜索量≥1,000且供需比、竞争产品数完整的关键词，未生成预判文件")
        search_terms, search_row_count = (None, 0)
        if args.search_term_report:
            search_terms, search_row_count = read_search_term_report(args.search_term_report)
        report_path = output_dir / naming.build_name(args.product_code, sequence, 3, "推荐前期精准推广预判词", timestamp, "html")
        report_html = exact_prediction_document(args.product_code, mapping_path.name, candidates, missing_score_count,
                                                search_terms, args.search_term_report.name if args.search_term_report else None,
                                                search_row_count)
        archive_dir = archive_previous_prediction_reports(output_dir, args.product_code)
        if archive_dir:
            print(f"Archived previous prediction reports: {archive_dir}")
        print(f"{write_if_safe(report_path, report_html, overwrite=args.overwrite)}: {report_path}")
        print(f"Prediction candidates={len(candidates)}; missing score fields={missing_score_count}")
        print(f"Source: {mapping_path.name}")
        if args.search_term_report:
            print(f"Search-term rows={search_row_count}; observed keyword candidates={len(search_terms)}; Source: {args.search_term_report}")
        return
    sequence, timestamp = versioned_output_identity(output_dir, args.product_code, 2)
    filename_prefix = f"{args.product_code}_V{sequence:03d}_2"
    l1_rows = [row for row in summary if (row.get("IntentLevel") or row.get("层级") or "").strip().upper() == "L1"]
    l1_rows.sort(key=lambda row: number(row.get("总搜索量")) or -1, reverse=True)
    if not l1_rows:
        raise ValueError("汇总文件无 L1 行")
    l1_by_code = {(row.get("IntentCode") or "").strip(): row for row in l1_rows}
    if "" in l1_by_code or len(l1_by_code) != len(l1_rows):
        raise ValueError("L1 IntentCode 缺失或重复")
    roots = {}
    for row in l1_rows:
        root = (row.get("第1层精准泛词") or row.get("精准泛词") or "").strip()
        if not root:
            raise ValueError("L1 行根精准泛词为空")
        roots[root] = row

    summary_by_term = {
        (row.get("精准泛词") or "").strip(): row
        for row in summary
        if (row.get("精准泛词") or "").strip()
    }

    a_groups = {root: [] for root in roots}
    a_filtered = 0
    for row in mapping:
        keyword = (row.get("词") or row.get("Keyword") or row.get("关键词英文") or "").strip()
        level = (row.get("Intent层级") or row.get("IntentLevel") or "").strip().upper()
        root = (row.get("所属L1层") or "").strip()
        if not root:
            if level == "L1":
                root = (row.get("精准泛词") or "").strip()
            else:
                parent = (row.get("父精准泛词") or row.get("ParentIntentName") or "").strip()
                visited = set()
                while parent and parent not in a_groups and parent not in visited:
                    visited.add(parent)
                    parent_row = summary_by_term.get(parent, {})
                    parent = (parent_row.get("父精准泛词") or parent_row.get("ParentIntentName") or "").strip()
                root = parent
        if not keyword or level not in {"L1", "L2", "L3"} or root not in a_groups:
            raise ValueError(f"关键词行缺少有效关键词/层级/L1归属：{row.get('Id', '')}")
        if exceeds_word_limit(keyword):
            a_filtered += 1
            continue
        volume = number(row.get("市场容量"))
        root_translation = (roots[root].get("中文名称") or roots[root].get("中文") or "").strip()
        assigned_intent = (row.get("精准泛词") or "").strip()
        assigned_translation = (row.get("精准泛词中文") or "").strip()
        a_groups[root].append((keyword, (row.get("中文") or row.get("关键词中文") or "").strip(), f"{int(volume):,}" if volume is not None else "—", root, root_translation, assigned_intent, assigned_translation))

    outputs = []
    if "A" in args.layers:
        ordered = [(root, a_groups[root]) for root in roots if a_groups[root]]
        txt = groups_for_layer([
            (f"{i:02d}-{volume_tier(number(roots[root].get('总搜索量')))}-{root}", terms)
            for i, (root, terms) in enumerate(ordered, start=1)
        ], enabled_keywords=enabled_exact_keywords)
        html_groups = [
            (f"{i:02d}-{volume_tier(number(roots[root].get('总搜索量')))}-{root}", terms, "A-01", sum_term_volumes(terms, 2))
            for i, (root, terms) in enumerate(ordered, start=1)
        ]
        outputs += [
            (output_dir / f"{filename_prefix}_A层_广告活动内容_{timestamp}.txt", txt),
            (output_dir / f"{filename_prefix}_A层_广告活动内容_{timestamp}.html", html_document(f"{args.product_code} A层广告活动内容", html_groups, f"{len(ordered)} 个广告组，{sum(map(len, a_groups.values()))} 个关键词。含各 L1 根词下的实际映射关键词。", show_root_intent=True, enabled_keywords=enabled_exact_keywords)),
        ]

    if "B" in args.layers:
        b_groups = {root: [] for root in roots}
        for row in summary:
            level = (row.get("IntentLevel") or row.get("层级") or "").strip().upper()
            term = (row.get("精准泛词") or "").strip()
            if level not in {"L1", "L2", "L3"} or not term:
                continue
            parent = (row.get("ParentIntentName") or row.get("父精准泛词") or "").strip()
            root = term if level == "L1" else ""
            visited = set()
            while not root and parent:
                if parent in roots:
                    root = parent
                    break
                if parent in visited:
                    break
                visited.add(parent)
                parent_row = summary_by_term.get(parent, {})
                parent = (parent_row.get("ParentIntentName") or parent_row.get("父精准泛词") or "").strip()
            if root not in b_groups:
                raise ValueError(f"B层精准泛词无法沿父子关系归入 L1：{term}")
            translation = (row.get("中文名称") or row.get("精准泛词中文") or row.get("中文") or "").strip()
            volume = number(row.get("总搜索量"))
            b_groups[root].append((term, translation, f"{int(volume):,}" if volume is not None else "—"))
        ordered_roots = [root for root in roots if b_groups[root]]
        b_txt_groups = []
        b_html_groups = []
        for i, root in enumerate(ordered_roots, start=1):
            l1_volume = number(roots[root].get("总搜索量"))
            standard_name = f"{i:02d}-{volume_tier(l1_volume)}-{root}"
            group_name = f"PH-{standard_name}"
            terms = b_groups[root]
            b_txt_groups.append((group_name, [(term, translation) for term, translation, _ in terms]))
            b_html_groups.append((group_name, terms, "B-Phrase", sum_term_volumes(terms, 2)))
        outputs += [
            (output_dir / f"{filename_prefix}_B层_广告活动内容_{timestamp}.txt", groups_for_layer(b_txt_groups)),
            (output_dir / f"{filename_prefix}_B层_广告活动内容_{timestamp}.html", html_document(f"{args.product_code} B层广告活动内容", b_html_groups, f"{len(b_html_groups)} 个 L1 广告组，Phrase 扩展词来自 6-0-3 正式精准泛词。")),
        ]
    if "C" in args.layers:
        assignment = load_layers(args.c_layer_map, l1_by_code)
        c_rows = {}
        for code, row in l1_by_code.items():
            root = (row.get("第1层精准泛词") or row.get("精准泛词") or "").strip()
            c_rows[root] = []
        c_filtered = 0
        for row in summary:
            level = (row.get("IntentLevel") or row.get("层级") or "").strip().upper()
            if level == "L1":
                root = (row.get("第1层精准泛词") or row.get("精准泛词") or "").strip()
                term = (row.get("精准泛词") or root).strip()
            elif level in {"L2", "L3"}:
                term = (row.get("精准泛词") or row.get("第2层精准泛词") or "").strip()
                parent = (row.get("ParentIntentName") or row.get("父精准泛词") or "").strip()
                visited = set()
                root = ""
                while parent:
                    if parent in c_rows:
                        root = parent
                        break
                    if parent in visited:
                        break
                    visited.add(parent)
                    parent_row = summary_by_term.get(parent, {})
                    parent = (parent_row.get("ParentIntentName") or parent_row.get("父精准泛词") or "").strip()
            else:
                continue
            if root not in c_rows or not term:
                raise ValueError(f"{level} 意图缺少有效父级 L1 或精准泛词")
            direct = number(row.get("直接搜索量"))
            total = number(row.get("总搜索量"))
            translation = (row.get("中文名称") or row.get("中文") or "").strip()
            c_rows[root].append((term, translation, direct, total, level))
        layer_groups = {}
        for code, row in l1_by_code.items():
            layer_groups.setdefault(assignment[code], []).append(row)
        c_txt_parts, c_html_groups, enabled_c_keywords = [], [], set()
        for layer in sorted(layer_groups, key=lambda value: int(value.split("-")[1])):
            rows = sorted(layer_groups[layer], key=lambda row: number(row.get("总搜索量")) or -1, reverse=True)
            groups = []
            for i, row in enumerate(rows, start=1):
                root = (row.get("第1层精准泛词") or row.get("精准泛词") or "").strip()
                name = f"{i:02d}-{volume_tier(number(row.get('总搜索量')))}-{root}"
                terms = sorted(c_rows[root], key=lambda term: 0 if term[4] == "L1" else 1)
                groups.append((name, terms))
                c_html_groups.append((name, terms, layer, number(row.get("总搜索量"))))
                if root in enabled_c_roots:
                    enabled_c_keywords.update(term[0] for term in terms)
            c_txt_parts.append(groups_for_layer(groups, layer, enabled_c_keywords))
        c_txt = "\n".join(part.rstrip() for part in c_txt_parts) + "\n"
        outputs += [
            (output_dir / f"{filename_prefix}_C层_广告活动内容_{timestamp}.txt", c_txt),
            (output_dir / f"{filename_prefix}_C层_广告活动内容_{timestamp}.html", html_document(f"{args.product_code} C层广告活动内容", c_html_groups, f"{len(c_html_groups)} 个 L1 广告组，Broad 探索词来自 6-0-3 L1/L2。", show_direct_total=True, enabled_keywords=enabled_c_keywords)),
        ]

    if "D" in args.layers:
        d_campaigns = [
            ("D-01-Top", 300), ("D-01-Os", 200), ("D-01-Pg", 100), ("D-01-All", 0)
        ]
        d_targets = [
            ("Close match", "紧密匹配", "Enabled"),
            ("Loose match", "宽泛匹配", "Paused"),
            ("Substitutes", "替代商品", "Paused"),
            ("Complements", "互补商品", "Paused"),
        ]
        d_txt = []
        d_html = []
        for campaign, modifier in d_campaigns:
            d_txt.extend([f"Campaign：{campaign}", "Campaign状态：ENABLED", f"广告组：{campaign}-Auto", "广告组状态：ENABLED"])
            d_txt.append(f"广告位加价：{modifier}%" if campaign != "D-01-All" else "广告位加价：0%")
            d_txt.append("自动 Target：")
            d_txt.extend(f"{name} ({translation})：{state}" for name, translation, state in d_targets)
            d_txt.append("")
            target_rows = "".join(
                f"<tr><td>{html.escape(name)}</td><td>{html.escape(translation)}</td><td>{state}</td></tr>"
                for name, translation, state in d_targets
            )
            modifier_label = f"位置加价：{modifier}%" if campaign != "D-01-All" else "位置加价：0%"
            d_html.append(
                f"<section><h2>{html.escape(campaign)}</h2><p>Campaign ENABLED · 自动广告组 ENABLED · {modifier_label}</p>"
                f"<table><thead><tr><th>自动 Target</th><th>中文</th><th>预览状态</th></tr></thead>"
                f"<tbody>{target_rows}</tbody></table></section>"
            )
        d_document = (
            f"<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
            f"<title>{html.escape(args.product_code)} D层广告活动内容</title><style>body{{font:16px/1.55 Arial,'Microsoft YaHei',sans-serif;max-width:1000px;margin:30px auto;padding:0 16px;color:#182230}}"
            "section{background:#fff;border:1px solid #dce4ee;border-radius:10px;padding:14px 18px;margin:14px 0}table{border-collapse:collapse;width:100%}td,th{text-align:left;padding:8px;border-bottom:1px solid #edf1f6}th{background:#f7f9fc}</style></head>"
            f"<body><h1>{html.escape(args.product_code)} D层自动投放内容</h1><p>本地内容预览；各活动和 Target 状态须执行前核验。</p>{''.join(d_html)}</body></html>"
        )
        outputs += [
            (output_dir / f"{filename_prefix}_D层_广告活动内容_{timestamp}.txt", "\n".join(d_txt).rstrip() + "\n"),
            (output_dir / f"{filename_prefix}_D层_广告活动内容_{timestamp}.html", d_document),
        ]

    archive_dir = archive_previous_outputs(output_dir, args.product_code, args.layers)
    if archive_dir:
        print(f"Archived previous generated files: {archive_dir}")
    for path, content in outputs:
        print(f"{write_if_safe(path, content, overwrite=args.overwrite)}: {path}")
    print(f"Sources: {mapping_path.name}; {summary_path.name}")
    print(f"A output terms={sum(map(len, a_groups.values()))}; L1 groups={len(roots)}")
    if "A" in args.layers:
        print(f"A terms excluded (>10 words)={a_filtered}")
    if "C" in args.layers:
        print(f"C terms excluded (>10 words)={c_filtered}")


if __name__ == "__main__":
    main()
