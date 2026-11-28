# -*- coding: utf-8 -*-
"""初始词库 —— 数据合并、分类与判定引擎（651 指令 23 通用版）

数据源（全部为本地已采集文件，不调接口）：
  1. ERP 排名范围导出（TSV 伪装成 .xls）：中文、建议竞价、自然/广告排名、词标签
  2. H10 Cerebro 反查（CSV）：搜索量、销量、竞品数、广告ASIN数、标题密度
  3. 近 14 天出单关键词 CSV / 出单搜索词 CSV：实际表现（可选，缺失则全部按「无出单」判定）

本模块不含任何产品硬编码：路径由 configure() 注入，产品特化规则由
apply_profile(profile_dict) 从 profiles/<Code>.json 注入；未提供 profile 时
使用下方「通用形态规则」兜底（只认链/钱包/裤装这类形态词，不做风格判断）。
"""
import collections
import csv
import datetime
import glob
import io
import json
import os
import re
import shutil

# ---------------- 全局口径 ----------------
SRC_DIR = ''
OUT_DIR = ''
LOG_DIRS = []
FILES = {'erp': [], 'h10': [], 'kw': [], 'st': [], 'bench14': []}
TARGET_ACOS = 30.0
BREAKEVEN_ACOS = 51.0
PRICE = 0.0
CVR = 0.10
OWN_CODE = ''      # 本产品代码（如 {Code}）；非空时自动排除别的产品源文件（指令 23 第一原则）

# 产品代码前缀形态：{Code}_ / {Code}_ / {Code-1} / {Code-2} 骷髅…。刻意不匹配 US_ / 02 之类非产品码前缀，
# 避免把 H10 的 US_AMAZON_cerebro_*.csv 或 ERP 的 02 ERP 排名范围*.xls 误杀。
_PROD_CODE_RE = re.compile(r'^(?:[A-Z]\d[A-Z0-9]{0,2}|\d[A-Z]\d?)(?=[ _\-])')


def is_other_product(path):
    """文件名以别的产品代码开头 → 判为跨产品文件，严禁混入本产品词库。

    例：{Code} 采集目录里躺着 {Code}_近14天出单关键词_20261019-20261101.csv → 命中并排除。
    未设 OWN_CODE 或前缀不像产品代码（US_ / 02 之类）时一律放行。
    """
    if not OWN_CODE:
        return False
    m = _PROD_CODE_RE.match(os.path.basename(path))
    if not m:
        return False
    return m.group(0).upper() != OWN_CODE.upper()


# ---------------- 本品 ERP vs 对标 ERP（2026-11-02 {Code} 实测后分层）----------------
# 起因：ERP「排名范围」导出文件名形如 `02 ERP 排名范围[1 - ] 产品编号[29241] 产品ASIN[B0MASK0007].xls`，
# 前缀既不是 `{Code}_` 也不是 `US_`，`is_other_product` 抓不到 → 三份**对标品**与一份**本品**混进同一个读池，
# 而 read_erp 是「后写覆盖」，mtime 最新的本品会覆盖对标自然/广告排名，列语义直接错乱。
# {Code} V002 的「自然排名/广告排名」两列实际写的是对标品（29069/29107/49679）的排名，
# 主表却按 ③对标 配色 —— 用户 2026-11-02 放入本品 29241 后要求分层，故：
#   文件名命中 own_asins（本品 ASIN）或 own_erp_ids（本品 ERP 编号）→ own_erp（本品实证排名 + 本品词标签）
#   其余 ERP 导出                                              → erp（对标排名）
# 两者在 build_rows 里分列输出，任何一列都不得混用另一侧数据。
OWN_ASINS = []      # 本品 ASIN（大小写不敏感，含父/子 ASIN）
OWN_ERP_IDS = []    # 本品 ERP 内部产品编号（字符串）
_OWN_ASIN_RE = re.compile(r'(B0[A-Z0-9]{8})', re.I)
_OWN_ERP_NO_RE = re.compile(r'产品编号\[\s*(\d+)\s*\]')


def is_own_erp_file(path):
    """判断一份 ERP「排名范围」导出是否属于本品（按文件名里的 ASIN / 产品编号）。"""
    b = os.path.basename(path)
    asins = set(m.group(1).upper() for m in _OWN_ASIN_RE.finditer(b))
    if asins and OWN_ASINS:
        if asins & set(a.upper() for a in OWN_ASINS):
            return True
    m = _OWN_ERP_NO_RE.search(b)
    if m and OWN_ERP_IDS and m.group(1) in set(str(x) for x in OWN_ERP_IDS):
        return True
    return False


def has_own_erp():
    """是否已配置本品识别依据（未配置时所有 ERP 一律按对标处理，保持旧行为）。"""
    return bool(OWN_ASINS or OWN_ERP_IDS)

# ABA 搜索频率排名候选列（只在来源文件自带时才可能有值；领星 MCP 无此接口）
ABA_RANK_COLS = ('ABA搜索频率排名', 'ABA 搜索频率排名', 'ABA Rank', 'Search Frequency Rank',
                 'ABA搜索排名', 'aba_rank')
ABA_FREQ_COLS = ('ABA月搜索频次', 'ABA 月搜索频次', 'ABA月搜索量', 'aba_freq')
# 搜索量候选列（ERP 与 H10 同源，取任一非空值）
SV_COLS = ('月搜索量', '搜索量', 'Search Volume')
# 市场侧「出单量」列名候选：H10 Cerebro 的关键词销量、卖家精灵/领星的月销量或出单词表。
# 产物表头叫「市场月出单」——是全市场 30 天成交估算，不是对标品自己的订单。
# 只按精确列名匹配，不做模糊包含 —— 「8天出单量上排名CPR值」是冲榜门槛，不是实际出单，绝不能混入。
BENCH_UNITS_COLS = ('关键词销量', '关键词月销量', '月销量', '关键词出单量', '出单量', '销量')
# 自己侧广告指标列名候选（领星 / 卖家精灵 / 亚马逊后台导出叫法不同，按序取第一个有值的）
CLICK_COLS = ('点击量', '点击', '点击次数', 'clicks', 'Clicks')
IMPR_COLS = ('曝光量', '曝光', '曝光次数', '展示量', '展示次数', 'impressions', 'Impressions')

# ---------------- 通用兜底规则（无产品画像时使用）----------------
THEME_RULES = [
    ['钱包链', ['wallet chain', 'chain wallet', 'wallet with chain', 'chain wallets']],
    ['裤链/腰带链', ['pants chain', 'jean chain', 'belt chain', 'pocket chain', 'waist chain']],
    ['钱包', ['wallet']],
    ['腰带', ['belt']],
    ['裤装', ['pants', 'jeans', 'trousers']],
    ['通用链条', ['chain']],
]
EXCLUDE_RULES = []
EXCLUDE_EXCEPTIONS = []
# 例外表（exclude_exceptions）只对「软排除」生效：品牌 / 鞋型 / 雨靴 / 劳保 / 兜底品类 /
# 裤装本体（裤链类产品需要 `pants chain` 这类例外救回）。
# 人群（女款/童款/宠物）、服装本体、配件、非本类等一律硬剔除，不因例外表豁免。
SOFT_EXCLUDE = {
    '品牌词', '运动鞋/其它鞋型', '凉拖鞋', '正装鞋', '雨靴(不同场景)', '雨鞋',
    '劳保安全鞋', '其它品类', '裤装本体',
}
STRONG_SIGNALS = ['wallet chain', 'pants chain', 'jean chain', 'belt chain', 'pocket chain']
MEDIUM_SIGNALS = ['chain', 'wallet', 'belt', 'pants', 'jeans']
# 纯 shoes（全文无 boot）词的处理策略：
#   'cap'     = 最高判 P2（默认，旧行为：视为邻接品类仍有需求交集）
#   'exclude' = 直接剔除（画像声明本品是靴，非靴词不进任何投放批次）
# 2026-11-02 {Code} 用户定：`shoes` 非靴词暂时排除，放量后再评估启用。
SHOES_ONLY_POLICY = 'cap'
# 策略性排除原因（前缀匹配）：命中这些原因的剔除，**不受**「剔除页不得出现自己已出单的词」
# 硬规则约束 —— 该硬规则的目的是防「规则误杀」，不是防「用户主动策略排除」。
# 此类词的备注必须写明自身实证数据，保证「以后放量再加」时有据可查。
POLICY_EXCLUDE_REASONS = []
SHAPE_EXCLUDES = []
# 「最高档位」规则（2026-11-03 {Code} 首建新增，画像键 `cap_rules`）：
# 格式 [[名称, 正则, 最高档('P2'), 说明], ...]。命中即把 P0/P1 **只降不剔**到该档，
# 判定依据里写明降级原因。与 shoes_only_policy 的 cap 同性质，但可由画像自定义多条。
# 用途：形态相邻但**人群/款式不符**的词（{Code}：女式腰链 chain belt 月搜 17 万、
# 腰带链 belt chain 属挂裤耳的边界形态、女款词人群不符）——量大但不是本品主战场，
# 直接剔除会丢掉「放量时可复活」的线索，留在 P2 观察更合适。默认空 = 不影响任何旧产品。
CAP_RULES = []
CN_TERM_FIX = []
CN_WORD_FIX = {}
PHRASE_EXTRA = []


