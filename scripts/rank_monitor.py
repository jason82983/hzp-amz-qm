# -*- coding: utf-8 -*-
"""指令 27：自然排名监控（ERP SQL Server，只读）。

数据源（唯一来源，不是领星也不是优麦云）：
- ``dbo.PickPwKView``     当前快照，一词一行，``RankOra``=自然排名、``RankAdv``=广告排名、
                          ``SearchVolume30``=30 日月搜索量；``RankOra=0`` 表示无自然排名。
- ``dbo.PickPwKRankLog``  历史快照，按 ``PwId`` 关联 ``PickPwKView.Id``，按 ``RecordDate`` 逐日存一份。

用法：
    python rank_monitor.py --product-code {Code}                    # 终端文本报表
    python rank_monitor.py --product-code {Code} --html             # 另出 HTML 并归档
    python rank_monitor.py --product-code {Code} --baseline-date 2026-10-18 --min-delta 10

口径要点（写进 SKILL 指令 27，不得擅改）：
1. 「前进/后退」= 基准快照排名 − 当前排名，正数为前进（名次数值变小）。基准默认取**最早有快照的那一天**，
   不是推广起始日；基准日之前无记录，报告中必须写明。
2. 基准有排名、当前 ``RankOra=0`` 记「掉出榜单」，不参与数值涨跌；基准无、当前有记「新进入」。
3. 月搜索量 ``SearchVolume30`` 缺失按 0 处理但要在缺口里点名，不得当成「搜索量为 0」结论。
4. 快照天数不足（<7 天）或日历有断档时，变化方向可信、单日精确涨跌不可信，报告必须提示。

凭证：SQL 密码只从环境变量 ``ERP_SQLSERVER_PASSWORD`` 读，不落盘、不进日志。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import naming  # noqa: E402

CONFIG_PATH = Path(r"{PRODUCT_ROOT}/01_公共资料/03_系统配置/sql-server-erp-connection.json")
PRODUCT_BASE = Path(r"{PRODUCT_ROOT}")
PRODUCT_ROOTS = ("03_已上架产品", "00_OtherSPro")
REPORT_SUBDIR = Path("06_SKILL分析报告") / "6-5-1_广告直操运营"
DATA_SUBDIR = "数据源"
INSTRUCTION = 27
MARKET = "US"

# 宽楦视野分组：命中任一关键词即归入 wide 系（与 {Code} 产品定位一致，可用 --bucket 覆盖）
DEFAULT_BUCKET = "wide,toe box,2e,4e,extra wide"


# --------------------------------------------------------------------------- #
# 产品定位与连接
# --------------------------------------------------------------------------- #
def resolve_product_root(code: str, explicit: str | None) -> Path:
    if explicit:
        root = Path(explicit)
        if not root.is_dir():
            raise SystemExit(f"[ERR] 产品目录不存在：{root}")
        return root
    hits: list[Path] = []
    for sub in PRODUCT_ROOTS:
        base = PRODUCT_BASE / sub
        if not base.is_dir():
            continue
        hits.extend(p for p in base.glob(f"{code} *") if p.is_dir())
        if not hits:
            hits.extend(p for p in base.glob(f"{code}*") if p.is_dir())
        if hits:
            break
    if not hits:
        raise SystemExit(f"[ERR] 在 {PRODUCT_BASE} 的两个产品根下都没找到 {code}，请用 --product-root 指定")
    return sorted(hits)[0]


def read_pro_id(product_root: Path, code: str, explicit: int | None) -> int:
    if explicit:
        return int(explicit)
    card = product_root / f"{code}_00_产品固定信息.md"
    if not card.exists():
        raise SystemExit(f"[ERR] 缺少固定信息文件：{card}，无法解析 ERP 产品编号，请用 --pro-id 指定")
    text = card.read_text(encoding="utf-8", errors="ignore")
    patterns = (
        r"ERP\s*产品编号\s*\|\s*(\d+)",
        r"ERP\s*产品编号\s*[:：]\s*(\d+)",
        r"ProId\s*[:：|]\s*(\d+)",
    )
    for pat in patterns:
        m = re.search(pat, text)
        if m:
            return int(m.group(1))
    raise SystemExit(f"[ERR] {card.name} 里没有「ERP 产品编号」字段，请用 --pro-id 指定")


def connect():
    if not CONFIG_PATH.exists():
        raise SystemExit(f"[ERR] 找不到连接配置：{CONFIG_PATH}")
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    pwd = os.environ.get("ERP_SQLSERVER_PASSWORD")
    if not pwd:
        raise SystemExit("[ERR] 缺少环境变量 ERP_SQLSERVER_PASSWORD（密码不落盘，必须由环境注入）")
    try:
        import pyodbc
    except ImportError:
        raise SystemExit("[ERR] 未安装 pyodbc：pip install pyodbc")
    cs = (
        f"DRIVER={{{cfg['driver']}}};SERVER={cfg['server']},{cfg['port']};"
        f"DATABASE={cfg['database']};UID={cfg['username']};PWD={pwd};"
        f"Encrypt=yes;TrustServerCertificate=yes;"
    )
    return pyodbc.connect(cs, timeout=30), cfg


# --------------------------------------------------------------------------- #
# 取数
# --------------------------------------------------------------------------- #
def fetch_snapshot(cur, pro_id: int) -> list[dict]:
    cur.execute(
        """
        SELECT Id, Keyword, KeywordCn, RankOra, RankAdv, SearchVolume30,
               RecordDate, UpdateTime, AmzSiteNo
        FROM dbo.PickPwKView WHERE ProId = ?
        ORDER BY RankOra ASC, Keyword ASC
        """,
        pro_id,
    )
    cols = [d[0] for d in cur.description]
    rows = []
    for r in cur.fetchall():
        row = dict(zip(cols, r))
        row["RankOra"] = int(row["RankOra"] or 0)
        row["RankAdv"] = int(row["RankAdv"] or 0)
        row["SearchVolume30"] = int(row["SearchVolume30"] or 0)
        row["RecordDate"] = str(row["RecordDate"])[:10]
        row["UpdateTime"] = str(row["UpdateTime"])[:19]
        rows.append(row)
    return rows


def fetch_history(cur, pro_id: int) -> list[dict]:
    cur.execute(
        """
        SELECT l.PwId, v.Keyword, l.RecordDate, l.RankOra, l.RankAdv
        FROM dbo.PickPwKRankLog l
        JOIN dbo.PickPwKView v ON l.PwId = v.Id
        WHERE v.ProId = ?
        ORDER BY l.PwId, l.RecordDate
        """,
        pro_id,
    )
    cols = [d[0] for d in cur.description]
    out = []
    for r in cur.fetchall():
        row = dict(zip(cols, r))
        row["RecordDate"] = str(row["RecordDate"])[:10]
        row["RankOra"] = int(row["RankOra"] or 0) if not isinstance(row["RankOra"], str) else int(float(row["RankOra"]))
        row["RankAdv"] = int(row["RankAdv"] or 0)
        out.append(row)
    return out


def baseline_asof(history: list[dict], baseline: str) -> dict:
    """基准日 as-of 口径：每个词取 <= 基准日的最后一条有效自然排名。"""
    base: dict = {}
    for row in history:
        if row["RecordDate"] > baseline:
            continue
        if row["RankOra"] <= 0:
            continue
        key = row["PwId"]
        if key not in base or row["RecordDate"] >= base[key][0]:
            base[key] = (row["RecordDate"], row["RankOra"])
    return {k: v[1] for k, v in base.items()}


def per_word_bounds(history: list[dict]) -> tuple[dict, dict]:
    """每词的首末有效排名（默认口径）。

    ``RankLog`` 每天只抓有排名的一部分词（{Code} 实测 13 天 6,004 行 / 约 462 词/天，而 View 有 980 词有排名），
    因此「某天没出现在快照里」≠「当天没有排名」。用固定某日做基准会产生大量假的「新进榜」，
    所以默认改为：每个词取自己最早与最新一条有效记录的排名做对比，样本起点不同但不受覆盖缺失影响。
    """
    first: dict = {}
    last: dict = {}
    for row in history:
        if row["RankOra"] <= 0:
            continue
        pid = row["PwId"]
        if pid not in first or row["RecordDate"] < first[pid][0]:
            first[pid] = (row["RecordDate"], row["RankOra"])
        if pid not in last or row["RecordDate"] >= last[pid][0]:
            last[pid] = (row["RecordDate"], row["RankOra"])
    return first, last


def missing_days(days: list[str]) -> list[str]:
    if not days:
        return []
    ds = sorted({str(d)[:10] for d in days})
    start = datetime.strptime(ds[0], "%Y-%m-%d").date()
    end = datetime.strptime(ds[-1], "%Y-%m-%d").date()
    have = set(ds)
    out = []
    cursor = start
    while cursor <= end:
        key = cursor.isoformat()
        if key not in have:
            out.append(key)
        cursor += timedelta(days=1)
    return out


# --------------------------------------------------------------------------- #
# 统计
# --------------------------------------------------------------------------- #
def build_stats(rows: list[dict], history: list[dict], baseline_mode: str, baseline_date: str | None,
                min_delta: int, bucket_kw: list[str]):
    total = len(rows)
    dist = {
        "p1": sum(1 for r in rows if 1 <= r["RankOra"] <= 10),
        "p2": sum(1 for r in rows if 11 <= r["RankOra"] <= 20),
        "p3": sum(1 for r in rows if 21 <= r["RankOra"] <= 48),
        "p4": sum(1 for r in rows if 49 <= r["RankOra"] <= 100),
        "p5": sum(1 for r in rows if r["RankOra"] > 100),
        "none": sum(1 for r in rows if r["RankOra"] <= 0),
    }
    ranked = total - dist["none"]

    first, _last = per_word_bounds(history)
    asof_ranks = baseline_asof(history, baseline_date) if baseline_mode == "asof" else {}

    cur_rank = {r["Id"]: r["RankOra"] for r in rows}
    by_id = {r["Id"]: r for r in rows}

    improved, worsened, flat = [], [], 0
    dropped, no_baseline = [], []
    used_base_dates: set[str] = set()

    for pid, (fdate, frank) in first.items():
        row = by_id.get(pid)
        if row is None:
            continue
        if baseline_mode == "asof":
            if pid not in asof_ranks:
                no_baseline.append({"kw": row["Keyword"], "cur": row["RankOra"], "sv": row["SearchVolume30"]})
                continue
            base_rank, base_date = asof_ranks[pid], baseline_date
        else:
            base_rank, base_date = frank, fdate
        used_base_dates.add(base_date)

        cur = cur_rank.get(pid, 0)
        if cur <= 0:
            dropped.append({"kw": row["Keyword"], "d": row["KeywordCn"], "base": base_rank,
                            "base_date": base_date, "sv": row["SearchVolume30"]})
            continue
        delta = base_rank - cur
        item = {"kw": row["Keyword"], "d": row["KeywordCn"], "base": base_rank, "cur": cur,
                "delta": delta, "sv": row["SearchVolume30"], "base_date": base_date}
        if delta >= min_delta:
            improved.append(item)
        elif delta <= -min_delta:
            worsened.append(item)
        else:
            flat += 1

    improved.sort(key=lambda x: -x["delta"])
    worsened.sort(key=lambda x: x["delta"])
    dropped.sort(key=lambda x: x["base"])

    def is_bucket(kw: str) -> bool:
        low = kw.lower()
        return any(t in low for t in bucket_kw)

    groups = {"bucket": [], "other": []}
    for pid, (fdate, frank) in first.items():
        row = by_id.get(pid)
        if row is None:
            continue
        if baseline_mode == "asof":
            if pid not in asof_ranks or row["RankOra"] <= 0:
                continue
            base_rank = asof_ranks[pid]
        else:
            if row["RankOra"] <= 0:
                continue
            base_rank = frank
        groups["bucket" if is_bucket(row["Keyword"]) else "other"].append(
            {"base": base_rank, "cur": row["RankOra"], "sv": row["SearchVolume30"], "kw": row["Keyword"]}
        )

    def summarize(arr):
        return {
            "n": len(arr),
            "up": sum(1 for x in arr if x["base"] - x["cur"] >= min_delta),
            "down": sum(1 for x in arr if x["cur"] - x["base"] >= min_delta),
            "top10": sum(1 for x in arr if x["cur"] <= 10),
            "top48": sum(1 for x in arr if x["cur"] <= 48),
            "sv": sum(x["sv"] for x in arr),
        }

    top48 = [r for r in rows if 1 <= r["RankOra"] <= 48]
    top48.sort(key=lambda r: r["RankOra"])
    sv_missing = sum(1 for r in rows if r["SearchVolume30"] <= 0)

    # 覆盖缺口：有排名但无历史记录（不能算涨跌）；无排名词的最后检查日（判断这批评判有多旧）
    ranked_no_hist = sum(1 for r in rows if r["RankOra"] > 0 and r["Id"] not in first)
    none_dates = [r["RecordDate"] for r in rows if r["RankOra"] <= 0 and r.get("RecordDate")]
    none_last_check = max(none_dates) if none_dates else None
    none_first_check = min(none_dates) if none_dates else None
    none_at_oldest = sum(1 for d in none_dates if d == none_first_check) if none_dates else 0
    none_stale = len(none_dates) - none_at_oldest

    dates = sorted(used_base_dates)
    if baseline_mode == "asof":
        baseline_label = baseline_date
    elif dates:
        baseline_label = dates[0] if len(dates) == 1 else f"{dates[0]} 起（各词首次记录日）"
    else:
        baseline_label = "—"

    return {
        "total": total,
        "ranked": ranked,
        "dist": dist,
        "improved": improved,
        "worsened": worsened,
        "flat": flat,
        "dropped": dropped,
        "no_baseline": no_baseline,
        "groups": {
            "bucket": summarize(groups["bucket"]),
            "other": summarize(groups["other"]),
            "bucket_days": bucket_kw,
        },
        "top48": top48,
        "top48_sv": sum(r["SearchVolume30"] for r in top48),
        "sv_missing": sv_missing,
        "history_words": len(first),
        "min_delta": min_delta,
        "baseline": baseline_label,
        "baseline_mode": baseline_mode,
        "ranked_no_hist": ranked_no_hist,
        "none_last_check": none_last_check,
        "none_first_check": none_first_check,
        "none_at_oldest": none_at_oldest,
        "none_stale": none_stale,
    }


# --------------------------------------------------------------------------- #
# 终端输出
# --------------------------------------------------------------------------- #
def print_text(code: str, pro_id: int, stats: dict, snap_meta: dict, log_meta: dict) -> None:
    d = stats["dist"]
    print(f"\n=== 指令 27 自然排名监控 · {code} / ProId={pro_id} / 站点 {snap_meta['site']} ===")
    print(f"当前快照 {snap_meta['last']} ｜ 词数 {stats['total']:,} ｜ 有自然排名 {stats['ranked']:,}"
          f"（{stats['ranked']/stats['total']*100:.1f}%）｜ 无排名 {d['none']:,}")
    print(f"历史快照 {log_meta['days']} 天（{log_meta['first']} ~ {log_meta['last']}）"
          f"｜ 有历史有效排名 {stats['history_words']:,} 词 ｜ 基准日 {stats['baseline']}")
    print(f"\n排名分布：1-10 名 {d['p1']} ｜ 11-20 名 {d['p2']} ｜ 21-48 名 {d['p3']}"
          f" ｜ 49-100 名 {d['p4']} ｜ >100 名 {d['p5']} ｜ 无排名 {d['none']}")
    print(f"前 3 页（≤48 名）{len(stats['top48'])} 词，月搜索量合计 {stats['top48_sv']:,}")
    print(f"覆盖缺口：有排名但无历史记录 {stats['ranked_no_hist']} 词（不计涨跌）｜"
          f" 无排名词 {stats['dist']['none']:,} 个，记录日 {stats['none_first_check'] or '—'} ~ "
          f"{stats['none_last_check'] or '—'}，其中 {stats['none_at_oldest']:,} 个停在最早日、此后未再检查到排名")

    md = stats["min_delta"]
    print(f"\n变化（基准 {stats['baseline']} → 当前）：前进≥{md} 名 {len(stats['improved'])} 词 ｜"
          f" 后退≥{md} 名 {len(stats['worsened'])} 词 ｜ 持平 {stats['flat']} 词 ｜"
          f" 掉出榜单 {len(stats['dropped'])} 词"
          + (f" ｜ 基准日无记录 {len(stats['no_baseline'])} 词"
             if stats["baseline_mode"] == "asof" else ""))

    g = stats["groups"]
    print(f"\n视野分组（{','.join(g['bucket_days'])}）："
          f" 命中 {g['bucket']['n']} 词（进 {g['bucket']['up']} / 退 {g['bucket']['down']} /"
          f" 前3页 {g['bucket']['top48']}）｜ 其他 {g['other']['n']} 词"
          f"（进 {g['other']['up']} / 退 {g['other']['down']} / 前3页 {g['other']['top48']}）")

    if stats["improved"]:
        print(f"\n=== 前进最多 TOP {stats['top']} ===")
        print("%-46s %6s %6s %6s %8s" % ("Keyword", "基准", "当前", "前进", "月搜索"))
        for x in stats["improved"][:stats["top"]]:
            print("%-46s %6d %6d %+6d %8d" % (x["kw"][:46], x["base"], x["cur"], x["delta"], x["sv"]))
    if stats["worsened"]:
        print("\n=== 后退最多 TOP 10 ===")
        print("%-46s %6s %6s %6s %8s" % ("Keyword", "基准", "当前", "后退", "月搜索"))
        for x in stats["worsened"][:10]:
            print("%-46s %6d %6d %+6d %8d" % (x["kw"][:46], x["base"], x["cur"], x["delta"], x["sv"]))
    if stats["top48"]:
        print("\n=== 当前前 3 页（≤48 名）全部词 ===")
        print("%-46s %6s %8s %s" % ("Keyword", "排名", "月搜索", "中文"))
        for r in stats["top48"]:
            print("%-46s %6d %8d %s" % (r["Keyword"][:46], r["RankOra"], r["SearchVolume30"],
                                        (r["KeywordCn"] or "")[:20]))
    print("\n未修改任何广告或 Listing（本指令只读）。\n")


# --------------------------------------------------------------------------- #
# HTML
# --------------------------------------------------------------------------- #
HTML_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{CODE}} 自然排名监控 · {{SNAPSHOT_DATE}}</title>
<style>
:root{--bg:#f5f6f8;--card:#fff;--line:#e5e7eb;--txt:#1f2328;--sub:#6b7280;--blue:#1a73e8;--green:#188038;--red:#d93025;--amber:#b06000}
*{box-sizing:border-box}
body{margin:0;padding:28px 20px 60px;background:var(--bg);color:var(--txt);
 font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,"Microsoft YaHei",sans-serif;font-size:14px;line-height:1.6}
.wrap{max-width:1120px;margin:0 auto}
h1{font-size:20px;margin:0 0 6px;font-weight:600}
.meta{color:var(--sub);font-size:12.5px;margin-bottom:22px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:20px 22px;margin-bottom:16px}
h2{font-size:15px;margin:0 0 14px;font-weight:600;padding-bottom:10px;border-bottom:1px solid var(--line)}
h3{font-size:13.5px;margin:18px 0 10px;font-weight:600;color:#374151}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:12px}
.kpi{border:1px solid var(--line);border-radius:8px;padding:12px 14px}
.kpi .l{color:var(--sub);font-size:12px}
.kpi .v{font-size:20px;font-weight:600;margin-top:4px}
.kpi .n{color:var(--sub);font-size:11.5px;margin-top:2px}
table{width:100%;border-collapse:collapse;font-size:13px}
th,td{padding:7px 10px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th{background:#fafbfc;color:var(--sub);font-weight:500;font-size:12px}
td.kw,th.kw{text-align:left;white-space:normal}
tr:last-child td{border-bottom:none}
.up{color:var(--green);font-weight:600}
.down{color:var(--red);font-weight:600}
.dim{color:var(--sub)}
.bar{height:22px;background:#eef1f4;border-radius:4px;overflow:hidden;position:relative}
.bar>i{display:block;height:100%;background:#c7d7ea}
.barrow{display:grid;grid-template-columns:120px 1fr 96px;gap:12px;align-items:center;margin-bottom:8px;font-size:13px}
.note{color:var(--sub);font-size:12.5px;line-height:1.75}
code{background:#f3f4f6;border:1px solid #eceef1;border-radius:3px;padding:0 4px;font-family:ui-monospace,Menlo,Consolas,monospace;font-size:12px;color:#374151}
.alert{background:#fff8e6;border:1px solid #f2e0b0;border-radius:8px;padding:12px 14px;font-size:13px;margin-top:12px}
.alert strong{color:var(--amber)}
.concl{background:#f0f6ff;border:1px solid #d6e4f7;border-radius:8px;padding:14px 16px;font-size:13.5px}
footer{color:var(--sub);font-size:12px;margin-top:24px;line-height:1.8}
</style></head><body><div class="wrap">
<h1>{{CODE}} 自然排名监控</h1>
<div class="meta">ERP 排名库 · ProId {{PRO_ID}} · AmzSiteNo {{SITE}} · 当前快照 {{SNAPSHOT_DATE}} ·
历史快照 {{LOG_DAYS}} 天（{{LOG_FIRST}} ~ {{LOG_LAST}}）· 生成 {{GENERATED}}（北京时间）</div>

<div class="card"><h2>结论</h2><div class="concl">{{CONCLUSION}}</div></div>

<div class="card"><h2>一、监控面与排名分布</h2>
<div class="kpis">
<div class="kpi"><div class="l">监控关键词</div><div class="v">{{TOTAL}}</div><div class="n">ERP 词库全量</div></div>
<div class="kpi"><div class="l">有自然排名</div><div class="v">{{RANKED}}</div><div class="n">{{RANKED_PCT}} 占比</div></div>
<div class="kpi"><div class="l">前 3 页（≤48 名）</div><div class="v">{{TOP48_N}}</div><div class="n">月搜合计 {{TOP48_SV}}</div></div>
<div class="kpi"><div class="l">首页（≤10 名）</div><div class="v">{{TOP10_N}}</div><div class="n">可被自然搜索看到</div></div>
<div class="kpi"><div class="l">无排名</div><div class="v">{{NO_RANK}}</div><div class="n">{{NO_RANK_PCT}} 占比</div></div>
</div>
<h3>排名分档</h3>
{{DIST_BARS}}
</div>

<div class="card"><h2>二、变化全景（基准 {{BASELINE}} → 当前）</h2>
<div class="kpis">
<div class="kpi"><div class="l">前进 ≥{{MIN_DELTA}} 名</div><div class="v up">{{UP_N}}</div><div class="n">词数</div></div>
<div class="kpi"><div class="l">后退 ≥{{MIN_DELTA}} 名</div><div class="v down">{{DOWN_N}}</div><div class="n">词数</div></div>
<div class="kpi"><div class="l">持平</div><div class="v">{{FLAT_N}}</div><div class="n">幅度 &lt; {{MIN_DELTA}} 名</div></div>
<div class="kpi"><div class="l">掉出榜单</div><div class="v down">{{DROP_N}}</div><div class="n">基准有排名、当前无</div></div>
<div class="kpi"><div class="l">{{EXTRA_LABEL}}</div><div class="v">{{EXTRA_VALUE}}</div><div class="n">{{EXTRA_NOTE}}</div></div>
</div>
<h3>视野分组</h3>
<table><thead><tr><th class="kw">分组</th><th>词数</th><th>前进</th><th>后退</th><th>进/退比</th><th>首页</th><th>前 3 页</th><th>词库月搜合计</th></tr></thead>
<tbody>{{GROUP_ROWS}}</tbody></table>
<h3>前进最多 TOP {{TOP_N}}</h3>
{{IMPROVED_TABLE}}
<h3>后退最多 TOP 10</h3>
{{WORSENED_TABLE}}
</div>

<div class="card"><h2>三、当前前 3 页词明细</h2>
{{TOP48_TABLE}}
</div>

<div class="card"><h2>四、口径与数据缺口</h2><div class="note">{{CAVEATS}}</div></div>

<footer>
数据源：ERP SQL Server（`Amazon` 库）`dbo.PickPwKView` 当前快照 + `dbo.PickPwKRankLog` 历史快照，
按 `ProId={{PRO_ID}}`、`AmzSiteNo={{SITE}}` 过滤。<br>
本报告只读，未修改任何广告、竞价、预算或 Listing。排名为亚马逊搜索结果自然位名次，0 表示该词当前无自然排名。<br>
生成脚本：`hzp-amz-wb-6-5-1-advertising-direct-operation/scripts/rank_monitor.py`（指令 27）·
数据源存档：`数据源/{{STEM}}/`
</footer>
</div></body></html>
"""


