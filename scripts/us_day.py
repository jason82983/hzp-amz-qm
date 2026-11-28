# -*- coding: utf-8 -*-
"""651 指令 26 的算日工具：把北京时间换算成 Amazon US（美东）日期。

为什么单独写一个：Windows Git Bash 下 ``TZ=America/New_York date`` 不生效，
会直接返回本地时间，得出「美东 = 北京同时刻」的荒谬结果（2026-11-03 实测）。
zoneinfo 在 Windows 上还依赖 tzdata 包，不一定装。所以用纯标准库按美国
夏令时规则手算：EDT = UTC-4（3 月第二个周日 07:00 UTC 起），EST = UTC-5
（11 月第一个周日 06:00 UTC 止）。

用法：
    python scripts/us_day.py                # 当前：美东日期 + 已过小时数
    python scripts/us_day.py --prev         # 美东前一自然日（完整日）
    python scripts/us_day.py --date 2026-11-03   # 判定某日：过去=完整 / 当天=日内 / 未来=拒绝

输出 JSON，字段：us_date / us_time / hours_elapsed / remaining_hours /
is_intraday / beijing_time / utc_time / dst / mode / hint。
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone


def _nth_sunday(year: int, month: int, n: int) -> datetime:
    """某年某月的第 n 个周日 00:00（UTC 容器，仅用于日期计算）。"""
    first = datetime(year, month, 1)
    first_sunday = first + timedelta(days=(6 - first.weekday()) % 7)
    return first_sunday + timedelta(weeks=n - 1)


def us_eastern(utc_now: datetime) -> tuple[datetime, int]:
    """UTC → 美东本地时间（含夏令时判定）。返回 (美东 naive datetime, 偏移小时)。"""
    if utc_now.tzinfo is None:
        utc_now = utc_now.replace(tzinfo=timezone.utc)
    u = utc_now.astimezone(timezone.utc).replace(tzinfo=None)
    year = u.year
    # 夏令时：3 月第二个周日 02:00 EST（=07:00 UTC）开始
    #         11 月第一个周日 02:00 EDT（=06:00 UTC）结束
    dst_start = _nth_sunday(year, 3, 2).replace(hour=7)
    dst_end = _nth_sunday(year, 11, 1).replace(hour=6)
    offset = -4 if dst_start <= u < dst_end else -5
    return u + timedelta(hours=offset), offset


def build_payload(us_dt: datetime, offset: int, utc_now: datetime) -> dict:
    beijing = utc_now.astimezone(timezone(timedelta(hours=8)))
    elapsed = us_dt.hour + us_dt.minute / 60.0 + us_dt.second / 3600.0
    is_intraday = elapsed < 24.0 and us_dt.date() == us_dt.date()
    return {
        "us_date": us_dt.strftime("%Y-%m-%d"),
        "us_time": us_dt.strftime("%H:%M"),
        "hours_elapsed": round(elapsed, 2),
        "remaining_hours": round(24.0 - elapsed, 2),
        # 取「当前美东这一天」时永远是进行中：美东当天结束时北京已是次日 13:00
        "is_intraday": True if is_intraday else False,
        "beijing_time": beijing.strftime("%Y-%m-%d %H:%M"),
        "utc_time": utc_now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"),
        "dst": offset == -4,
        "mode": "intraday",
        "hint": (
            f"美东今天 {us_dt:%Y-%m-%d} 仅过 {elapsed:.1f} 小时，是日内快照："
            f"取数后必须传 --intraday-until {us_dt:%H:%M}，量级不可与完整日比较。"
        ),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description="651 指令 26 算日工具（北京 → 美东）")
    ap.add_argument("--prev", action="store_true", help="取美东前一自然日（已结束的完整日）")
    ap.add_argument("--date", help="判定指定美国日期：过去=完整 / 当天=日内 / 未来=拒绝")
    ap.add_argument("--json", action="store_true", help="只输出 JSON（默认已是 JSON，保留兼容）")
    args = ap.parse_args()

    utc_now = datetime.now(timezone.utc)
    us_dt, offset = us_eastern(utc_now)

    if args.date:
        try:
            target = datetime.strptime(args.date.strip(), "%Y-%m-%d")
        except ValueError:
            print(json.dumps({"error": f"日期格式应为 YYYY-MM-DD：{args.date}"}, ensure_ascii=False))
            return 2
        today = datetime(us_dt.year, us_dt.month, us_dt.day)
        if target > today:
            print(json.dumps({
                "us_date": args.date, "mode": "future", "is_intraday": False,
                "error": "指定日期晚于美东今天，接口不会返回数据",
                "hint": f"美东今天是 {us_dt:%Y-%m-%d} {us_dt:%H:%M}，未来日期请先核对时区。",
            }, ensure_ascii=False, indent=2))
            return 2
        if target == today:
            payload = build_payload(us_dt, offset, utc_now)
            payload["us_date"] = args.date
            payload["hint"] = (
                f"{args.date} 就是美东今天，只能出日内快照（截至美东 {us_dt:%H:%M}，"
                f"已过 {payload['hours_elapsed']:.1f} 小时）。要完整日请取 --prev。"
            )
        else:
            payload = {
                "us_date": args.date, "mode": "complete", "is_intraday": False,
                "hours_elapsed": 24.0, "remaining_hours": 0.0,
                "beijing_time": utc_now.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
                "utc_time": utc_now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"),
                "dst": offset == -4,
                "hint": f"{args.date} 早于美东今天，是已结束的完整日，不要传 --intraday-until。",
            }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.prev:
        prev = us_dt - timedelta(days=1)
        print(json.dumps({
            "us_date": prev.strftime("%Y-%m-%d"),
            "mode": "complete",
            "is_intraday": False,
            "hours_elapsed": 24.0,
            "remaining_hours": 0.0,
            "beijing_time": utc_now.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M"),
            "utc_time": utc_now.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M"),
            "dst": offset == -4,
            "hint": f"美东前一自然日 {prev:%Y-%m-%d} 已结束，可做达标判读，不要传 --intraday-until。",
        }, ensure_ascii=False, indent=2))
        return 0

    print(json.dumps(build_payload(us_dt, offset, utc_now), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
