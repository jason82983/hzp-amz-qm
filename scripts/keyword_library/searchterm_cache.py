#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""14 天搜索词采集件的「近 3 天复用」判定与旧版归档（用户 2026-11-05 定）。

规则来源（651 SKILL.md 指令 20 / 25 / 32）：
- **近 3 天采集过就不重复下载**，除非用户明确说「重新下载 / 重拉 / 刷新 / 重新采集」。
- **有采集就存新的，旧的放历史文件夹**：新采集件落 `初始采集-对标词库/` 根部，同产品的旧版一律移入
  同目录 `历史文件/`，根部只留最新一版（与「同层只留一份防双计」一致）。

本文件是「采集目录搜索词 CSV」这一命名族的**唯一实现**（`scripts/naming.py` 只管报告类产物，
其正则要求文件名里带指令号与 `_YYYYMMDD_HHMMSS`，套不到 `{Code}_V002_搜索词_14天_20261019-20261101.csv`
这种命名）。禁止在别处再写一套匹配/移动逻辑。

用法::

    # 判定能否复用（退出码 0=可复用 1=需重新采集）
    python searchterm_cache.py check --root "E:/.../{Code} 示例靴类A" --code {Code} --days 14 --max-age 3

    # 新采集落地后归档旧版（先 --dry-run 看会动谁）
    python searchterm_cache.py archive --root "E:/.../{Code} 示例靴类A" --code {Code} --dry-run
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date, datetime
from pathlib import Path

SRC_SUBDIR = Path("09_广告日志") / "01 词库管理" / "初始采集-对标词库"
ARCHIVE_DIRNAME = "历史文件"

#: 权威全量件：<Code>_V###_搜索词_<N>天_<起>-<止>.csv（指令 20 与 25 同名同构）
FULL_RE = re.compile(
    r"^(?:6-5-1_)?(?P<code>[A-Za-z0-9]+)_V(?P<ver>\d{3,})_搜索词_(?P<days>\d+)天_"
    r"(?P<start>\d{8})-(?P<end>\d{8})\.csv$"
)
#: 同一批的伴随件（只为取采集时刻 / 判断是否为同一版）
SIBLING_TOKENS = (
    "搜索词AI查询表", "搜索词报告", "出单关键词", "出单ASIN形词",
    "搜索词情况汇总", "出单搜索词",
)
TS_RE = re.compile(r"(?P<d>\d{8})_(?P<t>\d{6})")
VER_TOKEN_RE = re.compile(r"_V(?P<ver>\d{3,})_")


def src_dir_of(root: Path) -> Path:
    if (root / SRC_SUBDIR).is_dir():
        return root / SRC_SUBDIR
    if root.name == "初始采集-对标词库":
        return root
    raise SystemExit(f"[ERR] 找不到采集目录：{root / SRC_SUBDIR}")


def parse_full(path: Path, code: str):
    """把权威全量件解析成记录；不是本产品/不是全量件返回 None。"""
    m = FULL_RE.match(path.name)
    if not m:
        return None
    if m.group("code").upper() != code.upper():
        return None
    start = datetime.strptime(m.group("start"), "%Y%m%d").date()
    end = datetime.strptime(m.group("end"), "%Y%m%d").date()
    return {
        "path": str(path),
        "name": path.name,
        "version": int(m.group("ver")),
        "days": int(m.group("days")),
        "window_start": start.isoformat(),
        "window_end": end.isoformat(),
        "window_days": (end - start).days + 1,
    }


def collected_at(rec: dict, folder: Path) -> tuple[datetime, str]:
    """采集时刻：文件名时间戳 → 同版伴随件时间戳 → 文件 mtime。"""
    m = TS_RE.search(rec["name"])
    if m:
        return datetime.strptime(m.group("d") + m.group("t"), "%Y%m%d%H%M%S"), "filename"
    tag = "_V%03d_" % rec["version"]
    best = None
    for p in folder.iterdir():
        if not p.is_file() or tag not in p.name:
            continue
        mm = TS_RE.search(p.name)
        if mm:
            ts = datetime.strptime(mm.group("d") + mm.group("t"), "%Y%m%d%H%M%S")
            best = ts if best is None or ts > best else best
    if best:
        return best, "sibling"
    return datetime.fromtimestamp(Path(rec["path"]).stat().st_mtime), "mtime"


def scan(folder: Path, code: str) -> list[dict]:
    recs = []
    for p in folder.iterdir():
        if not p.is_file():
            continue
        rec = parse_full(p, code)
        if not rec:
            continue
        ts, src = collected_at(rec, folder)
        rec["collected_at"] = ts.strftime("%Y-%m-%d %H:%M:%S")
        rec["collected_src"] = src
        rec["age_days"] = (date.today() - ts.date()).days
        rec["end_lag_days"] = (date.today() - datetime.strptime(rec["window_end"], "%Y-%m-%d").date()).days
        rec["bytes"] = p.stat().st_size
        recs.append(rec)
    recs.sort(key=lambda r: (r["version"], r["collected_at"]), reverse=True)
    return recs


