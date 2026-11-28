# -*- coding: utf-8 -*-
"""生成初始词库 Excel（651 指令 23 通用版）

用法（示例）：
  python build_keyword_library.py --code {Code} --name "skull 裤链" \
      --src-dir "E:/.../初始采集-对标词库" --out-dir "E:/.../09_广告日志/01 词库管理" \
      --profile profiles/{Code}.json --log-dir "E:/.../09_广告日志" \
      --price 18.99 --target-acos 30 --breakeven-acos 51 --perf-window "2026-10-19~11-01"

工作表（2026-11-02 起单表制）：
  1. 初始词库       全量词 × 42 列 —— 唯一数据表，市场/对标/自己/归属全在这张表
  2. 对标ASIN表现   （可选，需 --lx-target-json）
  3. 统计看板       主题/来源/优先级/竞争度交叉
  4. 字段说明       逐列口径

已废弃（禁止再加回）：对标出单词 / P0-立即投放 / P1-优先测试 / 剔除-否词库。
理由：这些页只是主表的筛选视图，另立页会出现两套口径；筛选、着色、归属全部在主表完成。

数据源分三类（口径硬边界）：
  ②市场 = ERP 排名范围 + H10 Cerebro（全站口径）
  ③对标 = **对标产品**的 14 天搜索词报告（文件名前缀是别的产品代码的搜索词 CSV，
          如 {Code} 目录下放 {Code}_近14天出单搜索词_*.csv）；含文本词与 ASIN 两类，
          用「类型」列区分，表现统一写 ③对标14天
  ④自己 = 本产品自己的 14 天广告报表（前缀是本产品代码或无前缀的搜索词/关键词报告）
"""
import argparse
import collections
import datetime
import glob
import io
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import openpyxl
from openpyxl.comments import Comment
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.datavalidation import DataValidation

import kwlib as L
from kwlib_translate import translate

CFG = {
    'code': '', 'name': '', 'product': '', 'asin': '',
    'price': 0.0, 'target_acos': 30.0, 'breakeven_acos': 51.0,
    'cvr': 0.10, 'perf_window': '', 'src_note': '', 'gen_date': '',
    'sort': 'sv', 'sort_note': '',
    'version': '',
    'out': '', 'alt': '', 'tmp': '',
}

# ---------- 配色 ----------
C_HEAD = '1F3864'      # 深蓝表头（市场列：全站口径，与任何单个 ASIN 无关）
C_HEAD2 = '2F5597'     # 次级表头
C_OWN = '375623'       # 深绿表头（自己列：本产品 ERP 排名 / 广告报表实测）
C_GEN = '595959'       # 深灰表头（①词：关键词/中文/词长）
C_CMP = '843C0C'       # 深棕表头（③对标：自然/广告排名 + 对标侧14天表现）
C_OWNER = '7030A0'     # 深紫表头（⑤归属：精准归属序号/广告说明/词打标签）
C_DEC = '44546A'       # 深蓝灰表头（⑥决策：优先级/相关度，2026-11-02 用户同意追加）
C_P0 = 'FCE4E4'        # P0 浅红
C_P1 = 'FFF2CC'        # P1 浅黄
C_P2 = 'E2EFDA'        # P2 浅绿
C_OUT = 'EDEDED'       # 剔除 浅灰
C_A = 'DDEBF7'         # A精准 浅蓝
C_B = 'FBE5D6'         # B词组 浅橙
C_WHITE = 'FFFFFF'

FN = 'Microsoft YaHei'

# ---------- 列定义（2026-11-02 用户定：最小化入场，只进 5 大模块，后续按建议追加）----------
# (列名, 宽度, 格式, 模块)  模块决定表头颜色，颜色即口径，禁止跨模块混读：
#   word = ①词      bench = ②市场（全站口径）
#   cmp  = ③对标    own   = ④自己（本产品实测）
#   owner= ⑤归属    dec   = ⑥决策（2026-11-02 用户同意追加：优先级/相关度）
COLUMNS = [
    # ① 词
    ('关键词', 44, 'text', 'word'),
    # 2026-11-02 用户定：对标搜索词报告里既有文本词也有 ASIN（商品投放命中），
    # 类型列紧跟关键词，值只有「关键词 / 产品」，表现数据统一落到 ③对标14天。
    ('类型', 8, 'text', 'word'),
    # 2026-11-02 用户定（V003 全量清洗）：美国站非英语站内搜索词（西语为主）量不小但转化口径不同，
    # 需要能单独筛出来分组投放，故独立成列，不塞进「词打标签」（那是人写列，脚本不得覆盖）。
    ('语言', 7, 'text', 'word'),
    ('中文释义', 26, 'text', 'word'),
    ('词长', 6, 'int', 'word'),
    # ⑥ 决策（词级判定，紧跟词本身，挑词时一眼判定「值不值得投」）
    ('优先级', 8, 'text', 'dec'),
    ('相关度', 8, 'text', 'dec'),
    # 2026-11-02 用户定（策略性排除）：剔除/降级的**判定依据**必须落盘。
    # 原先判定理由（女款/品牌词/非靴邻接品类…）只在控制台打印、不进表，
    # 导致「品牌词与非靴词暂时排除、放量后再启用」无法从表里筛回来。
    ('判定依据', 38, 'text', 'dec'),
    # ② 市场（全站口径）
    ('月搜索量', 12, 'int', 'bench'),
    # 2026-11-02 用户定：删「对标出单词」独立页，把「这个词市场端到底出不出单」直接搬进主表，
    # 紧跟搜索量，判断"有量有单 / 有量无单"不用翻页。
    ('市场月出单', 12, 'int', 'bench'),
    ('市场需求档', 11, 'text', 'bench'),
    ('ABA搜索排名', 13, 'int', 'bench'),
    ('搜索趋势%', 11, 'pct1', 'bench'),
    ('建议竞价$', 11, 'money', 'bench'),
    ('最低$', 10, 'money', 'bench'),
    ('最高$', 10, 'money', 'bench'),
    ('来源', 16, 'text', 'bench'),
    ('CPR', 8, 'int', 'bench'),
    ('CerebroIQ', 10, 'int', 'bench'),
    # ④ 自己 · 本品 ERP 实证（2026-11-02 接入本品 ERP「排名范围」导出后独立成段）
    # 表头深绿 = 自己口径。V002 曾把**对标品**排名写进「自然排名/广告排名」两列（③对标配色），
    # 列名与实际口径不一致，被误读成本品排名；故本品排名与对标排名从此严格分列。
    ('本品自然排名', 13, 'int', 'own'),
    ('本品广告排名', 13, 'int', 'own'),
    # ERP 对本品的词标签（1精准 / 2相关 / 3弃置 + 排名段 1-50）：第三方精准度标注，
    # 是规则判定的独立交叉验证源，冲突时触发「规则待复核」保护（不直接剔除）。
    ('ERP词标签', 18, 'text', 'own'),
    # ③ 对标
    ('对标自然排名', 13, 'int', 'cmp'),
    ('对标广告排名', 13, 'int', 'cmp'),
    ('对标14天曝光', 13, 'int', 'cmp'),
    ('对标14天点击', 13, 'int', 'cmp'),
    ('对标14天出单', 13, 'int', 'cmp'),
    ('对标14天CTR%', 13, 'pct2', 'cmp'),
    ('对标14天CVR%', 13, 'pct2', 'cmp'),
    ('对标14天销售$', 13, 'money', 'cmp'),
    ('对标14天ACOS%', 14, 'pct1', 'cmp'),
    # ④ 自己（本产品广告报表实测）
    ('自己14天曝光', 13, 'int', 'own'),
    ('自己14天点击', 13, 'int', 'own'),
    ('自己14天出单', 13, 'int', 'own'),
    ('自己14天CTR%', 13, 'pct2', 'own'),
    ('自己14天CVR%', 13, 'pct2', 'own'),
    ('自己14天ACOS%', 14, 'pct1', 'own'),
    ('自己14天销售额$', 14, 'money', 'own'),
    # ④ 自己 · 投放台账（指令 25 建投后回写，是「词已投到哪」的唯一台账）
    ('投放状态', 11, 'text', 'own'),
    ('投放活动', 34, 'text', 'own'),
    ('投放广告组', 26, 'text', 'own'),
    ('投放Bid$', 10, 'money', 'own'),
    ('投放匹配', 10, 'text', 'own'),
    ('建投日期', 12, 'text', 'own'),
    # ⑤ 归属
    ('精准归属序号', 14, 'text', 'owner'),
    ('广告说明', 34, 'text', 'owner'),
    ('词打标签', 26, 'text', 'owner'),
]

# 模块 → 表头配色
MOD_COLOR = {'word': C_GEN, 'bench': C_HEAD, 'cmp': C_CMP,
             'own': C_OWN, 'owner': C_OWNER, 'dec': C_DEC}

# 模块 → 中文名（归属说明 / 字段说明复用）
MOD_NAME = {'word': '①词', 'bench': '②市场', 'cmp': '③对标',
            'own': '④自己', 'owner': '⑤归属', 'dec': '⑥决策'}


def col_letter(name):
    """按列名取 Excel 列字母（避免硬编码 Z/AA 之类，改列后自动跟随）"""
    for j, c in enumerate(COLUMNS, 1):
        if c[0] == name:
            return get_column_letter(j)
    return None

HEADERS = [c[0] for c in COLUMNS]

P_ORDER = {'P0': 0, 'P1': 1, 'P2': 2, 'P3': 3, '剔除': 4}


def thin_border():
    s = Side(style='thin', color='BFBFBF')
    return Border(left=s, right=s, top=s, bottom=s)


