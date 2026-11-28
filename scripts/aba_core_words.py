#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""指令 28：ABA 核心词下载清单（只读 ERP + 本地 ABA 目录）

用途
----
从自建 ERP 词池（``Amazon.dbo.PickPwKView``）里挑出该产品最值得做
ABA 历年走势跟踪的核心词（默认 <=10 个），并与已有
``词aba排名-历年走势/`` 目录里已下载的文件比对，输出「已下载 / 待下载」。

设计原则
--------
* 只读：ERP 只读账号 + 本地目录扫描，不连领星/优麦云，不写任何广告实体。
* ABA 走势唯一用途是定预算节奏与攻坚时点，因此选词按「决策价值」而非「搜索量」排序。
* 品类骨架大词（根词 / 根词+for men）必选，不占 10 个名额里的可省部分。
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
from pathlib import Path

CONFIG_PATH = Path(r"{PRODUCT_ROOT}/01_公共资料/03_系统配置/sql-server-erp-connection.json")
PRODUCT_ROOTS = [Path(r"{PRODUCT_ROOT}/03_已上架产品"), Path(r"{PRODUCT_ROOT}/00_OtherSPro")]
ABA_SUBDIR = Path("09_广告日志/01 词库管理/词aba排名-历年走势")

# 排除：性别/年龄不对口
BAD_TOKENS = ("women", "womens", "woman", "girls", "girl", "ladies", "kids", "kid",
              "boys", "boy", "toddler", "baby", "infant", "youth")
# 排除：竞品品牌词（不进核心词清单）
BRANDS = ("timberland", "nortiv", "keen", "columbia", "salomon", "wolverine", "muck",
          "hunter", "brunt", "ugg", "merrell", "danner", "red wing", "ariat", "carhartt",
          "skechers", "crocs", "dr martens", "bogs", "kamik", "sorel")
# 排除：与品类无关的超大泛词
GENERIC = {"boots", "shoes", "sneakers", "sandals", "slippers", "clothing"}
# 宽楦标记
WIDE_RE = re.compile(r"(wide|toe box|\b2e\b|\b4e\b|extra wide|xx wide)", re.I)
DISCARD_TAG = "3弃置"


def connect():
    pwd = os.environ.get("ERP_SQLSERVER_PASSWORD")
    if not pwd:
        raise SystemExit("[ERR] 缺少环境变量 ERP_SQLSERVER_PASSWORD（密码不落盘，必须由环境注入）")
    try:
        import pyodbc
    except ImportError:
        raise SystemExit("[ERR] 未安装 pyodbc：pip install pyodbc")
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    cs = (
        f"DRIVER={{{cfg['driver']}}};SERVER={cfg['server']},{cfg['port']};"
        f"DATABASE={cfg['database']};UID={cfg['username']};PWD={pwd};"
        "TrustServerCertificate=yes;"
    )
    return pyodbc.connect(cs, timeout=30)


def resolve_root(code: str, explicit: str | None) -> Path:
    if explicit:
        p = Path(explicit)
        if not p.exists():
            raise SystemExit(f"[ERR] 产品根不存在：{p}")
        return p
    for base in PRODUCT_ROOTS:
        for p in base.glob(f"{code} *"):
            if p.is_dir():
                return p
    raise SystemExit(f"[ERR] 两个产品根下都没找到 `{code} *` 目录，请用 --product-root 指定")


def resolve_pro_id(root: Path, explicit: int | None) -> int:
    if explicit:
        return explicit
    for name in (f"{root.name.split()[0]}_00_产品固定信息.md",):
        fp = root / name
        if fp.exists():
            m = re.search(r"ERP 产品编号[^\d]{0,12}(\d{4,})", fp.read_text(encoding="utf-8", errors="ignore"))
            if m:
                return int(m.group(1))
    raise SystemExit("[ERR] 未能从产品固定信息解析 ERP 产品编号，请用 --pro-id 指定")


def load_pool(conn, pro_id: int) -> list[dict]:
    cur = conn.cursor()
    cur.execute(
        """SELECT [Keyword],[SearchVolume30],[SearchVolumeDaily],[MASKED-TOKEN-023],
                  [RankOra],[RankAdv],[IsMain],[IsLongTail],[Tags]
           FROM [Amazon].[dbo].[PickPwKView]
           WHERE [ProId] = ? AND [AmzSiteNo] = 1""",
        pro_id,
    )
    rows = []
    for r in cur.fetchall():
        rows.append({
            "keyword": (r[0] or "").strip(),
            "vol30": float(r[1] or 0),
            "daily": float(r[2] or 0),
            "growth": float(r[3] or 0),
            "rank_ora": int(r[4] or 0),
            "rank_adv": int(r[5] or 0),
            "is_main": bool(r[6]),
            "tags": (r[8] or ""),
        })
    return [x for x in rows if x["keyword"]]


