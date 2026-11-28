#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""指令 28 第二轮「下完后报告」HTML 渲染器（通用，跨产品复用）。

职责
----
把「ABA 十词周序列已算好的指标」渲染成一份固定的九节走势报告：
① 结论 ② 峰值日历 ③ 季节形态（月热度指数） ④ 同期对齐 ⑤ 爬坡周数
⑥ 逐周实况 ⑦ 谁在吃流量 ⑧ 预算节奏表 ⑨ 口径、纠错与限制

设计原则
--------
* **只渲染、不计算**：所有数字由取数脚本算好写进 JSON（见 ``scripts/aba_trend_stats.py``），
  脚本不做二次计算，避免两处口径打架。
* 不依赖外网 CDN，纯内联 CSS/JS，``file://`` 打开可用。
* 表格横向溢出走 ``.tw`` 容器内滚动，不撑破页面。

用法
----
    python aba_trend_html.py --json trend.json --out <报告.html>

JSON 结构
---------
``meta``      code / title / ver / now / market / window / source_n / product
``lead``      一句话结论（纯文本，渲染时转义）
``kpi``       [[标签, 值, 副标], ...] 3~5 组
``findings``  [[标题, 正文], ...] 结论分条
``peaks``     [{kw, family, vol, ora, adv, peak25, peak26, cur, yoy, vs_peak, ramp, t3}]
              peak24/peak25/peak26/cur = [MM-DD 或 YYYY-MM-DD, rank]