def write_sheet(wb, title, rows, tab_color=None, frozen='{Code}', with_validation=True,
                row_fill=None):
    ws = wb.create_sheet(title)
    if tab_color:
        ws.sheet_properties.tabColor = tab_color

    # 表头（市场列深蓝 / 自己列深绿 / 通用决策深灰，颜色即口径，避免两套出单混读）
    for j, (name, width, fmt, grp) in enumerate(COLUMNS, 1):
        c = ws.cell(row=1, column=j, value=name)
        c.font = Font(name=FN, size=10, bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor=MOD_COLOR.get(grp, C_GEN))
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        c.border = thin_border()
        ws.column_dimensions[get_column_letter(j)].width = width
    ws.row_dimensions[1].height = 34

    # 数据
    for i, r in enumerate(rows, start=2):
        vals = [
            # ① 词
            r['keyword'],
            r['kind'],
            r.get('lang') or 'en',
            r['cn'],
            r['wordn'],
            # ⑥ 决策
            r['p'],
            r['relevance'],
            r.get('n') or '',
            # ② 市场
            r['sv'] or None,
            r['units'] or None,
            r['bench_tier'],
            r['aba_rank'] or None,
            (r['sv_trend'] / 100) if r['sv_trend'] else None,
            r['sug_bid'] or None,          # 建议竞价 = 综合建议Bid（ERP/H10 可得值）
            None,                          # 最低$：源表未提供竞价区间，待补
            None,                          # 最高$：源表未提供竞价区间，待补
            r['source'],
            r['cpr'] or None,
            r['iq'] or None,
            # ④ 自己 · 本品 ERP 实证（本品「排名范围」导出：排名 + 词标签）
            r['rank_org'] or None,
            r['rank_ad'] or None,
            r.get('erp_tag') or '',
            # ③ 对标（对标产品 14 天搜索词报告：文本词与 ASIN 两类都写在这里）
            r['rank_org_bench'] or None,
            r['rank_ad_bench'] or None,
            r['bench_impr'] or None,
            r['bench_clicks'] or None,
            r['bench_orders'] or None,
            r['bench_ctr'],
            r['bench_cvr'],
            r['bench_sales'] or None,
            r['bench_acos'],
            # ④ 自己
            r['perf_impr'] or None,
            r['perf_clicks'] or None,
            r['perf_orders'] or None,
            r['perf_ctr'],
            r['perf_cvr'],
            (r['perf_spends'] / r['perf_sales']) if r['perf_sales'] else None,
            r['perf_sales'] or None,
            # ④ 自己 · 投放台账（重建时用 --inherit 从旧库继承，禁止清空）
            r.get('launch_state') or '未投',
            r.get('launch_campaign') or '',
            r.get('launch_adgroup') or '',
            r.get('launch_bid'),
            r.get('launch_match') or '',
            r.get('launch_date') or '',
            # ⑤ 归属
            r.get('launch_owner') or '',
            r.get('owner_note') or '',
            r.get('word_tag') or '',
        ]
        for j, (v, (_, _, fmt, _grp)) in enumerate(zip(vals, COLUMNS), 1):
            c = ws.cell(row=i, column=j, value=v)
            c.font = Font(name=FN, size=9)
            c.border = thin_border()
            if fmt == 'int':
                c.number_format = '#,##0'
                c.alignment = Alignment(horizontal='right', vertical='center')
            elif fmt == 'money':
                c.number_format = '0.00'
                c.alignment = Alignment(horizontal='right', vertical='center')
            elif fmt == 'pct1':
                c.number_format = '0.0%'
                c.alignment = Alignment(horizontal='right', vertical='center')
            elif fmt == 'pct2':
                c.number_format = '0.00%'
                c.alignment = Alignment(horizontal='right', vertical='center')
            else:
                c.alignment = Alignment(horizontal='left', vertical='center',
                                        wrap_text=(COLUMNS[j - 1][1] >= 26))
        ws.cell(row=i, column=1).font = Font(name=FN, size=9, bold=True)

    last = len(rows) + 1
    ws.auto_filter.ref = '{Code}:%s%d' % (get_column_letter(len(COLUMNS)), last)
    ws.freeze_panes = frozen
    if with_validation:
        add_validation(ws, last)
    add_conditional(ws, last, row_fill)
    return ws


def add_validation(ws, last):
    """关键列下拉校验。精简版主表无枚举列（优先级/匹配/层级等已不进主表），
    后续若按建议追加枚举列，在此补 spec 即可，列名用 col_letter() 取，不要硬编码字母。"""
    spec = [
        (col_letter('优先级'), '"P0,P1,P2,P3,剔除"'),
        (col_letter('相关度'), '"核心,高,中,低,ASIN,剔除"'),
        (col_letter('投放状态'), '"未投,已投,已建-无位置,已建-有位置,暂停"'),
    ]
    for col, formula in spec:
        if not col:          # 列被精简掉时静默跳过，不要抛错
            continue
        dv = DataValidation(type='list', formula1=formula, allow_blank=True,
                            showErrorMessage=True)
        dv.error = '取值不在允许范围'
        dv.errorTitle = '请从下拉列表中选择'
        ws.add_data_validation(dv)
        dv.add('%s2:%s%d' % (col, col, max(last, 2)))


def add_conditional(ws, last, row_fill=None):
    """精简版主表着色：
    - row_fill：分页底色（P0 浅红 / P1 浅黄 / 剔除 浅灰），替代已移除的「优先级」列整行规则
    - ACOS 超标标红（自己侧按保本线、对标侧按目标线）
    - 已填「精准归属序号」的行，该列标绿=已被某精准活动排他占用"""
    rng = '{Code}:%s%d' % (get_column_letter(len(COLUMNS)), last)
    if row_fill:
        ws.conditional_formatting.add(rng, FormulaRule(
            formula=['TRUE'], fill=PatternFill('solid', fgColor=row_fill),
            stopIfTrue=False))
    else:
        # 全量页：优先级整行着色（分页页已有整行底色，不叠加避免冲突）
        pc = col_letter('优先级')
        if pc:
            for val, bg in (('P0', C_P0), ('P1', C_P1), ('P2', C_P2), ('剔除', C_OUT)):
                ws.conditional_formatting.add(rng, FormulaRule(
                    formula=['$%s2="%s"' % (pc, val)],
                    fill=PatternFill('solid', fgColor=bg), stopIfTrue=False))

    # 自己侧 ACOS：超保本标红 / 目标内标绿
    own_acos = col_letter('自己14天ACOS%')
    if own_acos:
        cr = '%s2:%s%d' % (own_acos, own_acos, last)
        ws.conditional_formatting.add(cr, CellIsRule(
            operator='greaterThan', formula=[str(CFG.get('breakeven_acos', 51) / 100.0)],
            fill=PatternFill('solid', fgColor='FFC7CE'),
            font=Font(name=FN, size=9, bold=True, color='9C0006')))
        ws.conditional_formatting.add(cr, CellIsRule(
            operator='lessThanOrEqual', formula=[str(CFG.get('target_acos', 30) / 100.0)],
            fill=PatternFill('solid', fgColor='C6EFCE'),
            font=Font(name=FN, size=9, bold=True, color='006100')))

    # 归属列：已填写即视为被该精准活动排他占用（浅绿）
    ow = col_letter('精准归属序号')
    if ow:
        o_rng = '%s2:%s%d' % (ow, ow, last)
        ws.conditional_formatting.add(o_rng, FormulaRule(
            formula=['LEN($%s2)>0' % ow],
            fill=PatternFill('solid', fgColor='C6EFCE'),
            font=Font(name=FN, size=9, bold=True, color='006100'),
            stopIfTrue=True))

    # 类型列：产品（ASIN）标浅紫，一眼区分「词」和「ASIN 素材」
    kc = col_letter('类型')
    if kc:
        ws.conditional_formatting.add('%s2:%s%d' % (kc, kc, last), CellIsRule(
            operator='equal', formula=['"产品"'],
            fill=PatternFill('solid', fgColor='D9D2E9'),
            font=Font(name=FN, size=9, bold=True, color='3F3151')))

    # 对标侧 14 天出单 > 0：浅棕强调（说明对标在这个词/ASIN 上真出过单）
    bv = col_letter('对标14天出单')
    if bv:
        ws.conditional_formatting.add('%s2:%s%d' % (bv, bv, last), CellIsRule(
            operator='greaterThan', formula=['0'],
            fill=PatternFill('solid', fgColor='FBE5D6'),
            font=Font(name=FN, size=9, bold=True, color='833C0B')))



ASIN_COLS = [
    ('竞品ASIN', 18, 'text'), ('标题', 52, 'text'), ('价格$', 9, 'money'),
    ('星级', 7, 'text'), ('评论数', 9, 'int'),
    ('广告组', 26, 'text'), ('活动', 34, 'text'), ('Bid$', 9, 'money'), ('状态', 10, 'text'),
    ('曝光', 10, 'int'), ('点击', 9, 'int'), ('出单数', 9, 'int'),
    ('花费$', 10, 'money'), ('销售额$', 11, 'money'),
    ('CPC$', 9, 'money'), ('ACOS%', 9, 'pct1'), ('CTR%', 9, 'pct2'), ('CVR%', 9, 'pct2'),
]