def esc(s) -> str:
    return (str(s).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def kv_row(kw: str, cn: str) -> str:
    cn = (cn or "").strip()
    if not cn:
        return esc(kw)
    return f'{esc(kw)}<div class="dim" style="font-size:11.5px">{esc(cn)}</div>'


def render_html(code: str, pro_id: int, stats: dict, snap_meta: dict, log_meta: dict, stem: str) -> str:
    d = stats["dist"]
    total = stats["total"] or 1
    ranked_base = stats["ranked"] or 1
    bars = []
    spec = [
        ("首页 1-10 名", d["p1"], "#188038"),
        ("11-20 名", d["p2"], "#1a73e8"),
        ("21-48 名（前 3 页）", d["p3"], "#5b8def"),
        ("49-100 名", d["p4"], "#9aa6b2"),
        ("100 名以后", d["p5"], "#c9cfd6"),
    ]
    for label, n, color in spec:
        pct = n / ranked_base * 100
        bars.append(
            f'<div class="barrow"><span>{label}</span>'
            f'<span class="bar"><i style="width:{max(pct,0.5):.2f}%;background:{color}"></i></span>'
            f'<span style="text-align:right"><strong>{n:,}</strong> <span class="dim">({pct:.1f}%)</span></span></div>'
        )
    bars.append(
        f'<p class="note" style="margin:6px 0 0">上表分母为<strong>有自然排名的 {stats["ranked"]:,} 个词</strong>；'
        f'另有 <strong>{d["none"]:,}</strong> 个词当前无排名（占全部 {total:,} 词的 {d["none"]/total*100:.1f}%），'
        f'未画进条形图否则其余各档会被压成一条线。</p>'
    )

    g = stats["groups"]
    def ratio(a, b):
        if b == 0:
            return "—" if a == 0 else "仅进"
        return f"{a/b:.1f}:1"
    group_rows = []
    for label, key in ((f"命中「{','.join(g['bucket_days'])}」", "bucket"), ("其他词", "other")):
        s = g[key]
        group_rows.append(
            f"<tr><td class='kw'>{esc(label)}</td><td>{s['n']}</td>"
            f"<td class='up'>{s['up']}</td><td class='down'>{s['down']}</td>"
            f"<td>{ratio(s['up'], s['down'])}</td><td>{s['top10']}</td><td>{s['top48']}</td>"
            f"<td>{s['sv']:,}</td></tr>"
        )

    def mover_table(items, head):
        if not items:
            return f'<div class="note">本次窗口内没有{head}≥{stats["min_delta"]} 名的词。</div>'
        rows = []
        for x in items:
            cls = "up" if x["delta"] > 0 else "down"
            rows.append(
                f"<tr><td class='kw'>{kv_row(x['kw'], x.get('d',''))}</td>"
                f"<td class='dim'>{x['base']}</td><td>{x['cur']}</td>"
                f"<td class='{cls}'>{x['delta']:+d}</td><td>{x['sv']:,}</td></tr>"
            )
        return ("<table><thead><tr><th class='kw'>关键词</th><th>基准</th><th>当前</th>"
                "<th>变化</th><th>月搜索</th></tr></thead><tbody>" + "".join(rows) + "</tbody></table>")

    if stats["top48"]:
        rows = []
        for r in stats["top48"]:
            rows.append(
                f"<tr><td class='kw'>{kv_row(r['Keyword'], r['KeywordCn'])}</td>"
                f"<td><strong>{r['RankOra']}</strong></td><td>{r['SearchVolume30']:,}</td>"
                f"<td class='dim'>{r['RankAdv'] or '—'}</td></tr>"
            )
        top48_table = ("<table><thead><tr><th class='kw'>关键词</th><th>自然排名</th>"
                       "<th>月搜索</th><th>广告排名</th></tr></thead><tbody>"
                       + "".join(rows) + "</tbody></table>")
    else:
        top48_table = '<div class="note">当前没有任何词进入前 3 页。</div>'

    gb = g["bucket"]
    best = stats["improved"][0] if stats["improved"] else None
    concl = (
        f"监控 {stats['total']:,} 个词，{stats['ranked']:,} 个有自然排名（{stats['ranked']/total*100:.1f}%），"
        f"<strong>{len(stats['top48'])} 个进入前 3 页、{d['p1']} 个进入首页</strong>。"
        f"基准 {stats['baseline']} → 当前：前进 ≥{stats['min_delta']} 名 <strong>{len(stats['improved'])}</strong> 词、"
        f"后退 <strong>{len(stats['worsened'])}</strong> 词、掉出榜单 {len(stats['dropped'])} 词。"
        f"命中「{','.join(g['bucket_days'])}」的词 {gb['n']} 个，进/退比 <strong>{ratio(gb['up'], gb['down'])}</strong>，"
        f"其他词 {g['other']['n']} 个、进/退比 {ratio(g['other']['up'], g['other']['down'])}。"
    )
    if best:
        concl += (f"进步最大的是 <strong>{esc(best['kw'])}</strong>（{best['base']} → {best['cur']} 名，"
                  f"月搜 {best['sv']:,}）。")
    concl += "前 3 页词的月搜索量合计 " + f"{stats['top48_sv']:,}" + f"，可作为自然流量的量级参考。"

    caveats = [
        ("<strong>基准口径：</strong>「前进/后退」= 基准排名 − 当前排名（正数为前进）。本次基准 = "
         + esc(str(stats["baseline"]))
         + ("，为<strong>每个词自己的首个有效快照日</strong>——ERP 每天只抓有排名的一部分词"
            "（{Code} 实测约 462 词/天，而当前有排名 980 词），若固定某一天做基准，"
            "没被当天抓到的词会被误算成「新进榜」。样本起点不同，横向比较看方向不看绝对值。"
            if stats["baseline_mode"] == "per_word_first" else
            "，为<strong>用户指定基准日</strong>的 as-of 快照（该日及之前最后一条有效记录）；"
            "基准日无记录的词单列，不计入涨跌。")
         + "基准日之前无任何排名记录，因此「推广带来的总涨幅」无法计算，只能算快照窗口内的变化。"),
        f"<strong>快照覆盖：</strong>历史快照 {log_meta['days']} 天（{log_meta['first']} ~ {log_meta['last']}），"
        f"缺失日期 {{MISSING_DAYS}}。样本不足 7 天或日历有断档时，"
        f"<strong>变化方向可信、单个词的精确涨跌不可信</strong>——排名单日漂移 10~20 名属常见波动。",
        "<strong>掉出榜单的含义：</strong>基准有排名、当前 `RankOra=0`，计入「掉出榜单」而不是数值后退；"
        "它可能掉到 200 名以外，也可能只是当天未被抓到，需连续多日确认才能判定为真实下滑。",
        f"<strong>月搜索量：</strong>取 `SearchVolume30`（30 天口径），{{SV_MISSING}} 个词该字段为 0 或缺失，"
        f"按 0 计入合计但<strong>不代表该词真的没人搜</strong>；用搜索量做结论前需先剔除这批词。",
        ("<strong>覆盖缺口：</strong>当前 " + f"{stats['ranked']:,}" + " 个有排名的词里，"
         + f"{stats['ranked_no_hist']:,}" + " 个没有任何历史快照，<strong>不参与涨跌统计</strong>；"
         f"涨跌只覆盖有历史的 {stats['history_words']:,} 个词。ERP 的排名按天增量抓取"
         "（每天 400~520 词），不是每日全量扫描，所以「没出现」不等于「没排名」。"),
        ("<strong>无排名词的时效：</strong>" + f"{stats['dist']['none']:,}" + " 个无排名词的 `RecordDate` 跨 "
         + f"{stats['none_first_check'] or '—'} ~ {stats['none_last_check'] or '—'}" + "，其中 "
         + f"{stats['none_at_oldest']:,}" + " 个停在最早那一天、此后未再抓到过排名。"
         "ERP 的判定逻辑是「抓到才更新」，`RankOra=0` 反映的是<strong>最后一次检查时</strong>的状态，"
         "不等于今天仍然无排名；要确认某个词当前是否真的无排名，需单独复查。"
         "反过来说，有排名的词 `RecordDate` 全部等于当前快照日，说明排名抓取本身是每天在跑的。"),
        "<strong>排名 ≠ 流量：</strong>本报告只回答「在什么位置」，不包含点击率、转化率；"
        "自然单的增量仍需用产品报表的 sessions/order 交叉验证。",
        "<strong>只读边界：</strong>本指令只读 ERP 排名库并生成报告，不修改任何广告、竞价、预算、Listing 或价格。",
    ]
    missing = log_meta.get("missing") or []
    miss_txt = "、".join(missing) if missing else "无（日历连续）"
    caveats = [c.replace("{MISSING_DAYS}", miss_txt).replace("{SV_MISSING}", f"{stats['sv_missing']:,}")
               for c in caveats]
    caveats = "".join(f"<p>{c}</p>" for c in caveats)

    if stats["baseline_mode"] == "asof":
        extra = ("无基准记录", str(len(stats["no_baseline"])), "该日无快照，不计涨跌")
    else:
        extra = ("可算涨跌", f"{stats['history_words']:,}", "有历史快照的词数")

    repl = {
        "{{CODE}}": esc(code),
        "{{PRO_ID}}": str(pro_id),
        "{{SITE}}": esc(snap_meta["site"]),
        "{{SNAPSHOT_DATE}}": esc(snap_meta["last"]),
        "{{LOG_DAYS}}": str(log_meta["days"]),
        "{{LOG_FIRST}}": esc(log_meta["first"] or "—"),
        "{{LOG_LAST}}": esc(log_meta["last"] or "—"),
        "{{GENERATED}}": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "{{CONCLUSION}}": concl,
        "{{TOTAL}}": f"{stats['total']:,}",
        "{{RANKED}}": f"{stats['ranked']:,}",
        "{{RANKED_PCT}}": f"{stats['ranked']/total*100:.1f}%",
        "{{TOP48_N}}": str(len(stats["top48"])),
        "{{TOP48_SV}}": f"{stats['top48_sv']:,}",
        "{{TOP10_N}}": str(d["p1"]),
        "{{NO_RANK}}": f"{d['none']:,}",
        "{{NO_RANK_PCT}}": f"{d['none']/total*100:.1f}%",
        "{{DIST_BARS}}": "".join(bars),
        "{{BASELINE}}": esc(stats["baseline"]),
        "{{MIN_DELTA}}": str(stats["min_delta"]),
        "{{UP_N}}": str(len(stats["improved"])),
        "{{DOWN_N}}": str(len(stats["worsened"])),
        "{{FLAT_N}}": str(stats["flat"]),
        "{{DROP_N}}": str(len(stats["dropped"])),
        "{{EXTRA_LABEL}}": extra[0],
        "{{EXTRA_VALUE}}": extra[1],
        "{{EXTRA_NOTE}}": extra[2],
        "{{GROUP_ROWS}}": "".join(group_rows),
        "{{IMPROVED_TABLE}}": mover_table(stats["improved"][:stats["top"]], "前进"),
        "{{WORSENED_TABLE}}": mover_table(stats["worsened"][:10], "后退"),
        "{{TOP48_TABLE}}": top48_table,
        "{{CAVEATS}}": caveats,
        "{{STEM}}": esc(stem),
        "{{TOP_N}}": str(stats["top"]),
    }
    html = HTML_TMPL
    for k, v in repl.items():
        html = html.replace(k, v)
    leftover = re.findall(r"\{\{[A-Z0-9_]+\}\}", html)
    if leftover:
        raise SystemExit(f"[ERR] HTML 仍有未替换占位符：{sorted(set(leftover))}")
    # 正文里的 `xxx` 按行内代码渲染（只处理标签外的文本，CSS 内无反引号，安全）
    html = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", html)
    return html


# --------------------------------------------------------------------------- #
# 归档
# --------------------------------------------------------------------------- #
def archive_previous(report_dir: Path, code: str, keep: Path) -> list[str]:
    """把被替代的旧报告移入 历史文件/，其数据源目录同步移入 数据源/历史文件/。

    报告与数据必须一一对应：根部只留最新一版报告和最新一批数据，旧的一起进历史。
    """
    moved = []
    archive = report_dir / naming.ARCHIVE_DIRNAME
    src_archive = report_dir / DATA_SUBDIR / naming.ARCHIVE_DIRNAME
    for path in list(report_dir.iterdir()):
        if not path.is_file() or path == keep:
            continue
        if naming.version_of(path.name, code, INSTRUCTION, "html") is None:
            continue
        archive.mkdir(exist_ok=True)
        target = archive / path.name
        try:
            shutil.move(str(path), str(target))
            moved.append(path.name)
        except Exception as exc:  # 占用等
            print(f"[WARN] 归档失败（保留原处）：{path.name} → {exc}")
            continue
        src_dir = report_dir / DATA_SUBDIR / path.stem
        if src_dir.is_dir():
            src_archive.mkdir(parents=True, exist_ok=True)
            try:
                shutil.move(str(src_dir), str(src_archive / path.stem))
            except Exception as exc:
                print(f"[WARN] 数据源归档失败（保留原处）：{src_dir.name} → {exc}")
    return moved


def sha256_prefix(path: Path, n: int = 12) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:n]


