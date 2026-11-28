# A2 广告调整历史方案快照

## 状态

`EXECUTED_PARTIAL_REFERENCE_ONLY`

该文件保留 2026-09-24 执行前的分析证据，不能再次直接执行。实际结果以产品日志目录中的 `6-5-1_A2_001_广告操作日志_20260924_101037.*`、`6-5-1_A2_002_广告操作日志_20260924_152600.*` 及各 Campaign 持续 CSV/MD 为准。

- 批次 001 已执行 4 条精准否定和自动广告“同类商品”Bid `$0.30 → $0.24`。
- 批次 002 已调整预算，并以最终名称 `A2.1.SP-A-01-EX` 创建 2 个去重后的 Exact 词；历史候选、旧名称和旧参数不得重复创建。
- 后续必须重新读取 `01_产品档案.md`、当前 Campaign 日志和 领星实时状态；本文件只作历史证据。

- 产品：A2 skull裤链
- 市场：Amazon US
- 数据窗口：2026-08-25 至 2026-09-23，30 天搜索词广告明细
- 数据源：`STORE-A-US-SP搜索词-按词-0825-0923-每日明细-2102893100762374146 (1).xlsx`
- 当前分析报告：`C:\Users\qmhzp\Documents\Codex\2026-09-22\new-chat\outputs\ads_optimization_summary.html`
- 产品档案：ASIN `B0MASK0015`；SKU `A2-B-2`；店铺 `STORE-A`；变体代号 `B`；广告组合 `A2.裤链.41071`
- 经营基准：目标 ACoS `30%`；盈亏平衡 ACoS `51%`；盈亏平衡 CPC `$0.80`
- 口径：仅分析广告活动名称以 `A2` 开头的记录；以下动作是分析建议，不是已批准的写入命令。
- 2026-09-24 复核：已重新读取原始 Excel；以下点击、订单、花费和销售额以原始 Excel 聚合为准，纠正此前摘要中的错误数字。

## 方案摘要

| 类别 | 待执行/待确认动作 | 依据 |
|---|---|---|
| 否定精准 | 在 `A2.1.SP-C-01-BR-OLD` 的 `主要核心-广泛` 下，将搜索词 `wallet chains` 加为 exact negative | 25 clicks，0 orders，spend `$16.91` |
| 否定精准 | 在 `A2.1.SP-C-03-BR-JC` 的 `B / jean chain broad` 下，将 `jean chain` 加为 exact negative | 22 clicks，0 orders，spend `$14.22` |
| 否定精准 | 在 `A2.1.SP-C-03-BR-JC` 的 `P / jean chain phrase` 下，将 `jean chains for men` 加为 exact negative | 31 clicks，0 orders，spend `$9.64` |
| 否定精准 | 在 `A2.1.SP-C-03-BR-JC` 的 `B / jean chain broad` 下，将 `jean chains for men` 加为 exact negative | 20 clicks，0 orders，spend `$8.56` |
| 精准收词候选 | `wallet chains for men` | C-01 broad：107 clicks，13 orders，花费 `$60.05`，销售额 `$245.87`，ACOS `24.42%` |
| 精准收词候选 | `chain wallets for men` | C-01 broad：44 clicks，6 orders，花费 `$28.88`，销售额 `$113.94`，ACOS `25.35%` |
| 精准收词候选 | `wallet chain` | C-01 broad：58 clicks，6 orders，花费 `$37.04`，销售额 `$113.94`，ACOS `32.51%`；先查是否已有可复用的 exact |
| 精准收词候选 | `purse chains for handbags` | B-01 `chain for purse` broad：18 clicks，3 orders，花费 `$10.50`，销售额 `$57.97`，ACOS `18.11%` |
| 精准收词候选 | `chain for jeans` | C-03 B `jean chain` broad：12 clicks，3 orders，花费 `$9.30`，销售额 `$56.97`，ACOS `16.32%` |
| 精准收词候选 | `jean chain` | C-03 P `jean chain` phrase：11 clicks，3 orders，花费 `$7.42`，销售额 `$56.97`，ACOS `13.02%` |
| 精准收词候选 | `belt chain` | B-01 p `belt chains` phrase：11 clicks，2 orders，花费 `$6.20`，销售额 `$37.98`，ACOS `16.32%` |
| 精准收词候选 | `pants chains` | C-03 B `jean chain` broad：3 clicks，2 orders，花费 `$2.46`，销售额 `$37.98`，ACOS `6.48%`；样本小，低优先级 |
| 高 ACOS 控制 | `chain wallet`：暂不直接降搜索词 bid；先保留观察，必要时在实体隔离后再处理 | C-01 wallet chain broad：36 clicks，2 orders，花费 `$23.56`，销售额 `$37.98`，ACOS `62.03%` |
| 高 ACOS 控制 | `pocket chain`：暂不直接降搜索词 bid；产品相关性仍在，先观察 | C-01 biker chain broad：38 clicks，1 order，花费 `$20.11`，销售额 `$18.99`，ACOS `105.90%` |
| 高 ACOS 控制 | C-03 P 中的 `wallet chains for men`：在 Exact 收词成功并确认承接后，再考虑对该来源加 exact negative，避免高 ACOS 来源抢量 | 31 clicks，1 order，花费 `$15.74`，销售额 `$18.99`，ACOS `82.89%` |
| 高 ACOS 控制 | `wallet with chain`：暂不直接降搜索词 bid，避免误伤承接它的 broad 关键词 | C-01 wallet chain broad：29 clicks，1 order，花费 `$13.79`，销售额 `$18.99`，ACOS `72.62%` |
| 高 ACOS 控制 | `gold wallet chain`：先确认 live Listing 无 gold 变体；若确认无对应商品，再加 exact negative | C-01 wallet chain broad：21 clicks，1 order，花费 `$12.84`，销售额 `$18.99`，ACOS `67.61%` |
| 自动活动 | `A2.1.SP-D-01-AT` 的 `同类商品`：确认实时 target ID 和 bid 后，target-level 相对降价 `20%`；自动活动整体保留 | 26 clicks，1 order，ACOS `60.45%`；自动活动整体 19 orders，ACOS `26.61%` |

