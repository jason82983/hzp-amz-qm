# -*- coding: utf-8 -*-
"""Amazon 类目榜单快照（New Releases + Best Sellers）。

用法（推荐，自动落到产品统一竞品目录）：
    py zg_rank_snapshot.py --node 5658904011 --label "Mens Snow Boots" \
        --product-root "E:/…/03_已上架产品/{Code} 示例靴类A" --ours B0MASK0016,B0MASK0028
        → <Product Root>/09_广告日志/05 竞品数据/01 类目榜单/Mens Snow Boots_5658904011/20261103_美东1102晚/

显式指定目录（调试 / 迁移旧快照时用）：
    py zg_rank_snapshot.py --node 5658904011 --archive "E:/…/临时目录"

为什么必须用真实浏览器：
  1) 普通抓取丢失评分与评论数（榜单页面把星级放在 <i class="a-icon-alt">，且评论数在链接里）；
  2) 价格被渲染成隐藏文本 `$4499` + 可见的 `$ 44 99` 两段，正则直取会得到 4499。
本脚本用 Playwright + 本机 Chrome（channel='chrome'），并优先读 a-price-whole / a-price-fraction。
"""
import argparse, csv, io, json, os, re, sys, time
from statistics import median, mean

sys.stdout.reconfigure(encoding='utf-8')

NODE_URLS = {
    'new_releases': 'https://www.amazon.com/gp/new-releases/fashion/{node}/ref=zg_bs_tab_t_fashion_bsnr',
    'best_sellers': 'https://www.amazon.com/Best-Sellers/zgbs/fashion/{node}/ref=zg_bsnr_tab_t_fashion_bs',
}
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36')


def fetch(node, outdir):
    from playwright.sync_api import sync_playwright
    saved = {}
    with sync_playwright() as p:
        b = p.chromium.launch(headless=True, channel='chrome',
                              args=['--disable-blink-features=AutomationControlled'])
        ctx = b.new_context(user_agent=UA, locale='en-US', viewport={'width': 1440, 'height': 1600},
                            extra_http_headers={'Accept-Language': 'en-US,en;q=0.9'})
        ctx.add_init_script("Object.defineProperty(navigator,'webdriver',{get:()=>undefined})")
        pg = ctx.new_page()
        for key, tpl in NODE_URLS.items():
            url = tpl.format(node=node)
            pg.goto(url, wait_until='domcontentloaded', timeout=60000)
            time.sleep(3)
            html = pg.content()
            if 'Enter the characters you see below' in html or 'Robot Check' in pg.title():
                raise RuntimeError('%s 被验证码拦截，降级处理（稍后重试或换 UA）' % key)
            fp = os.path.join(outdir, 'zg_%s.html' % key)
            io.open(fp, 'w', encoding='utf-8').write(html)
            saved[key] = fp
            print('  [%s] %s  %d bytes' % (key, url, len(html)))
        b.close()
    return saved


def clean_price(txt):
    if not txt:
        return None
    t = txt.replace('\u00a0', ' ').replace('\n', ' ')
    m = re.search(r'(\d[\d,]*)\s*\.\s*(\d{2})\b', t)
    if m:
        return round(float(m.group(1).replace(',', '') + '.' + m.group(2)), 2)
    m = re.search(r'\$\s*(\d[\d,]*)\s+(\d{2})\b', t)
    if m:
        return round(float(m.group(1).replace(',', '') + '.' + m.group(2)), 2)
    m = re.search(r'\$\s*(\d[\d,]*)', t)
    if m:
        s = m.group(1).replace(',', '')
        if len(s) >= 4:
            return round(float(s[:-2] + '.' + s[-2:]), 2)
        return float(s)
    return None