def write_bench_asin_sheet(wb, targets, tab_color='7030A0'):
    """对标 ASIN 表现：一个竞品 ASIN 一行，曝光/点击/出单数/花费/销售额 + CPC/ACOS/CTR/CVR 现算。

    targets: {asin: {...}}，由 pull_lx.pull_targets 产出，字段缺失按 0 处理；
    分母为 0 的比率一律留空，绝不显示 0（0% 会被读成「投了但完全没转化」，与「没投」是两回事）。
    """
    ws = wb.create_sheet('对标ASIN表现')
    if tab_color:
        ws.sheet_properties.tabColor = tab_color
    for j, (name, width, fmt) in enumerate(ASIN_COLS, 1):
        c = ws.cell(row=1, column=j, value=name)
        c.font = Font(name=FN, size=10, bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor=C_OWN)
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        c.border = thin_border()
        ws.column_dimensions[get_column_letter(j)].width = width
    ws.row_dimensions[1].height = 30

    i = 2
    for asin, d in (targets or {}).items():
        if isinstance(d, dict):
            d = dict(d)
            d.setdefault('asin', asin)
        else:
            d = {'asin': asin}
        impr, clicks = L.num(d.get('impr')), L.num(d.get('clicks'))
        spends, sales = L.num(d.get('spends')), L.num(d.get('sales'))
        orders = L.num(d.get('orders'))
        pm = L.perf_derive(orders, clicks, impr, spends, sales)
        vals = [d.get('asin') or '', d.get('title') or '', L.num(d.get('price')) or None,
                d.get('stars') or '', L.num(d.get('reviews')) or None,
                d.get('adgroup') or '', d.get('campaign') or '', L.num(d.get('bid')) or None,
                d.get('state') or '', impr or None, clicks or None, orders or None,
                spends or None, sales or None,
                pm['cpc'], pm['acos'], pm['ctr'], pm['cvr']]
        for j, (v, (_, _, fmt)) in enumerate(zip(vals, ASIN_COLS), 1):
            c = ws.cell(row=i, column=j, value=v)
            c.font = Font(name=FN, size=9)
            c.border = thin_border()
            if fmt == 'int':
                c.number_format = '#,##0'
                c.alignment = Alignment(horizontal='right', vertical='center')
            elif fmt == 'money':
                c.number_format = '0.00'
                c.alignment = Alignment(horizontal='right', vertical='center')
            elif fmt == 'pct1':
                c.number_format = '0.0%'
                c.alignment = Alignment(horizontal='right', vertical='center')
            elif fmt == 'pct2':
                c.number_format = '0.00%'
                c.alignment = Alignment(horizontal='right', vertical='center')
            else:
                c.alignment = Alignment(horizontal='left', vertical='center', wrap_text=(j == 2))
        ws.cell(row=i, column=1).font = Font(name=FN, size=9, bold=True)
        i += 1

    ws.auto_filter.ref = '{Code}:%s%d' % (get_column_letter(len(ASIN_COLS)), max(i - 1, 1))
    ws.freeze_panes = '{Code}'
    ws['{Code}'].comment = Comment(
        '竞品 ASIN 维度的对标表现，数据来自领星「商品投放报告」（ad_campaign_targeting_report，E 层竞品投放）。'
        '**口径**：这是「我们把广告投在这个竞品 ASIN 页面上」的效果，不是竞品自己的广告数据；竞品的真实 '
        'CPC/ACOS/CTR/CVR 属 Amazon 未公开数据，任何工具都取不到。'
        'CPC=花费÷点击、ACOS=花费÷销售额、CTR=点击÷曝光、CVR=出单数÷点击，一律现算；分母为 0 时留空而非填 0。',
        '%s对标ASIN' % CFG['code'])
    return ws


# ---------------- 统计看板 ----------------
def block(title, start_row, data, header, note=None, ws=None):
    ws.cell(row=start_row, column=2, value=title).font = Font(name=FN, size=11, bold=True, color='C00000')
    r = start_row + 1
    if note:
        c = ws.cell(row=r, column=2, value=note)
        c.font = Font(name=FN, size=9, color='595959')
        c.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=7)
        ws.row_dimensions[r].height = 28
        r += 1
    for j, h in enumerate(header, 2):
        c = ws.cell(row=r, column=j, value=h)
        c.font = Font(name=FN, size=9, bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='595959')
        c.alignment = Alignment(horizontal='center', vertical='center')
        c.border = thin_border()
    r += 1
    for row in data:
        for j, v in enumerate(row, 2):
            c = ws.cell(row=r, column=j, value=v)
            c.font = Font(name=FN, size=9)
            c.border = thin_border()
            c.alignment = Alignment(horizontal='right' if isinstance(v, (int, float)) else 'left',
                                    vertical='center')
        r += 1
    return r + 1


def build_summary(wb, rows):
    ws = wb.create_sheet('统计看板')
    ws.sheet_properties.tabColor = '7F7F7F'
    ws.column_dimensions['A'].width = 2
    for col, w in zip('BCDEFGHI', (34, 12, 12, 12, 14, 14, 16, 16)):
        ws.column_dimensions[col].width = w
    tot = len(rows)
    # 一、数据来源概览
    dat = [
        ['数据来源文件', CFG['src_note'] or '未提供来源说明'],
        ['去重后总词数', '%d 词' % tot],
        ['主表默认排序', CFG.get('sort_note') or '月搜索量降序'],
        ['ERP+H10 双源覆盖', '%d 词' % sum(1 for r in rows if r['source'] == 'ERP+H10')],
        ['仅 ERP', '%d 词' % sum(1 for r in rows if r['source'] == '仅ERP')],
        ['仅本品 ERP（本品排名范围独有）', '%d 词' % sum(1 for r in rows if r['source'] == '仅本品ERP')],
        ['仅 H10', '%d 词' % sum(1 for r in rows if r['source'] == '仅H10')],
        ['仅对标 14 天搜索词（两源未收录）', '%d 词' % sum(1 for r in rows if r['source'] == '对标14天')],
        ['仅本产品 14 天出单词（两源未收录）', '%d 词' % sum(1 for r in rows if r['source'] == '14天出单词')],
        ['仅手动精准词清单（两源未收录）', '%d 词' % sum(1 for r in rows if r['source'] == '手动精准词')],
        ['类型：关键词 / 产品(ASIN)', '%d / %d 词' % (sum(1 for r in rows if r.get('kind') == '关键词'),
                                                 sum(1 for r in rows if r.get('kind') == '产品'))],
        ['搜索量合计（月）', '%s 次' % format(int(sum(r['sv'] for r in rows)), ',')],
        ['— 市场侧有出单词数（市场月出单 > 0）', '%d 词' % sum(1 for r in rows if r['units'] > 0)],
        ['— 市场侧出单合计（月）', '%s 单' % format(int(sum(r['units'] for r in rows)), ',')],
        ['— 对标侧有单词数（对标14天出单 > 0）', '%d 词' % sum(1 for r in rows if L.num(r.get('bench_orders')) > 0)],
        ['— 对标侧 14 天曝光 / 点击 / 出单 / 销售',
         '%s / %s / %s / $%s' % (format(int(sum(L.num(r.get('bench_impr')) for r in rows)), ','),
                                 format(int(sum(L.num(r.get('bench_clicks')) for r in rows)), ','),
                                 format(int(sum(L.num(r.get('bench_orders')) for r in rows)), ','),
                                 format(int(sum(L.num(r.get('bench_sales')) for r in rows)), ','))],
        ['— 自己侧有单词数（14 天订单 > 0）', '%d 词' % sum(1 for r in rows if r['perf_orders'] > 0)],
        ['— 自己侧 14 天曝光 / 点击 / 出单',
         '%s / %s / %s' % (format(int(sum(r['perf_impr'] for r in rows)), ','),
                           format(int(sum(r['perf_clicks'] for r in rows)), ','),
                           format(int(sum(r['perf_orders'] for r in rows)), ','))],
    ]
    tg = CFG.get('bench_targets') or {}
    if tg:
        dat.append(['— 对标 ASIN 数（E 层竞品投放）', '%d 个' % len(tg)])
        dat.append(['— 对标 ASIN 曝光 / 点击 / 出单',
                    '%s / %s / %s' % (format(int(sum(L.num(v.get('impr')) for v in tg.values())), ','),
                                      format(int(sum(L.num(v.get('clicks')) for v in tg.values())), ','),
                                      format(int(sum(L.num(v.get('orders')) for v in tg.values())), ','))])
        dat.append(['— 对标 ASIN 花费 / 销售额',
                    '$%s / $%s' % (format(sum(L.num(v.get('spends')) for v in tg.values()), ',.2f'),
                                   format(sum(L.num(v.get('sales')) for v in tg.values()), ',.2f'))])
    nxt = block('一、数据来源概览', 1, dat, ['项目', '值'], ws=ws,
                note='统计口径：关键词按小写归一化去重；ASIN 词单列。')

    # 二、优先级分布（按出单归属拆开）
    pdat = []
    for k in ['P0', 'P1', 'P2', 'P3', '剔除']:
        sub = [r for r in rows if r['p'] == k]
        pdat.append([k, len(sub), round(len(sub) / tot * 100, 1) if tot else 0,
                     int(sum(r['sv'] for r in sub)),
                     sum(1 for r in sub if r['order_owner'] in ('双有', '仅自己')),
                     sum(1 for r in sub if r['order_owner'] == '仅对标'),
                     sum(1 for r in sub if r['order_owner'] == '都无')])
    nxt = block('二、优先级分布（按出单归属拆开）', nxt, pdat,
                ['优先级', '词数', '占比%', '市场搜索量合计', '自己已出单', '仅对标有量', '两侧都无'],
                note='P0=立即投；P1=优先测试；P2=观察；P3=留存；剔除=不投。'
                     '「自己已出单」=%s 实证，「仅对标有量」=市场有量但未验证，「两侧都无」=纯需求推测。'
                     % (CFG['code'] or '本产品'),
                ws=ws)

    # 三、词主题分布
    tv = collections.Counter(r['theme'] for r in rows)
    tdat = []
    for k, c in tv.most_common(16):
        sub = [r for r in rows if r['theme'] == k]
        tdat.append([k, c, int(sum(r['sv'] for r in sub)),
                     sum(1 for r in sub if r['p'] in ('P0', 'P1'))])
    nxt = block('三、词主题分布', nxt, tdat, ['词主题', '词数', '月搜索量合计', 'P0+P1'], ws=ws)

    # 四、建议投放层级
    lv = collections.Counter(r['l'] for r in rows)
    nxt = block('四、建议投放层级', nxt, [[k, v] for k, v in lv.most_common()],
                ['建议层级', '词数'],
                note='A精准=精确匹配；B词组=词组匹配；C广泛=广泛匹配；E商品投放=ASIN素材；不投=否决或留存。',
                ws=ws)

    # 五、竞争强度分布
    cv = collections.Counter(r['competition'] for r in rows)
    nxt = block('五、竞争强度分布', nxt, [[k, v] for k, v in cv.most_common()],
                ['竞争强度', '词数'],
                note='以 H10「广告推广 ASIN 数」分档：<100 低 / 100-250 中 / 250-350 高 / ≥350 极高。'
                     '仅 ERP 来源的词无此字段，标「数据缺失」。',
                ws=ws)

    # 六、自己侧 14 天表现
    hv = collections.Counter(r['h'] for r in rows)
    hdat = []
    for k in ['高效', '达标', '超目标未亏', '亏损', '有单无额', '无出单']:
        sub = [r for r in rows if r['h'] == k]
        if not sub:
            continue
        sp = sum(r['perf_spends'] for r in sub)
        sa = sum(r['perf_sales'] for r in sub)
        hdat.append([k, len(sub), int(sum(r['perf_orders'] for r in sub)),
                     round(sp, 2), round(sa, 2),
                     round(sp / sa * 100, 1) if sa else None])
    nxt = block('六、自己侧 14 天表现（%s 广告实际订单）' % (CFG['code'] or '本产品'), nxt, hdat,
                ['表现档', '词数', '14天订单', '14天花费$', '14天销售额$', '14天ACOS%'],
                note='窗口 %s。关键词层与搜索词层按词取订单较多的一侧。'
                     '此表全部是本产品自己投出来的单，不含市场侧数据。'
                     '**注意：只保证「同一个词」不双计；关键词层的订单/花费本身就包含它匹配到的搜索词，'
                     '所以跨层不同词的合计会高于真实值（{Code} 首建实测：本表 $427 vs 领星 $340，约 +25%%）。'
                     '故本表合计不可与领星对账，对账口径一律以指令 25 搜索词报告为准。**'
                     % (CFG['perf_window'] or '未提供'),
                ws=ws)

    # 七、出单归属矩阵
    own_map = {'双有': '市场有量 + 自己已出单，核心词，优先保量',
               '仅自己': '市场侧无数据但自己已打出单，实证最强，别漏',
               '仅对标': '市场有量、自己未验证，属测试池',
               '都无': '两侧都无出单证据，纯需求推测'}
    odat = []
    for k in ['双有', '仅自己', '仅对标', '都无']:
        sub = [r for r in rows if r['order_owner'] == k]
        odat.append([k, len(sub), round(len(sub) / tot * 100, 1) if tot else 0,
                     int(sum(r['units'] for r in sub)),
                     int(sum(r['perf_orders'] for r in sub)),
                     own_map[k]])
    nxt = block('七、出单归属矩阵（市场侧 vs 自己侧）', nxt, odat,
                ['出单归属', '词数', '占比%', '市场月出单合计', '自己14天订单合计', '含义'],
                note='两列口径完全不同：市场月出单=H10 该词 30 天全市场销量估算；自己14天订单=本产品广告实际成交。'
                     '主体不同、单位不同、窗口不同，只能并列看，禁止相加，也不要用一个换算成另一个。'
                     '想看「哪些词市场端真在出单、出多少」，直接看主表的「市场月出单 / 市场需求档」两列，按列筛选即可。',
                ws=ws)

    # 八、主题 × 自己侧表现交叉
    cross = []
    for k, _ in tv.most_common(12):
        sub = [r for r in rows if r['theme'] == k]
        p0 = sum(1 for r in sub if r['p'] == 'P0')
        p1 = sum(1 for r in sub if r['p'] == 'P1')
        od = int(sum(r['perf_orders'] for r in sub))
        sp = sum(r['perf_spends'] for r in sub)
        sa = sum(r['perf_sales'] for r in sub)
        cross.append([k, len(sub), p0, p1, od, round(sp, 2), round(sa, 2),
                      round(sp / sa * 100, 1) if sa else None])
    block('八、主题 × 自己侧表现交叉', nxt, cross,
          ['词主题', '词数', 'P0', 'P1', '14天订单', '14天花费$', '14天销售额$', '14天ACOS%'],
          note='用于判断哪条风格线已被市场验证、哪条只有搜索量没有成交。此处订单/花费/ACOS 全部为自己侧口径。',
          ws=ws)

    ws.freeze_panes = '{Code}'
    return ws


