# PickPwK 产品关键词排名数据契约

仅在广告决策或复盘需要产品关键词当前/历史排名时读取本参考。查询只读，不修改数据库。

## 表与关联关系

### `[Amazon].[dbo].[PickPwKView]`

产品与关键词的当前档案/当前排名视图。关键字段：

- `Id`：产品关键词关系 ID，也是排名日志的 `PwId`。
- `ProId`：产品 ID。
- `KwId`：关键词 ID。
- `Keyword`、`KeywordCn`：关键词及中文。
- `RankOra`：当前自然排名。
- `RankAdv`：当前广告排名。
- `RankRec`：当前推荐位排名。
- `UpdateTime`、`RecordDate`：当前记录的数据时间。
- `AmzSiteNo`：Amazon 站点标识；存在多站点或同词多行时必须核对。
- `SearchVolume30`、`SearchVolumeDaily`、`SearchCvtRate`、`Cpr8`、`CprDaily` 等字段可作为推词价值的辅助证据，但不能替代真实广告转化或自然订单证据。

### `[Amazon].[dbo].[PickPwKRankLog]`

产品关键词关系的历史排名日志。关键字段：

- `Id`：日志记录自身 ID。
- `PwId`：对应 `PickPwKView.Id` 的外键语义字段。
- `RankOra`、`RankAdv`、`RankRec`：该记录时点的自然、广告和推荐位排名。
- `RecordDate`：排名记录时间。

唯一正确的历史关联关系：

```sql
PickPwKRankLog.PwId = PickPwKView.Id
```

不要使用 `PickPwKRankLog.Id = PickPwKView.Id`。

## 查询顺序

1. 从产品档案或可信 ERP 映射取得当前产品 `ProId`，不要从产品代码、ASIN 或目录名猜数字。
2. 优先用 `ProId + KwId` 定位 `PickPwKView`。没有 KwId 时，使用 `ProId + Keyword` 精确匹配并核对站点。
3. 如果同一产品和关键词返回多行，先用 `AmzSiteNo`、关键词 ID 和当前产品站点消歧；无法唯一确定时停止并报告，不能合并或任选一行。
4. 取得 `PickPwKView.Id` 后，把它作为 `PwId` 查询全部历史日志。

## 参考 SQL

按产品和关键词定位当前记录：

```sql
SELECT
    v.Id,
    v.KwId,
    v.ProId,
    v.Keyword,
    v.KeywordCn,
    v.AmzSiteNo,
    v.RankOra,
    v.RankAdv,
    v.RankRec,
    v.UpdateTime,
    v.RecordDate,
    v.SearchVolume30,
    v.SearchVolumeDaily,
    v.SearchCvtRate,
    v.Cpr8,
    v.CprDaily
FROM [Amazon].[dbo].[PickPwKView] AS v
WHERE v.ProId = @ProId
  AND v.Keyword = @Keyword;
```

已知 `KwId` 时，用 `v.KwId = @KwId` 替代关键词文本条件。参数必须绑定，不能拼接未转义的用户输入。

按已解析的产品关键词关系 ID 查询历史：

```sql
SELECT
    v.Id AS PwId,
    v.ProId,
    v.KwId,
    v.Keyword,
    v.AmzSiteNo,
    l.Id AS RankLogId,
    l.RankOra,
    l.RankAdv,
    l.RankRec,
    l.RecordDate
FROM [Amazon].[dbo].[PickPwKView] AS v
INNER JOIN [Amazon].[dbo].[PickPwKRankLog] AS l
    ON l.PwId = v.Id
WHERE v.Id = @PwId
ORDER BY l.RecordDate ASC, l.Id ASC;
```

## 广告调整效果观察

- 基线：选择广告变更时间之前最近一条可靠日志；同时记录其 `RecordDate`。
- 复查：按动作建议的观察窗口读取后续日志，不强求每天都有记录。
- 自然排名变化可记为 `基线 RankOra - 复查 RankOra`；结果为正表示名次数值下降、位置改善。仅在两个值都为有效正整数时计算。
- 同时比较广告表现和订单证据。自然排名改善但转化/自然订单未改善时，不能直接判断推词成功；广告订单增长但 `RankOra` 不变时，也不能声称自然权重已提升。
- `RankAdv` 与领星的广告展示排名（`search_impression_rank`/`searchrank`）可能来自不同口径；报告中注明来源，不做未经验证的等值替换。

## 本机执行方式（2026-09-29 已验证）

排名契约只描述数据关系；本机实际执行方式固定为：

1. 读取 `E:\【产品目录根】\01_公共资料\03_系统配置\sql-server-erp-connection.json` 取得连接参数，密码从环境变量 `ERP_SQLSERVER_PASSWORD` 取（`passwordRef` 字段），**不得把密码写入任何文件或日志**。
2. 用 pyodbc 连接（受管 venv `~\.workbuddy\binaries\python\envs\default` 已可用）：

```python
cs = (f"DRIVER={{{cfg['driver']}}};SERVER={cfg['server']},{cfg['port']};DATABASE={cfg['database']};"
      f"UID={cfg['username']};PWD={os.environ['ERP_SQLSERVER_PASSWORD']};Encrypt=yes;TrustServerCertificate=yes;")
```

3. `ProId` 用 `read_erp_pro_id()`（`skills/scripts/erp_keyword_adapter.py`）从当前产品档案解析，不猜数字；禁止把 Product_Code/ASIN 当 ProId。
4. 数据量提示：单个产品 `PickPwKView` 可能上万行、但其中有 `RankOra > 0` 的通常只有几百行；`RankOra = 0` 表示未抓到该词当前自然位，**不得解释为具体名次或"排名第 0"**。历史日志可能只有 3–22 条，趋势判断前先看条数，样本过少时只描述方向不描述幅度。
5. 关键词历史轨迹要与广告动作时间对齐后再表述；先取"调整前最近一条"作基线，复查取窗口内最新一条，并写明各自 `RecordDate`。

## 广告调整效果观察

- 基线：选择广告变更时间之前最近一条可靠日志；同时记录其 `RecordDate`。
- 复查：按动作建议的观察窗口读取后续日志，不强求每天都有记录。
- 自然排名变化可记为 `基线 RankOra - 复查 RankOra`；结果为正表示名次数值下降、位置改善。仅在两个值都为有效正整数时计算。
- 同时比较广告表现和订单证据。自然排名改善但转化/自然订单未改善时，不能直接判断推词成功；广告订单增长但 `RankOra` 不变时，也不能声称自然权重已提升。
- `RankAdv` 与领星的广告展示排名（`search_impression_rank`/`searchrank`）可能来自不同口径；报告中注明来源，不做未经验证的等值替换。
