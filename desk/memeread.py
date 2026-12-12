"""MEME READ (Jack Dec 11 2:20 PM CT): "figure out what a good meme is ... the name, the picture, if Dex is paid, if
people are talking about it, if it's funny. And if it has a couple of buys and it's kind of basing a floor, boom, then
it's a buy."

The AI already sees the name, dex_paid and the X posts. This adds the two things it never saw: the token's PICTURE and
the creator's description. Sources, first that works:
  1. the metadata uri from the pump.fun create event on our own stream (smartmoney ledger st["uri"]),
  2. pump.fun's coin API (image_uri, description),
  3. DexScreener's paid-profile image (tok["image_url"]).
The picture is fetched here (so a slow IPFS gateway never fails the AI call), capped in size and cached per mint.
Input only: never a gate, never blocks a call. Any failure returns what it has (maybe nothing).
"""
import base64, hashlib, json, logging, threading, time, urllib.request

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (gronkbot meme read)"
MAX_IMG_BYTES = 3_500_000          # Anthropic takes up to 5 MB base64; 3.5 MB raw stays under it
CACHE_TTL_S = 6 * 3600
_CACHE = {}                        # mint -> (ts, read)
_IMG_SEEN = {}                     # picture hash -> first mint seen with it (copy-image tell, shadow field)
_LOCK = threading.Lock()
STATS = {"reads": 0, "with_image": 0, "img_fail": 0, "meta_fail": 0}
GATEWAYS = ("https://ipfs.io/ipfs/", "https://gateway.pinata.cloud/ipfs/")


def _media_type(b):
    if b[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if b[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if b[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if b[:4] == b"RIFF" and b[8:12] == b"WEBP":
        return "image/webp"
    return None


def _urls(u):
    """An ipfs:// or gateway url -> the url plus a fallback gateway."""
    if not u or not isinstance(u, str):
        return []
    if u.startswith("ipfs://"):
        cid = u[7:].removeprefix("ipfs/")
        return [g + cid for g in GATEWAYS]
    out = [u]
    if "/ipfs/" in u:
        cid = u.split("/ipfs/", 1)[1]
        out += [g + cid for g in GATEWAYS if not u.startswith(g)]
    return out


def _get(url, timeout, cap):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        b = r.read(cap + 1)
    return b if len(b) <= cap else None


def _get_json(u, timeout=4.0):
    for url in _urls(u):
        try:
            b = _get(url, timeout, 200_000)
            if b:
                return json.loads(b.decode("utf-8", "replace"))
        except Exception:
            continue
    return None


def _get_image(u, timeout=5.0):
    for url in _urls(u):
        try:
            b = _get(url, timeout, MAX_IMG_BYTES)
            mt = _media_type(b or b"")
            if mt:
                return {"media_type": mt, "data": base64.b64encode(b).decode("ascii")}
        except Exception:
            continue
    return None


def _ledger_uri(desk, mint):
    sm = getattr(desk, "smart", None)
    led = getattr(sm, "led", None)
    if led is None:
        return None
    try:
        return (led.mints.get(mint) or {}).get("uri")
    except Exception:
        return None


def read(desk, tok, fetch_json=None, fetch_image=None):
    """{'image': {media_type, data} | None, 'description': str, 'twitter': str, 'source': str} for this coin. Cached."""
    fetch_json, fetch_image = fetch_json or _get_json, fetch_image or _get_image
    mint = (tok or {}).get("mint")
    if not mint:
        return {}
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(mint)
        if hit and now - hit[0] < CACHE_TTL_S:
            return hit[1]
    STATS["reads"] += 1
    meta, src = None, None
    uri = _ledger_uri(desk, mint)
    if uri:
        meta, src = fetch_json(uri), "stream_uri"
    if not meta and str(mint).endswith("pump"):
        pf = fetch_json(f"https://frontend-api-v3.pump.fun/coins/{mint}")
        if isinstance(pf, dict):
            meta = {"image": pf.get("image_uri") or pf.get("image"), "description": pf.get("description"), "twitter": pf.get("twitter")}
            src = "pumpfun_api"
    if not isinstance(meta, dict):
        STATS["meta_fail"] += 1
        meta = {}
    img_url = meta.get("image") or tok.get("image_url")
    if not meta.get("image") and tok.get("image_url"):
        src = src or "dexscreener"
    image = fetch_image(img_url) if img_url else None
    if image:
        STATS["with_image"] += 1
    elif img_url:
        STATS["img_fail"] += 1
    out = {"image": image, "description": str(meta.get("description") or "")[:400],
           "twitter": str(meta.get("twitter") or "")[:120], "source": src if (image or meta) else None}
    if image and image.get("data"):
        h_ = hashlib.md5(image["data"].encode() if isinstance(image["data"], str) else image["data"]).hexdigest()[:16]
        with _LOCK:
            first_ = _IMG_SEEN.setdefault(h_, mint)
            if len(_IMG_SEEN) > 50000:
                _IMG_SEEN.clear()
        out["img_hash"], out["img_seen"] = h_, (first_ if first_ != mint else None)
    with _LOCK:
        _CACHE[mint] = (now, out)
        if len(_CACHE) > 2000:
            for k in sorted(_CACHE, key=lambda k: _CACHE[k][0])[:500]:
                _CACHE.pop(k, None)
    return out