def pick(recs: list[dict], days: int, max_age: int):
    """可复用的最优件：窗口够长 + 采集时刻在 max_age 天内；取版本最高、采集最新的那份。"""
    for r in recs:
        if r["age_days"] <= max_age and r["window_days"] >= days:
            return r
    return None


def cmd_check(args) -> int:
    root = Path(args.root).resolve()
    folder = src_dir_of(root)
    recs = scan(folder, args.code)
    hit = pick(recs, args.days, args.max_age)

    print(f"[采集目录] {folder}")
    print(f"[判定] {args.code} ｜ 需要 {args.days} 天 ｜ 复用门槛 = 采集时刻距今 ≤ {args.max_age} 天")
    if not recs:
        print("  ✗ 没有任何本产品全量搜索词 CSV → **必须重新采集**")
    for r in recs:
        flag = "✅可复用" if r["age_days"] <= args.max_age and r["window_days"] >= args.days else "✗不复用"
        why = ""
        if r["age_days"] > args.max_age:
            why = f"采集于 {r['age_days']} 天前 > {args.max_age}"
        elif r["window_days"] < args.days:
            why = f"窗口仅 {r['window_days']} 天 < {args.days}"
        print(f"  {flag} V{r['version']:03d} {r['window_start']}~{r['window_end']} "
              f"({r['window_days']}天) 采集 {r['collected_at']}({r['collected_src']}) "
              f"距今天 {r['age_days']} 天 末日晚 {r['end_lag_days']} 天 {why}")

    if hit:
        print("\n[结论] **复用，不要重新下载**")
        print(f"  用这一份：{hit['name']}")
        print(f"  窗口 {hit['window_start']} ~ {hit['window_end']}（{hit['window_days']} 天），"
              f"采集于 {hit['collected_at']}，距今天 {hit['age_days']} 天")
        print(f"  报告正文必须写明：数据源 = 沿用 {hit['collected_at'][:10]} 采集件，"
              f"窗口末日晚 {hit['end_lag_days']} 天（未重新采集）")
    else:
        print("\n[结论] **需重新采集**（无 3 天内可用件）")
    if args.json:
        print(json.dumps({"reusable": bool(hit), "picked": hit, "all": recs},
                         ensure_ascii=False, indent=1))
    return 0 if hit else 1


def cmd_archive(args) -> int:
    """新采集落地后：同产品全量件只留最新一版在根部，其余移入 历史文件/。"""
    root = Path(args.root).resolve()
    folder = src_dir_of(root)
    recs = scan(folder, args.code)
    if not recs:
        print("[归档] 无候选")
        return 0
    keep = recs[0]
    if args.keep:
        m = [r for r in recs if r["name"] == args.keep]
        if not m:
            print(f"[ERR] --keep 指定的文件不在候选里：{args.keep}")
            return 2
        keep = m[0]
    archive = folder / ARCHIVE_DIRNAME
    moved, failed, kept = [], [], [keep["name"]]
    for r in recs:
        if r["name"] == keep["name"]:
            continue
        src = Path(r["path"])
        if args.dry_run:
            moved.append(f"[dry] {src.name}")
            continue
        try:
            archive.mkdir(exist_ok=True)
            dst = archive / src.name
            if dst.exists():
                dst = archive / f"{src.stem}_dup{src.suffix}"
            src.rename(dst)
            moved.append(dst.name)
        except OSError as exc:
            failed.append(f"{src.name} :: {exc}")
    print(f"[归档] 保留 {keep['name']}（V{keep['version']:03d}）")
    for n in moved:
        print(f"  移入历史文件/ {n}")
    for n in failed:
        print(f"  ✗ 移动失败（多为被 Excel/浏览器占用，关掉后重跑）：{n}")
    if not args.dry_run and moved:
        # 同版伴随件（AI 查询表 / 报告 md+html）一并归档，根部只留最新一版全套
        tag = "_V%03d_" % keep["version"]
        for p in list(folder.iterdir()):
            if not p.is_file() or p.name == keep["name"] or tag in p.name:
                continue
            if not any(t in p.name for t in SIBLING_TOKENS):
                continue
            try:
                archive.mkdir(exist_ok=True)
                dst = archive / p.name
                if dst.exists():
                    dst = archive / f"{p.stem}_dup{p.suffix}"
                p.rename(dst)
                print(f"  移入历史文件/ {p.name}（旧版伴随件）")
            except OSError as exc:
                print(f"  ✗ 移动失败：{p.name} :: {exc}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="14 天搜索词采集件复用判定 / 旧版归档")
    sub = ap.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("check", help="判定近 3 天是否已采集、能否直接复用")
    c.add_argument("--root", required=True, help="产品根目录（含 09_广告日志）")
    c.add_argument("--code", required=True)
    c.add_argument("--days", type=int, default=14, help="需要的天数（默认 14）")
    c.add_argument("--max-age", type=int, default=3, help="可复用的最大采集天数（默认 3）")
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=cmd_check)

    a = sub.add_parser("archive", help="新采集落地后把旧版移入 历史文件/")
    a.add_argument("--root", required=True)
    a.add_argument("--code", required=True)
    a.add_argument("--keep", default=None, help="指定保留的文件名；缺省保留版本号最大的一份")
    a.add_argument("--dry-run", action="store_true")
    a.set_defaults(func=cmd_archive)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