``monthly``   [{kw, idx: {"2025-01": 62, ...}}]  100 = 该词最好月
``weeks``     [week_start, ...]（升序）
``weekly``    {kw: [rank, ...]}  与 weeks 等长，缺失用 null
``highlight`` {peak: [周起, ...], cold: [周起, ...], now: "YYYY-MM-DD"}
``asins``     [{asin, n, words, title}]
``own``       {asin: 进前三次数}
``cadence``   [{phase, window, rel, action, budget}]
``rules``     [口径条目, ...]
``caveats``   [纠错/限制条目, ...]
``foot``      页脚说明
"""

from __future__ import annotations

import argparse
import html as H
import json
from pathlib import Path

CSS = """
  :root{
    --bg:#f6f7f9; --card:#ffffff; --ink:#1b2230; --ink2:#4a5468; --ink3:#8b95a7;
    --line:#e3e7ee; --accent:#1f5fb8; --accent-soft:#eef4fd;
    --warn:#b4530a; --warn-soft:#fff6ea; --ok:#0f7a4d; --ok-soft:#eefaf3; --bad:#b02a37;
  }
  *{box-sizing:border-box}
  body{margin:0;background:var(--bg);color:var(--ink);
    font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;
    font-size:14px;line-height:1.65;-webkit-font-smoothing:antialiased}
  .wrap{max-width:1260px;margin:0 auto;padding:28px 22px 56px}
  header{border-bottom:2px solid var(--ink);padding-bottom:14px;margin-bottom:22px}
  h1{margin:0 0 8px;font-size:22px;letter-spacing:-.2px}
  .meta{color:var(--ink3);font-size:12.5px;display:flex;flex-wrap:wrap;gap:6px 16px}
  .meta b{color:var(--ink2);font-weight:600}
  h2{font-size:16px;margin:36px 0 12px;padding-left:10px;border-left:3px solid var(--accent)}
  h2 .en{color:var(--ink3);font-size:12px;font-weight:400;margin-left:8px}
  h3{font-size:13.5px;margin:20px 0 8px;color:var(--ink2)}
  p{margin:8px 0}
  .lead{background:var(--accent-soft);border:1px solid #d9e6fa;border-radius:8px;padding:14px 16px;margin:16px 0 6px;font-size:14.5px}
  .lead b{color:var(--accent)}
  .kpi{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin:16px 0 4px}
  .kpi div{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:11px 13px}
  .kpi .lab{font-size:11.5px;color:var(--ink3)}
  .kpi .val{font-size:19px;font-weight:700;margin-top:2px;font-variant-numeric:tabular-nums;letter-spacing:-.3px}
  .kpi .sub{font-size:11.5px;color:var(--ink3);margin-top:2px}
  ol.find{padding-left:20px;margin:12px 0}
  ol.find li{margin:8px 0}
  ol.find b{color:var(--ink)}
  .tw{overflow-x:auto;-webkit-overflow-scrolling:touch;border:1px solid var(--line);border-radius:8px}
  table{width:100%;border-collapse:collapse;background:var(--card);font-size:13px}
  th{background:#f0f3f8;text-align:left;padding:8px 10px;font-weight:600;color:var(--ink2);
    border-bottom:1px solid var(--line);white-space:nowrap;font-size:12.5px;position:sticky;top:0;z-index:1}
  td{padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:middle;white-space:nowrap}
  tr:last-child td{border-bottom:none}
  td.num{text-align:right;font-variant-numeric:tabular-nums}
  .kw{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-weight:600}
  .tag{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;white-space:nowrap;background:#eef1f6;color:var(--ink2)}
  .tag.sk{background:#e8eefc;color:#2c4f9e}
  .tag.wal{background:#fdf0e4;color:#9a5a12}
  .tag.belt{background:#fdeaea;color:var(--bad)}
  .tag.adj{background:#eefaf3;color:#176b45}
  .pk{font-weight:700;color:var(--accent)}
  .cold{color:var(--ink3)}
  .good{color:var(--ok)} .bad{color:var(--bad)}
  tr.peakrow td{background:#d8e6fa}
  tr.coldrow td{background:#fdeedd}
  tr.nowrow td{background:#e6eaf2;font-weight:700}
  .heat{text-align:center;font-variant-numeric:tabular-nums;padding:6px 4px;font-size:12px}
  .note{background:var(--warn-soft);border:1px solid #f2ddc2;border-radius:8px;padding:11px 14px;
    font-size:12.5px;color:#7a4a12;margin:14px 0}
  .note b{color:#8a4a08}
  .okbox{background:var(--ok-soft);border:1px solid #cbe9d9;border-radius:8px;padding:11px 14px;
    font-size:12.5px;color:#155e3d;margin:14px 0}
  ol.rules{padding-left:20px;margin:10px 0}
  ol.rules li{margin:6px 0;color:var(--ink2);font-size:13px}
  .foot{margin-top:38px;padding-top:14px;border-top:1px solid var(--line);color:var(--ink3);font-size:12px}
  code{background:#f1f3f7;padding:1px 5px;border-radius:4px;font-size:12px;font-family:ui-monospace,Consolas,monospace}
  .legend{display:flex;gap:14px;flex-wrap:wrap;color:var(--ink3);font-size:12px;margin:8px 0 0}
  .legend i{display:inline-block;width:10px;height:10px;border-radius:2px;margin-right:4px;vertical-align:-1px}
  @media (max-width:900px){.kpi{grid-template-columns:repeat(2,1fr)}}
"""


def esc(s) -> str:
    return H.escape(str(s), quote=True)


ALLOWED = {"&lt;b&gt;": "<b>", "&lt;/b&gt;": "</b>",
           "&lt;code&gt;": "<code>", "&lt;/code&gt;": "</code>",
           "&lt;br&gt;": "<br>"}


def rich(s) -> str:
    """先整体转义，再只放行白名单标签 + 反引号转 <code>，避免注入又被当成纯文本。"""
    out = esc(s)
    for k, v in ALLOWED.items():
        out = out.replace(k, v)
    # 成对反引号 → <code>
    parts = out.split("`")
    if len(parts) > 2:
        buf = [parts[0]]
        for i, seg in enumerate(parts[1:], start=1):
            buf.append(f"<code>{seg}</code>" if i % 2 == 1 else seg)
        out = "".join(buf)
    return out


def heat_color(idx: int) -> str:
    """月热度指数 → 底色（100 最好=深蓝，越小越浅）。"""
    if idx is None:
        return "#fbfcfd"
    v = max(0, min(100, idx))
    # 从 #f7f9fc 到 #b9cdf0 线性
    r = int(247 + (185 - 247) * v / 100)
    g = int(249 + (205 - 249) * v / 100)
    b = int(252 + (240 - 252) * v / 100)
    return f"rgb({r},{g},{b})"


def fmt_rank(v):
    """整数千分位；浮点先取整（ERP 月搜等字段可能是 11875.0，不能显示成 11,875.0）。"""
    if v is None:
        return "—"
    try:
        v = int(float(v))
    except (TypeError, ValueError):
        return "—"
    if v == 0:
        return "—"
    return f"{v:,}"


def render(d: dict) -> str:
    m = d["meta"]

    kpi_html = "".join(
        f'<div><div class="lab">{esc(a)}</div><div class="val">{esc(b)}</div>'
        f'<div class="sub">{esc(c)}</div></div>'
        for a, b, c in d.get("kpi", [])
    )

    findings = "".join(f"<li><b>{rich(x[0])}</b>　{rich(x[1])}</li>" for x in d.get("findings", []))

    # ---- 二、峰值日历 ----
    fam_tag = {"骨架": "sk", "钱包链": "wal", "腰带链": "belt", "相邻支线": "adj"}
    peak_rows = []
    for r in d.get("peaks", []):
        def cell(p, bold=False):
            if not p:
                return '<td class="num">—</td>'
            klass = "num pk" if bold else "num"
            return '<td class="%s">%s<br><span class="cold">#%s</span></td>' % (
                klass, esc(p[0]), fmt_rank(p[1]))

        yoy = r.get("yoy")
        yoy_txt = "—" if yoy is None else "%.2f×" % yoy
        if yoy is None:
            yoy_cls = ""
        elif yoy < 0.95:
            yoy_cls = "good"
        elif yoy > 1.15:
            yoy_cls = "bad"
        else:
            yoy_cls = ""
        vsp = r.get("vs_peak")
        vsp_txt = "—" if vsp is None else "%.2f×" % vsp
        ramp = r.get("ramp")
        if ramp is None:
            ramp_txt = "—"
        elif ramp > 0:
            ramp_txt = "%d 周" % ramp
        else:
            ramp_txt = "同周起爆"
        cur = r.get("cur")
        if cur:
            cur_html = '<td class="num">%s<br><span class="cold">#%s</span></td>' % (
                esc(cur[0][5:]), fmt_rank(cur[1]))
        else:
            cur_html = '<td class="num">—</td>'
        fam = r.get("family", "")
        stable = r.get("stable")
        t3 = r.get("t3")
        tds = [
            '<td class="kw">%s</td>' % esc(r["kw"]),
            '<td><span class="tag %s">%s</span></td>' % (fam_tag.get(fam, ""), esc(fam)),
            '<td class="num">%s</td>' % fmt_rank(r.get("vol")),
            '<td class="num">%s</td>' % fmt_rank(r.get("ora")),
            cell(r.get("peak24")),
            cell(r.get("peak25")),
            cell(r.get("peak26"), bold=True),
            cur_html,
            '<td class="num %s">%s</td>' % (yoy_cls, yoy_txt),
            '<td class="num">%s</td>' % vsp_txt,
            '<td class="num">%s</td>' % ramp_txt,
            '<td class="num">%s</td>' % ("—" if t3 is None else t3),
            '<td><span class="tag %s">%s</span></td>' % (
                "adj" if stable else "belt", "两年同周" if stable else "两年不一致"),
        ]
        peak_rows.append("<tr>" + "".join(tds) + "</tr>")

    # ---- 三、月热度指数 ----
    months = [f"{mm:02d}" for mm in range(1, 13)]
    heat_rows = []
    for r in d.get("monthly", []):
        idx = r.get("idx", {})
        cells25 = "".join(
            f'<td class="heat" style="background:{heat_color(idx.get("2025-" + mm))}">'
            f'{idx.get("2025-" + mm, "—")}</td>' for mm in months)
        cells26 = "".join(
            f'<td class="heat" style="background:{heat_color(idx.get("2026-" + mm))}">'
            f'{idx.get("2026-" + mm, "—")}</td>' for mm in months)
        heat_rows.append(
            f'<tr><td class="kw">{esc(r["kw"])}</td>{cells25}'
            '<td style="border-left:2px solid #cdd5e2"></td>'
            f'{cells26}</tr>')

    # ---- 六、逐周实况 ----
    weeks = d.get("weeks", [])
    weekly = d.get("weekly", {})
    hl = d.get("highlight", {})
    peak_set = set(hl.get("peak", []))
    cold_set = set(hl.get("cold", []))
    now = hl.get("now")
    wcols = list(weekly.keys())
    wk_rows = []
    for i, wk in enumerate(weeks):
        cls = ""
        if wk in peak_set:
            cls = ' class="peakrow"'
        elif wk in cold_set:
            cls = ' class="coldrow"'
        elif wk == now:
            cls = ' class="nowrow"'
        cells = []
        for k in wcols:
            arr = weekly[k]
            v = arr[i] if i < len(arr) else None
            if v is None:
                cells.append('<td class="num cold">—</td>')
            else:
                # 该词全期最优做基准，本格 ≤1.3 倍高亮
                base = min([x for x in arr if x] or [1])
                hot = v <= base * 1.15
                cells.append(f'<td class="num{" pk" if hot else ""}">{v:,}</td>')
        wk_rows.append(f"<tr{cls}><td>{esc(wk[5:])}</td>{''.join(cells)}</tr>")

    # ---- 五、爬坡 ----
    ramp_rows = "".join(
        f'<tr><td class="kw">{esc(r["kw"])}</td>'
        f'<td class="num">{esc(r["peak26"][0]) if r.get("peak26") else "—"}</td>'
        f'<td class="num">{fmt_rank(r["peak26"][1]) if r.get("peak26") else "—"}</td>'
        f'<td class="num">{"—" if r.get("ramp") is None else r["ramp"]}</td>'
        f'<td>{esc(r.get("ramp_note", ""))}</td></tr>'
        for r in d.get("ramps", []))

    # ---- 七、ASIN ----
    asin_rows = "".join(
        f'<tr><td class="kw">{esc(a["asin"])}</td><td class="num">{a["n"]}</td>'
        f'<td class="num">{a["words"]}/10</td>'
        f'<td style="white-space:normal;color:var(--ink2);font-size:12.5px">{esc(a["title"])}</td></tr>'
        for a in d.get("asins", []))

    # ---- 八、预算节奏 ----
    cad_rows = "".join(
        f'<tr><td><b>{esc(x["phase"])}</b></td><td>{esc(x["window"])}</td>'
        f'<td class="num">{esc(x["rel"])}</td>'
        f'<td style="white-space:normal">{esc(x["action"])}</td>'
        f'<td style="white-space:normal;color:var(--ink2)">{esc(x["budget"])}</td></tr>'
        for x in d.get("cadence", []))

    # ---- 四、同期对齐 ----
    def _yoy_row(x) -> str:
        """yoy 可能为 None（该词样本不足 104 周 / 缺去年同周），须容错。"""
        y = x.get("yoy")
        if y is None:
            yoy_cell = '<td class="num">—</td>'
        else:
            cls = "good" if y < 0.95 else ("bad" if y > 1.15 else "")
            yoy_cell = f'<td class="num {cls}">{y:.2f}×</td>'
        return (
            f'<tr><td class="kw">{esc(x["kw"])}</td>'
            f'<td class="num">{fmt_rank(x["cur"])}</td>'
            f'<td class="num">{fmt_rank(x["ly"])}</td>'
            f'{yoy_cell}'
            f'<td>{esc(x["read"])}</td></tr>'
        )

    yoy_rows = "".join(_yoy_row(x) for x in d.get("yoy_rows", []))

    rules = "".join(f"<li>{rich(x)}</li>" for x in d.get("rules", []))
    caveats = "".join(f"<li>{rich(x)}</li>" for x in d.get("caveats", []))

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{esc(m["code"])} V{m["ver"]} 指令28 ABA十词走势与季节归属</title>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">
<header>
  <h1>{esc(m["title"])}</h1>
  <div class="meta">
    <span><b>产品</b> {esc(m.get("product", ""))}（{esc(m["code"])}）</span>
    <span><b>站点</b> {esc(m.get("market", "US"))}</span>
    <span><b>版本</b> V{m["ver"]:03d}</span>
    <span><b>统计周期</b> {esc(m["window"])}</span>
    <span><b>数据源</b> {esc(m.get("source_n", ""))}</span>
    <span><b>生成时间</b> {esc(m["now"])}</span>
  </div>
</header>

<div class="lead">{rich(d.get("lead", ""))}</div>
<div class="kpi">{kpi_html}</div>

<h2>一、结论<span class="en">Findings</span></h2>
<ol class="find">{findings}</ol>

<h2>二、十词峰值日历<span class="en">Peak calendar</span></h2>
<p class="cold" style="font-size:12.5px">按 2026 季峰值时间排序。底色标「峰值周 + 该周 ABA 排名」，
排名越小越热。倍数口径：<code>同期对齐</code> &lt;1 表示今年比去年热，&gt;1 表示更冷。</p>
<div class="tw"><table>
<thead><tr>
  <th>关键词</th><th>词族</th><th>ERP月搜</th><th>自然排名</th>
  <th>2024 峰</th><th>2025 峰</th><th>2026 峰</th><th>当前<br>（10-25）</th>
  <th>今年/去年<br>同周</th><th>当前<br>/峰值</th><th>爬坡</th><th>前三<br>集中度%</th><th>峰期<br>一致性</th>
</tr></thead>
<tbody>{''.join(peak_rows)}</tbody>
</table></div>
<div class="legend">
  <span><i style="background:#e8eefc"></i>骨架词（裤链族）</span>
  <span><i style="background:#fdf0e4"></i>钱包链</span>
  <span><i style="background:#fdeaea"></i>腰带链</span>
  <span><i style="background:#eefaf3"></i>相邻支线</span>
  <span>爬坡 = 峰值前首次进入峰值 1.5 倍以内的周数</span>
</div>

<h2>三、季节形态：月热度指数<span class="en">Seasonality</span></h2>
<p class="cold" style="font-size:12.5px">每词取当年该月周排名均值，除以该词全年最好月，得指数（<b>100 = 该词最热月</b>）。
横轴左段 2025、右段 2026。指数越低颜色越浅＝越冷。</p>
<div class="tw"><table>
<thead><tr><th rowspan="2">关键词</th><th colspan="12" style="text-align:center">2025</th>
<th rowspan="2" style="background:#f0f3f8"></th><th colspan="12" style="text-align:center">2026</th></tr>
<tr>{''.join(f'<th class="heat">{mm}</th>' for mm in months)}
<th style="background:#f0f3f8"></th>{''.join(f'<th class="heat">{mm}</th>' for mm in months)}</tr></thead>
<tbody>{''.join(heat_rows)}</tbody>
</table></div>

<h2>四、同期对齐：今年 vs 去年<span class="en">Year over year</span></h2>
<p class="cold" style="font-size:12.5px">取日历最近周（容差 ≤4 天）：今年 <code>2026-10-25</code> 对去年 <code>2025-10-26</code>。
倍数 = 今年排名 ÷ 去年排名，<b>&lt;1 今年更热、&gt;1 今年更冷</b>。</p>
<div class="tw"><table>
<thead><tr><th>关键词</th><th>今年排名</th><th>去年排名</th><th>倍数</th><th>判读</th></tr></thead>
<tbody>{yoy_rows}</tbody>
</table></div>

<h2>五、爬坡周数：钱要提前几周布<span class="en">Ramp</span></h2>
<p class="cold" style="font-size:12.5px">从 2026 季峰值周往前数，第一个「排名劣于峰值 1.5 倍」的周即爬坡起点。
周数越短＝起量越陡，越需要在峰值前把预算放到位。</p>
<div class="tw"><table>
<thead><tr><th>关键词</th><th>2026 峰值周</th><th>峰值排名</th><th>爬坡周数</th><th>含义</th></tr></thead>
<tbody>{ramp_rows}</tbody>
</table></div>

<h2>六、逐周实况（2026）<span class="en">Weekly actuals</span></h2>
<p class="cold" style="font-size:12.5px">深蓝＝该词自身最优周（≤1.15 倍）；<span style="background:#d8e6fa;padding:0 4px">蓝底行</span>＝峰值周，
<span style="background:#fdeedd;padding:0 4px">橙底行</span>＝observed 最冷段，<span style="background:#e6eaf2;padding:0 4px">灰底行</span>＝当前周。</p>
<div class="tw"><table>
<thead><tr><th>周起</th>{''.join(f'<th>{esc(k)}</th>' for k in wcols)}</tr></thead>
<tbody>{''.join(wk_rows)}</tbody>
</table></div>

<h2>七、谁在吃流量<span class="en">Who owns the clicks</span></h2>
<p class="cold" style="font-size:12.5px">近 12 个月（2025-10 起）十词前三名出现次数，共 {esc(d.get("asin_total", ""))} 个 ASIN 进过前三。
<b>我们自己（{esc(", ".join(d.get("own", {}).keys()))}）进前三次数 = {esc(sum(d.get("own", {}).values()))}</b>。</p>
<div class="tw"><table>
<thead><tr><th>ASIN</th><th>进前三次数</th><th>覆盖词数</th><th>标题（截断）</th></tr></thead>
<tbody>{asin_rows}</tbody>
</table></div>
{("<div class='note'><b>关键：</b>" + rich(d["asin_note"]) + "</div>") if d.get("asin_note") else ""}

<h2>八、预算节奏表<span class="en">Budget cadence</span></h2>
<div class="tw"><table>
<thead><tr><th>阶段</th><th>时间窗</th><th>相对峰值<br>排名倍数</th><th>动作</th><th>预算口径</th></tr></thead>
<tbody>{cad_rows}</tbody>
</table></div>
{("<div class='note'>" + rich(d["cadence_note"]) + "</div>") if d.get("cadence_note") else ""}

<h2>九、口径、纠错与限制<span class="en">Method &amp; caveats</span></h2>
<h3>口径</h3>
<ol class="rules">{rules}</ol>
<h3>纠错与限制</h3>
<ol class="rules">{caveats}</ol>

<div class="foot">{esc(d.get("foot", ""))}</div>
</div>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser(description="指令 28 走势报告渲染器")
    ap.add_argument("--json", required=True, help="统计脚本产出的 trend.json")
    ap.add_argument("--out", required=True, help="输出 HTML 路径")
    args = ap.parse_args()

    d = json.loads(Path(args.json).read_text(encoding="utf-8"))
    html = render(d)
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(html, encoding="utf-8")
    print(f"[ok] {args.out}  ({len(html):,} chars)")


if __name__ == "__main__":
    main()