# ---------------- 字段说明 ----------------
def build_readme(wb, rows=None):
    rows = rows or []
    asin_n = sum(1 for r in rows if r['relevance'] == 'ASIN')
    theme_chain = '→'.join(n for n, _ in L.THEME_RULES)
    ws = wb.create_sheet('字段说明')
    ws.sheet_properties.tabColor = 'A6A6A6'
    ws.column_dimensions['A'].width = 4
    ws.column_dimensions['B'].width = 20
    ws.column_dimensions['C'].width = 14
    ws.column_dimensions['D'].width = 76

    # 字段说明：口径归属直接取 MOD_NAME，颜色即口径，避免说明与表头两张皮
    docs = [
        ('关键词', '①词', '三源按小写归一化去重（去 U+FFFC 乱码符、弯引号转直引号、压缩空格）后的唯一主键'),
        ('类型', '①词', '关键词=文本搜索词；产品=ASIN 形态（B0 开头 10 位，买家直接搜型号命中）。'
                        '对标搜索词报告里的 ASIN 单独立行，表现同样写进 ③对标14天，'
                        '其「相关度」判为 ASIN、「建议层级」判为 E商品投放'),
        ('语言', '①词', '搜索词语言：en=英语（正常投放）/ es=西语等非英语站内搜索词'
                        '（美国站确有量，但转化口径与英语词不可混算，最高只判 P2，单独成组试投）'),
        ('中文释义', '①词', 'ERP 导出带的中文优先；无中文的按词根直译，仅辅助理解，不作为文案依据'),
        ('词长', '①词', '关键词分词数量，用于判断匹配方式与长尾程度'),
        ('优先级', '⑥决策', '四维判定：需求大小 × 相关度 × 竞争度 × 出单归属。'
                        'P0 立即投 / P1 优先测试 / P2 观察 / P3 留存 / 剔除 不投；全量页整行着色（红P0/黄P1/绿P2/灰剔除）'),
        ('相关度', '⑥决策', '核心=强风格信号+形态词；高=风格强信号；中=单一形态泛词；低=单词超泛；剔除=非本品类；'
                        'ASIN=买家直接搜型号（应作 E 层商品投放，不要建成关键词）'),
        ('判定依据', '⑥决策', '该行优先级是怎么判出来的（剔除原因 / 降级原因 / 实证冲突留痕）。'
                            '**策略性排除**（品牌词、非靴邻接品类）会写「属主动策略暂缓，放量时优先复活」并附自身出单数据，'
                            '**放量时按此列筛选即可批量复活**；本列每次重建自动重算，不是人写列'),
        ('月搜索量', '②市场', '该词全站月搜索量（ERP「月搜索量」与 H10「搜索量」同源，取任一）'),
        ('市场月出单', '②市场', 'H10 Cerebro「关键词销量」= 该词 30 天全市场成交估算（含对标品、竞品在该词下的成交）。'
                             '**不是本产品的订单，也不是某一个对标 ASIN 的订单**；与「自己14天出单」不可相加、不可换算'),
        ('市场需求档', '②市场', '按市场月出单分档：大 ≥50 / 中 20-49 / 小 5-19 / 微量 1-4 / 无 0。'
                            '一眼判断「这个词市场端到底有没有人买」，不用再翻独立页'),
        ('ABA搜索排名', '②市场', 'ABA 搜索频率排名，只从采集文件自带的 ABA 列读取；领星 MCP 无此接口，'
                            '禁止用自然排名或广告曝光排名推算冒充'),
        ('搜索趋势%', '②市场', 'H10 给出的月环比变化，正为上升'),
        ('建议竞价$', '②市场', 'ERP 建议竞价与 H10 建议出价按相关度加权后的综合建议 Bid，上限受保本 CPC ×1.6 约束'),
        ('最低$', '②市场', '建议竞价区间下限：源表未提供区间时留空，**不补 0**'),
        ('最高$', '②市场', '建议竞价区间上限：源表未提供区间时留空，**不补 0**'),
        ('来源', '②市场', 'ERP+H10 双源覆盖最可信；仅ERP / 仅H10 单源；仅本品ERP=只在本品 ERP 排名范围里出现；'
                         '对标14天=仅对标产品报表里有、两源未收录；14天出单词=本产品自己广告出过单；'
                         '手动精准词=本产品手动精准词清单（kwid/keyword 英文表头）里有、两源未收录'),
        ('CPR', '②市场', '该词 8 天冲到首页所需订单量（冲榜门槛，不是实际出单），与预算规划相关'),
        ('CerebroIQ', '②市场', 'H10 词级综合评分（竞争/机会），越高越值得打'),
        ('本品自然排名', '④自己', '**本产品**在该词下的自然搜索排名（本品 ERP「排名范围」导出），'
                                '0 / 空 = 未进导出范围（该导出只覆盖到第 N 页）；'
                                '本列与「对标自然排名」严格分列，任一侧不得回填另一侧'),
        ('本品广告排名', '④自己', '**本产品**在该词下的广告位排名（0 = 未获得广告位）；'
                                '有排名即有现成广告位，是加码或收缩的实证依据'),
        ('ERP词标签', '④自己', 'ERP 对**本品**的词标签：1精准 / 2相关 / 3弃置 + 排名段（1-50、1-50.）。'
                             '第三方精准度标注，与本地规则判定互为交叉验证；'
                             '标「精准/相关」但规则判剔除时，脚本按「规则待复核」降 P2 而非直接剔除'),
        ('对标自然排名', '③对标', '**对标产品**在该词下的自然搜索排名（对标 ERP 导出），0 表示未进前 N 页；'
                               '不是本产品排名'),
        ('对标广告排名', '③对标', '**对标产品**在该词下的广告位排名，0 表示未获得广告位；不是本产品排名'),
        ('对标14天曝光', '③对标', '对标产品广告在该词下近 14 天曝光；无源留空，不补 0'),
        ('对标14天点击', '③对标', '对标产品广告在该词下近 14 天点击'),
        ('对标14天出单', '③对标', '对标产品广告在该词下近 14 天出单数'),
        ('对标14天CTR%', '③对标', '对标侧点击÷曝光现算（不采信导出比率列）'),
        ('对标14天CVR%', '③对标', '对标侧订单÷点击现算（不采信导出比率列）'),
        ('对标14天销售$', '③对标', '对标产品广告在该词下近 14 天销售额'),
        ('对标14天ACOS%', '③对标', '对标侧花费÷销售额现算（不采信导出比率列）'),
        ('自己14天曝光', '④自己', '本产品该词近 14 天曝光量；源表缺列留空，不补 0'),
        ('自己14天点击', '④自己', '本产品该词近 14 天点击量；源表缺列留空，不补 0'),
        ('自己14天出单', '④自己', '本产品该词近 14 天实际出单数'),
        ('自己14天CTR%', '④自己', '点击÷曝光现算'),
        ('自己14天CVR%', '④自己', '订单÷点击现算'),
        ('自己14天ACOS%', '④自己', '花费÷销售额现算；≤目标绿、>保本红'),
        ('自己14天销售额$', '④自己', '本产品该词近 14 天广告销售额'),
        ('投放状态', '④自己·台账', '未投 / 已投 / 已建-无位置 / 已建-有位置 / 暂停（指令 25 建投后回写）'),
        ('投放活动', '④自己·台账', '该词实际建在哪个活动'),
        ('投放广告组', '④自己·台账', '该词实际建在哪个广告组'),
        ('投放Bid$', '④自己·台账', '建投时写入的关键词 Bid'),
        ('投放匹配', '④自己·台账', '建投时使用的匹配方式'),
        ('建投日期', '④自己·台账', '建投日期'),
        ('精准归属序号', '⑤归属', '**精准层排他锁**：填 A-01 之类归属号即视为被该精准活动占用，'
                              '挑词只从该列为空的行选。含义查同目录《%s_归属说明.xlsx》' % (CFG['code'] or '本产品')),
        ('广告说明', '⑤归属', '该词在广告里的用法说明（人填写，更新时不得清空）'),
        ('词打标签', '⑤归属', '自定义标签，用于分组与否词辅助（人填写，更新时不得清空）'),
    ]
    r = 1
    c = ws.cell(row=r, column=2, value='%s · 初始词库字段说明' % (CFG['name'] or CFG['code']))
    c.font = Font(name=FN, size=14, bold=True, color='FFFFFF')
    c.fill = PatternFill('solid', fgColor=C_HEAD)
    c.alignment = Alignment(horizontal='left', vertical='center')
    ws.merge_cells('B1:D1')
    ws.row_dimensions[1].height = 26
    r = 2
    c = ws.cell(row=r, column=2, value='数据源：%s ｜ 生成日期 %s' % (
        CFG['src_note'] or '未提供', CFG['gen_date']))
    c.font = Font(name=FN, size=9, color='595959')
    c.alignment = Alignment(horizontal='left', vertical='center')
    ws.merge_cells('B2:D2')
    r = 4
    for j, h in enumerate(['列名', '口径归属', '说明'], 2):
        c = ws.cell(row=r, column=j, value=h)
        c.font = Font(name=FN, size=10, bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='595959')
        c.alignment = Alignment(horizontal='center', vertical='center')
        c.border = thin_border()
    r += 1
    for name, src, desc in docs:
        for j, v in enumerate([name, src, desc], 2):
            c = ws.cell(row=r, column=j, value=v)
            c.font = Font(name=FN, size=9, bold=(j == 2))
            c.border = thin_border()
            c.alignment = Alignment(horizontal='left', vertical='center', wrap_text=(j == 4))
        ws.row_dimensions[r].height = 30
        r += 1

    r += 1
    ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=4)
    c = ws.cell(row=r, column=2, value='使用提示')
    c.font = Font(name=FN, size=11, bold=True, color='C00000')
    r += 1
    tips = [
        '1. 「优先级」列已按 需求大小 × 相关度 × 竞争度 × 出单归属 四维自动判定，条件格式整行着色，红=P0、黄=P1、灰=剔除。',
        '1a. **表头颜色即口径（六模块，禁止跨模块混读）**：深灰=①词｜深蓝灰=⑥决策（优先级/相关度）｜'
        '深蓝=②市场（全站口径，与任何单个 ASIN 无关）｜深棕=③对标（对标产品 14 天搜索词报告：文本词 + ASIN）｜'
        '深绿=④自己（本产品实测 + 投放台账）｜深紫=⑤归属（人填写，更新时不得清空）。',
        '1a-1. **「类型」列紧跟关键词**：关键词=文本搜索词；产品=ASIN（B0 开头 10 位，买家直接搜型号命中）。'
        '对标报告里的 ASIN 单独立行，其 14 天表现同样写在 ③对标14天，相关度判 ASIN、建议层级判 E商品投放，**不要建成关键词**。',
        '1b. **三套出单口径必须分开读**：`市场月出单`=H10 全市场 30 天成交估算；`对标14天出单`=对标产品广告实际出单；'
        '`自己14天出单`=本产品广告实际成交。三者不可相加、不可换算，「出单归属」列只做证据定位。',
        '1c. **单表制：所有信息只在「初始词库」一张表**（2026-11-02 用户定，对标出单词 / P0 / P1 / 剔除四个分页已删除）。'
        '市场端出不出单看「市场月出单 / 市场需求档」；优先级看「优先级」列（整行着色，红P0/黄P1/绿P2/灰剔除）；'
        '归属看「精准归属序号」列（填了即为该精准活动排他占用）；否词直接按「相关度=剔除」筛选后导出。'
        '**不要为了看图方便再去建分页**，分页一多必然出现两套口径。',
        '1d. 自己侧五项全部由原始计数现算（CPC=花费÷点击、CTR=点击÷曝光、CVR=订单÷点击、ACOS=花费÷销售额），'
        '不采信导出文件自带的比率列，避免口径混用后无法追溯。来源报表缺曝光/点击列时，这四项留空而不补 0。',
        '1e. **「对标ASIN表现」页的六项指标：口径是「我们把广告投在这个竞品 ASIN 页面上」的效果**，不是竞品自己的广告数据。'
        '竞品的真实 CPC/ACOS/CTR/CVR 属 Amazon 未公开数据，任何工具都取不到，禁止用关键词层或搜索词层的数字冒充，'
        '也不要把这页的 CVR 说成「竞品的转化率」。',
        '2. 「来源=14天出单词」的条目是两源都没收录、但实际出过单的词，价值最高，建议优先补进精准层。'
        '这类词通常落在「仅自己」——市场库看不见，但本产品已经赚到了。',
        '3. 「相关度=ASIN」的 %d 条不是关键词，是买家直接搜型号命中的，应作为商品投放（E 层）素材，不要建成关键词。' % asin_n,
        '4. 「竞争强度=数据缺失」的词只来自 ERP（ERP 无广告 ASIN 数），投放前建议先在 H10 补查一次。',
        '5. 「综合建议Bid」是参考值，实际上限受保本 CPC 约束：售价 $%s × 保本 ACoS %d%% × CVR %d%% ≈ 保本 CPC $%.2f，建议 Bid 不超过其 1.6 倍。' % (
            CFG['price'] or '—', int(CFG['breakeven_acos']), int(CFG['cvr'] * 100),
            (CFG['price'] * CFG['breakeven_acos'] / 100 * CFG['cvr']) if CFG['price'] else 0),
        '6. 本表只做词库，不含否定词决策；「剔除」页可直接作为否词候选，但仍需结合搜索词报告复核。',
        '7. 「仅对标」的词只能证明市场有需求，不能证明本产品能转化；建议先小预算测试再放量，不要因为市场月出单高就直接进 P0。',
        '8. **重建必须用 --inherit 指向旧库**：投放台账六列与「精准归属序号 / 广告说明 / 词打标签」属人写内容，'
        '脚本只按关键词精确匹配继承，不会重算；不带 --inherit 重建会把已建广告的投放记录清空。',
        '9. **采集目录里的他产品「搜索词」报告是对标源，不是污染**：文件名前缀是别的产品代码的'
        '`*出单搜索词*.csv` 会被识别成「对标14天」写进 ③对标；但同类 `*出单关键词*.csv` 仍是本产品口径数据，'
        '会按第一原则排除并打印告警（{Code} 目录自己的关键词报告不该放在 {Code} 名下）。',
        '10. **对标 14 天只做旁证，不能替代本产品实证**：对标出单最多把优先级抬到 P2（ASIN 到 P2），'
        '绝不因对标出单就直接进 P0——P0 必须有本产品自己的出单实证或核心大词体量。',
    ]
    for t in tips:
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=4)
        c = ws.cell(row=r, column=2, value=t)
        c.font = Font(name=FN, size=9)
        c.alignment = Alignment(horizontal='left', vertical='center', wrap_text=True)
        ws.row_dimensions[r].height = 30
        r += 1

    ws.sheet_view.showGridLines = False
    return ws