def price_from_item(it):
    for ap in it.select('span.a-price'):
        w = ap.select_one('span.a-price-whole')
        fr = ap.select_one('span.a-price-fraction')
        if w:
            whole = re.sub(r'[^\d]', '', w.get_text())
            frac = (re.sub(r'[^\d]', '', fr.get_text()) if fr else '00')
            frac = (frac + '00')[:2]
            if whole:
                return round(float(whole + '.' + frac), 2)
    for sp in it.select('span.a-color-price, span[class*="p13n-sc-price"]'):
        pr = clean_price(sp.get_text(' ', strip=True))
        if pr:
            return pr
    m = re.search(r'\$[\d,.]*[\d]', it.get_text(' ', strip=True))
    return clean_price(m.group(0)) if m else None


def parse(fn, label):
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(io.open(fn, encoding='utf-8').read(), 'lxml')
    rows = []
    for it in soup.select('div#gridItemRoot'):
        txt = it.get_text(' ', strip=True)
        rk = None
        bdg = it.select_one('span.zg-bdg-text')
        if bdg:
            m = re.search(r'#\s*([\d,]+)', bdg.get_text())
            rk = int(m.group(1).replace(',', '')) if m else None
        asin = None
        for a in it.select('a[href*="/dp/"]'):
            m = re.search(r'/dp/([A-Z0-9]{10})', a.get('href', ''))
            if m:
                asin = m.group(1)
                break
        title = None
        for cand in it.select('div[class*="line-clamp"], span[class*="line-clamp"]'):
            t = cand.get_text(' ', strip=True)
            if t and len(t) > 20:
                title = t
                break
        if not title:
            img = it.select_one('img')
            if img and img.get('alt'):
                title = img['alt'].strip()
        rating = None
        ra = it.select_one('span.a-icon-alt, i.a-icon-star-small span, i.a-icon-star span')
        if ra:
            m = re.search(r'([\d.]+)\s*out of\s*5', ra.get_text(' ', strip=True))
            rating = float(m.group(1)) if m else None
        if rating is None:
            m = re.search(r'([\d.]+)\s*out of\s*5 stars', txt)
            rating = float(m.group(1)) if m else None
        reviews = None
        for a in it.select('a[href*="customerReviews"]'):
            m = re.search(r'([\d,]+)', a.get_text(' ', strip=True))
            if m:
                reviews = int(m.group(1).replace(',', ''))
                break
        if reviews is None:
            m = re.search(r'out of 5 stars\s*([\d,]+)', txt)
            reviews = int(m.group(1).replace(',', '')) if m else None
        rows.append({'list': label, 'rank': rk, 'asin': asin, 'title': title,
                     'price': price_from_item(it), 'rating': rating, 'reviews': reviews})
    return rows


def spearman(pairs):
    n = len(pairs)
    if n < 4:
        return None
    xs, ys = [p[0] for p in pairs], [p[1] for p in pairs]

    def rank(v):
        order = sorted(range(len(v)), key=lambda i: v[i])
        r, i = [0.0] * len(v), 0
        while i < len(order):
            j = i
            while j + 1 < len(order) and v[order[j + 1]] == v[order[i]]:
                j += 1
            avg = (i + j) / 2 + 1
            for k in range(i, j + 1):
                r[order[k]] = avg
            i = j + 1
        return r

    rx, ry = rank(xs), rank(ys)
    mx, my = mean(rx), mean(ry)
    num = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    den = (sum((a - mx) ** 2 for a in rx) * sum((b - my) ** 2 for b in ry)) ** 0.5
    return num / den if den else None


