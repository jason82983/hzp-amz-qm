# -*- coding: utf-8 -*-
"""领星 MCP 直连取数（词库用）。

为什么要有这个脚本：
  1) 领星调用链是 help -> search -> action，直接用 action 会报 code 102
     「工具参数定义已更新，请刷新工具列表后重新调用」，每个 toolId 必须先 search；
  2) 报表返回每行 ~80 个字段，逐页直接读会把上下文撑爆，必须脚本取完后只留需要的键；
  3) 领星每个报告都返回**一行汇总行**（id / 文本为空），聚合前必须剔除，否则计数翻倍。

用法（命令行）：
    python pull_lx.py keywords --profile-id 9000000000000004 --start 2026-10-31 --end 2026-11-01 --out kw.json
    python pull_lx.py targets  --profile-id 9000000000000004 --start 2026-10-31 --end 2026-11-01 --out tgt.json

用法（模块）：
    import pull_lx
    pull_lx.pull_keywords(pid, '2026-10-31 - 2026-11-01')
"""
import argparse
import io
import json
import os
import sys
import urllib.error
import urllib.request

URL = 'https://openmcp.lingxing.com/mcp-servers/lingxing-mcp'
MCP_PATH = os.path.expanduser('~/.workbuddy/mcp.json')

_sess = {'sid': None, 'id': 0, 'searched': set()}


def _key():
    with io.open(MCP_PATH, encoding='utf-8') as fp:
        return json.load(fp)['mcpServers']['LingXing-MCP']['headers']['X-Mcp-Key']


def _post(body):
    data = json.dumps(body).encode('utf-8')
    headers = {'Content-Type': 'application/json',
               'Accept': 'application/json, text/event-stream',
               'X-Mcp-Key': _key()}
    if _sess['sid']:
        headers['Mcp-Session-Id'] = _sess['sid']
    req = urllib.request.Request(URL, data=data, headers=headers, method='POST')
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            sid = resp.headers.get('Mcp-Session-Id') or resp.headers.get('mcp-session-id')
            if sid:
                _sess['sid'] = sid
            raw = resp.read().decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:
        raise RuntimeError('HTTP %s %s' % (e.code, e.read().decode('utf-8', 'replace')[:300]))
    return _parse(raw)


def _parse(raw):
    raw = raw.strip()
    if raw[:1] in ('{', '['):
        return json.loads(raw)
    for line in raw.splitlines():
        line = line.strip()
        if line.startswith('data:'):
            p = line[5:].strip()
            if p and p != '[DONE]':
                try:
                    return json.loads(p)
                except Exception:
                    continue
    raise RuntimeError('无法解析响应: %s' % raw[:200])


def _rpc(method, params):
    _sess['id'] += 1
    return _post({'jsonrpc': '2.0', 'id': _sess['id'], 'method': method, 'params': params})


def init():
    if _sess['sid']:
        return
    _rpc('initialize', {'protocolVersion': '2024-11-05', 'capabilities': {},
                        'clientInfo': {'name': 'wb-651-kwlib', 'version': '1.0'}})
    try:
        _post({'jsonrpc': '2.0', 'method': 'notifications/initialized', 'params': {}})
    except Exception:
        pass


def _search(tool_id):
    if tool_id in _sess['searched']:
        return
    init()
    _rpc('tools/call', {'name': 'search', 'arguments': {'toolId': tool_id}})
    _sess['searched'].add(tool_id)


RETRY_MARKS = ('429', '并发已达上限', 'Too Many Requests', '503', '502')


def _retryable(err):
    txt = str(err)
    return any(m in txt for m in RETRY_MARKS)


def action(tool_id, params, retries=6):
    """调用 action；遇领星 429（该工具并发达上限）/ 502 / 503 走指数退避重试。
    2026-11-03 {Code} 指令 25 实测：逐日循环时偶发 429，退避后恢复正常。"""
    last = None
    for i in range(retries):
        try:
            return _action_once(tool_id, params)
        except RuntimeError as e:
            if not _retryable(e) or i == retries - 1:
                raise
            last = e
            wait = min(2 ** i, 30)
            print('  [retry] %s 第 %d 次，%ds 后重试' % (str(e)[:80].replace('\n', ' '), i + 1, wait))
            import time
            time.sleep(wait)
    if last:
        raise last