# ---------------- 主流程 ----------------
def parse_args(argv=None):
    ap = argparse.ArgumentParser(description='651 指令 23：从本产品已采集文件构建初始词库')
    ap.add_argument('--code', default='', help='产品代码，如 {Code}')
    ap.add_argument('--name', default='', help='产品简称，如 skull 裤链')
    ap.add_argument('--asin', default='', help='主推 ASIN（只作元数据）')
    ap.add_argument('--src-dir', default='', help='本产品采集源目录（ERP 导出 / H10 导出 / 出单词 CSV）')
    ap.add_argument('--out-dir', default='', help='输出目录：<Product Root>/09_广告日志/01 词库管理')
    ap.add_argument('--out', default='', help='完整输出路径；缺省 <out-dir>/<Code>_V###_初始词库_<suffix>_<YYYYMMDD_HHMMSS>.xlsx')
    ap.add_argument('--version', default='', help='强制版本号（V001 / 1 / 001 都可，自动补零）；缺省自动取 历史里最大 V 号 +1')
    ap.add_argument('--keep-old', action='store_true', help='不自动把旧版移入 历史文件/（默认自动归档）')
    ap.add_argument('--suffix', default='', help='文件名后缀名称（版本说明，如 归入手动精准词）；'
                                                 '缺省只带日期时间。2026-11-02 用户定：新库一律带日期+时间+后缀名，旧库移入 历史文件/')
    ap.add_argument('--tmp', default='', help='中间文件路径；缺省 <out-dir>/.build/_out.xlsx')
    ap.add_argument('--profile', default='', help='产品画像 JSON；缺省自动用 profiles/<Code>.json')
    ap.add_argument('--log-dir', action='append', default=[],
                    help='额外扫描出单关键词/搜索词 CSV 的目录（可多次，通常是产品 09_广告日志）')
    ap.add_argument('--erp', default='', help='显式指定 ERP 导出文件')
    ap.add_argument('--own-erp', default='',
                    help='显式指定【本品】ERP「排名范围」导出（写本品自然/广告排名 + ERP词标签）；'
                         '缺省按画像 own_asins / own_erp_ids 自动识别，其余 ERP 一律作对标')
    ap.add_argument('--own-asin', action='append', default=[],
                    help='本品 ASIN（可多次），用于识别本品 ERP 文件；缺省取画像 own_asins + --asin')
    ap.add_argument('--h10', default='', help='显式指定 H10 Cerebro 导出')
    ap.add_argument('--kw-csv', default='', help='显式指定出单关键词 CSV')
    ap.add_argument('--st-csv', default='', help='显式指定【本产品】出单搜索词 CSV（写 ④自己14天）')
    ap.add_argument('--bench14', default='',
                    help='显式指定【对标产品】14 天搜索词 CSV（写 ③对标14天）。'
                         '不传时自动识别：采集目录里文件名前缀是别的产品代码的搜索词报告，'
                         '即视为对标源（如 {Code} 目录下的 {Code}_近14天出单搜索词_*.csv）')
    ap.add_argument('--price', type=float, default=0.0, help='售价（用于保本 CPC 提示）')
    ap.add_argument('--target-acos', type=float, default=30.0, help='目标 ACOS %%（默认 30）')
    ap.add_argument('--breakeven-acos', type=float, default=51.0, help='保本 ACOS %%（默认 51）')
    ap.add_argument('--cvr', type=float, default=0.10, help='参考 CVR（默认 0.10）')
    ap.add_argument('--perf-window', default='', help='出单词表现窗口描述，如 2026-10-19~11-01')
    ap.add_argument('--sort', choices=['sv', 'sv-all', 'priority'], default='sv',
                    help='主表默认排序：sv=月搜索量降序、剔除词垫底（默认）；'
                         'sv-all=纯搜索量降序（连剔除一起排）；'
                         'priority=优先级优先（P0→P3→剔除，同档按搜索量）')
    ap.add_argument('--inherit', default='',
                    help='旧词库 xlsx 路径：重建时继承「用户标注类」保留列'
                         '（投放六列 + 精准归属序号/广告说明/词打标签），按关键词精确匹配，未命中留默认值')
    ap.add_argument('--reset-owner', action='store_true',
                    help='归属重来：继承时**跳过**精准归属序号/广告说明/词打标签 三列（投放台账仍继承）。'
                         '用户要求「之前的归属都不要了」时必须带此参数')
    ap.add_argument('--lx-target-json', default='',
                    help='领星商品投放（竞品 ASIN）表现 JSON，由 pull_lx.py targets 产出；给了才建「对标ASIN表现」页')
    ap.add_argument('--dry-run', action='store_true', help='只统计不写文件')
    return ap.parse_args(argv)