def load_downloaded(aba_dir: Path) -> dict[str, dict]:
    """读 ABA 目录里每个 xlsx 的真实搜索词（文件名会被导出端截断，不能靠文件名）"""
    out: dict[str, dict] = {}
    files = [f for f in glob.glob(str(aba_dir / "*.xlsx"))]
    for fp in files:
        try:
            import openpyxl
            wb = openpyxl.load_workbook(fp, read_only=True, data_only=True)
            ws = wb[wb.sheetnames[0]]
            kw, weeks, dates = None, 0, []
            for row in ws.iter_rows(min_row=2, values_only=True):
                if not row or len(row) < 6 or not row[1]:
                    continue
                if kw is None:
                    kw = str(row[1]).strip()
                weeks += 1
                if row[4]:
                    dates.append(str(row[4])[:10])
            wb.close()
            if kw:
                out[kw.lower()] = {
                    "file": os.path.basename(fp),
                    "weeks": weeks,
                    "start": min(dates) if dates else "",
                    "end": max(dates) if dates else "",
                }
        except Exception as exc:  # noqa: BLE001
            print(f"[WARN] 读取失败 {os.path.basename(fp)}: {exc}", file=sys.stderr)
    return out


def classify(kw: str, rec: dict, skeleton: list[str], require: list[str]) -> tuple[str, int] | None:
    """返回 (类别, 类内优先级越小越靠前) 或 None 表示排除"""
    low = kw.lower().strip()
    if any(t in low.split() or f" {t} " in f" {low} " for t in BAD_TOKENS):
        return None
    if any(b in low for b in BRANDS):
        return None
    if DISCARD_TAG in rec["tags"]:
        return None
    if low in GENERIC:
        return None
    if low in skeleton:
        return ("骨架", 0)
    # 宽楦词不受品类根词闸限制（"wide toe box boots" 本身不含 snow/winter，但正是产品优势区）
    if WIDE_RE.search(low):
        if rec["vol30"] < 800:  # 量太小的宽楦词属长尾精准词，归指令 23 词库而非 ABA 走势
            return None
        return ("宽楦", 2)
    # 品类相关性闸：非骨架/非宽楦词必须命中本品类根词之一（避免 hiking / rubber 等旁支混入）。
    # 例外：`mens boots` / `boots for men` 这类极简形式是品类上位词，但只允许按「上位泛词」判定，
    # 不能借道进入「有排名近义大词」（否则 mens hiking boots 这类旁支会混进来）。
    if require and not any(t in low for t in require):
        is_upper = ("boots" in low.split() and len(low.split()) <= 3
                    and any(x in low for x in ("men", "mens", "men's")))
        if not is_upper:
            return None
        return ("上位泛词", 3) if rec["vol30"] >= 40000 else None
    if any(x in low for x in ("for men", "mens", "men's", " men ")):
        if rec["rank_ora"] > 0 and rec["vol30"] >= 5000:
            return ("有排名近义大词", 1)
        if rec["vol30"] >= 40000:
            return ("上位泛词", 3)
        return None
    return None


# 非骨架词的配额：保证宽楦词与上位泛词不被大词全部挤掉
CLASS_QUOTA = {"有排名近义大词": 3, "宽楦": 2, "上位泛词": 1}


def normalize(kw: str) -> str:
    """同义写法归并：for/the 丢弃，men/mens/men's→man，用于去重"""
    toks = [t for t in re.split(r"\s+", kw.lower().strip()) if t and t not in {"for", "the", "a"}]
    toks = ["man" if t in {"men", "mens", "men's", "man", "man's"} else t for t in toks]
    toks = ["woman" if t in {"women", "womens", "women's"} else t for t in toks]
    return "|".join(sorted(toks))


def score(cat: str, rec: dict) -> float:
    """越大越优。排名靠前 > 月搜 > 增长；极小基数的暴增要降权，否则 1300% 会压过真需求词"""
    base = {"骨架": 1e9, "有排名近义大词": 1e6, "宽楦": 2e5, "上位泛词": 1e4}.get(cat, 0)
    rank_bonus = min(200_000 / max(rec["rank_ora"], 1), 3000) if rec["rank_ora"] else 0
    vol = rec["vol30"] * (0.3 if rec["vol30"] < 500 else 1.0)  # 月搜 <500 多为失真/极小基数
    growth = min(max(rec["growth"], 0), 200) * 8
    return base + vol + rank_bonus + growth