## 执行前必须补齐

1. 用领星获取 A2 对应 sid、profile_id、US 店铺、ASIN/SKU、campaignId/adGroupId、keyword/target ID（`ad_campaign_report`、`ad_campaign_keyword_report`、`erp_listing`）。
2. 用实时广告数据确认每个搜索词实际承接的关键词或商品投放实体；不能按搜索词文本直接写入。搜索词不能单独调 bid。
3. 读取当前 bid、budget、state 和已有否定词/否定目标；Excel 中没有的当前值不允许猜测。
4. 按第一批动作准备 change plan：4 个 exact negative；新建 Exact 收词活动/广告组和去重后的关键词；自动活动 `同类商品` target 降 20%。高 ACOS 搜索词暂不直接改 bid。
5. 新建 Exact 活动暂按产品档案使用变体 `B` 和 `A` 收割目标；活动名按 `A2.B.SP-A-01-EX` 解析，01 为混装，广告组按 wallet/jean/purse/belt 子市场拆分；不擅自填写未确认的市场短码或位置。
6. 将否定精准、收词创建、自动 target 调整分开准备 change plan，并逐项核对 preview。
7. 没有用户当前明确执行授权时，只保存或展示 preview，不调用任何领星写接口。

## 复核重点

- 收词候选不是自动创建命令；需要先确认已有词、广告组、匹配类型、落地页和预算；已有 exact 或等价 close match 时不重复创建。
- 本次原始报表没有当前 bid、budget、placement、SKU/ASIN 和广告状态；竞价与重复投放必须以领星实时数据为准。
- 搜索词层面的高 ACOS 不能直接映射为搜索词 bid 调整；直接改承接 broad/phrase 关键词会同时影响已有转化词，因此第一批不直接降这些搜索词的 bid。
- `gold wallet chain` 是否降价取决于 A2 是否真实销售对应颜色/款式，不能仅凭 ACOS 写死。
- 自动活动整体表现尚可，不能因为单个 `同类商品` 行而暂停整个自动活动。
- 以上数据来自历史 30 天报表，执行前必须重查实时状态；任何 plan warning、身份冲突或回读不一致都阻断。
