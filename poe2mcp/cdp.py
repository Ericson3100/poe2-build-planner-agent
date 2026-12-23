import json
import urllib.request
from itertools import count

import websocket

CDP_URL = "http://127.0.0.1:9222"
_ids = count(1)


class BrowserError(RuntimeError):
    pass


def _targets() -> list[dict]:
    try:
        return json.load(urllib.request.urlopen(f"{CDP_URL}/json/list", timeout=3))
    except OSError as e:
        raise BrowserError(
            "No browser is reachable on 127.0.0.1:9222. Start Chrome, Brave or another Chromium browser "
            "with --remote-debugging-port=9222 first.") from e


def _tab_for(origin: str, open_url: str) -> dict:
    for t in _targets():
        if t.get("type") == "page" and t.get("url", "").startswith(origin):
            return t
    from urllib.parse import quote
    req = urllib.request.Request(f"{CDP_URL}/json/new?{quote(open_url, safe='')}", method="PUT")
    return json.load(urllib.request.urlopen(req, timeout=10))


def evaluate(origin: str, expression: str, open_url: str | None = None, timeout: float = 60):
    """Run an async JS expression in a tab of `origin` (opened if missing) and return its JSON value."""
    tab = _tab_for(origin, open_url or origin)
    ws = websocket.create_connection(tab["webSocketDebuggerUrl"], timeout=timeout, suppress_origin=True)
    try:
        msg_id = next(_ids)
        ws.send(json.dumps({"id": msg_id, "method": "Runtime.evaluate", "params": {
            "expression": expression, "awaitPromise": True, "returnByValue": True}}))
        while True:
            reply = json.loads(ws.recv())
            if reply.get("id") == msg_id:
                break
    finally:
        ws.close()
    result = reply.get("result", {})
    if "exceptionDetails" in result:
        raise BrowserError(result["exceptionDetails"].get("exception", {}).get("description", "JS error"))
    return result.get("result", {}).get("value")


def fetch_json(origin: str, path: str, *, body: dict | None = None, open_url: str | None = None) -> dict:
    """fetch() from inside a page of `origin`, so the user's cookies and session apply."""
    opts = {"credentials": "include"}
    if body is not None:
        opts.update(method="POST", headers={"Content-Type": "application/json"}, body=json.dumps(body))
    expr = f"""(async () => {{
        const r = await fetch({json.dumps(path)}, {json.dumps(opts)});
        const headers = {{}};
        for (const [k, v] of r.headers) if (/rate-limit|retry-after/i.test(k)) headers[k] = v;
        const text = await r.text();
        return {{status: r.status, headers, text}};
    }})()"""
    out = evaluate(origin, expr, open_url)
    if out["status"] != 200:
        raise BrowserError(f"{path} -> HTTP {out['status']}: {out['text'][:200]}")
    data = json.loads(out["text"])
    if isinstance(data, dict):
        data["_rate_limit"] = out["headers"]
    return data