def summarize(rows, name, our_asins=()):
    rs = sorted([r for r in rows if r['price']], key=lambda r: r['rank'] or 99)
    ps = [r['price'] for r in rs]
    rv = [r['reviews'] for r in rs if r['reviews'] is not None]
    print('\n=== %s（%d 项）===' % (name, len(rows)))
    print('价格 中位 $%.2f 均值 $%.2f 区间 $%.2f~$%.2f' % (median(ps), mean(ps), min(ps), max(ps)))
    print('≤$50 %d 项(%.0f%%)  ≤$60 %d 项(%.0f%%)' % (
        sum(1 for x in ps if x <= 50), sum(1 for x in ps if x <= 50) / len(ps) * 100,
        sum(1 for x in ps if x <= 60), sum(1 for x in ps if x <= 60) / len(ps) * 100))
    if rv:
        print('评论 中位 %d 均值 %d 区间 %d~%d' % (median(rv), mean(rv), min(rv), max(rv)))
    print('Spearman(价格,排名) %+.3f   Spearman(评论,排名) %+.3f' % (
        spearman([(r['price'], r['rank']) for r in rs]) or 0,
        spearman([(r['reviews'], r['rank']) for r in rs if r['reviews'] is not None]) or 0))
    print('宽楦命中 %d 项（平均排名 %.1f）' % (
        sum(1 for r in rs if re.search(r'\bwide\b|\bwide toe box\b|\bextra wide\b', r['title'] or '', re.I)),
        mean([r['rank'] for r in rs if re.search(r'\bwide\b|\bwide toe box\b|\bextra wide\b', r['title'] or '', re.I)]) if any(
            re.search(r'\bwide\b|\bwide toe box\b|\bextra wide\b', r['title'] or '', re.I) for r in rs) else 0))
    for r in rs:
        if r['asin'] in our_asins:
            print('  ★ 我方在榜：%s #%s $%.2f %.1f★ %s 评论' % (
                r['asin'], r['rank'], r['price'], r['rating'] or 0, r['reviews']))


def resolve_outdir(product_root, label, node, archive):
    """归档目录统一在 <Product Root>/09_广告日志/05 竞品数据/01 类目榜单/<label>_<node>/<北京日>_美东<美东日><早|晚>。
    时段按美东时区判定（榜单按美东日滚动）：美东 <12 点记「早」，否则记「晚」。"""
    if archive:
        return archive
    if not product_root:
        return os.getcwd()
    from datetime import datetime, timedelta, timezone
    now_bj = datetime.now(timezone.utc) + timedelta(hours=8)
    now_et = datetime.now(timezone.utc) - timedelta(hours=5)   # 11~3 月 EST
    span = now_et.strftime('%m%d') + (u'\u65e9' if now_et.hour < 12 else u'\u665a')
    d = u'%s_\u7f8e\u4e1c%s' % (now_bj.strftime('%Y%m%d'), span)
    lab = (label or node).replace('/', '_')
    base = os.path.join(product_root, u'09_\u5e7f\u544a\u65e5\u5fd7', u'05 \u7ade\u54c1\u6570\u636e',
                        u'01 \u7c7b\u76ee\u699c\u5355', u'%s_%s' % (lab, node), d)
    # 同一时段重复抓取不覆盖：追加 _r2 / _r3 …（SKILL「竞品数据统一归档」硬要求）
    out, i = base, 1
    while os.path.isdir(out) and os.listdir(out):
        i += 1
        out = u'%s_r%d' % (base, i)
    return out