# 归属建议模板：(归属序号, 建议主要作用, 为什么这样分)
# 只作「推荐」落盘，真正的作用由用户拍板后改写本文件对应行。
# 2026-11-02 用户定：`A-0N` = 第 N 个精准活动（一个意图簇），不再是功能分类或批次号。
# 归属说明页改为「精准活动清单」，由主表投放台账聚合生成，不再内置死建议。
# 兼容两种写法：
#   新 → {Code}.x.A-01-wallet chain-All-(1/1)-1.12U      （100% 省略百分比、策略字母必填）
#   旧 → {Code}.x.A-01-All-100%(593/593)-0.2            （带百分比、无策略字母、无自定义名称）
#   旧 → {Code}.s.A-07-长尾词-(5/5)-2.09O                （无位置段，旧「偶数序号不拆位置」写法）
# prefix 允许含点（CampaignPrefix 常带尾点，如 `{Code}.x.`），故用 .+? 而非 [^.]+。
CAMP_RE = re.compile(
    r'^(?P<prefix>.+?)\.(?P<layer>[A-E])-(?P<seq>\d{2})-(?:(?P<name>.+?)-)?'
    r'(?:(?P<pos>Top|Os|Pg|All)-)?(?:(?P<pct>\d+)%)?\((?P<used>\d+)/(?P<total>\d+)\)-'
    r'(?P<bid>[\d.]+)(?P<strat>[UOG])?$')


def parse_camp(name):
    """解析活动名 → dict(layer, seq, name, pos, pct, used, total, bid, strat)；不匹配返回 None。

    兼容新规范与三种历史写法；位置段缺省时若「自定义名称」恰好是 Top/Os/Pg/All，
    视为该段就是位置（旧名 `A-01-All-100%(593/593)-0.2` 不能把 All 当自定义名称）。
    """
    m = CAMP_RE.match(name or '')
    if not m:
        return None
    d = m.groupdict()
    if not d.get('pos') and d.get('name') in ('Top', 'Os', 'Pg', 'All'):
        d['pos'], d['name'] = d['name'], None
    return d


