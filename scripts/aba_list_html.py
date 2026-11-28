#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""指令 28 清单 HTML 渲染器（通用，跨产品复用）。

职责
----
把「AI 定的选词 + 理由」渲染成一份可直接拿去下载的清单 HTML。
每个关键词自带一键复制按钮，另有批量复制（全部 / 仅优先档），
因为用户的下一步动作就是把这些词粘到 ABA 导出端。

设计原则
--------
* 只渲染，不选词：选词与理由由 AI 写进 picks JSON（业务判断不进脚本）。
* 数字一律来自 JSON 里已算好的值，脚本不做二次计算，避免两处口径。
* 不依赖外网 CDN，纯内联 CSS/JS，file:// 打开也能用（带 execCommand 回退）。

用法
----
    python aba_list_html.py --json picks.json --out <清单.html>

picks.json 结构见函数 ``render`` 的 docstring。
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
  .wrap{max-width:1240px;margin:0 auto;padding:28px 22px 56px}
  header{border-bottom:2px solid var(--ink);padding-bottom:14px;margin-bottom:22px}
  h1{margin:0 0 8px;font-size:22px;letter-spacing:-.2px}
  .meta{color:var(--ink3);font-size:12.5px;display:flex;flex-wrap:wrap;gap:16px}
  .meta b{color:var(--ink2);font-weight:600}
  h2{font-size:16px;margin:34px 0 12px;padding-left:10px;border-left:3px solid var(--accent)}
  h2 .en{color:var(--ink3);font-size:12px;font-weight:400;margin-left:8px}
  p{margin:8px 0}
  .lead{background:var(--accent-soft);border:1px solid #d9e6fa;border-radius:8px;padding:14px 16px;margin:16px 0 6px}
  .lead b{color:var(--accent)}
  .bar{display:flex;flex-wrap:wrap;align-items:center;gap:10px;margin:14px 0 4px}
  .btn{border:1px solid var(--line);background:var(--card);color:var(--ink2);cursor:pointer;
    border-radius:7px;padding:8px 14px;font-size:13px;font-weight:600;line-height:1;
    font-family:inherit;transition:.14s;white-space:nowrap}
  .btn:hover{border-color:var(--accent);color:var(--accent)}
  .btn.primary{background:var(--accent);border-color:var(--accent);color:#fff}
  .btn.primary:hover{background:#1a4f9b;color:#fff}
  .btn.ok{background:var(--ok);border-color:var(--ok);color:#fff}
  .btn.err{background:#fdeaea;border-color:#f0c0c4;color:var(--bad)}
  .hint{color:var(--ink3);font-size:12px}
  table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--line);
    border-radius:8px;overflow:hidden;font-size:13px}
  th{background:#f0f3f8;text-align:left;padding:9px 10px;font-weight:600;color:var(--ink2);
    border-bottom:1px solid var(--line);white-space:nowrap;font-size:12.5px}
  td{padding:9px 10px;border-bottom:1px solid var(--line);vertical-align:top}
  tr:last-child td{border-bottom:none}
  tr.total td{background:#fafbfd;font-weight:600}
  td.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
  .kwcell{white-space:nowrap}
  .kw{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;font-weight:600;color:var(--ink)}
  .mini{margin-left:6px;border:1px solid var(--line);background:#f7f9fc;color:var(--ink3);
    cursor:pointer;border-radius:5px;padding:1px 7px;font-size:11px;line-height:1.5;
    font-family:inherit;transition:.14s;vertical-align:1px}
  .mini:hover{border-color:var(--accent);color:var(--accent);background:#eef4fd}
  .mini.ok{background:var(--ok-soft);border-color:#cbe9d9;color:var(--ok)}
  .mini.err{background:#fdeaea;border-color:#f0c0c4;color:var(--bad)}
  .tag{display:inline-block;padding:1px 7px;border-radius:10px;font-size:11px;white-space:nowrap;
    background:#eef1f6;color:var(--ink2)}
  .tag.sk{background:#e8eefc;color:#2c4f9e}
  .tag.wide{background:#fdf0e4;color:#9a5a12}
  .tag.up{background:#eaf6ef;color:#176b45}
  .tag.warn{background:#fdeaea;color:var(--bad)}
  .tag.todo{background:var(--warn-soft);color:var(--warn);border:1px solid #f2ddc2}
  .tag.done{background:var(--ok-soft);color:var(--ok);border:1px solid #cbe9d9}
  .why{color:var(--ink2);font-size:12.5px;line-height:1.55;min-width:220px}
  .tw{overflow-x:auto;-webkit-overflow-scrolling:touch;border-radius:8px}
  .sub2{color:var(--ink3);font-size:11.5px;font-weight:400}
  .kpi{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:14px 0}
  .kpi div{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px 14px}
  .kpi .lab{font-size:11.5px;color:var(--ink3)}
  .kpi .val{font-size:19px;font-weight:700;margin-top:2px;font-variant-numeric:tabular-nums}
  .kpi .sub{font-size:11.5px;color:var(--ink3);margin-top:2px}
  .acos{font-weight:600;font-variant-numeric:tabular-nums}
  .acos.good{color:var(--ok)} .acos.bad{color:var(--bad)} .acos.mute{color:var(--ink3);font-weight:400}
  .pos{color:var(--ok)} .neg{color:var(--bad)}
  ol.rules{padding-left:20px;margin:10px 0}
  ol.rules li{margin:6px 0}
  .note{background:var(--warn-soft);border:1px solid #f2ddc2;border-radius:8px;padding:11px 14px;
    font-size:12.5px;color:#7a4a12;margin:14px 0}
  .foot{margin-top:36px;padding-top:14px;border-top:1px solid var(--line);color:var(--ink3);font-size:12px}
  code{background:#f1f3f7;padding:1px 5px;border-radius:4px;font-size:12px;
    font-family:ui-monospace,Consolas,monospace}
  @media (max-width:820px){.kpi{grid-template-columns:repeat(2,1fr)}}
"""

JS = """
(function(){
  function fallback(t){
    var ta=document.createElement('textarea');
    ta.value=t; ta.setAttribute('readonly','');
    ta.style.position='fixed'; ta.style.top='-1000px'; ta.style.opacity='0';
    document.body.appendChild(ta);
    ta.select(); ta.setSelectionRange(0,t.length);
    var ok=false;
    try{ ok=document.execCommand('copy'); }catch(e){ ok=false; }
    document.body.removeChild(ta);
    return ok;
  }
  function withTimeout(p, ms){
    return new Promise(function(res, rej){
      var done=false;
      var tid=setTimeout(function(){ if(!done){ done=true; rej(new Error('timeout')); } }, ms);
      p.then(function(v){ if(!done){ done=true; clearTimeout(tid); res(v); } },
             function(e){ if(!done){ done=true; clearTimeout(tid); rej(e); } });
    });
  }
  function copy(t){
    // 先用同步 execCommand（在用户手势内最稳、不依赖权限），失败再试异步剪贴板 API
    if(fallback(t)){ return Promise.resolve(true); }
    if(navigator.clipboard && window.isSecureContext){
      return withTimeout(navigator.clipboard.writeText(t).then(function(){ return true; }), 1500);
    }
    return Promise.reject(new Error('copy failed'));
  }
  function flash(btn, text, ok){
    if(!btn) return;
    var old=btn.textContent, cls=btn.className;
    btn.textContent=text;
    if(ok!==false){ btn.classList.add('ok'); } else { btn.classList.add('err'); }
    setTimeout(function(){ btn.textContent=old; btn.className=cls; }, 2200);
  }
  function rows(){
    return Array.prototype.slice.call(document.querySelectorAll('tr[data-kw]'));
  }
  function pick(sel){
    return rows().filter(function(tr){ return tr.getAttribute('data-tier').indexOf(sel)===0; })
                 .map(function(tr){ return tr.getAttribute('data-kw'); });
  }
  function selectText(el){
    if(!el || !window.getSelection) return;
    try{
      var r=document.createRange(); r.selectNodeContents(el);
      var s=window.getSelection(); s.removeAllRanges(); s.addRange(r);
    }catch(e){}
  }
  document.addEventListener('click', function(e){
    var b=e.target.closest('button'); if(!b) return;
    var t=b.getAttribute('data-copy');
    if(t!==null){
      copy(t).then(function(){ flash(b,'已复制'); })
             .catch(function(){ flash(b,'复制失败',false); selectText(b.parentNode.querySelector('.kw')); });
      return;
    }
    var act=b.getAttribute('data-batch');
    if(act){
      var list;
      if(act==='all'){ list=rows().map(function(tr){ return tr.getAttribute('data-kw'); }); }
      else if(act==='pri'){ list=pick('P0').concat(pick('P1')); }
      else { list=rows().map(function(tr){ return tr.getAttribute('data-kw'); }); }
      if(!list.length) return;
      copy(list.join('\\n')).then(function(){ flash(b,'已复制 '+list.length+' 个词'); })
                         .catch(function(){ flash(b,'复制失败',false); });
    }
  });
})();
"""


def esc(s) -> str:
    return H.escape(str(s), quote=True)


def render(d: dict) -> str:
    """d['meta'] / d['lead'] / d['kpi'] / d['picks'] / d['families'] / d['rules'] / d['notes']"""
    m = d["meta"]
    code = m["code"]

    # 第二节标题随状态切换：全下齐后不该再写「要下载的」（2026-11-03 用户定「两份报告」后）
    _picks = d.get("picks", [])
    # 表现列周期标签：默认 14 天（历史口径），{Code} 首跑因只有 30 天词级数据而传 meta.perf_label="30天"
    perf_lab = m.get("perf_label", "14天")
    _done = _picks and all(p.get("status") == "已下载" for p in _picks)
    sec2_title = "已下载的" if _done else "要下载的"

    kpi_html = "".join(
        f'<div><div class="lab">{esc(a)}</div><div class="val">{esc(b)}</div>'
        f'<div class="sub">{esc(c)}</div></div>'
        for a, b, c in d.get("kpi", [])
    )

    rows = []
    for i, p in enumerate(d["picks"], 1):
        tier, kw = p["tier"], p["kw"]
        tag_cls = p.get("tag_cls") or (
            "tag sk" if tier.startswith("P0") else
            "tag up" if "赚" in tier else
            "tag wide" if "钱包" in tier else "tag")
        status = p.get("status", "待下载")
        st_cls = "tag done" if status == "已下载" else "tag todo"
        rows.append(
            f'<tr data-kw="{esc(kw)}" data-tier="{esc(tier)}">'
            f'<td class="num">{i}</td>'
            f'<td><span class="{tag_cls}">{esc(tier)}</span></td>'
            f'<td class="kwcell"><span class="kw">{esc(kw)}</span>'
            f'<button class="mini" data-copy="{esc(kw)}" title="复制「{esc(kw)}」">复制</button></td>'
            f'<td class="num">{esc(p.get("vol","—"))}</td>'
            f'<td class="num {"neg" if p.get("growth",0) < 0 else "pos"}">{esc(p.get("growth_txt","—"))}</td>'
            f'<td class="num">{esc(p.get("ora","—"))}</td>'
            f'<td class="num">{esc(p.get("adv","—"))}</td>'
            f'<td class="num">{esc(p.get("perf_imp","—"))}</td>'
            f'<td class="num">{esc(p.get("perf_cost","—"))}</td>'
            f'<td class="num"><span class="acos {p.get("acos_cls","mute")}">{esc(p.get("acos","—"))}</span></td>'
            f'<td class="why">{p.get("why","")}{p.get("warn","")}</td>'
            f'<td><span class="{st_cls}">{esc(status)}</span></td>'
            "</tr>"
        )

    fam_rows, fam_total = [], ""
    for r in d.get("families", {}).get("rows", []):
        zero_sales = not r.get("v")
        cls = "bad" if zero_sales else ("good" if r["acos"] <= r.get("bep", 49.26) else "bad")
        acos_cell = "— <span class=\"sub2\">0 单</span>" if zero_sales else f'{r["acos"]:.1f}%'
        fam_rows.append(
            "<tr>"
            f'<td><b>{esc(r["name"])}</b><div class="sub2">{esc(r.get("desc",""))}</div></td>'
            f'<td class="num">{r["n"]}</td><td class="num">{r["o"]}</td>'
            f'<td class="num">${r["c"]:.2f}</td><td class="num">${r["v"]:.2f}</td>'
            f'<td class="num"><span class="acos {cls}">{acos_cell}</span></td>'
            "</tr>"
        )
    t = d.get("families", {}).get("total")
    if t:
        fam_total = (
            '<tr class="total">'
            f'<td><b>{esc(t.get("name","全词合计"))}</b></td><td class="num">{t["n"]}</td>'
            f'<td class="num">{t["o"]}</td><td class="num">${t["c"]:.2f}</td>'
            f'<td class="num">${t["v"]:.2f}</td>'
            f'<td class="num"><span class="acos bad">{t["acos"]:.1f}%</span></td></tr>'
        )

    rules = "".join(f"<li>{r}</li>" for r in d.get("rules", []))
    notes_l = d.get("notes", [])
    notes = ""
    if notes_l:
        notes = '<div class="note">' + "<br>".join(notes_l) + "</div>"

    total = len(d["picks"])
    pri = len([p for p in d["picks"] if p["tier"].startswith(("P0", "P1"))])

    # 词族亏损表是可选章节：产品还没有 14 天搜索词口径数据时（如首轮、新品），
    # 空表会让读者误以为「查了但没数据」，因此整段省略并只留一句口径说明。
    fam_note = d.get("families", {}).get("note", "")
    if fam_rows:
        sec_fam_html = f"""
<h2>三、为什么是这 {total} 个：先看清钱亏在哪<span class="en">{esc(d.get("families",{}).get("sub","14 天搜索词按词族聚合"))}</span></h2>
<div class="tw">
<table>
  <thead>
    <tr><th>词族</th><th>词数</th><th>订单</th><th>花费</th><th>销售额</th><th>ACOS</th></tr>
  </thead>
  <tbody>
{chr(10).join(fam_rows)}
{fam_total}
  </tbody>
</table>
</div>
{fam_note}
"""
        n_rule, n_caveat = 4, 5
    else:
        sec_fam_html = f"""
<h2>三、为什么是这 {total} 个<span class="en">选词依据</span></h2>
<div class="note"><b>本产品暂无 14 天搜索词口径数据，词族亏损拆解本次未生成。</b>
{fam_note or "该产品尚未跑过指令 20/25（搜索词全量），或首次建库前无逐词表现。"}
本次选词依据改为「ERP 自然/广告排名 + 词池体量 + 产品形态与卖点匹配」，逐词理由见上表「为什么是它」，口径见第四节。</div>
"""
        n_rule, n_caveat = 4, 5

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{esc(code)} ABA 核心词下载清单（指令 28）</title>
<style>{CSS}</style>
</head>
<body>
<div class="wrap">

<header>
  <h1>{esc(code)} {esc(m.get("product_name",""))} · ABA 核心词下载清单</h1>
  <div class="meta">
    <span>指令 <b>651，28，{esc(code)}</b></span>
    <span>产品 <b>{esc(code)}</b>（ERP {esc(m.get("pro_id",""))}）</span>
    <span>站点 <b>{esc(m.get("market","美国"))}</b>　ASIN <b>{esc(m.get("asin",""))}</b></span>
    <span>版本 <b>{esc(m.get("ver",""))}</b></span>
    <span>生成 <b>{esc(m.get("now",""))}</b></span>
  </div>
</header>

<div class="lead">{d.get("lead","")}</div>

<h2>一、现状<span class="en">选词前先看约束</span></h2>
<div class="kpi">{kpi_html}</div>

<h2>二、{sec2_title} {total} 个词<span class="en">按优先级排序，理由逐条给出</span></h2>
<div class="bar">
  <button class="btn primary" data-batch="all">复制全部 {total} 个词</button>
  <button class="btn" data-batch="pri">只复制优先 {pri} 个（P0+P1）</button>
  <span class="hint">每个词右侧也有独立「复制」。批量复制为一行一个，可直接粘进 ABA 导出端。</span>
</div>
<div class="tw">
<table>
  <thead>
    <tr>
      <th>#</th><th>优先级</th><th>词</th><th>ERP月搜</th><th>30天增长</th>
      <th>自然排名</th><th>广告排名</th><th>{esc(perf_lab)}曝光/点击</th><th>{esc(perf_lab)}花费/单</th><th>{esc(perf_lab)}ACOS</th>
      <th>为什么是它</th><th>状态</th>
    </tr>
  </thead>
  <tbody>
{chr(10).join(rows)}
  </tbody>
</table>
</div>
<p class="sub2">自然排名 / 广告排名为 ERP <code>RankOra</code> / <code>RankAdv</code> 快照（越小越好，0 = 当前无排名）；{esc(perf_lab)}表现取自 {esc(m.get("window","搜索词报告区间"))}。</p>

{sec_fam_html}
<h2>四、下载规范（照这个做，数据才能直接进分析）</h2>
<ol class="rules">{rules}</ol>

<h2>五、口径说明<span class="en">读这份清单前必须知道</span></h2>
<ol class="rules">{d.get("caveats","")}</ol>

{notes}

<div class="foot">{d.get("foot","")}</div>

</div>
<script>{JS}</script>
</body>
</html>
"""


def main() -> int:
    ap = argparse.ArgumentParser(description="指令 28 清单 HTML 渲染器（带关键词一键复制）")
    ap.add_argument("--json", required=True, help="picks JSON 路径")
    ap.add_argument("--out", required=True, help="输出 HTML 路径")
    args = ap.parse_args()

    d = json.loads(Path(args.json).read_text(encoding="utf-8"))
    html = render(d)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(html, encoding="utf-8")
    print(f"[html] {out}  {len(html.encode('utf-8')):,} bytes  picks={len(d['picks'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
