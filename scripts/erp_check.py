#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""ERP 关键词排名连接自检（只读）

用途：新人装完 651 技能后，一条命令判断「ERP 排名库到底能不能读」，把问题定位到具体一环，
      不用靠猜。只读，不改任何数据。

用法：
    python erp_check.py                        # 只测连接与库表
    python erp_check.py --pro-id 6826          # 顺带查这个 ERP 产品编号的词数与前 3 个词的排名
    python erp_check.py --product-code {Code}      # 从产品档案里解析 ProId 再查

退出码：0 全通 / 1 配置缺失 / 2 驱动或 pyodbc 缺失 / 3 连不上 / 4 查不到数据
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys
import time

CONFIG_REL = os.path.join("01_公共资料", "03_系统配置", "sql-server-erp-connection.json")
ROOTS = [r"{PRODUCT_ROOT}", r"{PRODUCT_ROOT}"]  # 正式 / 其它产品同根
PWD_ENV = "ERP_SQLSERVER_PASSWORD"


def ok(msg):
    print("  [OK]   " + msg)


def bad(msg, fix=""):
    print("  [FAIL] " + msg)
    if fix:
        print("         → " + fix)


def head(t):
    print("\n" + t)


def find_config(explicit: str | None) -> str | None:
    if explicit:
        return explicit if os.path.exists(explicit) else None
    for root in ROOTS:
        p = os.path.join(root, CONFIG_REL)
        if os.path.exists(p):
            return p
    return None


