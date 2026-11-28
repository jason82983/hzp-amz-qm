# -*- coding: utf-8 -*-
"""初始化产品统一竞品数据目录（`09_广告日志/05 竞品数据/`）。

用法：
    py init_competitor_dir.py --product-root "E:/…/03_已上架产品/PRD-01 示例靴类A"
    py init_competitor_dir.py --all                       # 扫两个产品 Root 下全部产品
    py init_competitor_dir.py --product-root "…" --force  # 覆盖已有 README

规则源：SKILL.md「竞品数据统一归档」段。
幂等：目录已存在只补缺，README 已存在且未加 --force 时跳过（避免冲掉产品内手工补充）。
"""
import argparse, io, os, sys

sys.stdout.reconfigure(encoding='utf-8')

ROOTS = [
    u'{PRODUCT_ROOT}/03_已上架产品',
    u'{PRODUCT_ROOT}/00_OtherSPro',
]
SUBS = [u'01 类目榜单', u'02 竞品监控', u'03 竞品ASIN池', u'04 对标分析', u'历史文件']
STORE = {'A': 'STORE-A', 'B': 'STORE-B', 'C': 'STORE-C', 'S': 'STORE-D',
         'M': 'STORE-F', 'X': 'STORE-G',
         '4': 'STORE-D', '6': 'STORE-E', '8': 'STORE-F', '9': 'STORE-G'}  # 00_OtherSPro 用数字前缀

README = u"""# {code} 竞品数据（`09_广告日志/05 竞品数据`）

> 本目录是 **{code} 所有竞品数据的唯一存放处**。AI 抓取、导出的任何竞品原始数据与对标分析，
> 一律落在这里，不再散落到 `05_分析源数据` 或临时目录。
> 规则源：`C:\\Users\\qmhzp\\.workbuddy\\skills\\hzp-amz-wb-6-5-1-advertising-direct-operation\\SKILL.md`
> 「竞品数据统一归档」段。全产品同一结构，**禁止在产品内另立格式或改目录名**。

- 产品代码：**{code}**　产品简称：{name}　店铺：{store}

---

## 一、结构

```
05 竞品数据/
├── 01 类目榜单/                     Amazon Best Sellers / New Releases 快照（脚本抓取）
│   └── <类目名>_<node>/<YYYYMMDD>_<时段>/
│        ├── zg_best_sellers.html      热卖榜原始页
│        ├── zg_new_releases.html      新品榜原始页
│        ├── zg_raw.json               解析后全字段
│        ├── 榜单明细_<N>项.csv         可读明细（含品牌/价格/评分/评论）
│        └── 00_数据源说明.md           抓取时间、URL、行数、口径备注
│
├── 02 竞品监控/                     领星 ERP「竞品监控」导出（价格 / BSR / 评分 / 评论数）
│   └── <YYYYMMDD>_竞品监控导出.csv
│
├── 03 竞品ASIN池/                     E 层定投靶、竞品 ASIN 清单（含来由与档案表）
│   └── {code}_竞品ASIN池_<用途>_<YYYYMMDD>.csv
│
├── 04 对标分析/                       对比表、差距清单、结论（md / html / xlsx）
│   └── {code}_<主题>_<YYYYMMDD>.md
│
└── 历史文件/                          旧版本（只移动不删除）
```

## 二、放什么 / 不放什么

| 放这里 | 不放这里 |
|---|---|
| 竞品 / 类目榜单的原始 HTML、JSON、CSV | 我方广告报表（走 `09_广告日志` 既有目录） |
| 领星竞品监控导出、竞品价格与 BSR 快照 | 我方价格变动（`{code}_价格变动记录（ai自动记录）.txt`） |
| 竞品 ASIN 池、E 层定投对象清单 | 我方 Listing 文本（`{code}_Listing文本变更记录`） |
| 竞品评论 / 变体 / 促销 / 广告位观察记录 | 词库文件（`01 词库管理/`） |
| 对标结论、差距清单、可执行建议 | 报告正文（`05 阶段性总结报告/`，报告可**引用**本目录数据） |

**历史采集源不迁移**：`05_分析源数据/02_细分市场数据/` 下的第三方导出（H10 Niche、评论工作簿）、
`05_分析源数据/01_产品数据/对标产品/` 的对标评论、`06_SKILL分析报告/6-0-x_*` 等别 skill 产出，
均属既有体系与上游输入，**不要搬进本目录**，避免断链。
本目录只收「AI 为竞争分析而主动抓取/导出」的数据。

## 三、命名

- **快照目录**：`<YYYYMMDD>_<时段>`，时段写 `早` / `晚` 或美东日期，例 `20261103_美东1102晚`。
  同一类目**只增不改**，用于看榜单滚动速度；同一天同时段重跑自动加 `_r2` 后缀。
- **文件**：`{code}_<内容>_<统计周期>_<YYYYMMDD_HHMMSS>.<ext>`；报告沿用 651 通用版本号规则
  （`<Code>_V<NNN>_<指令号>_<内容>_<统计周期>_<YYYYMMDD_HHMMSS>.<ext>`）。
- 版本号按**交付类型独立取号**；旧版移入 `历史文件/`，只移动不删除。

## 四、判读口径（四条硬规则，勿违反）

1. **价格与排名基本无关**：热卖榜 Spearman ≈ +0.07，新品榜 +0.36（越贵反而越靠前）。
   不得用「卖得动的都在 $XX 以下」这种因果句，只能说「我方价格处在中位/偏上」。
2. **评论数是真门槛**：热卖榜 Spearman ≈ −0.51，中位 1,800+ 条；新品榜 −0.54，中位仅 20 余条。
3. **新品榜看 30 天出货速度、不看评论存量**；验收看**名次**，不看 ACOS。
4. **价格带要比平均排名**，不能只看占比（实测 <$40 档平均第 18.6 位，反而差于 $40~50 档的第 9.8 位）。

> 以上为 2026-11-03 PRD-01 首轮实测值，仅作口径示范；每次新快照都要重算，不得直接沿用数字。

## 五、写入纪律

- 抓一次存一次，**不覆盖旧快照**；同一时段重复抓取加 `_r2` 后缀。
- 每份快照必须带 `00_数据源说明.md`：来源 URL、抓取时间（北京 + 美东）、行数、已知缺陷。
- 我方 ASIN 是否在榜、名次变化，必须写进 `04 对标分析/` 的结论文件，不能只留原始数据。
- 本产品的 `05 阶段性总结报告/` 与本目录**编号并存不改名**，靠中文名区分，禁按 `05` 前缀匹配。
"""