# ---------------- 基础工具 ----------------
def _read_text(path):
    """ERP 导出的 .xls 实为 UTF-8 TSV，个别环境是 GBK；按序探测。"""
    raw = open(path, 'rb').read()
    for enc in ('utf-8-sig', 'utf-8', 'gbk'):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode('utf-8', 'replace')


def num(v):
    if v is None:
        return 0.0
    s = str(v).strip().replace(',', '').replace('%', '').replace('$', '')
    if s in ('', '-', '--', '—', 'N/A', 'null', 'None'):
        return 0.0
    try:
        return float(s)
    except ValueError:
        return 0.0


def first_num(row, cols):
    """按候选列名优先级取第一个可解析的数值"""
    for c in cols:
        if c in row:
            v = num(row.get(c))
            if v:
                return v
    return 0.0


_CLEAN_MAP = [
    ('\ufffc', ''),      # 对象替换符（ERP 导出常见乱码）
    ('\u200b', ''),      # 零宽空格
    ('\u2019', "'"),     # 弯引号
    ('\u2018', "'"),
    ('\u201c', '"'),
    ('\u201d', '"'),
    ('\u2013', '-'),     # en dash
    ('\u2014', '-'),     # em dash
    ('\u00a0', ' '),     # 不换行空格
]


def clean(v):
    """归一化关键词：去对象替换符、弯引号转直引号、压缩空格、小写"""
    s = '' if v is None else str(v)
    for a, b in _CLEAN_MAP:
        s = s.replace(a, b)
    s = re.sub(r'\s+', ' ', s).strip().lower()
    return s


def file_sort_key(path):
    """文件新旧排序键（升序=旧→新）：文件名里的日期优先，无日期用修改时间。"""
    m = re.search(r'(20\d{2})[-._]?(\d{2})[-._]?(\d{2})', os.path.basename(path))
    if m:
        return (0, m.group(1) + m.group(2) + m.group(3))
    try:
        return (1, str(int(os.path.getmtime(path))))
    except OSError:
        return (2, os.path.basename(path))


# 数据文件扩展名白名单。2026-11-02 修：判型只看内容前 4000 字符、不看扩展名，
# 导致采集目录里的说明文档（README.md / 00 待采集清单.md / *搜索词情况汇总*.md）
# 因为正文中出现「Cerebro」「搜索词」字样而被误判成 h10 / st 数据源，污染词库。
DATA_EXT = ('.csv', '.tsv', '.txt', '.xls', '.xlsx')

# 归档/参考/原始数据目录一律不进词库源（2026-11-02 用户定，全产品通用）。
# 起因：log_dirs 会递归 glob `*出单搜索词*.csv` / `*出单关键词*.csv`，
# 归档到 `历史文件/` 的旧窗口 CSV 仍被收录 → 与新的全量搜索词 CSV 按词相加，
# 重叠窗口的花费/订单被算两遍（{Code} 实测 st 同时命中历史件 + 新件）。归档必须真的失效。
SKIP_DIRS = frozenset({
    '历史文件', '_参考', '_raw', '_raw_v2', '_raw_v3', '_旧版', '旧版',
    '归档', 'archive', 'Archive',
})


def _in_skip_dir(path):
    """路径任一层目录名命中 SKIP_DIRS 即视为归档/参考内容，不作数据源。"""
    try:
        parts = os.path.normpath(os.path.abspath(path)).split(os.sep)
    except Exception:
        return False
    return any(p in SKIP_DIRS for p in parts)


# 文件名级排除（2026-11-02 加）：指令 20 新增的「AI 查询表」与全量搜索词 CSV
# 同窗口、同样含「搜索词」列，_sniff_kind 会判成 st 层 → 与 ① 相加双计。
# 它只是同一批数据的查询视图，**绝不能**当数据源，故按文件名令牌硬跳过。
SKIP_FILE_TOKENS = ('AI查询', 'AI-Query', 'ai-query', 'AI_QUERY',
                    # 2026-11-02 起指令 25 出「按天统计」件：日分/每日汇总同样含「搜索词」列，
                    # 若不在 _raw/ 下（或被人手工搬出来）必须靠文件名令牌拦住。
                    '搜索词日分', '每日汇总')


def _is_skip_file(path):
    """文件名命中 SKIP_FILE_TOKENS 即跳过（不看目录层级）。"""
    b = os.path.basename(path)
    return any(t in b for t in SKIP_FILE_TOKENS)


# 文件名里的统计窗口：`20261019-20261101` / `2026-10-19至2026-11-01` / `20261018_20261031`
_WIN_RE = re.compile(
    r'(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})\D{1,6}(20\d{2})[-_.]?(\d{2})[-_.]?(\d{2})')


def _win_of(path):
    """从文件名解析统计窗口，返回 (start_date, end_date)；无窗口返回 None。"""
    m = _WIN_RE.search(os.path.basename(path))
    if not m:
        return None
    try:
        s = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        e = datetime.date(int(m.group(4)), int(m.group(5)), int(m.group(6)))
    except ValueError:
        return None
    if s > e:
        s, e = e, s
    if (e - s).days > 400:
        return None
    return (s, e)


def _drop_overlapping(paths):
    """同层多文件窗口重叠时只留「窗口更晚」的一份。

    2026-11-02 用户定：`read_perf` 对同分类多文件是按词相加，一旦同一产品的
    出单搜索词（旧窗口）与全量搜索词报告（新窗口）区间重叠，重叠期的花费/订单/
    销售额会被算两遍。归档能解决，但归档可能因文件被 Excel/预览占用而失败
    （实测 mv 报 Device or resource busy），所以这里再做一道**自动兜底**：
    窗口重叠时保留结束日更晚的、同日则保留文件名日期更新的，旧件跳过并打印告警。
    无窗口日期的文件（ERP/H10/手动精准词）一律保留，不参与比较。
    """
    items = [(p, _win_of(p)) for p in paths]
    if len(items) < 2:
        return paths
    keep = []
    for p, w in items:
        if w is None:
            keep.append(p)
            continue
        loser = False
        for q, wq in items:
            if q == p or wq is None:
                continue
            overlap = not (w[1] < wq[0] or wq[1] < w[0])
            if not overlap:
                continue
            # 谁更该被丢：结束日早的丢；结束日相同则文件名日期旧的丢
            if (wq[1], file_sort_key(q)) > (w[1], file_sort_key(p)):
                loser = True
                print('[skip-overlap] %s 与 %s 窗口重叠，已忽略前者'
                      % (os.path.basename(p), os.path.basename(q)))
                break
        if not loser:
            keep.append(p)
    return keep


def _sniff_kind(path):
    """按内容判型：erp=制表符且含「关键词英文」；h10=含「关键词词组」；perf=含「搜索词」或「关键词」。

    英文表头的出单词/精准词表（`kwid,keyword,keywordcn,SearchVolume30`）也归 `kw`——
    2026-11-02 用户定「手动精准词.csv 直接归入」，它是本产品自己的词源，不是对标侧。

    **扩展名白名单（2026-11-02 硬约束）**：非 `.csv/.tsv/.txt/.xls/.xlsx` 一律返回 None。
    采集目录允许放 README / 采集清单 / 汇总报告等 markdown 说明，它们**绝不能**被当数据源。
    """
    if not str(path).lower().endswith(DATA_EXT):
        return None
    try:
        txt = _read_text(path)
    except Exception:
        return None
    head = txt[:4000]
    low = head.lower()
    if '\t' in head and '关键词英文' in head:
        return 'erp'
    if '关键词词组' in head or 'Cerebro' in head or 'cerebro' in head:
        return 'h10'
    if '搜索词' in head or 'search term' in low:
        return 'st'
    if '关键词' in head:
        return 'kw'
    # 英文表头兜底：kwid / keyword / keywordcn / searchvolume30（领星·ERP 导出的精准词表）
    if 'kwid' in low or 'keywordcn' in low or 'searchvolume30' in low:
        return 'kw'
    if 'keyword' in low:
        return 'kw'
    return None


