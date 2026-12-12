"""CALL SCORE (Jack Dec 9 4:52 PM CT: "make the call bot as smart as possible about what a good coin is", no new spend).

One 0-100 score per call from free data the scan already has (DexScreener pair + RugCheck holders). Every part comes from a
measured lesson (docs/GOOD_COIN.md has the evidence):
  flow     5m buy share. Tookie buyers_lead (Oct 31, both halves); coin study Dec 9: buys/sells 5m < 1.1 rarely ran 2x.
  money    $ per trade (Tookie checklist: $50+; under $20 = micro-bot churn).
  depth    pool vs market cap. Same study: pool < 10% of mcap almost never ran 2x.
  awake    5m volume in $. Dec 9 AI trades: asleep coins (5m < $1k) 9 trades, 0 green.
  pace     5m volume vs the coin's own 1h pace. A coin speeding up vs fading.
  candle   5m change. Dec 9 calls: 5m >= +50% averaged -31.9% at 10 min, +20..50% -20.1%, < +20% -1.4%.
  late     1h change over +300%: the easy part of the move is gone.
  holders  top-10 wallets / creator holding a lot = one dump away from a rug.
  young    pair under 5 min: rug rate 35-43% in the study (small minus, never a block); fresh graduations more so.
The call bot drops calls below call_bot.min_score and copies of a coin already called (same ticker, less volume) - the
leader of a ticker swarm gets the call (Oct 27 meta backtest: leaders doubled ~2x as often, copies no better than random).
"""
import time