def write_owner_workbook(rows):
    """第二个工作簿：精准活动清单（一行一个 A-0N 活动）。

    2026-11-02 用户定：A-0N = 第 N 个精准活动（一个意图簇），序号全局递增不复用；
    批次 = 连续序号区间，仅在此表记录。数据一律从主表投放台账聚合，不内置死建议。
    """
    d = os.path.dirname(CFG['out'])
    if not d:
        d = '.'
    path = os.path.join(d, '%s_归属说明.xlsx' % CFG['code'])
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = '归属说明'

    title = ws.cell(row=1, column=1, value='%s · 精准活动清单（A-0N = 第 N 个精准活动 / 一个意图簇）' % CFG['code'])
    title.font = Font(name=FN, size=13, bold=True, color='FFFFFF')
    title.fill = PatternFill('solid', fgColor=C_OWNER)
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=7)
    ws.row_dimensions[1].height = 26

    total = len(rows)
    cnt = collections.Counter((r.get('launch_owner') or '').strip() for r in rows)
    unassigned = cnt.get('', 0)

    ws.cell(row=2, column=1, value='生成日期：%s ｜ 总词数 %d ｜ 已归属 %d ｜ 未归属 %d ｜ A-0N = 第 N 个精准活动，序号全局递增、不复用' % (
        CFG.get('gen_date', ''), total, total - unassigned, unassigned)).font = \
        Font(name=FN, size=9, color='595959')
    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=7)

    heads = ['活动序号', '自定义名称', '投入内容（主题）', '词数', '搜索量合计', '日预算', '状态']
    for j, h in enumerate(heads, 1):
        c = ws.cell(row=3, column=j, value=h)
        c.font = Font(name=FN, size=10, bold=True, color='FFFFFF')
        c.fill = PatternFill('solid', fgColor='595959')
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        c.border = thin_border()
        ws.column_dimensions[get_column_letter(j)].width = [12, 24, 40, 7, 12, 9, 14][j - 1]
    ws.row_dimensions[3].height = 24

    # 按投放活动聚合
    camp = {}
    for r in rows:
        name = (r.get('launch_campaign') or '').strip()
        if not name:
            continue
        d0 = camp.setdefault(name, {'n': 0, 'sv': 0.0, 'kw': []})
        d0['n'] += 1
        try:
            d0['sv'] += float(r.get('sv') or 0)
        except Exception:
            pass
        if len(d0['kw']) < 6:
            d0['kw'].append(r.get('keyword', ''))

    out = []
    parsed = {n: parse_camp(n) for n in camp}
    # 2026-11-03 {Code} 首建：① 托管活动（YMY- 前缀）必须单列只读，不得混进「精准活动清单」；
    # ② B/C/D 层的层号（B-01/C-01/D-01）与精准活动序号 A-0N 同形，状态里必须写明层名，
    #    否则用户会把 C-01 当精准归属序号读；③ 有 campaign_meta（活动名→日预算/状态）就填日预算列。
    LAYER_CN = {'A': '精准层', 'B': '词组层', 'C': '广泛层', 'D': '自动层', 'E': '商品投放'}
    meta = CFG.get('campaign_meta') or {}

    def _sk(x):
        d0 = parsed.get(x)
        if d0:
            return (d0['layer'], int(d0['seq']))
        return ('ZZ', 999) if x.startswith('YMY-') else ('Z', 999)

    for name in sorted(camp, key=_sk):
        v = camp[name]
        d0 = parsed.get(name)
        m0 = meta.get(name) or {}
        budget = m0.get('budget') or ''
        state_sfx = ''
        if m0.get('state'):
            state_sfx = ' / %s' % m0['state']
        if name.startswith('YMY-'):
            seq = '托管'
            nm = name if len(name) <= 46 else name[:44] + '…'
            state = '只读 · 优麦云托管（651 永不写入）' + state_sfx
        elif d0:
            seq = '%s-%s' % (d0['layer'], d0['seq'])
            nm = d0['name'] or '（无自定义名称）'
            tail = d0['bid'] + (d0['strat'] or '')
            state = '已建（%s %s / %s / %s/%s%s）' % (
                LAYER_CN.get(d0['layer'], ''), d0['pos'] or '无位置', tail,
                d0['used'], d0['total'], state_sfx)
        else:
            # 2026-11-03 {Code} 首建暴露：历史命名的活动（{Code}.rw.B-01-PH-0.88 等）走不到 parse_camp，
            # 原实现统一写「（活动名不符合命名规范）」，11 个活动全同一行文字、用户无法区分是哪个。
            # 改为直接显示**真实活动名**，序号能捞到 A-0N 就照写、捞不到写「—」，状态标「历史命名」。
            mm = re.search(r'([A-E])-(\d{2})', name)
            seq = '%s-%s' % (mm.group(1), mm.group(2)) if mm else '—'
            nm = name if len(name) <= 46 else name[:44] + '…'
            layer_cn = LAYER_CN.get(mm.group(1), '') if mm else ''
            state = '已建（历史命名，待重构%s%s）' % (
                (' / ' + layer_cn + '·不占锁') if layer_cn and (not mm or mm.group(1) != 'A') else '',
                state_sfx)
        out.append([seq, nm, ' / '.join(v['kw']) + (' …' if v['n'] > 6 else ''),
                    v['n'], round(v['sv']), budget, state])

    if not out:
        out.append(['—', '—', '尚无已建活动：先跑指令 23 的「第 1 批精准词」推荐 → 建活动 → 回填主表投放台账，本表自动生成',
                    0, 0, '', '待建'])

    for i, r in enumerate(out, start=4):
        for j, v in enumerate(r, 1):
            c = ws.cell(row=i, column=j, value=v)
            c.font = Font(name=FN, size=9, bold=(j == 1))
            c.border = thin_border()
            c.alignment = Alignment(horizontal='left', vertical='center',
                                    wrap_text=(j in (2, 3, 7)))
        if r[6] == '待建':
            for j in range(1, 8):
                ws.cell(row=i, column=j).fill = PatternFill('solid', fgColor='FFF2CC')
    ws.freeze_panes = 'A4'
    wb.properties.title = '%s 精准活动清单' % CFG['code']
    try:
        wb.save(path)
        print('OWNER = %s（%d 个活动）' % (path, len(out)))
    except PermissionError:
        alt = os.path.join(d, '%s_归属说明_%s.xlsx' % (
            CFG['code'], datetime.datetime.now().strftime('%Y%m%d_%H%M%S')))
        wb.save(alt)
        print('!! 归属说明原文件被占用，已另存：%s' % alt)
    return path


def main(argv=None):
    args = parse_args(argv)

    # 1) 产品画像：显式路径 > profiles/<Code>.json > 通用兜底
    profile = args.profile
    if not profile:
        cand = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                            'profiles', '%s.json' % args.code)
        if os.path.exists(cand):
            profile = cand
    if profile and os.path.exists(profile):
        L.apply_profile(profile)
        print('PROFILE = %s' % profile)
    else:
        print('PROFILE = (通用兜底规则，无产品特化)')
    L.TARGET_ACOS = float(args.target_acos)
    L.BREAKEVEN_ACOS = float(args.breakeven_acos)
    L.PRICE = float(args.price)
    L.CVR = float(args.cvr)

    # 2) 识别输入
    own_asins = list(args.own_asin)
    if args.asin:
        own_asins.append(args.asin)
    files = L.configure(src_dir=args.src_dir, log_dirs=args.log_dir,
                        erp=args.erp, h10=args.h10, kw_csv=args.kw_csv, st_csv=args.st_csv,
                        bench14=args.bench14, own_code=args.code,
                        own_asins=own_asins, own_erp=args.own_erp)
    print('INPUT erp=%d own_erp=%d h10=%d kw=%d st=%d bench14=%d' % (
        len(files['erp']), len(files['own_erp']), len(files['h10']), len(files['kw']),
        len(files['st']), len(files['bench14'])))
    print('本品识别依据 own_asins=%s own_erp_ids=%s' % (L.OWN_ASINS, L.OWN_ERP_IDS))
    for k in ('erp', 'own_erp', 'h10', 'kw', 'st', 'bench14'):
        for p in files[k]:
            print('   %-7s %s' % (k, p if p else '(未找到)'))

    # 3) 领星竞品 ASIN 表现（可选）
    bench_targets = {}
    if args.lx_target_json and os.path.exists(args.lx_target_json):
        try:
            with io.open(args.lx_target_json, encoding='utf-8') as fp:
                bench_targets = json.load(fp).get('targets') or {}
            print('LX-TARGET = %s（%d 个竞品 ASIN）' % (args.lx_target_json, len(bench_targets)))
        except Exception as e:
            print('!! 读取 --lx-target-json 失败：%s' % e)

    # 4) 建行 + 排序（2026-11-02 用户定：主表默认按「月搜索量」降序，优先级降为次级键）
    rows = L.build_rows()
    if args.sort == 'priority':
        rows.sort(key=lambda r: (P_ORDER.get(r['p'], 9), -r['sv'], r['keyword']))
        CFG['sort'], CFG['sort_note'] = 'priority', '优先级优先（P0→P3→剔除，同档按搜索量降序）'
    elif args.sort == 'sv-all':
        rows.sort(key=lambda r: (-r['sv'], P_ORDER.get(r['p'], 9), r['keyword']))
        CFG['sort'], CFG['sort_note'] = 'sv-all', '纯月搜索量降序（剔除词也在其中）'
    else:
        # 默认：剔除词垫底，其余按月搜索量降序 —— 否则大搜索量的噪音词（bag charms 107788 之类）会占满表头
        rows.sort(key=lambda r: (r['p'] == '剔除', -r['sv'], P_ORDER.get(r['p'], 9), r['keyword']))
        CFG['sort'], CFG['sort_note'] = 'sv', '月搜索量降序（剔除词垫底，同量按优先级再按词名）'
    print('SORT = %s｜%s' % (CFG['sort'], CFG['sort_note']))
    cnt = collections.Counter(r['p'] for r in rows)
    print('总词数 %d ｜ P0 %d ｜ P1 %d ｜ P2 %d ｜ P3 %d ｜ 剔除 %d' % (
        len(rows), cnt.get('P0', 0), cnt.get('P1', 0), cnt.get('P2', 0),
        cnt.get('P3', 0), cnt.get('剔除', 0)))
    owner_stat(rows)

    # 4.5) 继承旧库的用户标注列（重建前必做：已建广告台账 / 精准归属不能被清空）
    inherit_old(args.inherit, rows, reset_owner=args.reset_owner)

    if args.dry_run:
        print('DRY-RUN：不写文件')
        return rows

    # 5) 元数据
    CFG.update({
        'code': args.code, 'name': args.name, 'asin': args.asin,
        'price': args.price, 'target_acos': args.target_acos,
        'breakeven_acos': args.breakeven_acos, 'cvr': args.cvr,
        'perf_window': args.perf_window, 'gen_date': datetime.date.today().strftime('%Y-%m-%d'),
        'bench_targets': bench_targets,
    })
    now = datetime.datetime.now()
    stamp = now.strftime('%Y%m%d_%H%M%S')
    # 2026-11-02 用户定：产物带版本号 <Code>_V001_初始词库_<后缀>_<时间戳>.xlsx，逐次递增、不复用。
    ver = (args.version or '').strip().upper()
    if ver:
        m = re.match(r'^V?0*(\d+)$', ver)
        ver = 'V%03d' % int(m.group(1)) if m else ver
    else:
        ver = L.next_version(args.out_dir, args.code)
    base = '%s_%s_初始词库' % (args.code, ver)
    sfx = (args.suffix or '').strip()
    if sfx:
        base = '%s_%s' % (base, sfx)
    out = args.out or os.path.join(args.out_dir, '%s_%s.xlsx' % (base, stamp))
    alt = os.path.join(args.out_dir, '%s_%s_2.xlsx' % (base, stamp))
    tmp = args.tmp or os.path.join(args.out_dir, '.build', '_out.xlsx')
    print('版本 = %s（下一个版本号，由目录与 历史文件/ 里已有最大 V 号 +1 得出）' % ver)
    CFG['out'], CFG['alt'], CFG['tmp'], CFG['version'] = out, alt, tmp, ver
    # 2026-11-03 {Code} 首建修：只有本品 ERP、没有对标 ERP 时（erp=0），原实现会把市场侧写成
    # 「ERP 排名范围导出（0 词）」，与事实相反（本品 ERP 347 词明明入库了，只是归在 own_erp 池）。
    # 现把本品 ERP 单独列出，两个池都报，避免统计看板「数据来源文件」误导。
    CFG['src_note'] = ('市场侧：ERP 排名范围导出（对标 %d 词）+ H10 Cerebro 反查（%d 词）｜'
                       '自己侧：本品 ERP 排名范围（%d 词）+ 近14天投放词（%d 词）+ 手动精准词（%d 词）') % (
        sum(1 for r in rows if r['source'] in ('ERP+H10', '仅ERP')),
        sum(1 for r in rows if r['source'] in ('ERP+H10', '仅H10')),
        len(L.read_erp(files.get('own_erp') or [])),
        sum(1 for r in rows if r['source'] == '14天出单词'),
        sum(1 for r in rows if r['source'] == '手动精准词'))
    print('来源：%s' % CFG['src_note'])

    # 6) 写文件
    os.makedirs(os.path.dirname(tmp), exist_ok=True)
    wb = openpyxl.Workbook()
    wb.remove(wb.active)
    ws1 = write_sheet(wb, '初始词库', rows, tab_color='C00000')
    ws1['{Code}'].comment = Comment(
        '全量词库（单表制，6 大模块）。表头颜色=口径，禁止跨模块混读：'
        '深灰=①词｜深蓝灰=⑥决策｜深蓝=②市场（全站口径）｜深棕=③对标｜深绿=④自己（本产品实测）｜深紫=⑤归属。'
        '「精准归属序号」填了即被该精准活动排他占用，后续挑词只从该列为空的行选。'
        '归属含义见同目录《%s_归属说明.xlsx》。' % CFG['code'],
        '%s词库' % CFG['code'])
    # 2026-11-02 用户定：不再生成「对标出单词」「P0-立即投放」「P1-优先测试」「剔除-否词库」分页。
    # 全部信息都在主表：市场端出单看「市场月出单 / 市场需求档」，优先级看「优先级」列（整行着色），
    # 归属看「精准归属序号」列，否词直接按「相关度=剔除」筛选。分页一律不建，避免两套口径。
    if bench_targets:
        write_bench_asin_sheet(wb, bench_targets)
    try:
        build_summary(wb, rows)
        build_readme(wb, rows)
    except Exception as e:
        print('!! 统计看板/字段说明生成失败（主表已可用）：%s' % e)

    wb.properties.title = '%s 初始词库' % CFG['code']
    wb.properties.creator = '651 广告 AI'
    wb.properties.description = 'ERP 排名范围 + H10 Cerebro 反查 + 近期出单词合并去重，含分类判定与优先级建议'

    wb.save(tmp)
    written = out
    try:
        shutil.copyfile(tmp, out)
        print('OUT = %s' % out)
    except PermissionError:
        shutil.copyfile(tmp, alt)
        print('!! 原文件被 WPS/Excel 占用，已另存为：')
        print('ALT = %s' % alt)
        written = alt
    print('大小 %.1f KB' % (os.path.getsize(tmp) / 1024.0))
    # 2026-11-02 用户定：新版本落地后，同目录里除本次产物外的旧版一律移入 历史文件/，
    # 不留两个候选（取当前库 = 目录里 V 号最大的那份）。
    if not args.keep_old:
        moved, failed = L.archive_old_versions(args.out_dir, args.code, keep=written)
        for b in moved:
            print('归档 -> 历史文件/%s' % b)
        for b in failed:
            print('!! 归档失败（文件被打开，关掉后手动 mv）：%s' % b)
    # 7) 第二个工作簿：归属说明（与初始词库同目录）
    try:
        write_owner_workbook(rows)
    except Exception as e:
        print('!! 归属说明生成失败（主表已可用）：%s' % e)
    return rows


