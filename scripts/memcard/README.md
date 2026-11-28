# memcard —— 全产品 AI 记忆卡批量生成器

## 用途

为**两个产品根目录**下的每个产品生成 `<Code>_00_AI记忆卡.md`（7 段结构，硬上限 200 行）：

- `E:\【产品目录根】\03_已上架产品\<产品>\` —— A/B/C 系 14 个
- `E:\【产品目录根】\00_OtherSPro\<产品>\` —— 4A1 / 6A1 / 8A1 / 8A2 / 9A1 / 9A5 / 9A6

扫描逻辑是「目录里有 `*_00_产品固定信息.md` 才建卡」，两个 Root 都扫，不需要维护产品清单。

## 三步刷新

```bash
cd ~/.workbuddy/skills/hzp-amz-wb-6-5-1-advertising-direct-operation/scripts/memcard

# 1) 抽本地事实（固定信息 + 04 目标 + 日志目录探测）
python mem_scan.py

# 2) 重拉领星活动快照（改里面的 WIN 日期）
python all_products_ads.py        # STORE-A/STORE-B/STORE-C/STORE-E 四店
python pull_extra_shops.py        # STORE-D/STORE-F/STORE-G 三店，合并进同一 json，按 campaign_id 去重

# 3) 生成 / 覆盖记忆卡
python gen_memcard_all.py                      # 全量
MEMCARD_ONLY=6A1 python gen_memcard_all.py     # 只刷 6A1（逗号分隔支持多个）
```

## 店铺 profile 对照（拉活动必用）

| 店铺 | profile_id | 覆盖产品 | 拉取脚本 |
|---|---|---|---|
| STORE-A | `9000000000000044` | A1 / A2 / A3 / A6 | `all_products_ads.py` |
| STORE-B | `9000000000000003` | B1 / B2 / B3 / B4 / B5 | `all_products_ads.py` |
| STORE-C | `9000000000000016` | C1 / C2 / C3 / C5 / C6 | `all_products_ads.py` |
| STORE-E | `9000000000000004` | 6A1 | `all_products_ads.py` |
| STORE-D | `900000000000045` | 4A1 | `pull_extra_shops.py` |
| STORE-F | `9000000000000046` | 8A1 / 8A2 | `pull_extra_shops.py` |
| STORE-G | `9000000000000047` | 9A1 / 9A5 / 9A6 | `pull_extra_shops.py` |

> 七店全覆盖（2026-11-02 补齐后三店）。两窗口各拉一次：7 天 `2026-10-26 - 2026-11-02`、60 天 `2026-09-03 - 2026-11-02`。窗口确实生效——STORE-D 7 天 $32.75 / 60 天 $755.14。

## 数据口径

| 文件 | 内容 | 窗口 |
|---|---|---|
| `all_products_facts.json` | 本地事实层（身份/ASIN/SKU/组合/售价/04 要求与约束/文件存在性） | — |
| `all_products_camps.json` | 活动表现 | 近 7 天 |
| `all_products_camps_60d.json` | 活动清单与 enabled 状态 | 近 60 天 |
| `ymy_owner.json` | YMY 托管组合归属（**当前全部为空**，商品报表按 campaign_id 反查返回 0 行，零曝光实体查不到） | — |

**窗口选择很重要**：`ad_campaign_report` 的近 7 天窗口**只返回有数据的活动**，enabled 但零曝光的活动查不到。所以**活动数与 enabled 数必须用 60 天窗口**，否则会低估（A1 用 7 天口径只有 5 条 enabled，60 天是 16 条；6A1 用 7 天口径能查到 27 条但指标全为 null）。

## 硬规则

- **`C2` 不覆盖**：脚本内 `if code == 'C2': continue`，C2 卡是手工精修版，批量重跑会跳过它。
- **`手工维护` 标记自动跳过**：卡内出现该字符串即不覆盖（当前 C2 / 6A1 / 4A1 / 8A1 / 8A2 / 9A1 / 9A5 / 9A6 共 8 张）。标记存在的代价是数据不再自动刷新，**第 1/3/5 段的数字要手工更新**。
- **`MEMCARD_ONLY` 白名单**：只生成指定代码，避免改一个产品时顺手覆盖其他手工调过的卡。
- **卡片不写易变数据以外的判断**：第 4 段「核心判断」只放通用口径 + 从 `04` 已确认执行边界抽的原文；产品特定判断靠对话追加到第 7 段后再提炼。
- **冲突自动标红**：`04` 写的「日预算合计不超过 $N/日」与实时 enabled 活动预算合计比对，超了在第 2 段插 ⚠️ 并在第 5 段列未决。
- **生成后必须手工补三段**：① 第 1 段的产品定性（尤其「零曝光根因」这种脚本看不出来的）；② 第 4 段的产品特定硬口径；③ 第 5 段的未决事项。脚本只能给通用骨架。
- 生成后必须抽查：定位段 ASIN 是否正确、组合归属（自建/🔒托管）是否合理、口径冲突是否被识别。

## 已知局限

- 主 ASIN 在本卡写「待补」的产品（B4/B5/C1/C5/C6）用固定信息卡里第一个非父 ASIN 兜底，可能与真实主推款不一致。
- `ymy_owner.json` 为空 → 托管组合归属只能依赖各产品固定信息卡的登记；未登记的产品在卡里可能漏掉托管组合。
- 活动「归属」按 `portfolio_name` 是否以 `<Code>.` 或 `<Code>-` 开头判定，命名不规范的产品会漏。
- **商品广告（SP ad）挂载情况完全读不到**：领星没有 `put_ads_sp` / `advertising_list_sp_ads` / 广告组读接口，零曝光时 `ad_campaign_product_report` 也返回 0 行。只能靠创建回执，脚本无法纳入卡片事实层。
- 活动名在卡内截断到 56 字符（6A1 的 `-1.52U` 类后缀要完整显示，截太短会丢最高竞价）。