def find_sources(src_dir='', log_dirs=None):
    """在采集目录（及产品 09_广告日志 下的出单词 CSV）中自动识别五类输入。

    返回 dict(erp=, h10=, kw=, st=, bench14=)，值为路径列表，按文件日期旧→新排序。
    同类多文件全部收录（词库唯一性：一词一条，冲突以最新文件为准）。
    识别失败不报错，由调用方按缺失处理并在报告头部说明。

    **归属铁律（2026-11-02 用户定，唯一判据 = 文件名前缀的产品代码）**：
      前缀 == 本产品代码（OWN_CODE，如 {Code}）→ 自己侧（④自己14天）
      前缀 == 别的产品代码（如 {Code}）        → 对标侧（③对标14天）
    不再按「搜索词/关键词」区分归属：{Code}_近14天出单关键词 与 {Code}_近14天出单搜索词
    都是 {Code} 的广告表现，属对标侧，一律进 bench14（不再当跨产品污染排除）。
    无产品码前缀（如 手动精准词.csv / US_AMAZON_cerebro_*.csv）→ 按文件类型归自己侧。
    """
    src_dir = src_dir or SRC_DIR
    out = {'erp': [], 'own_erp': [], 'h10': [], 'kw': [], 'st': [], 'bench14': []}
    if not src_dir or not os.path.isdir(src_dir):
        return out
    for p in glob.glob(os.path.join(src_dir, '*')):
        if not os.path.isfile(p) or os.path.basename(p).startswith('~$'):
            continue
        if _in_skip_dir(p) or _is_skip_file(p):
            continue
        k = _sniff_kind(p)
        if not k:
            continue
        if is_other_product(p):
            # 别的产品代码 = 对标侧数据源，全部放行并单独归类（关键词层/搜索词层均可）
            out['bench14'].append(p)
            print('[bench14] 对标14天源（%s层）：%s'
                  % ('搜索词' if _bench_layer(p) == 'st' else '关键词', os.path.basename(p)))
            continue
        if k == 'erp' and has_own_erp():
            if is_own_erp_file(p):
                out['own_erp'].append(p)
                print('[own_erp] 本品 ERP（自然/广告排名 + 本品词标签）：%s' % os.path.basename(p))
                continue
            print('[erp] 对标 ERP（仅提供对标排名）：%s' % os.path.basename(p))
            out['erp'].append(p)
            continue
        out[k].append(p)
    # 出单词 CSV 也允许放在 09_广告日志 下
    # 2026-11-02 修：src_dir 通常就是 log_dirs 的子目录，递归 glob 会把同一文件再收一遍
    # （实测 kw=2 / st=4，实为 1 / 2 个文件的双路径）。已收录的路径按 realpath 去重。
    seen = {os.path.realpath(p) for v in out.values() for p in v}
    for d in (log_dirs or LOG_DIRS):
        if not d or not os.path.isdir(d):
            continue
        for pat, k in (('*出单关键词*.csv', 'kw'), ('*出单搜索词*.csv', 'st')):
            for p in glob.glob(os.path.join(d, '**', pat), recursive=True):
                if not os.path.isfile(p) or os.path.basename(p).startswith('~$'):
                    continue
                if _in_skip_dir(p) or _is_skip_file(p):
                    continue
                rp = os.path.realpath(p)
                if rp in seen:
                    continue
                seen.add(rp)
                if is_other_product(p):
                    out['bench14'].append(p)   # 别的产品的词 = 对标源（关键词层/搜索词层均可）
                    continue
                out[k].append(p)
    for k in out:
        out[k].sort(key=file_sort_key)
    # kw / st 两层做窗口重叠去重（防 read_perf 按词相加双计）
    out['kw'] = _drop_overlapping(out['kw'])
    out['st'] = _drop_overlapping(out['st'])
    return out


VERSION_RE = re.compile(r'^V(\d{3})$')
_LIB_VERSION_RE = r'^%s_V(\d{3})_初始词库'


def next_version(out_dir, code):
    """返回下一个可用版本号，形如 `V001`。

    2026-11-02 用户定：词库产物必须带版本号（`<Code>_V001_初始词库_…`），逐次递增不复用。
    扫描 out_dir 与 out_dir/历史文件 里所有 `<code>_V###_…`，取最大号 +1；
    历史里只有无版本号的旧名时，从 V001 开始（等价于「把旧名那次算 V000」）。
    """
    mx = 0
    pat = re.compile(_LIB_VERSION_RE % re.escape(code))
    for d in (out_dir, os.path.join(out_dir, '历史文件')):
        if not d or not os.path.isdir(d):
            continue
        for p in glob.glob(os.path.join(d, '%s_V*.xlsx' % code)):
            m = pat.match(os.path.basename(p))
            if m:
                mx = max(mx, int(m.group(1)))
    return 'V%03d' % (mx + 1)


def archive_old_versions(out_dir, code, keep=''):
    """把 out_dir 里本产品其余版本的词库移入 `历史文件/`，返回 (移走列表, 失败列表)。

    匹配 `<Code>_[V###_]初始词库*.xlsx`；keep 传新库绝对/相对路径则保留它。
    文件被 Excel/WPS 打开时 mv 会失败，失败项原样返回给调用方打印，不抛错。
    """
    keep = os.path.abspath(keep) if keep else ''
    hist = os.path.join(out_dir, '历史文件')
    ok, fail = [], []
    for p in sorted(glob.glob(os.path.join(out_dir, '%s_*初始词库*.xlsx' % code))):
        base = os.path.basename(p)
        if base.startswith('~$'):
            continue
        if keep and os.path.abspath(p) == keep:
            continue
        os.makedirs(hist, exist_ok=True)
        try:
            shutil.move(p, os.path.join(hist, base))
            ok.append(base)
        except Exception:
            fail.append(base)
    return ok, fail


def configure(src_dir=None, out_dir=None, erp=None, h10=None, kw_csv=None, st_csv=None,
              log_dirs=None, target_acos=None, breakeven_acos=None, price=None, cvr=None,
              own_code=None, bench14=None, own_asins=None, own_erp_ids=None, own_erp=None):
    """注入路径与利润口径。显式参数优先，其余在 src_dir / log_dirs 内自动识别。

    erp/h10/kw_csv/st_csv/bench14 可传单个路径或路径列表；同类多文件按旧→新合并，
    同词冲突以最新文件为准（词库唯一性硬规则）。
    bench14 = 对标产品 14 天搜索词报告（写入主表 ③对标14天）。
    own_asins / own_erp_ids = 本品识别依据，用于把 ERP「排名范围」导出分成
    `own_erp`（本品排名 + 本品词标签）与 `erp`（对标排名）两池；缺省从画像读。
    own_erp = 显式指定本品 ERP 文件（覆盖自动识别）。
    """
    global SRC_DIR, OUT_DIR, LOG_DIRS, FILES, TARGET_ACOS, BREAKEVEN_ACOS, PRICE, CVR
    global OWN_CODE, OWN_ASINS, OWN_ERP_IDS
    if own_code:
        OWN_CODE = own_code
    for v, box in ((own_asins, OWN_ASINS), (own_erp_ids, OWN_ERP_IDS)):
        for x in (v if isinstance(v, (list, tuple)) else [v] if v else []):
            x = str(x).strip()
            if x and x not in box:
                box.append(x)
    if src_dir:
        SRC_DIR = src_dir
    if out_dir:
        OUT_DIR = out_dir
    if log_dirs is not None:
        LOG_DIRS = log_dirs if isinstance(log_dirs, (list, tuple)) else [log_dirs]
    if target_acos is not None:
        TARGET_ACOS = float(target_acos)
    if breakeven_acos is not None:
        BREAKEVEN_ACOS = float(breakeven_acos)
    if price is not None:
        PRICE = float(price)
    if cvr is not None:
        CVR = float(cvr)

    def aslist(v):
        if not v:
            return []
        return v if isinstance(v, (list, tuple)) else [v]

    found = find_sources(SRC_DIR, LOG_DIRS)
    FILES = {
        'erp': aslist(erp) or found['erp'],
        'own_erp': aslist(own_erp) or found['own_erp'],
        'h10': aslist(h10) or found['h10'],
        'kw': aslist(kw_csv) or found['kw'],
        'st': aslist(st_csv) or found['st'],
        'bench14': aslist(bench14) or found['bench14'],
    }
    for k in FILES:
        FILES[k] = [p for p in FILES[k] if p and os.path.exists(p)]
        FILES[k].sort(key=file_sort_key)
    return FILES


