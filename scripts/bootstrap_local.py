#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
651 · 私有事实层生成器（bootstrap_local）
========================================

本仓库只保存规则、报表模板与数据配置结构；所有真实产品与店铺事实由本脚本
从产品根目录**本地生成**，不进入仓库。

用法
----
    python scripts/bootstrap_local.py --root "E:/产品目录根"
    python scripts/bootstrap_local.py --root "E:/产品目录根" --out ./LOCAL_CONTEXT.md

输入（只读）
------------
    {root}/01_公共资料/08_店铺固定信息/<店铺>.md     店铺身份常量
    {root}/03_已上架产品/<目录>/<Code>_00_产品固定信息.md   产品身份与广告配置
    {root}/03_已上架产品/<目录>/<Code>_00_AI记忆卡.md      现态指针（只索引，不复写）

输出
----
    LOCAL_CONTEXT.md   人读版（Markdown 表）
    local_facts.json   机读版（供脚本/Agent 直接取字段）

约定
----
- 缺项一律写 `MISSING`，**不猜、不用示例值兜底**。
- 不修改、不新建、不删除任何产品档案文件。
- 生成物 `generated_at` 超过 7 天应重跑；与接口返回值冲突时以接口为准。
"""
import os
import re
import sys
import json
import glob
import argparse
import datetime

SHOP_FIELDS = {
    "sellerId": "seller_id",
    "seller_id": "seller_id",
    "sid": "sid",
    "profile_id": "profile_id",
    "store_id": "store_id",
    "marketplace_string_id": "marketplace_id",
    "Marketplace": "marketplace_id",
}

PROD_FIELDS = {
    "Product_Code": "code",
    "产品名称": "name",
    "主 ASIN": "parent_asin",
    "父 ASIN": "parent_asin",
    "子 ASIN 数": "sku_count",
    "所属店铺": "shop",
    "领星 sid": "sid",
    "广告 profile_id": "profile_id",
    "Portfolio ID": "portfolio_id",
    "CampaignPrefix": "campaign_prefix",
}

KEY_HDR = ("字段", "项目", "Product_Code", "参数")
VAL_HDR = ("值", "内容", "说明", "取值")


def parse_kv(path):
    """按表头定位「字段列 / 值列」，兼容 2 列与 3 列表格。"""
    out, hdr = {}, None
    try:
        fh = open(path, encoding="utf-8", errors="ignore")
    except OSError:
        return out
    for line in fh:
        if not line.startswith("|"):
            hdr = None
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not cells or all(set(c) <= {"-", ":", " "} for c in cells):
            continue
        if hdr is None:
            hdr = cells
            continue
        ki = next((i for i, h in enumerate(hdr) if h in KEY_HDR), None)
        vi = next((i for i, h in enumerate(hdr) if h in VAL_HDR), None)
        if ki is None or vi is None or max(ki, vi) >= len(cells):
            continue
        k = cells[ki].strip().strip("`").strip()
        v = cells[vi].strip().strip("`").strip()
        if k and v and v not in {"-", "—"}:
            out.setdefault(k, v)
    fh.close()
    return out


def first_of(kv, keys, default="MISSING"):
    for k in keys:
        if k in kv and kv[k]:
            return kv[k]
    return default


def read_shops(root):
    d = os.path.join(root, "01_公共资料", "08_店铺固定信息")
    rows = []
    if not os.path.isdir(d):
        return rows, "店铺固定信息目录不存在：%s" % d
    for f in sorted(glob.glob(os.path.join(d, "*.md"))):
        name = os.path.basename(f)[:-3]
        if name.startswith("_") or name.upper() == "README":
            continue
        kv = parse_kv(f)
        rows.append({
            "store_name": name,
            "seller_id": first_of(kv, ["sellerId", "seller_id", "优麦云 sellerId"]),
            "sid": first_of(kv, ["sid", "领星 sid", "seller_id(领星)"]),
            "profile_id": first_of(kv, ["profile_id", "广告 profile_id"]),
            "store_id": first_of(kv, ["store_id", "广告 store_id"]),
            "marketplace_id": first_of(kv, ["marketplace_string_id", "marketplace_id", "Marketplace"]),
            "source": os.path.relpath(f, root).replace("\\", "/"),
        })
    return rows, None


PRODUCT_ROOTS = ("03_已上架产品", "00_OtherSPro")


def iter_product_dirs(root):
    """列举两个产品根下的产品文件夹：03_已上架产品 / 00_OtherSPro。
    用户新建或从模板复制的空文件夹同样会被列出（缺项由后续步骤标 MISSING）。
    """
    for sub in PRODUCT_ROOTS:
        d = os.path.join(root, sub)
        if not os.path.isdir(d):
            continue
        for name in sorted(os.listdir(d)):
            p = os.path.join(d, name)
            if os.path.isdir(p) and not name.startswith((".", "_", "~")):
                yield sub, name, p


def read_products(root):
    rows = []
    seen = set()
    found_root = any(os.path.isdir(os.path.join(root, x)) for x in PRODUCT_ROOTS)
    for sub, name, p in iter_product_dirs(root):
        code = name.split(" ")[0].split("_")[0]
        if code in seen:
            continue
        seen.add(code)
        files = glob.glob(os.path.join(p, "*_00_产品固定信息.md"))
        if not files:
            rows.append({"code": code, "name": name, "group": sub,
                         "status": "无固定信息文件（新建或待补档）"})
            continue
        kv = parse_kv(files[0])
        row = {"code": kv.get("Product_Code", code), "group": sub, "status": "ok"}
        for k, field in PROD_FIELDS.items():
            if k in kv and kv[k]:
                row[field] = kv[k]
        row.setdefault("name", "MISSING")
        row["source"] = os.path.relpath(files[0], root).replace("\\", "/")
        rows.append(row)
    if not found_root:
        return rows, ("尚无产品：两个产品根都不存在。新建 %s 后把产品文件夹（可用 "
                      "templates/PRODUCT_FOLDER 复制）放进去，再重跑本脚本。" % " / ".join(PRODUCT_ROOTS))
    if not rows:
        return rows, ("尚无产品：%s 下没有任何产品文件夹。复制一份产品文件夹（模板见 "
                      "templates/PRODUCT_FOLDER）进去后重跑。" % " / ".join(PRODUCT_ROOTS))
    return rows, None


def read_memcards(root):
    out = []
    paths = []
    for sub in PRODUCT_ROOTS:
        paths += glob.glob(os.path.join(root, sub, "*", "*_00_AI记忆卡.md"))
    for f in sorted(paths):
        code = os.path.basename(f).split("_")[0]
        heads = []
        try:
            for line in open(f, encoding="utf-8", errors="ignore"):
                if line.startswith("#"):
                    heads.append(line.strip("# ").strip())
                if len(heads) >= 6:
                    break
        except OSError:
            pass
        out.append({"code": code,
                    "path": os.path.relpath(f, root).replace("\\", "/"),
                    "sections": heads})
    return out


def render(root, shops, products, memcards, warn):
    now = datetime.datetime.now()
    L = ["# LOCAL_CONTEXT · 651 私有事实层", "",
         "> 生成物，**请勿手工编辑**；档案变化后重跑 `bootstrap_local.py`。",
         "> 生成时间：%s　根路径：`%s`" % (now.strftime("%Y-%m-%d %H:%M"), root),
         "> 店铺 %d · 产品 %d · 记忆卡 %d　（`MISSING`＝档案缺项，补齐后重跑）" % (len(shops), len(products), len(memcards)),
         "", "---", "",
         "## 一、店铺常量", ""]
    if shops:
        L += ["| 店铺 | 优麦云seller_id | 领星sid | profile_id | store_id | marketplace |",
              "|---|---|---|---|---|---|"]
        for r in shops:
            L.append("| %s | %s | %s | %s | %s | %s |" % (
                r["store_name"], r["seller_id"], r["sid"], r["profile_id"],
                r["store_id"], r["marketplace_id"]))
    else:
        L.append("- `MISSING`：未解析到店铺固定信息（%s）" % (warn.get("shops") or "目录为空"))

    L += ["", "## 二、产品清单", ""]
    if products:
        L += ["| 代码 | 名称 | 主ASIN | 子ASIN数 | 店铺 | profile_id | Portfolio | 前缀 |",
              "|---|---|---|---|---|---|---|---|"]
        for r in products:
            L.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
                r.get("code", "?"), r.get("name", "MISSING"), r.get("parent_asin", "MISSING"),
                r.get("sku_count", "MISSING"), r.get("shop", "MISSING"),
                r.get("profile_id", "MISSING"), r.get("portfolio_id", "MISSING"),
                r.get("campaign_prefix", "MISSING")))
    else:
        L.append("- `MISSING`：未解析到产品（%s）" % (warn.get("products") or "目录为空"))

    L += ["", "## 三、记忆卡指针（现态从这里读，不复制）", ""]
    if memcards:
        for r in memcards:
            sec = ("　章节：`%s`" % " / ".join(r["sections"][:4])) if r["sections"] else ""
            L.append("- `%s` → `%s`%s" % (r["code"], r["path"], sec))
    else:
        L.append("- `MISSING`：未找到 `*_00_AI记忆卡.md`")

    miss = [(r.get("code", "?"), k) for r in products for k, v in r.items() if v == "MISSING"]
    nofile = [r.get("code", "?") for r in products if r.get("status") == "无固定信息文件"]
    L += ["", "## 四、缺项统计", "",
          "- 产品字段缺项：**%d** 项%s" % (len(miss), ("　" + "；".join("%s.%s" % m for m in miss[:20])) if miss else ""),
          "- 无固定信息文件：**%d** 个%s" % (len(nofile), ("　" + " / ".join(nofile)) if nofile else ""),
          "", "---", "",
          "## 五、读取口径（与 SKILL.md 一致）", "",
          "1. 需要 `sid` / `profile_id` / `seller_id` 时，**先查本文件**；缺项或与接口冲突时以接口为准，并回写档案。",
          "2. `MISSING` 不得用示例值填充；先按指令 22 补档案，再重跑生成器。",
          "3. 本文件含真实账户标识，**禁止提交到公开仓库**。",
          ""]
    return "\n".join(L)


def main():
    ap = argparse.ArgumentParser(description="651 私有事实层生成器")
    ap.add_argument("--root", required=False, default=os.environ.get("PRODUCT_ROOT", ""),
                    help="产品目录根路径（默认读环境变量 PRODUCT_ROOT）")
    ap.add_argument("--out", default="LOCAL_CONTEXT.md", help="Markdown 输出路径")
    ap.add_argument("--json", default="local_facts.json", help="JSON 输出路径")
    args = ap.parse_args()

    if not args.root:
        print("ERROR: 缺少 --root（产品目录根路径）", file=sys.stderr)
        return 2
    root = os.path.abspath(args.root)
    if not os.path.isdir(root):
        print("ERROR: 根路径不存在：%s" % root, file=sys.stderr)
        return 2

    shops, w1 = read_shops(root)
    products, w2 = read_products(root)
    memcards = read_memcards(root)
    warn = {"shops": w1, "products": w2}

    md = render(root, shops, products, memcards, warn)
    with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(md)
    with open(args.json, "w", encoding="utf-8", newline="\n") as fh:
        json.dump({"generated_at": datetime.datetime.now().isoformat(timespec="seconds"),
                   "root": root, "shops": shops, "products": products, "memcards": memcards},
                  fh, ensure_ascii=False, indent=1)

    miss = sum(1 for r in products for v in r.values() if v == "MISSING")
    print("店铺 %d · 产品 %d · 记忆卡 %d · 缺项 %d" % (len(shops), len(products), len(memcards), miss))
    for w in (w1, w2):
        if w:
            print("WARN:", w)
    print("→", os.path.abspath(args.out))
    return 0


if __name__ == "__main__":
    sys.exit(main())