def main() -> int:
    ap = argparse.ArgumentParser(description="指令 28：ABA 核心词下载清单")
    ap.add_argument("--product-code", required=True)
    ap.add_argument("--product-root", default=None)
    ap.add_argument("--pro-id", type=int, default=None)
    ap.add_argument("--top", type=int, default=10, help="总清单上限（含骨架词），默认 10")
    ap.add_argument("--dir", default=None, help="ABA 目录，缺省按产品根拼")
    ap.add_argument("--skeleton", default="", help="品类骨架词，逗号分隔（必选、不占可省名额）")
    ap.add_argument("--require-token", default="", help="非骨架词必须命中的品类根词，逗号分隔；缺省自动从骨架词提取")
    ap.add_argument("--json-out", default=None)
    args = ap.parse_args()

    root = resolve_root(args.product_code, args.product_root)
    pro_id = resolve_pro_id(root, args.pro_id)
    aba_dir = Path(args.dir) if args.dir else root / ABA_SUBDIR
    if not aba_dir.exists():
        aba_dir.mkdir(parents=True, exist_ok=True)

    skeleton = [s.strip().lower() for s in args.skeleton.split(",") if s.strip()]
    if args.require_token:
        require = [t.strip().lower() for t in args.require_token.split(",") if t.strip()]
    else:
        # 从骨架词里去掉泛词 boots/boot 后剩下的品类根词（snow / winter ...）
        require = sorted({
            w for s in skeleton for w in re.split(r"[\s]+", s)
            if len(w) >= 3 and w not in {"boots", "boot", "for", "men", "mens", "men's", "and"}
        })
    conn = connect()
    pool = load_pool(conn, pro_id)
    conn.close()
    downloaded = load_downloaded(aba_dir)

    groups: dict[str, list[dict]] = {}
    for rec in pool:
        c = classify(rec["keyword"], rec, skeleton, require)
        if not c:
            continue
        cat, _ = c
        groups.setdefault(cat, []).append({**rec, "cat": cat, "score": score(cat, rec)})
    for v in groups.values():
        v.sort(key=lambda r: (-r["score"], -r["vol30"]))
    # 同义写法归并（winter shoes for men ≡ mens winter shoes），只留分数最高的那个。
    # 注意：ABA 是逐词条统计的，"winter boots for men" 与 "mens winter boots" 是两个独立词条，
    # 因此骨架词加 SK: 前缀单独登记，不吃掉同义的大词。
    seen: set[str] = set()
    for cat, v in groups.items():
        keep = []
        for r in v:
            n = ("SK:" + normalize(r["keyword"])) if cat == "骨架" else normalize(r["keyword"])
            if n in seen:
                continue
            seen.add(n)
            keep.append(r)
        groups[cat] = keep

    # 骨架词全取；其余按配额，配额未满时可从其他类补
    picked = list(groups.get("骨架", []))
    budget = max(args.top - len(picked), 0)
    for cat in ("有排名近义大词", "宽楦", "上位泛词"):
        take = min(CLASS_QUOTA.get(cat, 0), budget)
        picked.extend(groups.get(cat, [])[:take])
        budget -= len(groups.get(cat, [])[:take])
    if budget > 0:  # 配额没用满，按分数补
        rest = [r for cat, v in groups.items() if cat != "骨架" for r in v if r not in picked]
        rest.sort(key=lambda r: -r["score"])
        picked.extend(rest[:budget])
    picked.sort(key=lambda r: ({"骨架": 0, "有排名近义大词": 1, "宽楦": 2, "上位泛词": 3}[r["cat"]], -r["score"]))
    picked = picked[: max(args.top, len(skeleton))]

    # 骨架词缺失提示
    missing_sk = [s for s in skeleton if not any(p["keyword"].lower() == s for p in picked)]

    print(f"=== 指令 28 ABA 核心词清单  {args.product_code} / ProId {pro_id} ===")
    print(f"ABA 目录：{aba_dir}")
    print(f"词池 {len(pool)} 词 → 入选 {len(picked)} 个（上限 {args.top}）")
    if missing_sk:
        print(f"[WARN] 骨架词在 ERP 词池里找不到：{', '.join(missing_sk)}（仍需下载，ERP 里没有不代表 ABA 里没有）")

    done = [p for p in picked if p["keyword"].lower() in downloaded]
    todo = [p for p in picked if p["keyword"].lower() not in downloaded]
    print(f"\n已下载 {len(done)} 个 / 待下载 {len(todo)} 个\n")

    def show(items, tag):
        for i, p in enumerate(items, 1):
            meta = downloaded.get(p["keyword"].lower())
            flag = f"已下载 {meta['weeks']}周 {meta['start']}~{meta['end']}" if meta else "待下载"
            warn = "  [月搜疑似失真]" if (0 < p["rank_ora"] and p["vol30"] < 500) else ""
            print(f"  {i:>2}. {p['keyword']:<34} 月搜 {p['vol30']:>8,.0f}  {p['growth']:>+6.0f}%  "
                  f"自然排名 {p['rank_ora']:>5}  [{p['cat']}]  {flag}{warn}")

    if todo:
        print("【待下载】")
        show(todo, "todo")
    if done:
        print("\n【已下载】")
        show(done, "done")

    if args.json_out:
        payload = {
            "product_code": args.product_code,
            "pro_id": pro_id,
            "aba_dir": str(aba_dir),
            "pool_size": len(pool),
            "skeleton_missing": missing_sk,
            "downloaded": [p["keyword"] for p in done],
            "pending": [{k: p[k] for k in ("keyword", "vol30", "growth", "rank_ora", "cat")} for p in todo],
        }
        Path(args.json_out).write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n[json] {args.json_out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