def apply_profile(profile):
    """用产品画像覆盖规则。data 为 dict 或 JSON 文件路径。

    支持的键：theme_rules / exclude_rules / exclude_exceptions / strong_signals /
    medium_signals / cn_term_fix / cn_word_fix / phrase_extra / shape_excludes / name /
    shoes_only_policy / policy_exclude_reasons / cap_rules
    theme_rules 与 exclude_rules 必须是 [[名称, [关键词...]], ...] 列表。
    shoes_only_policy：'cap'（默认，非靴词最高 P2）/ 'exclude'（非靴词直接剔除）。
    policy_exclude_reasons：策略性排除原因前缀列表，命中者剔除不受「已出单词不进剔除页」限制。
    cap_rules：[[名称, 正则, 最高档(P2), 说明], ...]，命中 P0/P1 只降不剔（{Code} 首建引入）。
    """
    global THEME_RULES, EXCLUDE_RULES, EXCLUDE_EXCEPTIONS, STRONG_SIGNALS, MEDIUM_SIGNALS
    global CN_TERM_FIX, CN_WORD_FIX, PHRASE_EXTRA, SHAPE_EXCLUDES
    global SHOES_ONLY_POLICY, POLICY_EXCLUDE_REASONS, OWN_ASINS, OWN_ERP_IDS
    global CAP_RULES
    if isinstance(profile, str):
        with io.open(profile, encoding='utf-8-sig') as fp:
            data = json.load(fp)
    else:
        data = profile or {}
    if not data:
        return
    THEME_RULES = data.get('theme_rules') or THEME_RULES
    EXCLUDE_RULES = data.get('exclude_rules') or EXCLUDE_RULES
    EXCLUDE_EXCEPTIONS = data.get('exclude_exceptions') or EXCLUDE_EXCEPTIONS
    STRONG_SIGNALS = data.get('strong_signals') or STRONG_SIGNALS
    MEDIUM_SIGNALS = data.get('medium_signals') or MEDIUM_SIGNALS
    CN_TERM_FIX = data.get('cn_term_fix') or CN_TERM_FIX
    CN_WORD_FIX = data.get('cn_word_fix') or CN_WORD_FIX
    PHRASE_EXTRA = data.get('phrase_extra') or PHRASE_EXTRA
    SHAPE_EXCLUDES = data.get('shape_excludes') or SHAPE_EXCLUDES
    SHOES_ONLY_POLICY = (data.get('shoes_only_policy') or SHOES_ONLY_POLICY or 'cap').lower()
    POLICY_EXCLUDE_REASONS = data.get('policy_exclude_reasons') or POLICY_EXCLUDE_REASONS
    if 'cap_rules' in data:
        CAP_RULES = data.get('cap_rules') or []
    if data.get('own_asins'):
        OWN_ASINS = [str(x).strip() for x in data['own_asins'] if str(x).strip()]
    if data.get('own_erp_ids'):
        OWN_ERP_IDS = [str(x).strip() for x in data['own_erp_ids'] if str(x).strip()]


# ---------------- 分类 ----------------
ASIN_RE = re.compile(r'^b0[a-z0-9]{8}$', re.I)


def kind_of(keyword):
    """词的「类型」：产品（ASIN 形态）/ 关键词（文本词）。

    用户 2026-11-02 定：对标搜索词报告里既有文本词也有 ASIN（商品投放命中），
    主表必须在关键词旁用「类型」列区分，两者的表现数据都写进 ③对标14天。
    """
    return '产品' if ASIN_RE.match((keyword or '').strip()) else '关键词'


# 2026-11-02 用户定（V003 清洗）：非英语站内搜索词在西语市场确有量（{Code} 实测
# `botas de nieve para hombre` 月搜 5,070），但转化口径与英语词不可混算，
# 且旧活动实测西语词 8 点击 0 单、CPC $2.64 高于英语出单词。故：不剔除、单独标语言、
# 优先级最高只判 P2，由人选词时决定是否独立成组。
ES_MARKERS = {'botas', 'bota', 'nieve', 'hombre', 'mujer', 'hombres', 'mujeres',
              'invierno', 'para', 'la', 'el', 'los', 'las', 'con', 'de', 'del',
              'impermeables', 'calientes', 'talla', 'piel', 'cuero', 'mujer'}


def detect_lang(keyword):
    """返回 'es'（西语等非英语站内搜索词）或 'en'。按整词命中，避免 para/la 之类
    误伤英文词（英文词里几乎不会独立出现这些词元）。"""
    toks = re.findall(r"[a-zñáéíóúü']+", (keyword or '').lower())
    if not toks:
        return 'en'
    hits = sum(1 for t in toks if t in ES_MARKERS)
    # `botas`/`nieve`/`hombre` 任一命中即判西语；其余虚词需命中 2 个以上
    if any(t in ('botas', 'bota', 'nieve', 'hombre', 'mujeres', 'invierno',
                 'impermeables', 'talla') for t in toks):
        return 'es'
    return 'es' if hits >= 2 else 'en'


# 「无鞋型名词」的纯修饰词组合（如 `fleece lined`、`waterproof`）：买家不一定在找鞋，
# 也可能是打底裤/外套。{Code} 实测 `fleece lined` 月搜 2,252 却混进 P0，故单独判剔除。
FOOT_NOUN_RE = re.compile(r"\b(boot|boots|booties|shoe|shoes|sneaker|sneakers|"
                          r"sandal|sandals|slipper|slippers|botas|bota)\b", re.I)
MODIFIER_ONLY = ['fleece lined', 'fur lined', 'faux fur', 'insulated', 'waterproof',
                 'water proof', 'thermal', 'non-slip', 'non slip', 'anti-slip',
                 'slip resistant', 'fleece', 'lined', 'warm',
                 # 2026-11-02 补：纯保暖材料/克重词（无鞋型名词时无投放价值，如
                 # 「thinsulate insulation」月搜 1244 但只是材质查询，投了拿不到靴类流量）
                 'thinsulate', 'primaloft', 'gore tex', '800 gram', '400 gram', '200 gram']


def modifier_only_hit(kw):
    """只由修饰词构成、不含任何鞋型名词 → 真剔除（不豁免）。"""
    if FOOT_NOUN_RE.search(kw):
        return None
    hit = [m for m in MODIFIER_ONLY if m in kw]
    return hit[0] if hit else None


# 否定/反向修饰（`uninsulated`、`non waterproof`）：与本品「保暖防水」卖点相反，
# 投了也只会把预算送给不匹配需求，直接剔除。{Code} 实测 `uninsulated hunting boots` 月搜 586。
NEGATIVE_RE = re.compile(r"\bun[- ]?insulated\b|\bnon[- ]?waterproof\b|\bnot waterproof\b|"
                         r"\bnon[- ]?insulated\b|\bwithout (fur|fleece|lining)\b|\bno laces?\b", re.I)

# 靴 vs 鞋：本品是雪地靴，`... shoes` 且全文无 boot 属于邻接品类，
# 不剔除（仍有宽头需求交集），但最高只判 P2，不进主力批次。
BOOT_RE = re.compile(r"\bboot(s|ies)?\b|\bbotas?\b", re.I)
SHOE_ONLY_RE = re.compile(r"\bshoes?\b", re.I)


def shoes_only(kw):
    return bool(SHOE_ONLY_RE.search(kw)) and not bool(BOOT_RE.search(kw))


MEN_RE = re.compile(r"\b(for men|mens|men's|male|him|boyfriend|husband|dad)\b")


def theme_of(kw):
    """按主题规则顺序命中；返回 (主题, 词型, 词长)"""
    for name, words in THEME_RULES:
        for w in words:
            if w in kw:
                return name, w, len(kw.split())
    return '其它', '', len(kw.split())


def shape_hit(kw):
    """形态排除：命中正则且不含豁免词 → 剔除（用于把「腰带/钱包/珠宝本体」挡在核心之外）"""
    for item in SHAPE_EXCLUDES:
        if len(item) >= 3:
            _n, pat, exc = item[0], item[1], item[2]
        elif len(item) == 2:
            pat, exc = item[0], item[1]
        else:
            continue
        if re.search(pat, kw):
            if not any(e in kw for e in (exc or [])):
                return True
    return False


def relevance_of(kw):
    """返回 (相关度, 理由)"""
    if ASIN_RE.match(kw):
        return 'ASIN', ''
    # 1) 先剔除（顺序不能反：women 含 men，先剔除后定级）
    #   2026-11-02 修：例外表此前用 `e in kw` 子串判断，导致「wide toe box boots women」
    #   因为命中例外「wide toe box boots」而被整体豁免（女款词混进 P1，{Code} 实测 2 个）。
    #   现改为白名单式：**只有 SOFT_EXCLUDE（品牌/鞋型/雨靴/劳保）适用例外表**，
    #   人群、服装、配件、非本类等一律硬剔除、不豁免。
    for name, words in EXCLUDE_RULES:
        for w in words:
            if w in kw:
                if name in SOFT_EXCLUDE and any(
                        kw == e or kw.startswith(e + ' ') for e in EXCLUDE_EXCEPTIONS):
                    break
                return '剔除', name
    # 1.5) 否定/反向修饰词（uninsulated / non waterproof）→ 与卖点相反，剔除
    if NEGATIVE_RE.search(kw):
        return '剔除', '反向修饰（%s）' % NEGATIVE_RE.search(kw).group(0)
    # 2) 无鞋型名词的纯修饰词（`fleece lined` / `waterproof`）→ 剔除
    mo = modifier_only_hit(kw)
    if mo and len(kw.split()) <= 4:
        return '剔除', '无鞋型名词（仅修饰词：%s）' % mo
    # 3) 形态排除（风格强信号下的本体词，如 skull belt / skull jewelry）
    if shape_hit(kw):
        return '剔除', '形态不符'
    # 3.5) 纯 shoes 非靴（本品是靴，画像声明 exclude 时直接剔除；默认 cap 只在 decide 里封顶 P2）
    if SHOES_ONLY_POLICY == 'exclude' and shoes_only(kw):
        return '剔除', '邻接品类（非靴，策略性暂缓）'
    strong = [w for w in STRONG_SIGNALS if w in kw]
    medium = [w for w in MEDIUM_SIGNALS if w in kw]
    n = len(kw.split())
    if strong:
        if n >= 2 or MEN_RE.search(kw):
            return '核心', '+'.join(strong[:2])
        return '高', '+'.join(strong[:2])
    if medium:
        return '中', '+'.join(medium[:2])
    if n <= 1:
        return '低', '单词泛词'
    return '低', '无关词'


