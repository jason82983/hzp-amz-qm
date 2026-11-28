# -*- coding: utf-8 -*-
"""为全部产品批量生成 <Code>_00_AI记忆卡.md"""
import os, re, json, glob, collections

TMP = os.path.dirname(os.path.abspath(__file__))
STAMP = '2026-11-02 18:40'
SNAP = '2026-11-02 18:35'
# 只生成指定产品（逗号分隔，如 MEMCARD_ONLY=6A1,4A1）；留空 = 全部。C2 恒跳过（手工精修卡）
ONLY = set(x.strip() for x in os.environ.get('MEMCARD_ONLY', '').split(',') if x.strip())

PROF_SHOP = {'9000000000000044': 'STORE-A', '9000000000000003': 'STORE-B', '9000000000000016': 'STORE-C'}

def read(p):
    for enc in ('utf-8', 'utf-8-sig', 'gbk'):
        try:
            return open(p, encoding=enc).read()
        except Exception:
            continue
    return ''

def kv(txt):
    d = {}
    for line in txt.splitlines():
        if line.count('|') >= 3 and not line.strip().startswith('|---'):
            parts = [x.strip().strip('*').strip('`') for x in line.strip().strip('|').split('|')]
            if len(parts) >= 2 and parts[0] and parts[1]:
                d.setdefault(parts[0], parts[1])
    return d

def has_head(txt, kw):
    return any(l.startswith('#') and kw in l for l in txt.splitlines())

def sect(txt, kw, tail=False, n=12):
    lines = txt.splitlines()
    st = None
    for i, l in enumerate(lines):
        if l.startswith('#') and kw in l:
            st = i + 1
            break
    if st is None:
        return []
    buf = []
    for l in lines[st:]:
        if l.startswith('## ') or l.startswith('# '):
            break
        s = l.strip()
        if not s or s.startswith('|---'):
            continue
        buf.append(s)
    return buf[-n:] if tail else buf[:n]

facts = json.load(open(os.path.join(TMP, 'all_products_facts.json'), encoding='utf-8'))
camps60 = json.load(open(os.path.join(TMP, 'all_products_camps_60d.json'), encoding='utf-8'))
camps7 = json.load(open(os.path.join(TMP, 'all_products_camps.json'), encoding='utf-8'))
ymy = json.load(open(os.path.join(TMP, 'ymy_owner.json'), encoding='utf-8'))

def cl(v):
    return str(v if v is not None else '').strip().strip('`').strip('*').strip()

def strat(x):
    b = x.get('bidding')
    adj = []
    if isinstance(b, dict):
        st = b.get('strategy'); adj = b.get('adjustments') or []
    elif isinstance(b, str) and b:
        st = b
    else:
        st = x.get('bidding_type') or ''
    mp = {'legacyForSales': '只降低', 'autoForSales': '提高和降低', 'manual': '固定'}
    name = mp.get(st, st or '—')
    pm = {'placementTop': 'Top', 'placementRestOfSearch': '搜索其余', 'placementProductPage': '商品页'}
    parts = []
    for a in adj:
        pr = str(a.get('predicate', ''))
        pc = int(a.get('percentage') or 0)
        if pr in pm and pc:
            parts.append('%s+%d%%' % (pm[pr], pc))
    if parts:
        name += ' / ' + ' '.join(parts)
    return name

def n(x):
    try:
        return float(x or 0)
    except Exception:
        return 0.0

# 近 7 天按活动 id 建索引，用于补表现
sp7 = {}
for x in camps7:
    cid = str(x.get('campaign_id') or '')
    if cid:
        sp7[cid] = x

def pf_of(rows, code, extra_ids):
    """归组：portfolio_name 以 code. 或 code- 开头，或 ID 在 extra_ids"""
    ids = []
    for x in rows:
        pid = str(x.get('portfolio_id') or '')
        nm = x.get('portfolio_name') or ''
        if not pid:
            continue
        if re.match(r'^%s[.\-]' % re.escape(code), nm) or pid in extra_ids:
            ids.append((pid, nm))
    return sorted(set(ids))