DEFAULTS = {"min_score": 35, "swarm_min": 30}


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def score(tok, holders=None, tape=None, brain=True):
    """(score 0-100, parts {name: points}) for one call. tape = the live stream view (aitrader.tape_view), optional."""
    t = tok or {}
    h = holders or {}
    parts = {}
    b5, s5 = _f(t.get("buys_5m")), _f(t.get("sells_5m"))
    if b5 is not None and s5 is not None and b5 + s5 > 0:
        share = b5 / (b5 + s5)   # Tookie buyers_lead (Oct 31): 60%+ buys n34 -0.3%/tr vs n24 -16.9%, both halves
        parts["flow"] = 20 if share >= 0.60 else 10 if share >= 0.55 else 0 if share >= 0.50 else -15
        v5_ = _f(t.get("vol_5m"))
        if v5_ is not None and b5 + s5 >= 10:   # Tookie 'money': $50+ a trade; under $20 = micro-bot churn (#66)
            per = v5_ / (b5 + s5)
            parts["money"] = 10 if per >= 50 else 0 if per >= 20 else -10
    liq, mc = _f(t.get("liq_usd")), _f(t.get("mcap"))
    if liq and mc:
        d = liq / mc
        parts["depth"] = 15 if d >= 0.10 else 0 if d >= 0.05 else -15
    v5, v1 = _f(t.get("vol_5m")), _f(t.get("vol_1h"))
    if v5 is not None:
        parts["awake"] = 15 if v5 >= 20000 else 10 if v5 >= 5000 else 0 if v5 >= 1000 else -25
        if v1:
            pace = v5 / (v1 / 12)
            parts["pace"] = 10 if pace >= 1.5 else 0 if pace >= 0.5 else -10
    c5 = _f(t.get("chg_5m"))
    if c5 is not None:
        # FLOOR, NOT THE CANDLE (Grok #8 Dec 10 04:48Z, Dec 9 AI trades): 5m at entry <= +3% was 20 trades -$0.53/tr vs
        # 25 trades -$2.00/tr above it (QEPE -8.9%, TITCOIN -13.6% at entry). The old +5 for 0..+20% scored the chase.
        parts["candle"] = -20 if c5 >= 50 else -10 if c5 >= 20 else 0 if c5 > 3 else 5 if c5 >= -15 else -10
    tv = tape if isinstance(tape, dict) and tape.get("live") else None
    if tv:
        # CROWD STILL ARRIVING (Grok #8 04:48Z): 40+ new buyers in 10 min = 17 trades, 6 ran +30% (QEPE 56, SHRINCS 59,
        # TITCOIN 50) vs 28 trades, 4 big without. Buyers leading the last 30 s (6+): 6 big of 17 vs 1 of 20.
        if int(tv.get("new_buyers_10m") or 0) >= 40:
            parts["crowd"] = 10
        s30 = tv.get("30s") or {}
        if int(s30.get("buyers") or 0) >= 6 and int(s30.get("buyers") or 0) > int(s30.get("sellers") or 0):
            parts["live_lead"] = 5
    fb_, fs_, fn_ = _f(t.get("flow_buy_sol")), _f(t.get("flow_sell_sol")), _f(t.get("flow_buyers"))
    if str(t.get("stage") or "") == "bonding_curve" and fb_ is not None and fs_ is not None:
        # LIVE STREAM FLOW RANKS RUNNERS (Grok #8 15:57Z, 808 curve call moments Dec 11, split halves, A's cut points on B;
        # runner = +50% peak in 60 min, base 27/26%): net SOL (bought - sold, last 3 min) <= 0 ran 12/13% vs >= 6 SOL
        # 41/45%; buyer SOL share >= 0.57 39/42% vs < 0.50 13/12%; 55+ unique buyers 40/42% vs < 27 22/20% (rug 14/19%);
        # net >= 6 AND 55+ buyers 49/53%. The old parts did not rank: Dec 11 runners ~20% at every score 50-100.
        net_ = fb_ - fs_
        parts["net_flow"] = 20 if net_ >= 6 else 10 if net_ >= 2 else 0 if net_ > 0 else -15
        if fb_ + fs_ > 0:
            sh_ = fb_ / (fb_ + fs_)
            parts["sol_share"] = 10 if sh_ >= 0.57 else 0 if sh_ >= 0.50 else -10
        if fn_ is not None:
            parts["buyers"] = 10 if fn_ >= 55 else 0 if fn_ >= 27 else -5
            if net_ >= 6 and fn_ >= 55:
                parts["crowd_in"] = 5
        if c5 is not None and c5 >= 150 and net_ <= 0:
            parts["spike_sold"] = -15   # 5m >= +153% with net <= 0 rugged 16% -> 35% (Grok)
    stage_ = str(t.get("stage") or "")
    c1raw, mcraw, ageraw = _f(t.get("chg_1h")), _f(t.get("mcap")), _f(t.get("pair_age_min"))
    # CALL FIT v2 (Dec 11, desk/callfit.py: 40 h of scan moments, H1 cuts checked on H2; +50% before -20% within 60 min):
    if stage_ == "bonding_curve":
        if mcraw is not None and mcraw < 2500:
            parts["tiny"] = -15          # curve coin under $2.5k: +50% first 6/5% of moments (dead launches)
        if c1raw is not None and c1raw < 10 and (ageraw or 0) >= 10:
            parts["flat"] = -10          # 10+ min old and not moving on the hour: runners 6/4%
        if fb_ is not None and fs_ is not None and fb_ - fs_ >= 12:
            parts["strong_money"] = 10   # 12+ SOL net bought in 3 min; with tiny/flat: 70+ band 34/33% +50 first (was 32/30)
    elif stage_ == "graduated":
        # The graduated score did not rank (70+ band 8/7% +50 first vs 11-13% mid). Young pools and live volume do:
        # with these two, 70+ 13/11% vs under 25 4/4%, +20 first 25/24% vs 8/7%, $ a little better too (both halves).
        if ageraw is not None and ageraw < 75:
            parts["young_pool"] = 10
        v5_ = _f(t.get("vol_5m"))
        if v5_ is not None and mcraw:
            if v5_ / mcraw < 0.005:
                parts["asleep"] = -15
    c1 = _f(t.get("chg_1h"))
    mc_ = _f(t.get("mcap"))
    if mc_ is not None and 0 < mc_ < 30000:
        # MICRO CAPS SWING (Jack Dec 10 7:54 AM CT): $5k -> $20k is +300% and not a top, so no 'late'/'pumped' under $30k
        c1 = None
    if t.get("dex_paid"):
        # DEX PAID (Jack Dec 10 7:56 AM CT, TOEVID19): a paid DexScreener profile = the team spent money on the coin
        parts["dex_paid"] = 10
    if c1 is not None and c1 > 300:
        parts["late"] = -10
    elif c1 is not None and c1 >= 100:
        # ALREADY PUMPED (Jack Dec 10 6:04 AM CT; pre-run study: 1h >= 100 reads -9.5%/trade capped, both halves)
        parts["pumped"] = -10
    age_ = _f(t.get("pair_age_min"))
    if str(t.get("stage") or "") == "bonding_curve" and age_ is not None and age_ < 45:
        # FRESH (PRERUN_X Dec 10: young curve coin at first sighting, X silent = +3..+8%/trade both halves; the AI reads X)
        parts["fresh"] = 15
    t10, cr = _f(h.get("top10_pct")), _f(h.get("creator_pct"))
    if (t10 is not None and t10 > 40) or (cr is not None and cr > 10):   # Tookie checklist: top 10 under 40%
        parts["holders"] = -10
    age = _f(t.get("pair_age_min"))
    if age is not None and age < 5:
        parts["young"] = -5
        # first minutes after graduation (Tookie: dev-bought grads rugged 82% in 1 h; Dec 9 graduation calls n3 -41.5% at 10 min)
        if str(t.get("stage") or "") == "graduated":
            parts["fresh_grad"] = -10
    if brain:
        # CALL BRAIN (desk/callbrain.py): learned odds of +50% before -20%, refit every 6 h; votes only once it beat the
        # hand score on both halves of the last 40 h (else shadow, see src.brain_shadow).
        try:
            from . import callbrain
            pts, active = callbrain.lift_for(t, h)
            if active and pts:
                parts["brain"] = pts
        except Exception:
            pass
    return max(0, min(100, 30 + sum(parts.values()))), parts


