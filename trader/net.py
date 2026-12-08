"""Tiny rate-limited JSON GET shared by the venues (stdlib only, injectable for tests)."""
import json
import threading
import time
import urllib.error
import urllib.request


class NetError(RuntimeError):
    pass


UA = "grok-trading-desk-paper/2.0"   # default urllib UA is blocked by Cloudflare-fronted APIs (DexScreener 403)


def http_get(url, headers, timeout=10):
    headers = {"User-Agent": UA, **(headers or {})}
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            body = json.load(e)
        except Exception:
            body = None
        raise NetError(f"HTTP {e.code} {str((body or {}).get('message') or (body or {}).get('error') or '')[:80]}".strip()) from None
    except Exception as e:
        raise NetError(f"{type(e).__name__}: {str(e)[:120]}") from None


class Limiter:
    def __init__(self, min_gap_s):
        self.gap = float(min_gap_s)
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self):
        with self._lock:
            d = self._last + self.gap - time.monotonic()
            if d > 0:
                time.sleep(d)
            self._last = time.monotonic()
