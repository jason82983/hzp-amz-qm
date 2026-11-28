# -*- coding: utf-8 -*-
"""领星 MCP streamable-http 轻量客户端（脚本直连，零对话上下文消耗）"""
import json, os, sys, time
import urllib.request, urllib.error

CFG = json.load(open(os.path.expanduser(r"~\.workbuddy\mcp.json"), encoding="utf-8"))
S = CFG["mcpServers"]["LingXing-MCP"]
URL = S["url"]
KEY = S["headers"]["X-Mcp-Key"]

BASE_H = {
    "X-Mcp-Key": KEY,
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


class LX:
    def __init__(self):
        self.sid = None
        self.rpc = 0
        self._init()

    def _post(self, payload, extra=None):
        h = dict(BASE_H)
        if extra:
            h.update(extra)
        req = urllib.request.Request(URL, data=json.dumps(payload).encode(), headers=h, method="POST")
        try:
            r = urllib.request.urlopen(req, timeout=180)
        except urllib.error.HTTPError as ex:
            body = ex.read().decode("utf-8", "replace")[:800]
            raise RuntimeError(f"HTTP {ex.code}: {body}") from None
        sid = r.headers.get("Mcp-Session-Id") or r.headers.get("mcp-session-id")
        if sid:
            self.sid = sid
        ctype = (r.headers.get("Content-Type") or "").lower()
        raw = r.read().decode("utf-8", "replace")
        if "text/event-stream" in ctype:
            out = None
            for line in raw.splitlines():
                if line.startswith("data:"):
                    try:
                        obj = json.loads(line[5:].strip())
                    except Exception:
                        continue
                    if obj.get("id") == payload.get("id"):
                        out = obj
            return out
        try:
            return json.loads(raw)
        except Exception:
            return None

    def _init(self):
        r = self._post({
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                       "clientInfo": {"name": "wb651", "version": "1.0"}},
        })
        ex = {"Mcp-Session-Id": self.sid} if self.sid else None
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"}, ex)
        self.hdr = ex

    def call(self, name, args, retry=3):
        for k in range(retry):
            self.rpc += 1
            rid = 1000 + self.rpc
            try:
                r = self._post({"jsonrpc": "2.0", "id": rid, "method": "tools/call",
                                "params": {"name": name, "arguments": args}}, self.hdr)
            except RuntimeError as e:
                if k == retry - 1:
                    raise
                time.sleep(2 + 3 * k)
                continue
            if not r:
                if k == retry - 1:
                    raise RuntimeError("empty response")
                time.sleep(2)
                continue
            if "error" in r:
                raise RuntimeError(json.dumps(r["error"], ensure_ascii=False)[:600])
            res = r.get("result", {})
            out = []
            for c in res.get("content", []):
                if c.get("type") == "text":
                    out.append(c.get("text", ""))
            txt = "\n".join(out)
            try:
                return json.loads(txt)
            except Exception:
                return {"_raw": txt, "isError": res.get("isError")}
        return None


if __name__ == "__main__":
    lx = LX()
    print("session:", lx.sid)
    r = lx.call("ad_campaign_report", {
        "profile_ids": ["9000000000000016"],
        "report_date": "2026-10-19 - 2026-11-01",
        "page": 1, "length": 200,
        "sort_field": "spends", "sort_type": "desc",
    })
    d = (r or {}).get("data") or {}
    print("recordsFiltered", d.get("recordsFiltered"), "rows", len(d.get("data") or []))