def competition_of(ad_asins, comp_num=0.0):
    """竞争强度：以 H10 广告推广 ASIN 数为主，竞品数为辅；两源都无数据时标缺失"""
    a = num(ad_asins)
    if a:
        if a < 100:
            return '低'
        if a < 250:
            return '中'
        if a < 350:
            return '高'
        return '极高'
    c = num(comp_num)
    if c:
        if c < 1000:
            return '低'
        if c < 5000:
            return '中'
        if c < 10000:
            return '高'
        return '极高'
    return '数据缺失'


def bench_tier(u):
    u = num(u)
    if u >= 50:
        return '大'
    if u >= 20:
        return '中'
    if u >= 5:
        return '小'
    if u > 0:
        return '微量'
    return '无'


def sug_bid_of(row):
    """综合建议 Bid：两源取中位，按相关度调整；上限不超过保本 CPC 区间的 1.6 倍"""
    bids = [b for b in (num(row.get('erp_bid')), num(row.get('h10_bid'))) if b > 0]
    if not bids:
        return 0.0
    base = sum(bids) / len(bids)
    rel = row.get('relevance') or ''
    mul = {'核心': 1.15, '高': 1.05, '中': 0.9, '低': 0.75}.get(rel, 1.0)
    v = base * mul
    lo, hi = num(row.get('h10_bid_lo')), num(row.get('h10_bid_hi'))
    if lo and hi:
        v = min(max(v, lo), hi)
    if PRICE and CVR:
        ceiling = PRICE * BREAKEVEN_ACOS / 100.0 * CVR * 1.6
        if v > ceiling:
            v = ceiling
    return round(v, 2)


def owner_label(orders, units, bench_orders=0.0):
    """出单归属：这个词的出单证据落在哪一侧

    「对标侧」证据取并集：市场月出单（H10 全站口径）或 对标产品 14 天实际出单（③对标）。
    两者任一有，就说明市场/对手已经证明这词能出单，只是本产品尚未验证。
    """
    o, u, b = num(orders), num(units), num(bench_orders)
    if o > 0 and (u > 0 or b > 0):
        return '双有'
    if o > 0:
        return '仅自己'
    if u > 0 or b > 0:
        return '仅对标'
    return '都无'


def perf_derive(orders, clicks, impr, spends, sales):
    """自己侧衍生指标：CPC / CTR / CVR / ACOS 一律由原始计数现算，
    不采信来源文件自带的比率列 —— 口径混用后无法追溯，且各平台算法不一致。
    CTR/CVR/ACOS 返回小数（写 Excel 时按百分比格式显示）。
    """
    o, c, i = num(orders), num(clicks), num(impr)
    sp, sa = num(spends), num(sales)
    return {
        'cpc': (sp / c) if c else None,
        'ctr': (c / i) if i else None,
        'cvr': (o / c) if c else None,
        'acos': (sp / sa) if sa else None,
    }


# ---------------- 读源文件 ----------------
def read_erp(paths):
    """多文件合并：旧→新遍历，同词后写覆盖 = 冲突以最新文件为准；一词一条。"""
    out = {}
    for p in paths:
        txt = _read_text(p)
        lines = [l for l in txt.split('\n') if l.strip()]
        if not lines:
            continue
        hdr = [h.strip() for h in lines[0].rstrip('\r').split('\t')]
        for l in lines[1:]:
            row = dict(zip(hdr, l.rstrip('\r').split('\t')))
            k = clean(row.get('关键词英文') or row.get('关键词') or '')
            if k:
                out[k] = row
    return out


def read_h10(paths):
    """多文件合并：旧→新遍历，同词后写覆盖 = 冲突以最新文件为准；一词一条。"""
    out = {}
    for p in paths:
        with io.open(p, encoding='utf-8-sig', errors='replace') as fp:
            for row in csv.DictReader(fp):
                k = clean(row.get('关键词词组') or row.get('keyword') or row.get('关键词') or '')
                if k:
                    out[k] = row
    return out


def _perf_key(row):
    # 2026-11-02 修：指令 25 产出的「出单ASIN形词」CSV 表头是 `ASIN,原始搜索词,...`，
    # 既无「关键词/搜索词」列，若无 ASIN 兜底会整份文件被跳过（{Code} 实测 267 个 ASIN 全部丢失）。
    for c in ('关键词', '搜索词', 'keyword', 'search_term', 'query',
              'ASIN', 'asin', '原始搜索词'):
        v = row.get(c)
        if v:
            return clean(v)
    return ''


def read_perf(paths, kind):
    """单文件内按词聚合（同词多行=多活动口径，相加）；前缀区分关键词层/搜索词层。

    额外读 `SearchVolume30` 之类的搜索量列（手动精准词表自带），供 build_rows 在
    ERP/H10 都没搜索量时兜底；`label` 用于把「来源」标准（手动精准词 ≠ 14天出单词）。
    """
    out = {}
    for p in paths:
        label = '手动精准词' if '手动精准' in os.path.basename(p) else '14天出单词'
        with io.open(p, encoding='utf-8-sig', errors='replace') as fp:
            for row in csv.DictReader(fp):
                k = _perf_key(row)
                if not k:
                    continue
                d = out.setdefault(k, {})
                for src, key in (('订单', 'orders'), ('花费$', 'spends'), ('销售额$', 'sales'),
                                 ('点击量', 'clicks'), ('曝光量', 'impr')):
                    if src in row:
                        d[key] = num(d.get(key)) + num(row.get(src))
                for key, cols in (('clicks', CLICK_COLS), ('impr', IMPR_COLS)):
                    if d.get(key):
                        continue
                    v = first_num(row, cols)
                    if v:
                        d[key] = v
                if not num(d.get('sv')):
                    v = first_num(row, SV_COLS + ('SearchVolume30', 'Search Volume30',
                                                  'searchvolume30', 'Search Volume'))
                    if v:
                        d['sv'] = v
                if not (d.get('cn') or '').strip():
                    d['cn'] = (row.get('keywordcn') or row.get('关键词中文') or '').strip()
                d.setdefault('label', label)
    return out


def _bench_layer(path):
    """对标 14 天源分层：表头含「搜索词」列 = 搜索词层(st)；否则含「关键词」= 关键词层(kw)。"""
    try:
        with io.open(path, encoding='utf-8-sig', errors='replace') as fp:
            head = fp.readline()
    except Exception:
        return 'st'
    return 'st' if '搜索词' in head else 'kw'


def read_bench14(paths):
    """读「对标产品 14 天报表」→ {词: {impr,clicks,orders,spends,sales,src_type}}。

    用户 2026-11-02 定口径：文件名前缀是**别的产品代码**（如 {Code}）即为对标侧，
    关键词层、搜索词层都算；描述的是那个产品在自己广告里的表现，
    不是本产品的数据，因此只写主表 ③对标14天，绝不混入 ④自己14天。
    指标一律现算（CTR/CVR/ACOS 由 曝光/点击/订单/花费/销售额 推），不采信导出比率列。

    去重口径（与④自己侧一致）：
      层内同词多行相加（多活动口径）；跨文件同词以**最新文件**为准（唯一性硬规则）；
      关键词层 vs 搜索词层同词取**订单较大**的一层，不重复相加（避免同一笔单被算两次）。
    """
    layers = {'kw': {}, 'st': {}}
    for p in sorted([x for x in paths if x and os.path.exists(x)], key=file_sort_key):
        layer = _bench_layer(p)
        cur = {}
        with io.open(p, encoding='utf-8-sig', errors='replace') as fp:
            for row in csv.DictReader(fp):
                k = _perf_key(row)
                if not k:
                    continue
                d = cur.setdefault(k, {'impr': 0.0, 'clicks': 0.0, 'orders': 0.0,
                                       'spends': 0.0, 'sales': 0.0, 'src_type': ''})
                d['orders'] += num(row.get('订单') or row.get('广告订单') or row.get('出单数'))
                d['spends'] += num(row.get('花费$') or row.get('花费') or row.get('广告花费$'))
                d['sales'] += num(row.get('销售额$') or row.get('销售额') or row.get('广告销售额$'))
                d['impr'] += num(first_num(row, IMPR_COLS))
                d['clicks'] += num(first_num(row, CLICK_COLS))
                if not d['src_type']:
                    d['src_type'] = (row.get('来源类型') or '').strip()
        layers[layer].update(cur)      # 跨文件：新文件覆盖旧文件同词

    out = {}
    for k in set(layers['kw']) | set(layers['st']):
        a, b = layers['kw'].get(k) or {}, layers['st'].get(k) or {}
        if num(a.get('orders')) >= num(b.get('orders')):
            pick, other = a, b
        else:
            pick, other = b, a
        out[k] = {
            'orders': num(pick.get('orders')),
            'spends': num(pick.get('spends')),
            'sales': num(pick.get('sales')),
            'clicks': num(pick.get('clicks')),
            'impr': num(pick.get('impr')),
            'src_type': pick.get('src_type') or other.get('src_type') or '',
        }
    return out