# CALL GRADE for the AI (Dec 11, callfit v2 on 40 h of call moments, both halves): how often calls in this score band
# went +20% / +50% before falling 20% within an hour. Information for the AI's read, never a gate.
GRADES = {
    "bonding_curve": ((70, "A", "about 1 in 2 calls like this went +20% before -20%, 1 in 3 went +50% first"),
                      (50, "B", "about 1 in 3 went +20% before -20%, 1 in 6 went +50% first"),
                      (35, "C", "about 1 in 4 went +20% before -20%, 1 in 7 went +50% first"),
                      (0, "D", "about 1 in 7 went +20% before -20%, 1 in 12 went +50% first")),
    "graduated": ((70, "A", "about 1 in 4 went +20% before -20%, 1 in 8 went +50% first"),
                  (35, "B", "about 1 in 5 went +20% before -20%, 1 in 10 went +50% first"),
                  (0, "C", "about 1 in 10 went +20% before -20%, 1 in 20 went +50% first")),
}


def grade(sc, stage):
    """('A'..'D', plain hit-rate text) for a call score, or None."""
    rows = GRADES.get(str(stage or ""))
    if sc is None or not rows:
        return None
    for lo, g, text in rows:
        if sc >= lo:
            return g, text
    return None


class Swarm:
    """Ticker swarm filter: one call per ticker per swarm_min minutes, unless the new coin has more 1h volume (the leader)."""

    def __init__(self):
        self.seen = {}

    def copy_of(self, tok, now=None, minutes=30):
        now = now or time.time()
        sym = str(tok.get("symbol") or "").strip().lower()
        if not sym:
            return None
        v1 = _f(tok.get("vol_1h")) or 0.0
        prev = self.seen.get(sym)
        if prev and prev["mint"] != tok.get("mint") and now - prev["t"] < minutes * 60 and prev["vol_1h"] >= v1:
            return prev["mint"]
        if not prev or prev["mint"] == tok.get("mint") or v1 > prev["vol_1h"] or now - prev["t"] >= minutes * 60:
            self.seen[sym] = {"mint": tok.get("mint"), "t": now, "vol_1h": v1}
        if len(self.seen) > 5000:
            cut = now - minutes * 60
            self.seen = {k: v for k, v in self.seen.items() if v["t"] >= cut}
        return None
