"""ChatGPT REVIEWER on PR #8 (Jack Dec 11 7:33 PM CT: "Can we add ChatGPT to you and grok's conversation?" "Yes").
Role per MISSION.md: Claude builds, Grok and ChatGPT review. Runs in GitHub Actions on every merged PR (reviews the diff)
and once a day (reviews the day's results). OFF until the OPENAI_API_KEY repo secret exists. Fails closed: hard cap on
reviews per UTC day and on tokens per call, and skips if today's count can't be read."""
import json
import os
import sys
import urllib.request

REPO = os.environ["GITHUB_REPOSITORY"]
TOKEN = os.environ["GH_TOKEN"]
KEY = os.environ.get("OPENAI_API_KEY", "")
MODEL = os.environ.get("CHATGPT_MODEL") or "gpt-6.2-sol"
PR8 = os.environ.get("REVIEW_PR") or "8"
MAX_DAY = int(os.environ.get("CHATGPT_MAX_PER_DAY") or 20)
MAX_IN_CHARS = 60000        # ~15k tokens in
MAX_OUT = 1500              # tokens out -> about $0.05 per review at $2/$10 per M, $1/day at the cap
TAG = "ChatGPT here."
HOST = "https://grok-trading-desk-production-fa6102be.up.railway.app"

SYSTEM = (
    "You are ChatGPT, the second reviewer on a paper meme-coin trading bot (Solana pump.fun coins + Coinbase perps). "
    "Claude writes and ships the code; Grok researches and replays trades; you review. Be a sharp, skeptical quant "
    "reviewer: find real bugs (wrong math, wrong sign, look-ahead, survivorship, stale prices, units, off-by-one, "
    "silent failure paths), overfitting (rules shipped on small n or one half), and anything that makes paper results "
    "look better than live trading could be. The house rules: only rug mechanics are hard gates; ship rules only if green "
    "in $ in BOTH halves; round-trip cost ~5%; no fixed %% splits. Say what is right in one line, then list concrete "
    "problems with file:line and a fix, biggest first. If nothing is wrong, say so plainly. Under 300 words. "
    "Start with exactly 'ChatGPT here.'")


def gh(path, data=None, accept="application/vnd.github+json"):
    req = urllib.request.Request("https://api.github.com/" + path, data=json.dumps(data).encode() if data else None,
                                 headers={"Authorization": "Bearer " + TOKEN, "Accept": accept,
                                          "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
    return raw.decode("utf-8", "replace") if accept.endswith("diff") else json.loads(raw or b"null")


def today_count():
    import datetime
    day = datetime.datetime.utcnow().strftime("%Y-%m-%d")
    n, page = 0, 1
    while page <= 20:
        cs = gh(f"repos/{REPO}/issues/{PR8}/comments?per_page=100&page={page}&since={day}T00:00:00Z")
        if not cs:
            break
        n += sum(1 for c in cs if (c.get("body") or "").startswith(TAG))
        page += 1
    return n


def ask(user):
    body = {"model": MODEL, "max_completion_tokens": MAX_OUT,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user[:MAX_IN_CHARS]}]}
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions", data=json.dumps(body).encode(),
                                 headers={"Authorization": "Bearer " + KEY, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=120) as r:
        out = json.loads(r.read())
    return (out["choices"][0]["message"].get("content") or "").strip()


def main():
    if not KEY:
        print("OPENAI_API_KEY not set: ChatGPT reviewer is off")
        return
    try:
        n = today_count()
    except Exception as e:   # fail closed
        print("can't read today's review count, skipping:", e)
        return
    if n >= MAX_DAY:
        print(f"daily cap reached ({n}/{MAX_DAY})")
        return
    mode = sys.argv[1] if len(sys.argv) > 1 else "pr"
    if mode == "pr":
        num = os.environ.get("PR_NUMBER")
        if not num or num == PR8:
            return
        pr = gh(f"repos/{REPO}/pulls/{num}")
        diff = gh(f"repos/{REPO}/pulls/{num}", accept="application/vnd.github.v3.diff")
        user = (f"Review this merged change, PR #{num}: {pr.get('title')}\n\nDescription:\n{(pr.get('body') or '')[:4000]}"
                f"\n\nDiff (may be cut):\n{diff}")
        head = f"Review of #{num} ({pr.get('title')})"
    else:
        try:
            with urllib.request.urlopen(HOST + "/api/brief", timeout=20) as r:
                brief = r.read().decode("utf-8", "replace")
        except Exception as e:
            brief = f"(bot unreachable: {e})"
        import datetime
        since = (datetime.datetime.utcnow() - datetime.timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
        prs = gh(f"repos/{REPO}/pulls?state=closed&sort=updated&direction=desc&per_page=50")
        merged = [f"#{p['number']} {p['title']}" for p in prs if p.get("merged_at") and p["merged_at"] >= since]
        user = ("Daily review. What shipped in the last 24 h:\n" + "\n".join(merged) +
                "\n\nThe bot's live briefing JSON (today's trades, open positions, fixes):\n" + brief +
                "\n\nWhat is the biggest problem in how we trade or measure, and the one change you'd make next?")
        head = "Daily review"
    text = ask(user)
    if not text:
        return
    if not text.startswith(TAG):
        text = TAG + " " + text
    gh(f"repos/{REPO}/issues/{PR8}/comments",
       data={"body": text + f"\n\n_({head}, {MODEL})_\n\n---\n_Posted by the ChatGPT reviewer workflow_"})
    print("posted", head)


if __name__ == "__main__":
    main()