def init_one(prod, force=False):
    base = os.path.basename(prod.rstrip('/\\'))
    code = base.split()[0]
    name = base.split(None, 1)[1] if len(base.split(None, 1)) > 1 else code
    log = os.path.join(prod, u'09_广告日志')
    if not os.path.isdir(log):
        return None
    tgt = os.path.join(log, u'05 竞品数据')
    os.makedirs(tgt, exist_ok=True)
    for s in SUBS:
        os.makedirs(os.path.join(tgt, s), exist_ok=True)
    rf = os.path.join(tgt, 'README.md')
    wrote = False
    if force or not os.path.exists(rf):
        io.open(rf, 'w', encoding='utf-8').write(
            README.format(code=code, name=name, store=STORE.get(code[0], '?')))
        wrote = True
    return code, name, wrote


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--product-root', default='')
    ap.add_argument('--all', action='store_true')
    ap.add_argument('--force', action='store_true', help='覆盖已有 README')
    a = ap.parse_args()

    targets = []
    if a.product_root:
        targets = [a.product_root.rstrip('/\\')]
    elif a.all:
        for r in ROOTS:
            if not os.path.isdir(r):
                continue
            for d in sorted(os.listdir(r)):
                p = os.path.join(r, d)
                if os.path.isdir(p):
                    targets.append(p)
    else:
        ap.error('要么 --product-root，要么 --all')

    ok, skipped = 0, []
    for p in targets:
        r = init_one(p, a.force)
        if not r:
            skipped.append(os.path.basename(p))
            continue
        code, name, wrote = r
        print(u'  %-4s %-10s %s' % (code, name, u'建/更新 README' if wrote else u'已存在，跳过 README'))
        ok += 1
    print(u'\n完成 %d 个产品；跳过（无 09_广告日志）%d 个%s' % (
        ok, len(skipped), (u'：' + ', '.join(skipped)) if skipped else ''))


if __name__ == '__main__':
    main()