def _action_once(tool_id, params):
    init()
    _search(tool_id)
    res = _rpc('tools/call', {'name': 'action',
                              'arguments': {'toolId': tool_id, 'params': params}})
    result = res.get('result') or {}
    if result.get('isError'):
        txt = ''.join(c.get('text', '') for c in result.get('content') or [])
        raise RuntimeError('领星拒绝：%s' % txt[:300])
    txt = ''.join(c.get('text', '') for c in result.get('content') or [])
    if not txt.strip():
        raise RuntimeError('空响应')
    obj = json.loads(txt)
    inner = obj.get('data', obj)
    # code 语义不统一：报表类接口成功是 1，get_multi_platform_shop_list 等基础接口成功是 0，
    # 故只把明确的失败码当失败，0/1/None 一律放行，再由调用方按 success/data 字段判真假。
    if inner.get('success') is False or inner.get('code') not in (0, 1, '0', '1', None):
        raise RuntimeError('领星返回失败: %s' % json.dumps(inner, ensure_ascii=False)[:300])
    return inner


def num(v, default=0.0):
    if v is None:
        return default
    try:
        return float(str(v).replace(',', '').replace('$', '').strip())
    except Exception:
        return default


def _paged(tool_id, base, key_field, page_size=100, max_page=40, length_as_str=False):
    """翻页取数；剔除汇总行（key_field 为空）；按 key_field 去重（领星分页有边界重复行）。
    length_as_str：ad_campaign_targeting_report 的 length 在 schema 里是 string，
    传整数会触发 code 102，必须按字符串传。"""
    out = {}
    for page in range(1, max_page + 1):
        p = dict(base)
        p['page'] = page
        p['length'] = str(page_size) if length_as_str else page_size
        d = action(tool_id, p)
        rows = d.get('data') or []
        new = 0
        for row in rows:
            k = (row.get(key_field) or '').strip()
            if not k:          # 汇总行
                continue
            if k in out:
                continue
            out[k] = row
            new += 1
        if len(rows) < page_size or new == 0:
            break
    return out


def pull_keywords(profile_id, date_range, window_days=14):
    """已投关键词清单（含零曝光词）。返回 {'source','pulled_at','window_days','keywords':[...]}"""
    rows = _paged('ad_campaign_keyword_report', {
        'report_date': date_range, 'profile_ids': [profile_id],
        'sort_field': 'impressions', 'sort_type': 'desc', 'group_type': 'keyword_text',
    }, key_field='keyword_text')
    kws = {}
    for k, row in rows.items():
        kws[k.lower()] = {
            'keyword': row.get('keyword_text'),
            'count': row.get('keyword_count'),
            'impr': num(row.get('impressions')),
            'clicks': num(row.get('clicks')),
            'orders': num(row.get('orders')),
            'spends': num(row.get('spends')),
            'sales': num(row.get('sales')),
        }
    import datetime
    return {'source': 'LingXing MCP / ad_campaign_keyword_report',
            'pulled_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
            'window_days': window_days, 'keywords': kws}


def pull_targets(profile_id, date_range, window_days=14):
    """商品投放（竞品 ASIN）表现：曝光/点击/出单/花费/销售额。
    注意 length 必须传字符串、sponsored_type 必传，否则报 code 102。"""
    rows = _paged('ad_campaign_targeting_report', {
        'report_date': date_range, 'profile_ids': [profile_id],
        'sort_field': 'impressions', 'sort_type': 'desc',
        'with_ring': 0, 'sponsored_type': ['sp'],
    }, key_field='exp_value', length_as_str=True)
    out = {}
    for asin, row in rows.items():
        out[asin] = {
            'asin': asin,
            'title': row.get('asin_title'),
            'price': row.get('asin_price'),
            'stars': row.get('asin_stars'),
            'reviews': row.get('asin_review_count'),
            'adgroup': row.get('ad_group_name'),
            'campaign': row.get('campaign_name'),
            'bid': num(row.get('bid')),
            'state': row.get('state'),
            'impr': num(row.get('impressions')),
            'clicks': num(row.get('clicks')),
            'orders': num(row.get('orders')),
            'spends': num(row.get('spends')),
            'sales': num(row.get('sales')),
        }
    import datetime
    return {'source': 'LingXing MCP / ad_campaign_targeting_report',
            'pulled_at': datetime.datetime.now().strftime('%Y-%m-%d %H:%M'),
            'window_days': window_days, 'targets': out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('what', choices=('keywords', 'targets'))
    ap.add_argument('--profile-id', required=True)
    ap.add_argument('--start', required=True)
    ap.add_argument('--end', required=True)
    ap.add_argument('--window-days', type=int, default=14)
    ap.add_argument('--out', required=True)
    a = ap.parse_args()
    rng = '%s - %s' % (a.start, a.end)
    fn = pull_keywords if a.what == 'keywords' else pull_targets
    data = fn(int(a.profile_id), rng, a.window_days)
    with io.open(a.out, 'w', encoding='utf-8') as fp:
        json.dump(data, fp, ensure_ascii=False, indent=1)
    n = len(data.get('keywords') or data.get('targets'))
    print('已写入 %s：%d 条' % (a.out, n))


if __name__ == '__main__':
    sys.exit(main())