def merge_perf(kw_p, st_p):
    """近 14 天表现（本产品自己侧）：关键词层 + 搜索词层，按关键词聚合（取两者较大订单口径，不重复相加）。

    多文件时：文件内同词多行相加；跨文件同词以最新文件为准（唯一性硬规则）。
    """
    kw = read_perf(kw_p, 'kw')
    st = read_perf(st_p, 'st')
    keys = set(kw) | set(st)
    out = {}
    for k in keys:
        a, b = kw.get(k, {}), st.get(k, {})
        ao, bo = num(a.get('orders')), num(b.get('orders'))
        if ao > bo:
            pick, src = a, '关键词层'
        elif bo > ao:
            pick, src = b, '搜索词层'
        elif not a:
            pick, src = b, '搜索词层'
        elif not b:
            pick, src = a, '关键词层'
        else:
            # 2026-11-03 {Code} 首建暴露：原实现「a.orders >= b.orders 就取 a」，两侧都为 0 单时
            # 恒取关键词层 —— 而 0 单词通常只出现在搜索词层，导致**花费/曝光/点击被清零**，
            # 「高花费零单词」在词库里显示 $0，否词候选判断直接失真（{Code} 实测 9 个高花费零单词）。
            # 修法：订单相同时取花费更大的一侧（仍不跨层相加，保持「不重复计」口径）。
            pick, src = ((a, '关键词层') if num(a.get('spends')) >= num(b.get('spends'))
                         else (b, '搜索词层'))
        out[k] = {
            'orders': num(pick.get('orders')) or num(a.get('orders')) or num(b.get('orders')),
            'spends': num(pick.get('spends')),
            'sales': num(pick.get('sales')),
            'clicks': num(pick.get('clicks')),
            'impr': num(pick.get('impr')),
            'src': src,
            'sv': num(a.get('sv')) or num(b.get('sv')),
            'label': pick.get('label') or a.get('label') or b.get('label') or '',
        }
    return out


def fix_cn(cn, kw):
    """清洗 ERP 中文释义中的脏值，并做术语修正"""
    s = (cn or '').strip()
    s = re.sub(r'(QQ|qq)$', '', s)
    s = s.replace('??', '').replace('\ufffd', '')
    s = s.strip()
    if kw in CN_WORD_FIX:
        return CN_WORD_FIX[kw]
    for a, b in CN_TERM_FIX:
        s = s.replace(a, b)
    if not s:
        return ''
    # 中文缺失时交给词根直译兜底
    if not re.search(r'[\u4e00-\u9fff]', s):
        return ''
    return s


def norm_tag(tag):
    """把 ERP 词标签规范化成可读值。

    原始形态 `|1精准||1-50|`：先按 `|` 拆段、丢空段再拼，否则会留下 `精准//1-50`
    这种双斜杠（2026-11-02 {Code} 本品 ERP 接入时发现）。
    """
    s = (tag or '').strip()
    if not s:
        return ''
    parts = [p.strip() for p in s.split('|') if p.strip()]
    out = []
    for p in parts:
        p = (p.replace('1精准', '精准').replace('2相关', '相关').replace('2B相关', '相关')
              .replace('3弃置', '弃置'))
        if p not in out:
            out.append(p)
    return '/'.join(out) or ''


# ---------------- 建行 ----------------
def build_rows():
    """读全部来源 → 合并去重 → 分类与判定 → 返回 row 列表（按优先级+搜索量排序在后段做）

    数据分区（口径硬边界，禁止混读）：
      ②市场 = H10/ERP 全站口径（市场月出单、搜索量…）
      ③对标 = 对标产品（别的产品代码）的 14 天搜索词报告，含文本词与 ASIN 两类
      ④自己 = 本产品自己的 14 天广告报表
    """
    erp = read_erp(FILES['erp'])
    own_erp = read_erp(FILES.get('own_erp') or [])
    h10 = read_h10(FILES['h10'])
    perf = merge_perf(FILES['kw'], FILES['st'])
    bench = read_bench14(FILES['bench14'])

    keys = set(erp) | set(own_erp) | set(h10) | set(perf) | set(bench)
    rows = []
    for k in keys:
        e, oe, h = erp.get(k, {}), own_erp.get(k, {}), h10.get(k, {})
        p, b = perf.get(k), bench.get(k)
        if e and h:
            source = 'ERP+H10'
        elif e:
            source = '仅ERP'
        elif h:
            source = '仅H10'
        elif oe:
            source = '仅本品ERP'
        elif b:
            source = '对标14天'
        else:
            source = (p or {}).get('label') or '14天出单词'
        cn = fix_cn(oe.get('关键词中文') or e.get('关键词中文') or (p or {}).get('cn') or '', k)
        if not cn:
            try:
                from kwlib_translate import translate
                cn = translate(k)
            except Exception:
                cn = ''
        theme, wordtype, wordn = theme_of(k)
        rel, rel_reason = relevance_of(k)
        row = {
            'keyword': k,
            'cn': cn,
            'theme': theme,
            'wordtype': wordtype,
            'wordn': wordn,
            'source': source,
            # 搜索量：本品 ERP 优先（同一词的全站搜索量两源一致，本品导出更新更贴本品在售状态）
            'sv': (first_num(oe, SV_COLS) or first_num(e, SV_COLS) or first_num(h, SV_COLS)
                   or num((p or {}).get('sv'))),
            'sv_erp': first_num(e, SV_COLS),
            'sv_own_erp': first_num(oe, SV_COLS),
            'sv_h10': first_num(h, SV_COLS),
            'sv_trend': num(h.get('搜索量趋势')),
            'units': first_num(h, BENCH_UNITS_COLS),
            'bench_tier': bench_tier(first_num(h, BENCH_UNITS_COLS)),
            'erp_cpr8': num(oe.get('8天出单量上排名CPR值')) or num(e.get('8天出单量上排名CPR值')),
            'iq': num(h.get('Cerebro IQ 得分')),
            # 本品排名（own_erp）/ 对标排名（erp）严格分列：V002 把对标排名写在「自然排名」列，
            # 列语义被误读成本品排名，2026-11-02 起拆成两组，任一侧都不得回填另一侧。
            'rank_org': num(oe.get('自然排名')),
            'rank_ad': num(oe.get('广告排名')),
            'rank_org_bench': num(e.get('自然排名')),
            'rank_ad_bench': num(e.get('广告排名')),
            'aba_rank': first_num(h, ABA_RANK_COLS) or first_num(oe, ABA_RANK_COLS) or first_num(e, ABA_RANK_COLS),
            'aba_freq': first_num(h, ABA_FREQ_COLS) or first_num(oe, ABA_FREQ_COLS) or first_num(e, ABA_FREQ_COLS),
            'comp_num': num(h.get('竞品数')) or num(oe.get('竞争产品数量')) or num(e.get('竞争产品数量')),
            'ad_asins': (num(h.get('广告推广ASIN 数')) or num(h.get('广告推广ASIN数'))
                         or num(oe.get('竞争广告产品数量')) or num(e.get('竞争广告产品数量')) or None),
            'title_density': num(h.get('标题密度')),
            'cpr': num(h.get('CPR')) or num(oe.get('8天出单量上排名CPR值')) or num(e.get('8天出单量上排名CPR值')),
            'erp_bid': num(oe.get('建议竞价')) or num(e.get('建议竞价')),
            'erp_bid_lo': num(oe.get('建议竞价最低')) or num(e.get('建议竞价最低')),
            'erp_bid_hi': num(oe.get('建议竞价最高')) or num(e.get('建议竞价最高')),
            'h10_bid': num(h.get('H10 PPC 建议出价')),
            'h10_bid_lo': num(h.get('H10 PPC 建议最低出价')),
            'h10_bid_hi': num(h.get('H10 PPC 建议最高出价')),
            'sug_bid': 0.0,
            'competition': '',
            'relevance': rel,
            'rel_reason': rel_reason,
            # ERP 词标签：本品优先（ERP 对本品的人工/系统精准度标注 + 排名段），对标标签单独留档。
            # 注意「本品存在但未打标签」≠「没有本品数据」：此时必须留空，绝不 fallback 到对标标签，
            # 否则会把对标品的「弃置」误显示成本品的弃置结论。
            'erp_tag': norm_tag(oe.get('词标签') if oe else e.get('词标签')),
            'erp_tag_bench': norm_tag(e.get('词标签')),
            'record_date': (oe.get('记录数据日期') if oe else e.get('记录数据日期') or '').strip(),
            'perf_orders': (p or {}).get('orders', 0.0),
            'perf_spends': (p or {}).get('spends', 0.0),
            'perf_sales': (p or {}).get('sales', 0.0),
            'perf_clicks': (p or {}).get('clicks', 0.0),
            'perf_impr': (p or {}).get('impr', 0.0),
            'perf_cpc': 0.0, 'perf_ctr': None, 'perf_cvr': None,
            'perf_src': (p or {}).get('src', ''),
            # --- 类型：关键词 / 产品（ASIN）---
            'kind': kind_of(k),
            # --- 语言：en / es（西语等非英语站内搜索词，最高只判 P2）---
            'lang': detect_lang(k),
            # --- ③对标 14 天（对标产品的搜索词报告；与④自己严格分离）---
            'bench_impr': num((b or {}).get('impr')),
            'bench_clicks': num((b or {}).get('clicks')),
            'bench_orders': num((b or {}).get('orders')),
            'bench_spends': num((b or {}).get('spends')),
            'bench_sales': num((b or {}).get('sales')),
            'bench_src_type': (b or {}).get('src_type', ''),
        }
        pm = perf_derive(row['perf_orders'], row['perf_clicks'], row['perf_impr'],
                         row['perf_spends'], row['perf_sales'])
        row['perf_cpc'] = pm['cpc'] or 0.0
        row['perf_ctr'] = pm['ctr']
        row['perf_cvr'] = pm['cvr']
        row['perf_acos'] = pm['acos']
        bm = perf_derive(row['bench_orders'], row['bench_clicks'], row['bench_impr'],
                         row['bench_spends'], row['bench_sales'])
        row['bench_ctr'] = bm['ctr']
        row['bench_cvr'] = bm['cvr']
        row['bench_acos'] = bm['acos']
        row['competition'] = competition_of(row['ad_asins'], row['comp_num'])
        row['sug_bid'] = sug_bid_of(row)
        row['order_owner'] = owner_label(row['perf_orders'], row['units'], row['bench_orders'])
        row['h'] = hist_label(row)
        m, l, pr, hh, a, n = decide(row)
        row['m'], row['l'], row['p'], row['h'], row['a'], row['n'] = m, l, pr, hh, a, n
        rows.append(row)
    return rows