report = []
for dn, f in facts.items():
    code = (f.get('code') or '').strip('`* ')
    if not code or len(code) > 4:
        code = dn.split()[0]
    if code == 'C2':
        continue  # C2 已有手工精修卡，不覆盖
    if ONLY and code not in ONLY:
        continue
    # 卡内标了「手工维护」的跳过，避免覆盖人工补充的第 1/4/5 段
    _exist = os.path.join(f['root'], '%s_00_AI记忆卡.md' % code) if f.get('root') else ''
    if _exist and os.path.isfile(_exist) and '手工维护' in read(_exist):
        print('  SKIP %s（卡内标「手工维护」，不覆盖）' % code)
        continue
    root = f['root']
    t00 = read(glob.glob(os.path.join(root, '*_00_产品固定信息.md'))[0])
    f04p = glob.glob(os.path.join(root, '*_04_产品推广目标*.md'))
    t04 = read(f04p[0]) if f04p else ''

    # 00 卡登记的组合 ID
    extra = set(re.findall(r'`(\d{10,15})`', t00))
    pf = pf_of(camps60, code, extra)
    # 只保留确实有活动的组合
    by_pid = collections.defaultdict(list)
    for x in camps60:
        pid = str(x.get('portfolio_id') or '')
        if pid:
            by_pid[pid].append(x)

    mine = []
    for pid, nm in pf:
        rs = by_pid.get(pid) or []
        if not rs:
            continue
        mine.append((pid, nm, rs))

    ymy_mine = [(pid, v['name']) for pid, v in ymy.items()
                if pid in {p for p, _ in pf} or (code in v['name'])]

    en_all = [x for pid, nm, rs in mine for x in rs if (x.get('state') or '').lower() == 'enabled']
    bud = sum(n(x.get('budget') or x.get('daily_budget')) for x in en_all)
    sp7_sum = sum(n((sp7.get(str(x.get('campaign_id'))) or {}).get('spends')) for pid, nm, rs in mine for x in rs)
    od_sum = sum(int((sp7.get(str(x.get('campaign_id'))) or {}).get('orders') or 0) for pid, nm, rs in mine for x in rs)
    clk = sum(int(x.get('clicks') or 0) for pid, nm, rs in mine for x in rs)
    imp = sum(int(x.get('impressions') or 0) for pid, nm, rs in mine for x in rs)

    L = []
    L.append('# %s 产品 AI 记忆卡\n' % code)
    L.append('> **这张卡是「当前态摘要」，不是流水账。** 新对话给 `%s` 就先读它，再读 `%s_00_产品固定信息.md`。' % (code, code))
    L.append('> 固定不变的身份/ASIN/SKU/Portfolio → 固定信息卡；完整决策流水 → `%s_04_产品推广目标[ai对话决定].md`；活动级改动 → `09_广告日志/03 每个活动的创建修改日志/`。' % code)
    L.append('> 冲突时以领星实时回读为准，并当场修正本卡。\n')
    L.append('**最后更新：%s**　**广告快照时间：%s**　**维护：AI 自主，不等授权**\n' % (STAMP, SNAP))
    L.append('---\n')

    # 一、定位
    L.append('## 一、一句话定位\n')
    asins = cl(f.get('main_asin', '待补'))
    if not asins or '待' in asins:
        parents = set(re.findall(r'\bB0[A-Z0-9]{8}\b', cl(f.get('parent_asin', ''))))
        cand = [c for c in re.findall(r'\bB0[A-Z0-9]{8}\b', t00) if c not in parents]
        asins = cand[0] if cand else '待补'
    if asins == '待补':
        asin_disp = '待补（父 ASIN `%s`）' % cl(f.get('parent_asin', '待补'))
    else:
        asin_disp = '`%s`' % asins
    L.append('`%s` / `%s`，主 ASIN %s，父 ASIN `%s`，子 SKU %s 个。' % (
        cl(f.get('store')), dn, asin_disp, cl(f.get('parent_asin', '待补')), cl(f.get('sku_list_n') or '?')))
    L.append('参考售价 %s，目标 ACoS %s，保本 ACoS %s；CampaignPrefix `%s`，主组合 `%s`（`%s`）。' % (
        cl(f.get('price', '待补')), cl(f.get('acos', '待补')), cl(f.get('be_acos', '待补')),
        cl(f.get('prefix', '待确认')), cl(f.get('pf_name', '待核')), cl(f.get('pf_id', '待核'))))
    if en_all:
        L.append('当前 **%d 条活动在投**，名义日预算 $%.0f，近 7 天实花 $%.2f / %d 单。' % (
            len(en_all), bud, sp7_sum, od_sum))
    else:
        L.append('**当前无 enabled 广告活动**（近 60 天窗口亦无投放记录）。')
    L.append('')

    # 二、目标
    L.append('## 二、当前目标与约束（源自 `%s_04`，原文口径）\n' % code)
    req = sect(t04, '当前要求', n=14)
    con = sect(t04, '当前约束', n=8)
    if req:
        L.append('**当前要求**\n')
        for x in req:
            L.append('- %s' % x.lstrip('- '))
        L.append('')
    else:
        if has_head(t04, '当前要求'):
            L.append('**当前要求**：`04` 的「当前要求」段**为空**（未记录售价/目标 ACoS/日单量）。\n')
        else:
            L.append('**当前要求**：`04` 文件无该段 —— 售价/目标 ACoS 用固定信息卡的默认值。\n')
    if con:
        L.append('**当前约束**\n')
        for x in con:
            L.append('- %s' % x.lstrip('- '))
        L.append('')
    else:
        if has_head(t04, '当前约束'):
            L.append('**当前约束**：`04` 的「当前约束」段**为空**（未设日预算上限）→ 动预算前先问用户。\n')
        else:
            L.append('**当前约束**：`04` 文件无该段 → 动预算前先问用户。\n')
    # 预算冲突检查
    if en_all and con and bud > 0:
        m = re.search(r'\$\s*(\d+(?:\.\d+)?)\s*/?\s*[天日]', ' '.join(con))
        if m:
            cap = float(m.group(1))
            if cap and bud > cap * 1.02:
                L.append('> ⚠️ **口径冲突**：enabled 活动日预算合计 **$%.0f** 已超 `04` 约束 **$%.0f**。第 5 段列为待决事项。\n' % (bud, cap))

    # 三、广告快照
    L.append('## 三、广告结构快照（%s）\n' % SNAP)
    if mine:
        L.append('组合与活动数为近 60 天窗口口径（含 paused/archived），预算与花费为当前状态/近 7 天。\n')
        L.append('| 组合 | Portfolio ID | 归属 | 活动数 | enabled | 日预算 | 近7天花费 | 单 |')
        L.append('|---|---|---|---|---|---|---|---|')
        for pid, nm, rs in mine:
            e = [x for x in rs if (x.get('state') or '').lower() == 'enabled']
            b = sum(n(x.get('budget') or x.get('daily_budget')) for x in e)
            s7 = sum(n((sp7.get(str(x.get('campaign_id'))) or {}).get('spends')) for x in rs)
            o7 = sum(int((sp7.get(str(x.get('campaign_id'))) or {}).get('orders') or 0) for x in rs)
            tag = '**只读禁改**' if '不能修改' in nm else '可写'
            L.append('| `%s` | `%s` | %s | %d | %d | $%.0f | $%.2f | %d |' % (nm, pid, tag, len(rs), len(e), b, s7, o7))
        L.append('')
        if en_all:
            L.append('**enabled 活动明细（近 60 天窗口）**\n')
            cid2pf = {str(x.get('campaign_id')): (x.get('portfolio_name') or '') for pid, nm, rs in mine for x in rs}
            L.append('| 活动 | 组合归属 | campaign_id | 日预算 | 策略 | 近7天花费 | 单 |')
            L.append('|---|---|---|---|---|---|---|')
            for x in sorted(en_all, key=lambda y: -n((sp7.get(str(y.get('campaign_id'))) or {}).get('spends'))):
                cid = str(x.get('campaign_id') or '')
                s = sp7.get(cid) or {}
                pfk = '🔒托管' if 'YMY' in (cid2pf.get(cid) or '') else '自建'
                L.append('| `%s` | %s | `%s` | $%.0f | %s | $%.2f | %d |' % (
                    (x.get('name') or '')[:56], pfk, cid, n(x.get('budget') or x.get('daily_budget')),
                    strat(x), n(s.get('spends')), int(s.get('orders') or 0)))
            L.append('')
        paused = len([1 for pid, nm, rs in mine for x in rs if (x.get('state') or '').lower() == 'paused'])
        L.append('- 其余 **%d 条活动为 paused/archived**，按用户 2026-11-02 口径不再管、不预留否定。' % paused)
    else:
        L.append('**无广告活动**：近 60 天窗口内该产品无任何 campaign 记录。若要开投，从 A 层精准起步。\n')
    if ymy_mine:
        for pid, nm in ymy_mine:
            L.append('- 托管组合 `%s`（`%s`）**只读禁改**。' % (nm, pid))
    L.append('')

    # 四、硬口径
    L.append('## 四、已确认判断与硬口径（禁止项优先）\n')
    L.append('**禁止项（碰了就是错）**\n')
    hard = []
    hard.append('**优麦云托管组合 `YMY-*` 永不写入**（长期硬规则）—— 只能读表现、出建议，执行主体标「优麦云后台人工」。')
    hard.append('**不改售价与优惠券** —— 线上改价由用户用 Codex 执行，AI 只记录到价格变动记录。')
    hard.append('**暂停的活动基本不会再开**（2026-11-02 用户明确）—— 不必为 paused 活动预留否定或割接动作。')
    hard.append('**Top 位置加价不能砍**（2026-11-02，C3 干净对照）—— `Top+300%` CVR 9.8% vs `无Top` 1.9%，CPC 只贵 76%，CPA $68.3→$23.7。')
    # 从 00 卡抓禁改规则原文
    for line in t00.splitlines():
        if '禁改硬规则' in line or ('禁止' in line and '托管' in line):
            s = line.strip().lstrip('>').strip()
            if len(s) > 30 and s not in hard:
                hard.append(s[:300])
            break
    for i, h in enumerate(hard, 1):
        L.append('%d. %s' % (i, h))
    L.append('')
    L.append('**核心判断（做方案时的前提）**\n')
    core = []
    core.append('**曝光通常是第一约束，不是预算** —— 名义预算与实际花费常年差 3~10 倍，加预算换不来曝光，杠杆是「提有效竞价 + 提 CVR」。')
    core.append('**CPR（H10）是推自然排名的唯一门槛** —— 该词进前 3 页所需的 8 天订单量；CPR 低的词未必是机会，需核月搜索量与市场出单。')
    edge = sect(t04, '已确认执行边界', n=10)
    for x in edge:
        s = x.lstrip('- ')
        if len(s) > 20:
            core.append(s[:300])
    for i, c in enumerate(core, len(hard) + 1):
        L.append('%d. %s' % (i, c))
    L.append('')

    # 五、未决
    L.append('## 五、未决事项\n')
    und = []
    if en_all and con:
        m = re.search(r'\$\s*(\d+(?:\.\d+)?)\s*/?\s*[天日]', ' '.join(con))
        if m and float(m.group(1)) and bud > float(m.group(1)) * 1.02:
            und.append(('enabled 活动日预算合计 **$%.0f** 超 `04` 约束 **$%.0f**，差额 $%.0f' % (bud, float(m.group(1)), bud - float(m.group(1))),
                        '需用户确认是抬上限还是砍活动', '按最近 7 天实际花费看，若远低于上限则不急动'))
    if en_all:
        zero = [x for x in en_all if not n((sp7.get(str(x.get('campaign_id'))) or {}).get('spends'))]
        if len(zero) >= 3:
            und.append(('%d 条 enabled 活动近 7 天 **零花费**（名义预算 $%.0f 空转）' % (
                len(zero), sum(n(x.get('budget') or x.get('daily_budget')) for x in zero)),
                '待查是竞价不够还是词太窄', '优先抬 bid / 收窄到高效词，而不是加预算'))
    if not en_all:
        und.append(('**当前零活动在投**，产品未起量', '待用户定是否开投', '若有库存与季节窗口，从 A 层精准一词一活动起步'))
    if 'YMY' in t00 and not ymy_mine:
        und.append(('本产品是否挂有 `YMY-*` 托管组合未核实（商品报表按 campaign_id 反查返回 0 行，零曝光实体查不到）', '待有曝光后核', '先按「无托管组合」处理'))
    if not und:
        und.append(('无', '—', '—'))
    L.append('| # | 事项 | 状态 | 我的倾向 |')
    L.append('|---|---|---|---|')
    for i, (a, b, c) in enumerate(und, 1):
        L.append('| %d | %s | %s | %s |' % (i, a, b, c))
    L.append('')

    # 六、文件地图
    L.append('## 六、文件地图\n')
    L.append('| 文件 | 用途 |')
    L.append('|---|---|')
    L.append('| `%s_00_产品固定信息.md` | ASIN/SKU/Portfolio/profile_id 等不变事实，读取顺序第二位 |' % code)
    L.append('| `%s_00_AI记忆卡.md` | **本文件**，当前态摘要，读取顺序第一位 |' % code)
    if t04:
        L.append('| `%s_04_产品推广目标[ai对话决定].md` | 决策流水（已确认要求/约束/边界 + 历史提案） |' % code)
    extras = [('09_广告日志/03 每个活动的创建修改日志/', '每个活动一份 md，含配置、改动原因、回读结果'),
              ('09_广告日志/01 词库管理/', '词库 xlsx、精准活动清单、搜索词采集'),
              ('09_广告日志/05 阶段性总结报告/', '指令 19 阶段报告，按阶段累积不覆盖'),
              ('06_SKILL分析报告/6-5-1_广告直操运营/', '各指令产出的 HTML 报告')]
    for rel, use in extras:
        if os.path.isdir(os.path.join(root, rel)):
            L.append('| `%s` | %s |' % (rel, use))
    L.append('')

    # 七、对话要点
    L.append('## 七、最近对话要点（倒序，最多 10 条）\n')
    ups = sect(t04, '对话更新记录', tail=False, n=200)
    if ups:
        def dkey(t):
            m = re.match(r'^-?\s*(\d{4}-\d{2}-\d{2})', t.strip())
            return m.group(1) if m else '0000-00-00'
        for x in sorted(ups, key=dkey, reverse=True)[:8]:
            L.append('- %s' % x.lstrip('- ')[:280])
    else:
        L.append('- 无历史对话记录（本卡为首次建档，事实层全部来自本地固定信息与领星实时回读）。')
    L.append('')

    body = '\n'.join(L)
    outp = os.path.join(root, '%s_00_AI记忆卡.md' % code)
    open(outp, 'w', encoding='utf-8').write(body)
    report.append((code, dn, len(body.splitlines()), len(en_all), bud, round(sp7_sum, 2), od_sum, len(mine)))

print('%-4s %-14s %-5s %-5s %-9s %-8s %-5s %s' % ('code', 'dir', '行', 'en', '预算', '7天花费', '单', '组合'))
for r in report:
    print('%-4s %-14s %-5d %-5d $%-8.0f $%-7.2f %-5d %d' % r)
print('\n共生成', len(report), '张')