def archive_sources(report_dir: Path, stem: str, payloads: dict, stats: dict, meta: dict) -> Path:
    out = report_dir / DATA_SUBDIR / stem
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for name, data in payloads.items():
        p = out / name
        p.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        written.append(p)
    lines = [
        f"# {stem} 数据源说明",
        "",
        f"- 统计口径：ERP 自然排名当前快照 {meta['snapshot_date']}；历史快照 {meta['log_days']} 天"
        f"（{meta['log_first']} ~ {meta['log_last']}，缺失 {'、'.join(meta['missing']) or '无'}）",
        f"- 产品：{meta['code']}，ProId {meta['pro_id']}，站点 AmzSiteNo {meta['site']}",
        f"- 基准日：{stats['baseline']}（前进/后退一律相对该快照）",
        f"- 报告合计：监控 {stats['total']:,} 词 / 有排名 {stats['ranked']:,} / 前 3 页 {len(stats['top48'])} 词"
        f" / 月搜合计 {stats['top48_sv']:,}",
        "",
        "## 数据文件",
        "",
        "| 文件 | 来源 | 字节 | SHA256 前 12 位 |",
        "|---|---|---|---|",
    ]
    source_desc = {
        "01_排名当前快照.json": "`dbo.PickPwKView` WHERE ProId=?（当前快照，一词一行）",
        "02_排名历史快照.json": "`dbo.PickPwKRankLog` JOIN `PickPwKView` ON PwId=Id WHERE ProId=?（逐日快照）",
    }
    for p in written:
        lines.append(f"| `{p.name}` | {source_desc.get(p.name, '—')} | {p.stat().st_size:,} | `{sha256_prefix(p)}` |")
    lines += [
        "",
        "## 复算命令",
        "",
        "```bash",
        (f"python scripts/rank_monitor.py --product-code {meta['code']} --pro-id {meta['pro_id']} "
         + (f"--baseline-date {stats['baseline']} " if stats["baseline_mode"] == "asof" else "")
         + f"--json-in {out.as_posix()}"),
        "```",
        "",
        "（离线复算只读上述两个 JSON，不连数据库；默认 per-word 口径无需 `--baseline-date`，"
        "指定该参数则切换为固定基准日 as-of 口径。）",
        "",
        "## 口径要点",
        "",
        "1. 前进/后退 = 基准排名 − 当前排名，正数为前进。基准为每个词自己的首个有效快照日"
        "（RankLog 每日只抓 400~520 词、不是全量扫描，固定某日做基准会造出大量假的「新进榜」），"
        "不等于推广起始日；基准日之前无记录，推广带来的总涨幅无法计算。",
        "2. 基准有排名、当前 `RankOra=0` 记「掉出榜单」，不参与数值涨跌"
        "（可能掉到 200 名外，也可能只是当天没抓到，须连续多日确认）。",
        "3. `SearchVolume30` 为 30 天月搜索量，0/缺失按 0 计入合计，但不代表该词无搜索。",
        "4. 本目录是该报告唯一数据出处；复核与重跑只允许使用目录内文件，不得用新拉取数据替换旧文件。",
        "",
    ]
    (out / "00_数据源说明.md").write_text("\n".join(lines), encoding="utf-8")
    return out


