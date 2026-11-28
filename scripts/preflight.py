# -*- coding: utf-8 -*-
"""产品档案前置校验（硬门）。

用途：任何指令执行前，先判定目标产品在本机是否「存在且档案齐全」，
不通过即停，避免在无档案的产品上取数、建活动、改价或出报告。

档案两套口径并存，任一存在即算「有档案」：
  · 0-1 体系：`<Code>_01_产品档案.md`（或 `01_产品档案.md`）
  · 651 体系：`<Code>_00_AI记忆卡.md`（广告现态快照）

用法：
    python preflight.py --code {Code}
    python preflight.py --code {Code} --action write    # 写操作口径
    python preflight.py --code {Code} --action build    # 建档口径，只要目录可定位
    python preflight.py --code {Code} --json
    python preflight.py --list                      # 列出本机产品

退出码：
    0  通过（档案齐全）
    2  产品目录不存在        —— 全部动作禁止
    3  目录存在但无任何档案  —— 只允许建档类
    4  缺 09_广告日志        —— 允许读分析，禁止写入类报告与归档
    5  有档案但缺记忆卡      —— 允许执行，写前提示补卡（不阻断）
    9  参数错误
"""
import argparse
import json
import os
import sys

ROOTS = [
    r"{PRODUCT_ROOT}\03_已上架产品",
    r"{PRODUCT_ROOT}\02_新品待开发",
    r"{PRODUCT_ROOT}\00_OtherSPro",
]
ARCHIVE_SUFFIX = "_01_产品档案.md"
CARD_SUFFIX = "_00_AI记忆卡.md"
LOG_DIR = "09_广告日志"


def find_product(code):
    """按「文件夹名首个 token」定位；代码大小写不敏感，不做前缀/包含匹配。"""
    code = code.strip()
    hits = []
    for root in ROOTS:
        if not os.path.isdir(root):
            continue
        for name in sorted(os.listdir(root)):
            p = os.path.join(root, name)
            if not os.path.isdir(p):
                continue
            head = name.split(" ")[0].split("_")[0].strip()
            if head.upper() == code.upper():
                hits.append(p)
    return hits


def _pick(names, suffix):
    cand = [n for n in names if n.endswith(suffix) and ".bak" not in n and ".bk_" not in n]
    return cand[0] if cand else None


def judge(path):
    if path is None:
        return 2, "blocked", "产品目录不存在", None, None
    names = os.listdir(path)
    archive = _pick(names, ARCHIVE_SUFFIX)
    card = _pick(names, CARD_SUFFIX)
    has_log = os.path.isdir(os.path.join(path, LOG_DIR))
    if archive is None and card is None:
        return 3, "no_archive", "有目录但无任何档案（产品档案与记忆卡都缺）", None, None
    if not has_log:
        return 4, "log_missing", "缺 09_广告日志 目录", archive, card
    if card is None:
        return 5, "card_missing", "有产品档案但缺 AI 记忆卡（广告现态快照）", archive, card
    return 0, "ready", "档案齐全", archive, card


ALLOW = {
    0: "全部动作（取数／分析／建活动／改价／出报告／归档）",
    2: "无。不取数、不建档、不建活动、不追问是否补建",
    3: "仅建档类（708／709／714／715）；禁止写操作与结论型报告",
    4: "读分析可用；禁止写入类报告与日志归档",
    5: "全部动作可用；写操作前先提示补记忆卡",
}
OK_CODES = (0, 5)


def main():
    ap = argparse.ArgumentParser(add_help=True)
    ap.add_argument("--code", help="产品代码，如 {Code-1}、{Code-2}、{Code-3}")
    ap.add_argument("--action", default="read", choices=["read", "write", "build"])
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()

    if a.list:
        for root in ROOTS:
            if not os.path.isdir(root):
                continue
            for name in sorted(os.listdir(root)):
                if os.path.isdir(os.path.join(root, name)):
                    print(name)
        return 0

    if not a.code:
        print("[FAIL] 未提供产品代码（--code）")
        return 9

    hits = find_product(a.code)
    code, status, reason, archive, card = judge(hits[0] if hits else None)

    if code == 2:
        ok = False
    elif a.action == "build":
        ok = True
    elif a.action == "write":
        ok = code in OK_CODES
    else:
        ok = code in OK_CODES or code == 4

    verdict = "PASS" if ok else "BLOCK"
    out = {
        "code": a.code,
        "action": a.action,
        "status": status,
        "reason": reason,
        "verdict": verdict,
        "path": hits[0] if hits else None,
        "archive": archive,
        "memcard": card,
        "allow": ALLOW.get(code, ""),
        "conflicts": hits[1:] if len(hits) > 1 else [],
    }

    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=2))
    else:
        print(f"[{verdict}] 产品 {a.code} / 动作 {a.action}")
        print(f"  状态：{reason}（{status}）")
        print(f"  允许：{ALLOW.get(code, '')}")
        if hits:
            print(f"  目录：{hits[0]}")
            print(f"  产品档案：{archive or '缺'}｜AI记忆卡：{card or '缺'}")
            if len(hits) > 1:
                print(f"  [WARN] 同代码命中 {len(hits)} 个目录：")
                for h in hits:
                    print(f"        {h}")
        else:
            print(f"  已查根目录：{'; '.join(ROOTS)}")

    if not ok:
        return code if code not in (0, 5) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