def hist_label(row):
    """自己侧表现分档：高效 / 达标 / 超目标未亏 / 亏损 / 有单无额 / 无出单"""
    o, sp, sa = num(row.get('perf_orders')), num(row.get('perf_spends')), num(row.get('perf_sales'))
    if o <= 0:
        return '无出单'
    if sa <= 0:
        return '有单无额'
    acos = sp / sa * 100
    if acos <= TARGET_ACOS / 2:
        return '高效'
    if acos <= TARGET_ACOS:
        return '达标'
    if acos <= BREAKEVEN_ACOS:
        return '超目标未亏'
    return '亏损'


# ---------------- 判定 ----------------
def _fmt0(v):
    """整数展示兜底：0 / 空 / 非数 → '—'（排名 0 表示未进榜，不是「第 0 名」）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return '—'
    return ('%d' % int(f)) if f else '—'


def _erp_precise(row):
    """本品 ERP 词标签是否给出「精准 / 相关」结论（norm_tag 后形如 `1-50/精准`、`精准`）。"""
    t = row.get('erp_tag') or ''
    return ('精准' in t) or ('相关' in t)


def _decide(row):
    """给出 建议匹配 / 建议层级 / 优先级 / 历史表现 / 建议动作 / 备注

    判定顺序：剔除 → 亏损处置 → 有出单（按表现升级） → 无出单（按相关性+搜索量）
    """
    rel = row.get('relevance') or ''
    sv = num(row.get('sv'))
    comp = row.get('competition') or ''
    wordn = num(row.get('wordn')) or len((row.get('keyword') or '').split())
    o = num(row.get('perf_orders'))
    sp = num(row.get('perf_spends'))
    sa = num(row.get('perf_sales'))
    h = hist_label(row)
    units = num(row.get('units'))
    acos = (sp / sa * 100) if sa else 0.0

    # --- ASIN 形词：不是关键词，是商品投放素材 ---
    # 2026-11-02 用户定：对标搜索词报告里的 ASIN 也是数据，其 14 天表现与文本词同等对待
    if rel == 'ASIN':
        bo, bs = num(row.get('bench_orders')), num(row.get('bench_sales'))
        if o > 0:
            return ('不适用', 'E商品投放', 'P1', h, '作为商品投放（E层）ASIN 素材',
                    '本产品已实证 %d 单，验证后加入竞品/关联投放' % int(o))
        if bo > 0:
            return ('不适用', 'E商品投放', 'P2', h, '作为商品投放（E层）ASIN 素材（对标验证）',
                    '对标14天 %d 单 / $%.0f，市场已验证该 ASIN 能出单，小预算试投' % (int(bo), bs))
        return ('不适用', 'E商品投放', 'P3', h, '暂不投', '对标与本产品均无出单记录')

    # --- 规则判剔除 ---
    if rel == '剔除':
        reason = row.get('rel_reason') or '剔除'
        # 策略性排除（品牌词 / 非靴邻接品类等，由画像 policy_exclude_reasons 声明）：
        # 属用户主动决定「暂时不投、放量后再评估」，不是规则误杀 ——
        # 即使自己已出单也照判剔除，但必须把实证数据写进备注，便于以后启用时回查。
        if any(reason.startswith(x) for x in POLICY_EXCLUDE_REASONS):
            extra = ''
            if o > 0:
                extra = ('；注：自己14天已出 %d 单 / 花费 $%.2f / 销售额 $%.2f（ACOS %s），'
                         '属主动策略暂缓（筛本列用关键词：策略性暂缓），非规则误判，放量时优先复活' % (
                             int(o), sp, sa, ('%.0f%%' % acos) if sa else '无'))
            else:
                # 2026-11-03 {Code} 首建暴露：原实现只在「自己已出单」时才是补这句，导致
                # 无出单的策略性排除词（如 chain belt 月搜 30,894）判定依据里没有任何
                # 「策略性暂缓」字样 —— 用户按规则去剔除页筛「策略性暂缓」批量复活时会漏掉它们。
                extra = '；属主动策略暂缓（筛本列用关键词：策略性暂缓），非规则误判，放量时优先复活'
            return ('', '不投', '剔除', h, '暂不投（策略性排除，放量后评估）', reason + extra)
        if o > 0:
            return ('', '不投', 'P2', h, '暂不否词，先复核',
                    '实证冲突：规则判为「%s」，但自己14天已出 %d 单 / 花费 $%.2f —— '
                    '直接否定会杀掉已出单词，先留住观察' % (row.get('rel_reason') or '剔除', int(o), sp))
        # 2026-11-02 新增（{Code} 接入本品 ERP 后暴露）：ERP 对**本品**的词标签是「1精准 / 2相关」，
        # 但本地形态排除规则把它判剔除 → 规则误杀嫌疑。典型误杀：`baby proof wall anchor`、
        # `dresser secure to wall`、`loft bed wall anchor`（本品自然排名 23–51，明确是本品词）。
        # 处理：不剔除，降 P2 + 标注待复核，交人工裁决；只对**非策略性排除**生效
        # （品牌词 / 邻接品类属用户主动暂缓，ERP 标签不推翻该决定）。
        if _erp_precise(row):
            return ('', '不投', 'P2', h, '暂不否词，规则待复核',
                    'ERP标签「%s」判本品精准/相关（本品排名 自然%s / 广告%s），'
                    '但规则判为「%s」—— 疑规则误杀，先留住观察再复核形态排除白名单'
                    % (row.get('erp_tag') or '', _fmt0(row.get('rank_org')),
                       _fmt0(row.get('rank_ad')), row.get('rel_reason') or '剔除'))
        return ('', '不投', '剔除', h, '否词/不投', row.get('rel_reason') or '剔除')

    # --- 已亏损：先处置 ---
    # 2026-11-02 补（硬规则「剔除页不得出现自己已出单的词」）：
    # 原逻辑只在 rel∈(核心,高) 时保 P2，相关度「中」的亏损词会直接落到「否词或暂停」——
    # 实测 {Code} 的 `men's boots`（7 单 / $448.93，ACOS 57%）与 `hiking boots`（1 单，ACOS 85%）
    # 就是这样被判剔除的。否定词一加就杀不回来，故只要自己 14 天有出单，一律保 P2 降Bid观察。
    if h == '亏损':
        note = '14天 %d 单 ACOS %.0f%% 已亏' % (int(o), acos)
        if o > 0 or rel in ('核心', '高'):
            tail = ('已出 %d 单，不否词，先降Bid观察' % int(o)) if o > 0 else '相关度高不否词，先降Bid观察'
            return ('精确', 'A精准', 'P2', h, '降Bid至建议值、降位；' + tail, note)
        return ('', '不投', '剔除', h, '否词或暂停', note + '；相关度不足且已亏')

    # --- 有出单：按表现升级 ---
    if o > 0:
        extra = '市场月出单 %.0f（双有）' % units if units > 0 else '对标侧无量（仅自己实证）'
        if row.get('source') == '14天出单词':
            extra += '；两源未收录的实证词，建议补入精准'
        if h == '高效':
            return ('精确', 'A精准', 'P0', h, '提Bid抢量',
                    '自己实证 %d 单 ACOS %.0f%%；%s' % (int(o), acos, extra))
        if h == '达标':
            return ('精确', 'A精准', 'P0', h, '维持并加量',
                    '自己实证 %d 单 ACOS %.0f%%；%s' % (int(o), acos, extra))
        if h == '超目标未亏' or h == '有单无额':
            return ('精确', 'A精准', 'P1', h, '维持，降Bid压ACOS至%d%%内' % int(TARGET_ACOS),
                    '自己实证 %d 单 ACOS %s；%s' % (int(o), ('%.0f%%' % acos) if sa else '无销售额', extra))

    # --- 无出单：按相关度 + 搜索量 + 市场月出单 + 对标14天出单 ---
    # bo = 对标产品 14 天实际出单数（③对标），是「市场已验证能转化」的旁证，
    # 但不能替代本产品实证：最多把优先级抬到 P2，绝不因此直接进 P0。
    bo, bs = num(row.get('bench_orders')), num(row.get('bench_sales'))
    note = ''
    if units > 0:
        note = '市场月出单 %.0f（仅市场有量，自己未出单）' % units
    elif row.get('order_owner') == '都无':
        note = '两侧均无出单证据，纯需求推测'
    if bo > 0:
        note = (note + '；' if note else '') + '对标14天 %d 单 / $%.0f' % (int(bo), bs)

    # 无出单档位阈值（2026-11-02 依据 {Code} 基线 1768 词标定，见 SKILL 版本记录）
    if rel == '核心':
        if sv >= 1000:
            p, m, l, a = 'P0', '精确', 'A精准', '核心大词，搜索量 %.0f' % sv
        elif sv >= 300 or units >= 20 or bo >= 3:
            p, m, l, a = 'P1', '精确+词组双投', 'A精准', '词组起投，25% 预算试'
        elif sv > 0 or units >= 5 or bo > 0:
            p, m, l, a = 'P2', '精确', 'A精准', '低Bid试投'
        else:
            p, m, l, a = 'P3', '', '不投', '无搜索量数据，暂不投'
            note = note or '两源均无搜索量'
    elif rel == '高':
        if sv >= 500 or units >= 20 or bo >= 2:
            p, m, l, a = 'P1', '词组', 'B词组', '低Bid试投'
        elif sv > 0 or units > 0 or bo > 0:
            p, m, l, a = 'P2', '词组', 'B词组', '低Bid试投'
        else:
            p, m, l, a = 'P3', '', '不投', '无搜索量数据，暂不投'
            note = note or '两源均无搜索量'
    elif rel == '中':
        if sv >= 500 or units >= 5 or bo >= 2:
            p, m, l, a = 'P2', '词组', 'B词组', '广泛观察，配否词'
        elif sv > 0 or bo > 0:
            p, m, l, a = 'P3', '广泛', 'C广泛', '泛词，需盯搜索词'
        else:
            p, m, l, a = 'P3', '', '不投', '无搜索量数据，暂不投'
            note = note or '两源均无搜索量'
    else:
        if wordn <= 1:
            # 同上硬规则：超大泛词若自己已出单，不得进剔除页
            if o > 0:
                return ('精确', 'A精准', 'P2', h, '降Bid观察；不否词',
                        '超大泛词但自己14天已出 %d 单，先降Bid观察' % int(o))
            return ('', '不投', '剔除', h, '否词/不投', '超大泛词，只作否定词源')
        p, m, l, a = 'P3', '', '不投', '暂不投，留存备选'
        if not sv:
            a = '无搜索量数据，暂不投'
            note = note or '两源均无搜索量'

    # 竞争度修正：极高降一档，极低且有大词潜质升一档
    if comp == '极高':
        p = {'P0': 'P1', 'P1': 'P2', 'P2': 'P3', 'P3': 'P3', '剔除': '剔除'}.get(p, p)
        note = (note + '；' if note else '') + '广告ASIN %s 极高，正面竞价成本高' % (
            int(num(row.get('ad_asins'))) if num(row.get('ad_asins')) else '—')
    return (m, l, p, h, a, note)


def decide(row):
    """在 _decide 结果上加两道封顶（对所有分支生效，避免早返回绕过）：
    ① 非英语站内搜索词（西语等）→ 最高 P2；
    ② 纯 shoes 非靴型（邻接品类）→ 最高 P2。
    两道封顶都只降级、不剔除，词仍留在库里可被后续批次选用。
    """
    m, l, p, h, a, note = _decide(row)
    if p in ('P0', 'P1'):
        _ord = {'P0': 0, 'P1': 1, 'P2': 2, 'P3': 3}
        caps = []
        cap_to = p
        if (row.get('lang') or 'en') != 'en':
            caps.append('非英语站内搜索词，最高判 P2，单独成组试投')
            cap_to = 'P2'
        if shoes_only(row.get('keyword') or ''):
            caps.append('鞋类非靴型（邻接品类），最高判 P2')
            cap_to = 'P2'
        # 画像自定义封顶（2026-11-03 新增）：形态相邻但人群/款式不符的词只降不剔
        _kw_low = (row.get('keyword') or '').lower()
        for _item in (CAP_RULES or []):
            if len(_item) < 3:
                continue
            _name, _pat, _to = _item[0], _item[1], str(_item[2] or 'P2').upper()
            _why = _item[3] if len(_item) > 3 else ''
            try:
                _hit = re.search(_pat, _kw_low)
            except re.error:
                _hit = None
            if not _hit:
                continue
            if _to not in _ord:
                _to = 'P2'
            caps.append('%s，最高判 %s%s' % (_name, _to, ('：' + _why) if _why else ''))
            if _ord.get(_to, 2) > _ord.get(cap_to, 0):
                cap_to = _to
        if caps:
            p = cap_to
            note = (note + '；' if note else '') + '；'.join(caps)
        # 2026-11-02 新增（{Code} 本品 ERP 接入后暴露）：ERP 对本品标「弃置」= 本品**曾投过并主动放弃**。
        # 弃置原因不明（预算/断货/ACOS/季节性改版），因此不自动否决已判出的 P0/P1，
        # 但必须在判定依据里留痕 —— 否则会重复投一个已经被放弃过的词，且不知道上次为什么放弃。
        if '弃置' in (row.get('erp_tag') or ''):
            note = (note + '；' if note else '') + (
                'ERP标签「弃置」：本品曾投过并弃置，投前先查弃置原因（预算/断货/ACOS/季节性）')
    return (m, l, p, h, a, note)


def main():
    files = configure()
    print('INPUT erp=%d h10=%d kw=%d st=%d bench14=%d' % (
        len(files['erp']), len(files['h10']), len(files['kw']), len(files['st']),
        len(files['bench14'])))
    rows = build_rows()
    print('并集 %d 词' % len(rows))
    for name, key in (('来源:', 'source'), ('相关度:', 'relevance'), ('主题 TOP:', 'theme'),
                      ('竞争:', 'competition'), ('优先级:', 'p'), ('层级:', 'l'), ('历史表现:', 'h')):
        c = collections.Counter(r[key] for r in rows)
        print(name, dict(c.most_common(8)))
    out = [r for r in rows if r['p'] == '剔除']
    print('=== 剔除清单 %d ===' % len(out))
    for r in out[:40]:
        print('  %-40s sv=%-7.0f rel=%s %s' % (r['keyword'], r['sv'], r['relevance'], r['rel_reason']))
    p0 = sorted([r for r in rows if r['p'] == 'P0'], key=lambda r: -r['sv'])
    print('=== P0 清单 %d ===' % len(p0))
    for r in p0[:60]:
        print('  %-42s sv=%-7.0f comp=%-4s %-4s %-6s bid=%-5s %s' % (
            r['keyword'], r['sv'], r['competition'], r['m'], r['l'], r['sug_bid'], r['a']))
    return rows


if __name__ == '__main__':
    main()
