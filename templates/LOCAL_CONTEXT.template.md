# LOCAL_CONTEXT 模板（私有事实层）

> 本文件是**结构模板**，不含任何真实值。实际使用请运行
> `python scripts/bootstrap_local.py --root <PRODUCT_ROOT>` 生成 `LOCAL_CONTEXT.md`。
> 生成物含真实账户标识，**不得提交到本仓库**。

```markdown
# LOCAL_CONTEXT · 651 私有事实层
> 生成物，请勿手工编辑。生成时间：<YYYY-MM-DD HH:MM>　根路径：`<PRODUCT_ROOT>`

## 一、店铺常量
| 店铺 | 优麦云seller_id | 领星sid | profile_id | store_id | marketplace |
|---|---|---|---|---|---|
| <STORE-A> | <整数> | <整数> | <16位整数> | <整数> | ATVPDKIKX0DER |

## 二、产品清单
| 代码 | 名称 | 主ASIN | 子ASIN数 | 店铺 | profile_id | Portfolio | 前缀 |
|---|---|---|---|---|---|---|---|
| <PRD-01> | <中文名> | <父ASIN> | <整数> | <STORE-A> | <16位整数> | <16位整数> | <前缀> |

## 三、记忆卡指针
- `<PRD-01>` → `<相对路径>/<PRD-01>_00_AI记忆卡.md`

## 四、缺项统计
- 产品字段缺项：<n> 项
- 无固定信息文件：<n> 个
```

## 字段契约（SKILL.md 只引用字段名，不引用具体值）

| 段 | 字段 | 类型 | 用途 |
|---|---|---|---|
| 店铺 | `store_name` | str | 店铺标识，命名与日志使用 |
| 店铺 | `seller_id` | str | 优麦云店铺号 |
| 店铺 | `sid` | int | 领星店铺 ID |
| 店铺 | `profile_id` | int | 广告 API 的 profile |
| 店铺 | `store_id` | int | 广告 API 的 store |
| 店铺 | `marketplace_id` | str | 站点编码（如 `ATVPDKIKX0DER`） |
| 产品 | `code` | str | 产品代号＝活动名前缀 |
| 产品 | `name` | str | 产品中文名 |
| 产品 | `parent_asin` | str | 父 ASIN |
| 产品 | `sku_count` | int | 子 ASIN / SKU 数 |
| 产品 | `shop` | str | 所属店铺 |
| 产品 | `profile_id` | int | 该产品所在 profile |
| 产品 | `portfolio_id` | str | 广告组合 ID（可空） |
| 产品 | `campaign_prefix` | str | 活动名前缀 |

## 缺项处理

1. 生成器写 `MISSING`，不猜、不用示例值。
2. 按指令 22 补 `<Code>_00_产品固定信息.md`，重跑生成器。
3. 与接口返回值冲突时以接口为准，并回写档案。
