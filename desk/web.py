"""Dashboard + JSON API on $PORT: /  /api/summary  /health  /api/audit/verify"""
import json, urllib.parse, logging, signal, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from . import clock

log = logging.getLogger("desk.web")

PAGE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Paper Desk</title><style>
:root{--bg:#0f1115;--card:#181b22;--mut:#8a93a6;--txt:#e9edf5;--g:#22c55e;--r:#ef4444;--y:#eab308}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:16px/1.4 -apple-system,system-ui,Segoe UI,Roboto,sans-serif}
.w{max-width:720px;margin:0 auto;padding:14px}.card{background:var(--card);border-radius:14px;padding:14px;margin:10px 0}
.row{display:flex;justify-content:space-between;gap:8px;align-items:center}.mut{color:var(--mut);font-size:13px}
.big{font-size:34px;font-weight:700}.g{color:var(--g)}.r{color:var(--r)}.pill{padding:4px 10px;border-radius:99px;font-weight:700;font-size:13px}
.grid{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;text-align:center}.grid b{display:block;font-size:20px}
.item{padding:9px 0;border-top:1px solid #262a33}.item:first-child{border-top:0}a{color:var(--txt);text-decoration:none;font-weight:600}
h3{margin:0 0 6px;font-size:15px;color:var(--mut);font-weight:600;text-transform:uppercase;letter-spacing:.04em}svg{width:100%;height:120px}
</style></head><body><div class="w">
<div class="card"><div class="row"><span class="pill" id="st">…</span><span class="mut">PAPER MONEY · <span id="upd"></span></span></div>
<div id="lock" class="mut" style="margin-top:6px"></div>
<div class="big" id="bal">$–</div><div id="today"></div></div>
<div class="card"><div class="row"><h3 style="margin:0">Today's loss vs budget</h3><span id="bud" class="mut"></span></div>
<div style="background:#262a33;border-radius:99px;height:10px;margin-top:8px;overflow:hidden"><div id="bar" style="height:10px;width:0;background:var(--g);border-radius:99px"></div></div>
<div id="budnote" class="mut" style="margin-top:6px"></div></div>
<div class="card grid"><div><b id="wr">–</b><span class="mut">win rate</span></div><div><b id="nt">–</b><span class="mut">trades today</span></div><div><b id="tot">–</b><span class="mut">all-time</span></div></div>
<div class="card"><h3>Balance</h3><svg id="ch" viewBox="0 0 300 120" preserveAspectRatio="none"></svg></div>
<div class="card"><h3>Open trades</h3><div id="open"></div></div>
<div class="card"><h3>Recent trades</h3><div id="recent"></div></div>
<div class="card"><h3>What it's learning <span id="prof" class="mut"></span></h3><div id="learn"></div></div>
<div class="card"><h3>Is it getting better?</h3><div id="prog"></div>
<div class="mut" style="margin-top:10px">Equity curve (account balance)</div><svg id="peq" viewBox="0 0 300 120" preserveAspectRatio="none"></svg>
<div class="mut" style="margin-top:6px">Rolling expectancy: avg $ per trade over the last 25 closed trades</div><svg id="pre" viewBox="0 0 300 120" preserveAspectRatio="none"></svg>
<div id="pdet"></div></div>
<div class="card"><h3>Revival strategy <span class="mut">paper · older memecoins picking back up</span></h3><div id="rev"></div></div>
<div class="card"><h3>Coins it's watching</h3><div id="watch"></div></div>
<div class="mut" style="text-align:center;padding:10px">Simulated trades only. No real money, wallet or orders. Auto-refreshes every 10s.</div>
</div><script>
const $=id=>document.getElementById(id),usd=x=>(x<0?"-":"")+"$"+Math.abs(x).toFixed(2),sg=x=>x>0?"g":x<0?"r":"";
const px=x=>x==null?"–":x<0.001?x.toPrecision(3):x.toPrecision(4);
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
async function load(){try{const d=await (await fetch("/api/summary",{cache:"no-store"})).json();
const st=$("st");st.textContent=d.status;st.style.background=d.status=="SCANNING"?"#14532d":d.status=="LOCKED"?"#7f1d1d":"#713f12";
$("lock").textContent=d.lock_reason?("Locked: "+d.lock_reason):"";$("upd").textContent=d.updated_local;
$("bal").textContent=usd(d.balance);$("today").innerHTML=`<span class="${sg(d.today_pnl)}">${d.today_pnl>=0?"+":""}${usd(d.today_pnl)} today (${d.today_pnl_pct}%)</span>`;
const b=d.daily_loss_budget||{};const pct=Math.min(100,b.used_pct_of_budget||0);
$("bud").textContent=`${usd(b.used_usd||0)} of ${usd(b.limit_usd||0)} (${b.limit_pct}%)`;
const bar=$("bar");bar.style.width=pct+"%";bar.style.background=pct>=100?"#ef4444":pct>=60?"#eab308":"#22c55e";
$("budnote").textContent=b.breached?(b.lock_enabled?"Over the daily loss budget - desk locked.":"Over the daily loss budget - still trading (paper, lock off)."):(b.lock_enabled?"Desk locks at the budget.":"Lock is off (paper): keeps trading past the budget.");
$("wr").textContent=d.win_rate==null?"–":d.win_rate+"%";$("nt").textContent=d.trades_today;$("tot").innerHTML=`<span class="${sg(d.total_pnl)}">${usd(d.total_pnl)}</span>`;
const h=d.equity_history.map(p=>p.equity);if(h.length>1){const mn=Math.min(...h),mx=Math.max(...h),rg=(mx-mn)||1;
const pts=h.map((v,i)=>`${(i/(h.length-1)*300).toFixed(1)},${(112-(v-mn)/rg*104).toFixed(1)}`).join(" ");
$("ch").innerHTML=`<polyline fill="none" stroke="${h[h.length-1]>=h[0]?"#22c55e":"#ef4444"}" stroke-width="2" points="${pts}"/><text x="2" y="10" fill="#8a93a6" font-size="9">${usd(mx)}</text><text x="2" y="118" fill="#8a93a6" font-size="9">${usd(mn)}</text>`}
$("open").innerHTML=d.open.length?d.open.map(o=>`<div class="item"><div class="row"><a href="${esc(o.url)}" target="_blank">${esc(o.symbol)}</a>${o.strategy&&o.strategy!=="pump"?` <span class="mut">[${esc(o.strategy)}]</span>`:""}<span class="${sg(o.pnl_usd)}">${usd(o.pnl_usd)} (${o.pnl_pct}%)</span></div>
<div class="mut">${usd(o.size_usd)} · ${o.minutes_open}m open · ${o.trail_armed?"🟢 trailing stop "+px(o.trail_stop):"stop "+px(o.stop)+" · trail arms at "+px(o.trail_arms_at)}</div></div>`).join(""):'<div class="mut">None right now</div>';
$("recent").innerHTML=d.recent.length?d.recent.map(t=>`<div class="item"><div class="row"><a href="${esc(t.url)}" target="_blank">${esc(t.symbol)}</a><span class="${sg(t.pnl_usd)}">${t.pnl_usd>=0?"+":""}${usd(t.pnl_usd)}</span></div><div class="mut">${esc(t.reason)} · ${esc(t.closed_local)}</div></div>`).join(""):'<div class="mut">No closed trades yet</div>';
const L=d.learning||{};const tbl=(title,rows)=>`<div class="mut" style="margin-top:8px">${title}</div>`+(rows&&rows.length?rows.map(r=>`<div class="item"><div class="row"><span>${esc(r.group.replace("_"," "))}</span><span class="${sg(r.pnl_usd)}">${r.pnl_usd>=0?"+":""}${usd(r.pnl_usd)}</span></div><div class="mut">${r.trades} trade${r.trades==1?"":"s"} · win ${r.win_rate==null?"–":r.win_rate+"%"}${r.avg_hold_min!=null?" · avg hold "+r.avg_hold_min+"m":""}</div></div>`).join(""):'<div class="mut">No closed trades yet</div>');
$("prof").textContent=d.profile?("· "+d.profile+" mode"):"";$("learn").innerHTML=tbl("By coin type",L.by_coin_type)+tbl("By exit reason",L.by_exit_reason);
(()=>{const P=d.progress;if(!P||P.error){$("prog").innerHTML='<div class="mut">Scorecard unavailable</div>';return}
const W=P.windows,T=P.trend;const icon={improving:"📈 Improving",worse:"📉 Worse",flat:"➡️ Flat"}[T.verdict]||"⏳ Not enough trades yet";
const pf=x=>x==null?"–":x==="inf"?"∞":x.toFixed(2);const m=x=>x==null?"–":(x>=0?"+":"-")+"$"+Math.abs(x).toFixed(2);
const wl=(lab,w)=>w.trades?`<div class="item"><div class="row"><span>${lab}</span><span class="${sg(w.expectancy_usd)}">${m(w.expectancy_usd)}/trade</span></div>
<div class="mut">${w.trades} trades · win ${w.win_rate}% · avg win ${m(w.avg_win_usd)} vs avg loss ${m(w.avg_loss_usd)} · PF ${pf(w.profit_factor)} · max DD $${(w.max_drawdown_usd||0).toFixed(2)}</div></div>`:`<div class="item"><div class="row"><span>${lab}</span><span class="mut">no closed trades</span></div></div>`;
let h=`<div style="font-size:22px;font-weight:700">${icon}</div><div class="mut">${T.delta_expectancy_usd!=null?`Last 25 avg ${m(T.last.expectancy_usd)}/trade vs previous 25 ${m(T.previous.expectancy_usd)}/trade`:`Last 25: ${T.last.trades} trades · the 25 before: ${T.previous.trades} (need ${T.min_trades_each}+ in each)`}</div>`;
h+=`<div class="mut" style="margin-top:6px">Settings version now: <code>${esc(P.config_version)}</code></div>`;
const R=P.rounds||{};const cur=R.current;const rt=R.round_trend||{};const ic=v=>({improving:"📈 Improving",worse:"📉 Worse",flat:"➡️ Flat"}[v]||"⏳ Not enough rounds yet");
if(cur){h=`<div style="font-size:22px;font-weight:700">Round ${esc(cur.label)} · ${esc(cur.progress)} closed</div>
<div>P&amp;L <b class="${sg(cur.pnl_usd)}">${m(cur.pnl_usd)}</b> on $100 · win ${cur.win_rate==null?"–":cur.win_rate+"%"} · avg ${m(cur.expectancy_usd)}/trade</div>
<div class="mut" style="margin-top:4px">Round-over-round: ${ic(rt.verdict)}${rt.delta_expectancy_usd!=null?` — latest finished ${esc(rt.latest_round)} avg ${m(rt.latest_expectancy_usd)}/trade vs earlier ${m(rt.previous_expectancy_usd)}/trade`:` (${esc(rt.detail||"")})`}</div>
<div class="mut">25-trade trend: ${icon}</div>`+h.slice(h.indexOf('<div class="mut" style="margin-top:6px">Settings'));
if(R.rounds&&R.rounds.length){h+=`<div style="overflow-x:auto;margin-top:8px"><table style="width:100%;border-collapse:collapse;font-size:14px"><tr class="mut"><th style="text-align:left">Round</th><th>Closed</th><th>P&amp;L on $100</th><th>Win</th><th>Avg/trade</th><th>PF</th></tr>`+R.rounds.map(x=>`<tr style="border-top:1px solid #262a33${x===cur?";font-weight:700":""}"><td>${esc(x.label)}${x===cur&&!x.finished?" ◀":""}</td><td style="text-align:center">${esc(x.progress)}</td><td style="text-align:center" class="${sg(x.pnl_usd)}">${m(x.pnl_usd)}</td><td style="text-align:center">${x.win_rate==null?"–":x.win_rate+"%"}</td><td style="text-align:center">${m(x.expectancy_usd)}</td><td style="text-align:center">${pf(x.profit_factor)}</td></tr>`).join("")+`</table></div>`+(R.source==="inferred"?`<div class="mut">Rounds grouped by ${R.size||100} closed trades (round tags not stored yet).</div>`:(R.rounds.some(x=>!x.tagged)?`<div class="mut">pre-N = before round tags, grouped by ${R.size||100}.</div>`:""));}}
h+=wl("Last 10",W.last_10)+wl("Last 25",W.last_25)+wl("Last 50",W.last_50)+wl("All-time",W.all_time);
const gt=(title,rows)=>rows&&rows.length?`<div class="mut" style="margin-top:8px">${title}</div>`+rows.map(r=>`<div class="item"><div class="row"><span>${esc(String(r.group).replace("_"," "))}</span><span class="${sg(r.pnl_usd)}">${m(r.pnl_usd)}</span></div><div class="mut">${r.trades} trades · win ${r.win_rate}% · avg ${m(r.expectancy_usd)}/trade · PF ${pf(r.profit_factor)}</div></div>`).join(""):"";
h+=gt("By day (Chicago)",(P.by_day||[]).slice().reverse())+gt("By settings version",P.by_config_version)+gt("By coin type",P.by_coin_type)+gt("By exit reason",P.by_exit_reason);
h+=gt("By strategy",P.by_strategy);
$("prog").innerHTML=h;
const line=(id,vals,zero)=>{const el=$(id);if(!vals||vals.length<2){el.innerHTML='<text x="4" y="60" fill="#8a93a6" font-size="11">Not enough data yet</text>';return}
let mn=Math.min(...vals),mx=Math.max(...vals);if(zero){mn=Math.min(mn,0);mx=Math.max(mx,0)}const rg=(mx-mn)||1;
const y=v=>(112-(v-mn)/rg*104).toFixed(1);const pts=vals.map((v,i)=>`${(i/(vals.length-1)*300).toFixed(1)},${y(v)}`).join(" ");
const zl=zero?`<line x1="0" x2="300" y1="${y(0)}" y2="${y(0)}" stroke="#3a4050" stroke-dasharray="4 3"/>`:"";
const last=vals[vals.length-1];el.innerHTML=zl+`<polyline fill="none" stroke="${(zero?last>=0:last>=vals[0])?"#22c55e":"#ef4444"}" stroke-width="2" points="${pts}"/><text x="2" y="10" fill="#8a93a6" font-size="9">${zero?m(mx):usd(mx)}</text><text x="2" y="118" fill="#8a93a6" font-size="9">${zero?m(mn):usd(mn)}</text>`};
line("peq",(P.equity_curve||[]).map(p=>p.equity),false);line("pre",(P.rolling_expectancy||[]).map(p=>p.expectancy_usd),true);})();
$("watch").innerHTML=d.watch.length?d.watch.map(w=>`<div class="item"><div class="row"><a href="${esc(w.url)}" target="_blank">${esc(w.symbol)}</a><span class="mut">${w.chg_1h==null?"":(w.chg_1h>0?"+":"")+w.chg_1h+"% 1h"}</span></div><div class="mut">${esc(w.plain)}</div></div>`).join(""):'<div class="mut">First scan running…</div>';
}catch(e){$("st").textContent="OFFLINE"}}
load();setInterval(load,10000);
(()=>{const R=d.revival;const el=$("rev");if(!el)return;if(!R||R.error){el.innerHTML='<div class="mut">Revival unavailable</div>';return}
const L=R.last_scan||{};const U=L.universe||{};
let h=`<div class="mut">Last scan #${esc(L.scan??"–")}: ${U.discovered??0} discovered · ${L.in_universe??0} in universe (age ≥3d, liq ≥$50k, mcap $500k–$100M) · ${L.candidates??0} candidates · ${R.open_positions||0} open · exposure $${(R.exposure_usd||0).toFixed(2)} / budget $${(R.budget_usd||0).toFixed(2)}</div>`;
const ex=R.exits||{};h+=`<div class="mut">Exits: stop ${ex.stop_pct}% · trail arms +${ex.activation_pct}%, gives back ${ex.trail_pct}% · time stop ${ex.time_stop_minutes}m · X sentiment: ${esc((R.x_sentiment||{}).status||"disabled")}</div>`;
h+=(L.top||[]).map(t=>`<div class="item"><div class="row"><a href="${esc(t.url)}" target="_blank">${esc(t.symbol)}</a><span class="mut">${esc(t.verdict)}</span></div><div class="mut">${esc((t.reasons||[]).join("; "))} · age ${t.age_days??"?"}d · liq ${t.liq?("$"+Math.round(t.liq/1000)+"k"):"?"} · mcap ${t.mcap?("$"+(t.mcap/1e6).toFixed(2)+"M"):"?"} · 1h ${t.chg_1h==null?"?":t.chg_1h+"%"} · social ${t.social_score}</div></div>`).join("");
el.innerHTML=h;})();
</script></body></html>"""


def make_handler(desk):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype="application/json"):
            b = body if isinstance(body, bytes) else body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            path = self.path.split("?")[0]
            try:
                if path == "/":
                    return self._send(200, PAGE, "text/html; charset=utf-8")
                if path == "/api/summary":
                    return self._send(200, json.dumps(desk.summary(), default=str))
                if path == "/health":
                    ok = True
                    try:
                        desk.db.one("SELECT 1 AS ok")
                    except Exception:
                        ok = False
                    return self._send(200 if ok else 503, json.dumps({"ok": ok, "paper": True, "db": desk.db.kind,
                                                                      "last_scan": desk.last_scan, "now": clock.iso()}))
                if path == "/api/trades":
                    rows = desk.db.trades("1=1", order="opened_at DESC", limit=5000)
                    return self._send(200, json.dumps(rows, default=str))
                if path == "/api/path":
                    tid = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("trade_id", [""])[0]
                    return self._send(200, json.dumps(desk.paths.path(tid), default=str))
                if path == "/api/replay":
                    from .tuner import ExitTuner
                    closed = [t for t in desk.db.trades("status='closed'", order="closed_at ASC", limit=5000)
                              if (t.get("profile") or "learning") != "strict"]
                    return self._send(200, json.dumps(ExitTuner(desk.tuner).review(closed, apply=False), default=str))
                if path == "/api/audit/verify":
                    ok, msg = desk.audit.verify()
                    return self._send(200, json.dumps({"ok": ok, "detail": msg}))
                return self._send(404, json.dumps({"error": "not found"}))
            except Exception as e:
                log.exception("request failed")
                return self._send(500, json.dumps({"error": str(e)[:200]}))

        def log_message(self, *a):
            pass
    return H


def serve(desk, port):
    srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(desk))
    srv.daemon_threads = True
    log.info("dashboard on :%s", port)

    def _term(*_):
        log.info("SIGTERM: shutting down (releases the leader lock)")
        desk.stop_event.set()
        threading.Thread(target=srv.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, _term)
    signal.signal(signal.SIGINT, _term)
    srv.serve_forever()
    srv.server_close()
    desk.db.close()