# 重建时可继承的「用户标注类」保留列（列名 → row 字段）。
# 这些值由人或指令 25 写入，重建/更新一律不得清空；其余列全部按新数据重算。
INHERIT_HDR2KEY = {
    '投放状态': 'launch_state', '投放活动': 'launch_campaign',
    '投放广告组': 'launch_adgroup', '投放Bid$': 'launch_bid',
    '投放匹配': 'launch_match', '建投日期': 'launch_date',
    '精准归属序号': 'launch_owner', '所属精准活动': 'launch_owner',  # 旧列名兼容
    '广告说明': 'owner_note', '词打标签': 'word_tag',
}


def inherit_old(path, rows, reset_owner=False):
    """从旧词库继承用户标注列（重建前必须调用，否则已建广告的投放台账会丢）。

    按关键词小写精确匹配；只覆盖 INHERIT_HDR2KEY 列出的字段，且只在旧值非空时写入。
    reset_owner=True 时跳过归属三列（精准归属序号 / 广告说明 / 词打标签）——用户要求「归属重来」时用。
    返回 (命中词数, 各字段写入计数)。
    """
    if reset_owner:
        print('INHERIT = --reset-owner：归属三列（精准归属序号/广告说明/词打标签）不继承，投放台账照常继承')
    if not path or not os.path.exists(path):
        print('INHERIT = 跳过（未指定或文件不存在）：%s' % (path or '-'))
        return 0, {}
    wb = openpyxl.load_workbook(path, data_only=True)
    ws = wb['初始词库'] if '初始词库' in wb.sheetnames else wb[wb.sheetnames[0]]
    hdr = [ws.cell(row=1, column=j).value for j in range(1, ws.max_column + 1)]
    jmap = {}
    for j, h in enumerate(hdr, 1):
        k = INHERIT_HDR2KEY.get(h)
        if reset_owner and k in ('launch_owner', 'owner_note', 'word_tag'):
            continue
        if k and k not in jmap:
            jmap[k] = j
    if 'launch_state' not in jmap and 'launch_owner' not in jmap:
        print('INHERIT = 旧库无可继承列，跳过')
        return 0, {}

    # 关键词列必须按表头找：旧版第一列是「序号」，硬编码第 1 列会全部匹配失败
    kj = hdr.index('关键词') + 1 if '关键词' in hdr else 1
    old = {}
    for i in range(2, ws.max_row + 1):
        kw = ws.cell(row=i, column=kj).value
        if not kw:
            continue
        rec = {}
        for k, j in jmap.items():
            v = ws.cell(row=i, column=j).value
            if v not in (None, ''):
                rec[k] = v
        if rec:
            old[str(kw).strip().lower()] = rec

    hit, cnt, inferred = 0, collections.Counter(), 0
    for r in rows:
        rec = old.get((r['keyword'] or '').strip().lower())
        if not rec:
            continue
        hit += 1
        for k, v in rec.items():
            if k == 'launch_bid':
                try:
                    v = float(v)
                except (TypeError, ValueError):
                    continue
            r[k] = v
            cnt[k] += 1
        # 归属回填：旧库无「精准归属序号」列但已实际建投时，从活动名推断（如 -A-01- → A-01）。
        # 不回填会让已投词看起来「未归属」，后续挑词会重复选中它们。
        # reset_owner=True 时**禁止回填**——用户明确「之前的归属都不要了，重新来过」，推断值也算旧归属。
        if not reset_owner and not (r.get('launch_owner') or '').strip():
            # 活动名形如 {Code}.x.A-01-All-100%(593/593)-0.2：归属号前可能是 . 或 -，故不做前置连字符要求
            m = re.search(r'(?<![\w])([A-E]-\d{2})(?![\w])', str(r.get('launch_campaign') or ''))
            if m:
                r['launch_owner'] = m.group(1)
                inferred += 1
    print('INHERIT = %s ｜ 旧库 %d 条标注 ｜ 命中 %d 词 ｜ %s' % (
        path, len(old), hit,
        ' / '.join('%s×%d' % (k, v) for k, v in cnt.most_common()) or '无'))
    if inferred:
        print('INHERIT+ 归属回填 %d 词（旧库无归属列，按投放活动名推断）' % inferred)
        cnt['launch_owner'] = cnt.get('launch_owner', 0) + inferred
    return hit, dict(cnt)


def owner_stat(rows):
    print('出单归属分布：市场侧 vs 自己侧，两套口径分开报')
    c = collections.Counter(r['order_owner'] for r in rows)
    print('出单归属：双有 %d ｜ 仅自己 %d ｜ 仅对标 %d ｜ 都无 %d' % (
        c.get('双有', 0), c.get('仅自己', 0), c.get('仅对标', 0), c.get('都无', 0)))
    print('  市场侧有量(月出单>0) %d 词 ｜ 自己侧有单(14天) %d 词' % (
        sum(1 for r in rows if r['units'] > 0), sum(1 for r in rows if r['perf_orders'] > 0)))
    bt = collections.Counter(r['bench_tier'] for r in rows)
    print('  市场需求档：大 %d / 中 %d / 小 %d / 微量 %d / 无 %d' % (
        bt.get('大', 0), bt.get('中', 0), bt.get('小', 0), bt.get('微量', 0), bt.get('无', 0)))


if __name__ == '__main__':
    main()