def write_source_note(outdir, node, label, allrows, urls):
    """每份快照必须带 00_数据源说明.md（SKILL「竞品数据统一归档」硬要求）。"""
    import hashlib
    from datetime import datetime, timedelta, timezone
    now_utc = datetime.now(timezone.utc)
    bj = now_utc + timedelta(hours=8)
    et = now_utc - timedelta(hours=5)
    lines = []
    for f in sorted(os.listdir(outdir)):
        fp = os.path.join(outdir, f)
        if not os.path.isfile(fp) or f.startswith('00_'):
            continue
        h = hashlib.sha256(open(fp, 'rb').read()).hexdigest()[:12]
        lines.append(u'| `%s` | %d | `%s` |' % (f, os.path.getsize(fp), h))
    nbs = sum(1 for r in allrows if r['list'] == 'best_sellers')
    nnr = sum(1 for r in allrows if r['list'] == 'new_releases')
    doc = (u'# 数据源说明 · Amazon 类目榜单快照\n\n'
           u'| 项 | 值 |\n|---|---|\n'
           u'| 类目 | %s（节点 `%s`） |\n'
           u'| 热卖榜 | %s |\n| 新品榜 | %s |\n'
           u'| 抓取时刻 | 北京 %s　＝　美东 %s |\n'
           u'| 规模 | 热卖榜 %d 项 / 新品榜 %d 项 |\n'
           u'| 抓取方式 | 651 `scripts/zg_rank_snapshot.py`（Playwright + 本机 Chrome） |\n\n'
           u'## 文件清单\n\n| 文件 | 字节 | SHA256 前 12 位 |\n|---|---|---|\n%s\n\n'
           u'## 已知缺陷\n\n'
           u'1. 价格被渲染成隐藏 `$4499` + 可见 `$ 44 99` 两段，正则直取会得 4499；本脚本按 `a-price-whole`/`a-price-fraction` 取。\n'
           u'2. 品牌列为标题首词截取，非真实 brand 字段。\n'
           u'3. 评论数取 `customerReviews` 链接文本，缺失时退回正文正则，可能错位，抽 3~5 条核对。\n'
           u'4. 榜单只是前 30/100 切片，不代表类目全量，不能据此推算整体分布。\n'
           % (label or node, node, urls.get('best_sellers', ''), urls.get('new_releases', ''),
              bj.strftime('%Y-%m-%d %H:%M'), et.strftime('%Y-%m-%d %H:%M'), nbs, nnr,
              u'\n'.join(lines)))
    io.open(os.path.join(outdir, '00_\u6570\u636e\u6e90\u8bf4\u660e.md'), 'w',
            encoding='utf-8').write(doc)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--node', required=True)
    ap.add_argument('--label', default='')
    ap.add_argument('--product-root', default='', help='产品根目录，自动推导到 09_广告日志/05 竞品数据/01 类目榜单/')
    ap.add_argument('--archive', default='', help='显式指定归档目录（优先于 --product-root）')
    ap.add_argument('--ours', default='', help='我方 ASIN，逗号分隔')
    a = ap.parse_args()

    outdir = resolve_outdir(a.product_root, a.label, a.node, a.archive)
    os.makedirs(outdir, exist_ok=True)
    print('抓取节点 %s → %s' % (a.node, outdir))
    fetch(a.node, outdir)

    allrows = []
    for key, name in [('best_sellers', '热卖榜'), ('new_releases', '新品榜')]:
        rows = parse(os.path.join(outdir, 'zg_%s.html' % key), key)
        if not rows:
            raise RuntimeError('%s 解析到 0 项，页面结构可能变了' % key)
        allrows += rows
        summarize(rows, name, set(x.strip() for x in a.ours.split(',') if x.strip()))

    io.open(os.path.join(outdir, 'zg_raw.json'), 'w', encoding='utf-8').write(
        json.dumps(allrows, ensure_ascii=False, indent=1))
    with io.open(os.path.join(outdir, '榜单明细_%d项.csv' % len(allrows)), 'w',
                 encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['榜单', '排名', 'ASIN', '价格USD', '评分', '评论数', '品牌', '标题'])
        for r in sorted(allrows, key=lambda x: (x['list'], x['rank'] or 99)):
            w.writerow(['热卖榜' if r['list'] == 'best_sellers' else '新品榜', r['rank'], r['asin'],
                        r['price'] or '', r['rating'] or '',
                        r['reviews'] if r['reviews'] is not None else '',
                        (r['title'] or '').split()[0] if r['title'] else '', r['title'] or ''])
    urls = {k: v.format(node=a.node) for k, v in NODE_URLS.items()}
    write_source_note(outdir, a.node, a.label, allrows, urls)
    print('\n完成：%d 项，已有档到 %s' % (len(allrows), outdir))


if __name__ == '__main__':
    main()