def offline_load(json_dir: Path):
    snap = json.loads((json_dir / "01_排名当前快照.json").read_text(encoding="utf-8"))
    hist = json.loads((json_dir / "02_排名历史快照.json").read_text(encoding="utf-8"))
    return snap, hist


# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="指令 27 自然排名监控（只读 ERP 排名库）")
    ap.add_argument("--product-code", required=True)
    ap.add_argument("--pro-id", type=int, default=None)
    ap.add_argument("--product-root", default=None)
    ap.add_argument("--baseline-date", default=None, help="基准快照日 YYYY-MM-DD，默认最早快照日")
    ap.add_argument("--min-delta", type=int, default=10, help="判定前进/后退的名次阈值，默认 10")
    ap.add_argument("--top", type=int, default=20, help="前进榜条数，默认 20")
    ap.add_argument("--bucket", default=DEFAULT_BUCKET, help="视野分组关键词，逗号分隔")
    ap.add_argument("--html", action="store_true", help="生成 HTML 报告并归档")
    ap.add_argument("--dry-run", action="store_true", help="只算不落盘（HTML 写临时目录）")
    ap.add_argument("--output-dir", default=None)
    ap.add_argument("--json-out", default=None, help="把原始明细另存到指定目录")
    ap.add_argument("--json-in", default=None, help="离线复算：读已归档的数据源目录，不连数据库")
    args = ap.parse_args()

    code = args.product_code.strip()
    bucket_kw = [x.strip().lower() for x in args.bucket.split(",") if x.strip()]

    if args.json_in:
        src_dir = Path(args.json_in)
        snap, hist = offline_load(src_dir)
        pro_id = args.pro_id
        if pro_id is None:
            note = src_dir / "00_数据源说明.md"
            m = re.search(r"ProId\s*(\d+)", note.read_text(encoding="utf-8")) if note.exists() else None
            pro_id = int(m.group(1)) if m else 0
        site = str(snap[0].get("AmzSiteNo", 1)) if snap else "1"
        product_root = None
    else:
        product_root = resolve_product_root(code, args.product_root)
        pro_id = read_pro_id(product_root, code, args.pro_id)
        conn, _cfg = connect()
        cur = conn.cursor()
        snap = fetch_snapshot(cur, pro_id)
        hist = fetch_history(cur, pro_id)
        cur.execute("SELECT DISTINCT AmzSiteNo FROM dbo.PickPwKView WHERE ProId = ?", pro_id)
        sites = [r[0] for r in cur.fetchall()]
        site = ",".join(str(x) for x in sites)
        conn.close()

    if not snap:
        raise SystemExit(f"[ERR] ProId={pro_id} 在 PickPwKView 中没有任何记录，请核对 ERP 产品编号")

    snap_dates = [r["RecordDate"] for r in snap if r.get("RecordDate")]
    snap_meta = {"last": max(snap_dates) if snap_dates else "—",
                 "first": min(snap_dates) if snap_dates else "—",
                 "site": site}
    log_days_sorted = sorted({h["RecordDate"] for h in hist})
    log_meta = {
        "days": len(log_days_sorted),
        "first": log_days_sorted[0] if log_days_sorted else None,
        "last": log_days_sorted[-1] if log_days_sorted else None,
        "missing": missing_days(log_days_sorted),
    }

    mode = "asof" if args.baseline_date else "per_word_first"
    if args.baseline_date and log_days_sorted and args.baseline_date not in log_days_sorted:
        print(f"[WARN] 基准日 {args.baseline_date} 不是已有快照日，按 as-of 口径取该日及之前最后一条记录")

    stats = build_stats(snap, hist, mode, args.baseline_date, args.min_delta, bucket_kw)
    stats["top"] = args.top
    print_text(code, pro_id, stats, snap_meta, log_meta)

    if args.json_out:
        out = Path(args.json_out)
        out.mkdir(parents=True, exist_ok=True)
        (out / "01_排名当前快照.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1), encoding="utf-8")
        (out / "02_排名历史快照.json").write_text(json.dumps(hist, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"原始明细已存：{out}")

    if not args.html:
        return 0

    if args.output_dir:
        report_dir = Path(args.output_dir)
    elif product_root is not None:
        report_dir = product_root / REPORT_SUBDIR
    else:
        raise SystemExit("[ERR] 离线模式下生成 HTML 需要 --output-dir")
    report_dir.mkdir(parents=True, exist_ok=True)

    version = naming.next_version([report_dir], code, INSTRUCTION, "html")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    span = naming.stat_span([snap_meta["last"]])
    content = f"自然排名监控_统计日期{span}"
    name = naming.build_name(code, version, INSTRUCTION, content, stamp, "html")
    stem = Path(name).stem

    html = render_html(code, pro_id, stats, snap_meta, log_meta, stem)

    if args.dry_run:
        import tempfile
        tmp = Path(tempfile.mkdtemp(prefix=f"rank27_dry_{code}_")) / name
        tmp.write_text(html, encoding="utf-8")
        print(f"[dry-run] 未写入正式目录，临时文件：{tmp}")
        return 0

    target = report_dir / name
    target.write_text(html, encoding="utf-8")
    moved = archive_previous(report_dir, code, keep=target)
    src = archive_sources(
        report_dir, stem,
        {"01_排名当前快照.json": snap, "02_排名历史快照.json": hist},
        stats,
        {"code": code, "pro_id": pro_id, "site": site, "snapshot_date": snap_meta["last"],
         "log_days": log_meta["days"], "log_first": log_meta["first"], "log_last": log_meta["last"],
         "missing": log_meta["missing"]},
    )
    print(f"报告：{target}")
    print(f"数据源：{src}")
    if moved:
        print(f"已归档旧报告 {len(moved)} 份：{', '.join(moved)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