def resolve_pro_id(code: str) -> int | None:
    """从产品档案里抓 ProId（`ERP产品编号` / `ProId` 两种写法都认）。"""
    pats = [r"ProId\s*[：:=]\s*(\d+)", r"ERP\s*产品编号\s*[：:=]\s*(\d+)"]
    for root in ROOTS:
        for base in ("03_已上架产品", "00_OtherSPro"):
            hits = glob.glob(os.path.join(root, base, code + "*"))
            for h in hits:
                if not os.path.isdir(h):
                    continue
                for f in glob.glob(os.path.join(h, "*.md")):
                    try:
                        txt = open(f, encoding="utf-8", errors="ignore").read()
                    except OSError:
                        continue
                    for pat in pats:
                        m = re.search(pat, txt)
                        if m:
                            return int(m.group(1))
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config")
    ap.add_argument("--product-code", default="")
    ap.add_argument("--pro-id", type=int, default=0)
    a = ap.parse_args()

    print("=" * 58)
    print("ERP 关键词排名连接自检（只读）")
    print("=" * 58)
    print("python : %s" % sys.executable)

    # ---- 1 配置 ----
    head("1/5 连接配置")
    cfg_path = find_config(a.config)
    if not cfg_path:
        bad("找不到连接配置", r"把 sql-server-erp-connection.json 放到 {PRODUCT_ROOT}\01_公共资料\03_系统配置\ 下")
        return 1
    cfg = json.loads(open(cfg_path, encoding="utf-8").read())
    ok("配置文件 %s" % cfg_path)
    ok("服务器 %s:%s / 库 %s / 账号 %s" % (cfg.get("server"), cfg.get("port"), cfg.get("database"), cfg.get("username")))

    # ---- 2 密码 ----
    head("2/5 SQL 密码（环境变量，不落盘）")
    pwd = os.environ.get(PWD_ENV)
    if not pwd:
        bad("环境变量 %s 未设置" % PWD_ENV,
            'cmd 里执行 setx %s "找管理员要的密码" ，然后关掉当前窗口重开' % PWD_ENV)
        return 1
    ok("%s 已注入（%d 位）" % (PWD_ENV, len(pwd)))

    # ---- 3 pyodbc 与驱动 ----
    head("3/5 pyodbc 与 ODBC 驱动")
    try:
        import pyodbc
    except ImportError:
        bad("未安装 pyodbc",
            '"%s" -m pip install pyodbc' % sys.executable)
        return 2
    ok("pyodbc %s" % pyodbc.version)
    drivers = [d for d in pyodbc.drivers() if "SQL Server" in d]
    want = cfg.get("driver") or "ODBC Driver 17 for SQL Server"
    if want not in drivers:
        bad("缺少驱动 %s" % want,
            "装 msodbcsql17（微软官网 ODBC Driver 17 for SQL Server），已有可用驱动：%s" % (drivers or "无"))
        return 2
    ok("驱动 %s" % want)

    # ---- 4 连接 ----
    head("4/5 连通性")
    cs = ("DRIVER={%s};SERVER=%s,%s;DATABASE=%s;UID=%s;PWD=%s;Encrypt=yes;TrustServerCertificate=yes;"
          % (want, cfg["server"], cfg["port"], cfg["database"], cfg["username"], pwd))
    t0 = time.time()
    try:
        cn = pyodbc.connect(cs, timeout=int(cfg.get("connectTimeoutMs", 30000) / 1000))
    except Exception as e:  # noqa: BLE001
        msg = str(e).split("]")[-1].strip()[:160]
        bad("连接失败：%s" % msg,
            "密码错→重设 %s；超时→确认能访问 %s:%s（公司网络/防火墙）" % (PWD_ENV, cfg["server"], cfg["port"]))
        return 3
    ok("连接成功，耗时 %.2fs" % (time.time() - t0))
    cur = cn.cursor()

    # ---- 5 库表 ----
    head("5/5 两张排名表")
    for tbl in ("dbo.PickPwKView", "dbo.PickPwKRankLog"):
        t0 = time.time()
        try:
            cur.execute("SELECT COUNT(*) FROM %s" % tbl)
            n = cur.fetchone()[0]
            ok("%-20s 可读，%s 行（%.2fs）" % (tbl, format(n, ","), time.time() - t0))
        except Exception as e:  # noqa: BLE001
            bad("%s 不可读：%s" % (tbl, str(e).split("]")[-1].strip()[:120]),
                "账号无 SELECT 权限，找管理员给 readpro 授权")
            return 4

    pro_id = a.pro_id or (resolve_pro_id(a.product_code) if a.product_code else 0)
    if pro_id:
        print("\n-- 抽样：ProId=%d --" % pro_id)
        t0 = time.time()
        cur.execute("""SELECT Id, Keyword, RankOra, RankAdv, RecordDate
                       FROM dbo.PickPwKView WHERE ProId = ?""", pro_id)
        rows = cur.fetchall()
        print("  词数 %d，一次取全 %.2fs（逐词查一个要 1.2s，所以必须一次取）" % (len(rows), time.time() - t0))
        if not rows:
            bad("ProId=%d 在 PickPwKView 里没有记录" % pro_id, "核对产品档案里的 ERP 产品编号是否正确")
            return 4
        for r in rows[:3]:
            print("  · %-40s 自然 %-6s 广告 %-6s %s" % (str(r[1])[:40], r[2], r[3], str(r[4])[:10]))
        ids = [r[0] for r in rows]
        ph = ",".join("?" * len(ids))
        t0 = time.time()
        cur.execute("""SELECT PwId, RecordDate, RankOra, RankAdv FROM (
                         SELECT PwId, RecordDate, RankOra, RankAdv,
                                ROW_NUMBER() OVER(PARTITION BY PwId ORDER BY RecordDate DESC) rn
                         FROM dbo.PickPwKRankLog WHERE PwId IN (%s)) x
                       WHERE rn <= 5""" % ph, *ids)
        h = cur.fetchall()
        print("  历史 top5 共 %d 行，%.2fs" % (len(h), time.time() - t0))

    print("\n" + "=" * 58)
    print("结论：ERP 排名库可读，710/711 可以取到关键词排名。")
    print("=" * 58)
    return 0


if __name__ == "__main__":
    sys.exit(main())
