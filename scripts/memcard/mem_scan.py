# -*- coding: utf-8 -*-
"""扫描全部产品根目录，抽取记忆卡所需事实层数据"""
import os, re, json, glob

ROOTS = [r'E:\【产品目录根】\03_已上架产品',
         r'E:\【产品目录根】\00_OtherSPro']

def read(p):
    for enc in ('utf-8', 'utf-8-sig', 'gbk'):
        try:
            return open(p, encoding=enc).read()
        except Exception:
            continue
    return ''

def kv_from_md(txt):
    """抽取 | k | v | 形式的表格行 -> dict"""
    d = {}
    for line in txt.splitlines():
        if line.count('|') >= 3 and not line.strip().startswith('|---'):
            parts = [x.strip() for x in line.strip().strip('|').split('|')]
            if len(parts) >= 2 and parts[0] and not parts[0].startswith('-'):
                k = parts[0].replace('**', '').strip()
                v = parts[1].replace('**', '').strip()
                if k and v and k not in d:
                    d[k] = v
    return d

def grab(txt, keys):
    d = kv_from_md(txt)
    out = {}
    for want, cands in keys.items():
        for c in cands:
            if c in d:
                out[want] = d[c]
                break
    return out

def section(txt, title_kw, max_lines=14):
    """取某个 ## 标题下的正文前 N 行（跳过空行/表格分隔）"""
    lines = txt.splitlines()
    start = None
    for i, l in enumerate(lines):
        if l.startswith('#') and title_kw in l:
            start = i + 1
            break
    if start is None:
        return ''
    buf = []
    for l in lines[start:]:
        if l.startswith('## '):
            break
        s = l.strip()
        if not s or s.startswith('|---'):
            continue
        buf.append(s)
        if len(buf) >= max_lines:
            break
    return '\n'.join(buf)

def has_prefix_files(d):
    return sorted(os.path.basename(x) for x in glob.glob(os.path.join(d, '*')))

KEYS = {
 'code': ['Product_Code'],
 'name': ['产品名称'],
 'erp': ['ERP 产品编号'],
 'main_asin': ['主 ASIN'],
 'parent_asin': ['父 ASIN'],
 'sub_count': ['子 ASIN 数'],
 'store': ['所属店铺'],
 'sid': ['领星 sid'],
 'profile': ['广告 profile_id'],
 'store_id': ['store_id'],
 'ptype': ['亚马逊 productType'],
 'prefix': ['CampaignPrefix'],
 'pf_name': ['Portfolio 名称'],
 'pf_id': ['Portfolio ID'],
 'price': ['参考售价', '售价'],
 'acos': ['目标 ACoS', '目标ACOS'],
 'be_acos': ['保本 ACoS', '盈亏平衡 ACoS'],
 'sku': ['SKU 数', 'SKU 数量'],
}

out = {}
all_dirs = []
for _root in ROOTS:
    all_dirs += sorted(glob.glob(os.path.join(_root, '*')))
for d in all_dirs:
    if not os.path.isdir(d):
        continue
    dn = os.path.basename(d)
    f00 = glob.glob(os.path.join(d, '*_00_产品固定信息.md'))
    if not f00:
        continue
    t00 = read(f00[0])
    f04 = glob.glob(os.path.join(d, '*_04_产品推广目标*.md'))
    t04 = read(f04[0]) if f04 else ''
    info = {'dir': dn, 'root': d}
    info.update(grab(t00, KEYS))
    # SKU 清单
    skus = re.findall(r'^\|\s*`?([A-Z0-9]+-[A-Z0-9\-]+)`?\s*\|', t00, re.M)
    info['sku_list_n'] = len([s for s in skus if s.count('-') >= 2])
    info['req'] = section(t04, '当前要求', 12)
    info['cons'] = section(t04, '当前约束', 8)
    info['edge'] = section(t04, '已确认执行边界', 12)
    logdir = os.path.join(d, '09_广告日志', '03 每个活动的创建修改日志')
    info['camp_logs'] = len(glob.glob(os.path.join(logdir, '*.md'))) if os.path.isdir(logdir) else 0
    info['price_log'] = bool(glob.glob(os.path.join(d, '09_广告日志', '*价格变动记录*')))
    info['klib'] = bool(glob.glob(os.path.join(d, '09_广告日志', '01 词库管理', '*初始词库*.xlsx')))
    info['files'] = [f for f in has_prefix_files(d) if f.endswith(('.md', '.txt'))][:8]
    out[dn] = info

json.dump(out, open(os.path.join(os.path.dirname(__file__), 'all_products_facts.json'), 'w', encoding='utf-8'),
          ensure_ascii=False, indent=1)

for k, v in out.items():
    print('=' * 8, k)
    print(' code=%s | store=%s | sid=%s | profile=%s | prefix=%s' % (
        v.get('code'), v.get('store'), v.get('sid'), v.get('profile'), v.get('prefix')))
    print(' asin=%s / parent=%s / sku_rows=%s | port=%s(%s)' % (
        v.get('main_asin'), v.get('parent_asin'), v.get('sku_list_n'), v.get('pf_name'), v.get('pf_id')))
    print(' price=%s acos=%s be=%s | campLogs=%s priceLog=%s klib=%s' % (
        v.get('price'), v.get('acos'), v.get('be_acos'), v['camp_logs'], v['price_log'], v['klib']))
    if v['req']:
        print(' REQ:', v['req'][:220].replace('\n', ' / '))
    if v['cons']:
        print(' CON:', v['cons'][:160].replace('\n', ' / '))
