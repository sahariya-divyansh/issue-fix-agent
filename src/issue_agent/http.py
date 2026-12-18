"""Minimal JSON-over-HTTP on top of urllib (no third-party HTTP client needed)."""

import json
import urllib.error
import urllib.request


class HTTPError(RuntimeError):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


def request_json(method: str, url: str, payload=None, headers=None, timeout: float = 120):
    data = json.dumps(payload).encode() if payload is not None else None
    hdrs = {"Accept": "application/json", "User-Agent": "issue-fix-agent"}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode()
            return json.loads(body) if body else None
    except urllib.error.HTTPError as e:
        detail = e.read().decode(errors="replace")[:500]
        raise HTTPError(f"{method} {url} -> HTTP {e.code}: {detail}", e.code) from e
    except urllib.error.URLError as e:
        raise HTTPError(f"{method} {url} failed: {e.reason}") from e
