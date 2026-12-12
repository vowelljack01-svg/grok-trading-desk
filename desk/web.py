"""Dashboard + JSON API on $PORT: /  /api/summary  /health  /api/audit/verify"""
import json, urllib.parse, logging, signal, threading, time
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
<div class="big" id="bal">$–</div><div id="headline" class="mut"></div></div>
<div class="card"><h3>Rounds: are we improving round after round?</h3><div id="rcmp"></div></div>
<div class="card grid"><div><b id="wr">–</b><span class="mut">win rate (this round)</span></div><div><b id="nt">–</b><span class="mut">closed (this round)</span></div><div><b id="tot">–</b><span class="mut">avg $/trade (this round)</span></div></div>
<div class="card"><h3>Balance</h3><svg id="ch" viewBox="0 0 300 120" preserveAspectRatio="none"></svg></div>
<div class="card"><h3>Open trades</h3><div id="open"></div></div>
<div class="card"><h3>Recent trades</h3><div id="recent"></div></div>
<div class="card"><h3>What it's learning <span id="prof" class="mut"></span></h3><div id="learn"></div></div>
<div class="card"><h3>Scorecard: is it getting better? <span class="mut">this round</span></h3><div id="prog"></div>
<div class="mut" style="margin-top:10px">Equity curve (account balance, resets to the round start each round: $100 through R5, $500 from R6)</div><svg id="peq" viewBox="0 0 300 120" preserveAspectRatio="none"></svg>
<div class="mut" style="margin-top:6px">Rolling expectancy: avg $ per trade over the last 25 closed trades (can span rounds)</div><svg id="pre" viewBox="0 0 300 120" preserveAspectRatio="none"></svg>
<div id="pdet"></div></div>
<div class="card"><h3>Cumulative (all rounds / calendar day)</h3><div id="cum"></div></div>
<div class="card"><div class="row"><h3 style="margin:0">Daily loss budget (calendar day)</h3><span id="bud" class="mut"></span></div>
<div style="background:#262a33;border-radius:99px;height:10px;margin-top:8px;overflow:hidden"><div id="bar" style="height:10px;width:0;background:var(--g);border-radius:99px"></div></div>
<div id="budnote" class="mut" style="margin-top:6px"></div></div>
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
(()=>{const h=d.headline;if(h&&!h.error){$("bal").innerHTML=`${esc(h.label)}: ${usd(h.balance)} <span class="${sg(h.pnl_usd)}" style="font-size:.6em">(${h.pnl_usd>=0?"+":"-"}$${Math.abs(h.pnl_usd).toFixed(2)} on $${Math.round(h.start_balance)} start)</span>`;$("headline").innerHTML=`${esc(h.progress)} trades · resets to $0 next round`+(h.all_time_pnl_usd==null?"":` · <b>all rounds: <span class="${sg(h.all_time_pnl_usd)}">${h.all_time_pnl_usd>=0?"+":"-"}$${Math.abs(h.all_time_pnl_usd).toFixed(2)}</span></b>`);}else{$("bal").textContent=usd(d.balance);$("headline").innerHTML=``}})();
const b=d.daily_loss_budget||{};const pct=Math.min(100,b.used_pct_of_budget||0);
$("bud").textContent=`${usd(b.used_usd||0)} of ${usd(b.limit_usd||0)} (${b.limit_pct}%)`;
const bar=$("bar");bar.style.width=pct+"%";bar.style.background=pct>=100?"#ef4444":pct>=60?"#eab308":"#22c55e";
$("budnote").textContent=b.breached?(b.lock_enabled?"Over the daily loss budget - desk locked.":"Over the daily loss budget - still trading (paper, lock off)."):(b.lock_enabled?"Desk locks at the budget.":"Lock is off (paper): keeps trading past the budget.");
(()=>{const cm=(((d.progress||{}).current_round)||{}).metrics||{};const hh=d.headline||{};$("wr").textContent=cm.win_rate==null?"–":cm.win_rate+"%";$("nt").textContent=hh.progress||(cm.trades??"–");$("tot").innerHTML=`<span class="${sg(cm.expectancy_usd)}">${cm.expectancy_usd==null?"–":(cm.expectancy_usd>=0?"+":"-")+"$"+Math.abs(cm.expectancy_usd).toFixed(2)}</span>`;})();
const h=d.equity_history.map(p=>p.equity);if(h.length>1){const mn=Math.min(...h),mx=Math.max(...h),rg=(mx-mn)||1;
const pts=h.map((v,i)=>`${(i/(h.length-1)*300).toFixed(1)},${(112-(v-mn)/rg*104).toFixed(1)}`).join(" ");
$("ch").innerHTML=`<polyline fill="none" stroke="${h[h.length-1]>=h[0]?"#22c55e":"#ef4444"}" stroke-width="2" points="${pts}"/><text x="2" y="10" fill="#8a93a6" font-size="9">${usd(mx)}</text><text x="2" y="118" fill="#8a93a6" font-size="9">${usd(mn)}</text>`}
$("open").innerHTML=d.open.length?d.open.map(o=>`<div class="item"><div class="row"><a href="${esc(o.url)}" target="_blank">${esc(o.symbol)}</a>${o.strategy&&o.strategy!=="pump"?` <span class="mut">[${esc(o.strategy)}]</span>`:""}<span class="${sg(o.pnl_usd)}">${usd(o.pnl_usd)} (${o.pnl_pct}%)</span></div>
<div class="mut">${usd(o.size_usd)} · ${o.minutes_open}m open · ${o.trail_armed?"🟢 trailing stop "+px(o.trail_stop):"stop "+px(o.stop)+" · trail arms at "+px(o.trail_arms_at)}</div></div>`).join(""):'<div class="mut">None right now</div>';
$("recent").innerHTML=d.recent.length?d.recent.map(t=>`<div class="item"><div class="row"><a href="${esc(t.url)}" target="_blank">${esc(t.symbol)}</a><span class="${sg(t.pnl_usd)}">${t.pnl_usd>=0?"+":""}${usd(t.pnl_usd)}</span></div><div class="mut">${esc(t.reason)} · ${esc(t.closed_local)}</div></div>`).join(""):'<div class="mut">No closed trades yet</div>';
const L=d.learning||{};const tbl=(title,rows)=>`<div class="mut" style="margin-top:8px">${title}</div>`+(rows&&rows.length?rows.map(r=>`<div class="item"><div class="row"><span>${esc(r.group.replace("_"," "))}</span><span class="${sg(r.pnl_usd)}">${r.pnl_usd>=0?"+":""}${usd(r.pnl_usd)}</span></div><div class="mut">${r.trades} trade${r.trades==1?"":"s"} · win ${r.win_rate==null?"–":r.win_rate+"%"}${r.avg_hold_min!=null?" · avg hold "+r.avg_hold_min+"m":""}</div></div>`).join(""):'<div class="mut">No closed trades yet</div>');
$("prof").textContent=d.profile?("· "+d.profile+" mode"):"";$("learn").innerHTML=tbl("By coin type",L.by_coin_type)+tbl("By exit reason",L.by_exit_reason);
(()=>{const P=d.progress;if(!P||P.error){$("prog").innerHTML='<div class="mut">Scorecard unavailable</div>';return}
const pf=x=>x==null?"–":x==="inf"?"∞":x.toFixed(2);const m=x=>x==null?"–":(x>=0?"+":"-")+"$"+Math.abs(x).toFixed(2);
const wl=(lab,w)=>w.trades?`<div class="item"><div class="row"><span>${lab}</span><span class="${sg(w.expectancy_usd)}">${m(w.expectancy_usd)}/trade</span></div>
<div class="mut">${w.trades} trades · win ${w.win_rate}% · avg win ${m(w.avg_win_usd)} vs avg loss ${m(w.avg_loss_usd)} · PF ${pf(w.profit_factor)} · max DD $${(w.max_drawdown_usd||0).toFixed(2)}</div></div>`:`<div class="item"><div class="row"><span>${lab}</span><span class="mut">no closed trades</span></div></div>`;
const H=P.headline||{};const CR=P.current_round||{};const cm=CR.metrics||{};const RC=P.round_comparison||{};const RT=RC.trend||{};
const ic=v=>({improving:"📈 Improving",worse:"📉 Worse",lagging:"📉 Lagging",flat:"➡️ Flat"}[v]||"⏳ Not enough rounds yet");
const rl=H.label||(CR.round!=null?`Round ${CR.round}`:"Current round");
const hp=(H.pnl_usd!=null&&!H.error)?H.pnl_usd:cm.pnl_usd;
let h=`<div style="font-size:22px;font-weight:700">${esc(rl)} · ${esc(H.progress||((cm.trades||0)+"/100"))} closed</div>
<div>P&amp;L <b class="${sg(hp)}">${m(hp)}</b>${H.pnl_pct!=null?` (${H.pnl_pct>0?"+":""}${H.pnl_pct}%)`:""} on $${H.start_balance??100} start <span class="mut">· resets to $0 next round</span></div>`;
h+=cm.trades?wl("Closed in this round",cm):`<div class="mut">No closed trades in this round yet.</div>`;
h+=`<div class="mut" style="margin-top:6px">Round-over-round: ${ic(RT.verdict)} <span class="mut">(see round-by-round above)</span></div>`;
h+=`<div class="mut">Settings version now: <code>${esc(P.config_version)}</code></div>`;
const gt=(title,rows)=>rows&&rows.length?`<div class="mut" style="margin-top:8px">${title}</div>`+rows.map(r=>`<div class="item"><div class="row"><span>${esc(String(r.group).replace("_"," "))}</span><span class="${sg(r.pnl_usd)}">${m(r.pnl_usd)}</span></div><div class="mut">${r.trades} trades · win ${r.win_rate}% · avg ${m(r.expectancy_usd)}/trade · PF ${pf(r.profit_factor)}</div></div>`).join(""):"";
h+=gt("By coin type (this round)",CR.by_coin_type)+gt("By exit reason (this round)",CR.by_exit_reason)+gt("By strategy (this round)",(CR.by_strategy||[]).filter(r=>r.trades));
$("prog").innerHTML=h;
const line=(id,vals,zero)=>{const el=$(id);if(!vals||vals.length<2){el.innerHTML='<text x="4" y="60" fill="#8a93a6" font-size="11">Not enough data yet</text>';return}
let mn=Math.min(...vals),mx=Math.max(...vals);if(zero){mn=Math.min(mn,0);mx=Math.max(mx,0)}const rg=(mx-mn)||1;
const y=v=>(112-(v-mn)/rg*104).toFixed(1);const pts=vals.map((v,i)=>`${(i/(vals.length-1)*300).toFixed(1)},${y(v)}`).join(" ");
const zl=zero?`<line x1="0" x2="300" y1="${y(0)}" y2="${y(0)}" stroke="#3a4050" stroke-dasharray="4 3"/>`:"";
const last=vals[vals.length-1];el.innerHTML=zl+`<polyline fill="none" stroke="${(zero?last>=0:last>=vals[0])?"#22c55e":"#ef4444"}" stroke-width="2" points="${pts}"/><text x="2" y="10" fill="#8a93a6" font-size="9">${zero?m(mx):usd(mx)}</text><text x="2" y="118" fill="#8a93a6" font-size="9">${zero?m(mn):usd(mn)}</text>`};
line("peq",(P.equity_curve||[]).map(p=>p.equity),false);line("pre",(P.rolling_expectancy||[]).map(p=>p.expectancy_usd),true);})();
$("watch").innerHTML=d.watch.length?d.watch.map(w=>`<div class="item"><div class="row"><a href="${esc(w.url)}" target="_blank">${esc(w.symbol)}</a><span class="mut">${w.chg_1h==null?"":(w.chg_1h>0?"+":"")+w.chg_1h+"% 1h"}</span></div><div class="mut">${esc(w.plain)}</div></div>`).join(""):'<div class="mut">First scan running…</div>';
(()=>{const R=d.revival;const el=$("rev");if(!el)return;if(!R||R.error){el.innerHTML='<div class="mut">Revival unavailable</div>';return}
const L=R.last_scan||{};const U=L.universe||{};
let h=`<div class="mut">Last scan #${esc(L.scan??"–")}: ${U.discovered??0} discovered · ${L.in_universe??0} in universe (age ≥3d, liq ≥$50k, mcap $500k–$100M) · ${L.candidates??0} candidates · ${R.open_positions||0} open · exposure $${(R.exposure_usd||0).toFixed(2)} / budget $${(R.budget_usd||0).toFixed(2)}</div>`;
const ex=R.exits||{};h+=`<div class="mut">Exits: stop ${ex.stop_pct}% · trail arms +${ex.activation_pct}%, gives back ${ex.trail_pct}% · time stop ${ex.time_stop_minutes}m · X sentiment: ${esc((R.x_sentiment||{}).status||"disabled")}</div>`;
h+=(L.top||[]).map(t=>`<div class="item"><div class="row"><a href="${esc(t.url)}" target="_blank">${esc(t.symbol)}</a><span class="mut">${esc(t.verdict)}</span></div><div class="mut">${esc((t.reasons||[]).join("; "))} · age ${t.age_days??"?"}d · liq ${t.liq?("$"+Math.round(t.liq/1000)+"k"):"?"} · mcap ${t.mcap?("$"+(t.mcap/1e6).toFixed(2)+"M"):"?"} · 1h ${t.chg_1h==null?"?":t.chg_1h+"%"} · social ${t.social_score}</div></div>`).join("");
el.innerHTML=h;})();
(()=>{const C=d.round_comparison;const el=$("rcmp");const m=x=>x==null?"–":(x>0?"+":x<0?"-":"")+"$"+Math.abs(x).toFixed(2);
if(el){if(!C||C.error){el.innerHTML='<div class="mut">Round comparison unavailable</div>';}else{
let h=`<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:13px"><tr class="mut"><th style="text-align:left">Round</th><th>Start</th><th>Trades</th><th>P&amp;L</th><th>Avg %/trade</th><th>Win</th><th>Avg win</th><th>Avg loss</th><th>PF</th><th>Stop-loss avg</th><th>Best / worst strategy</th><th>Tuner changes</th></tr>`;
h+=C.rounds.map(r=>{const bs=r.best_strategy,ws=r.worst_strategy;const st=bs&&ws&&bs!==ws?`${esc(bs)} / ${esc(ws)}`:(bs?esc(bs):"–");
return `<tr style="border-top:1px solid #262a33${r.in_progress?";font-weight:700":""}"><td>${esc(r.label)}${r.in_progress?" ◀ in progress":""}${r.partial?" (partial)":""}</td><td style="text-align:center">$${r.start_balance??100}</td><td style="text-align:center">${esc(r.progress)}</td><td style="text-align:center" class="${sg(r.pnl_usd)}">${m(r.pnl_usd)} (${r.pnl_pct}%)</td><td style="text-align:center" class="${sg(r.avg_pct_per_trade)}">${r.avg_pct_per_trade==null?"–":(r.avg_pct_per_trade>0?"+":"")+r.avg_pct_per_trade+"%"}</td><td style="text-align:center">${r.win_rate==null?"–":r.win_rate+"%"}</td><td style="text-align:center">${m(r.avg_win_usd)}</td><td style="text-align:center">${m(r.avg_loss_usd)}</td><td style="text-align:center">${r.profit_factor==null?"–":r.profit_factor}</td><td style="text-align:center">${m(r.stop_loss_avg_usd)}${r.stop_loss_trades?" ("+r.stop_loss_trades+")":""}</td><td style="text-align:center">${st}</td><td style="text-align:center">${r.finished?r.tuner_changes.length:"–"}</td></tr>`}).join("")+`</table></div>`;
const T=C.trend||{};const pts=x=>x==null?"–":(x>0?"+":"")+x.toFixed(1)+" pts";
if(T.verdict==="not enough rounds yet"){h+=`<div style="margin-top:8px">Trend: not enough rounds yet <span class="mut">(${esc(T.detail||"")})</span></div>`;}
else{const ic={improving:"📈 Improving",lagging:"📉 Lagging",flat:"➖ Flat"}[T.verdict]||esc(T.verdict);const vp=T.vs_previous||{},va=T.vs_earlier_avg||{};
h+=`<div style="margin-top:8px;font-size:16px"><b>${ic}</b></div><div class="mut">${esc(T.latest_round)} vs ${esc(vp.round)}: win ${pts(vp.win_rate_pts)}, P&amp;L ${pts(vp.pnl_pct_pts)} of start, avg/trade ${pts(vp.avg_pct_per_trade)} · ${esc(T.latest_round)} vs avg of earlier rounds (${esc((va.rounds||[]).join(", "))}): win ${pts(va.win_rate_pts)}, P&amp;L ${pts(va.pnl_pct_pts)}, avg/trade ${pts(va.avg_pct_per_trade)}</div>`;}
h+=`<div class="mut" style="margin-top:4px">Completed rounds: P&amp;L = balance at round end vs that round's start ($100 through R5, $500 after). Current round: current balance vs its start. Compare rounds on P&amp;L % and avg %/trade.</div>`;
el.innerHTML=h;}}
const cu=$("cum");if(cu){const R=(d.rounds||{}).history||[];const allR=R.reduce((a,x)=>a+(x.pnl_usd||0),0)+(((d.rounds||{}).round_closed_stats||{}).pnl_usd||0);
cu.innerHTML=`<div class="item"><div class="row"><span>Calendar-day P&amp;L</span><span class="${sg(d.today_pnl)}">${m(d.today_pnl)} (${d.today_pnl_pct}%)</span></div></div>`+
`<div class="item"><div class="row"><span>All rounds, realized (closed trades)</span><span class="${sg(allR)}">${m(allR)}</span></div></div>`+
`<div class="item"><div class="row"><span>Trades today</span><span>${d.trades_today}</span></div></div>`;}
})();
}catch(e){$("st").textContent="OFFLINE"}}
load();setInterval(load,10000);
</script></body></html>"""


SIMPLE = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Paper Desk</title><style>
:root{--bg:#0f1115;--card:#181b22;--mut:#8a93a6;--txt:#e9edf5;--g:#22c55e;--r:#ef4444}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:16px/1.4 -apple-system,system-ui,Segoe UI,Roboto,sans-serif}
.w{max-width:720px;margin:0 auto;padding:14px}.card{background:var(--card);border-radius:14px;padding:14px;margin:10px 0}
.row{display:flex;justify-content:space-between;gap:8px;align-items:center}.mut{color:var(--mut);font-size:13px}
.g{color:var(--g)}.r{color:var(--r)}h3{margin:0 0 8px;font-size:15px;color:var(--mut);font-weight:600}
.item{padding:8px 0;border-top:1px solid #262a33}.item:first-child{border-top:0}a{color:var(--txt);text-decoration:none;font-weight:600}
.k{display:grid;grid-template-columns:1fr 1fr 1fr;gap:8px;text-align:center}.k b{display:block;font-size:22px}svg{width:100%;height:150px}
</style></head><body><div class="w">
<div class="card"><div class="row"><b>Today <span id="day" class="mut"></span></b><span class="mut"><span id="st"></span> · <a href="/" class="mut">scoreboards</a> · <a href="/full" class="mut">full dashboard</a></span></div>
<div id="trend" style="font-size:20px;margin:8px 0"></div>
<div class="k"><div><b id="wr">–</b><span class="mut">win rate</span></div><div><b id="ran">–</b><span class="mut">ran +10% or more</span></div><div><b id="nt">–</b><span class="mut">trades</span></div></div></div>
<div class="card"><h3>🤖 AI trader vs 📐 rules bot (own $500 paper wallets)</h3><div id="aivs"></div><div id="aiopen"></div><div id="airecent"></div></div>
<div class="card"><div class="row"><h3 style="margin:0">🧠 Brain IQ (how smart the bot is getting)</h3><b id="iq" style="font-size:28px">–</b></div>
<div id="iqparts" class="mut" style="margin:6px 0"></div><svg id="iqline" viewBox="0 0 300 150" preserveAspectRatio="none" style="height:90px"></svg>
<div id="ready" style="margin-top:6px"></div></div>
<div class="card"><h3>Conviction plans today (Fade skips · Scalp · Day hold · Long hold)</h3><div id="plans"></div></div>
<div class="card"><h3>Strategy lines (paper, since the reset · today)</h3><div id="lines"></div></div>
<div class="card"><h3>Where we can trade for real</h3><div id="venues"></div></div>
<div class="card"><h3>Trend today: net % per trade, last <span id="win"></span> trades (above the line = making money)</h3><svg id="roll" viewBox="0 0 300 150" preserveAspectRatio="none"></svg></div>
<div class="card"><h3>Hour by hour today: net % per trade</h3><svg id="hrs" viewBox="0 0 300 150" preserveAspectRatio="none"></svg></div>
<div class="card"><h3>Day over day: net % per trade</h3><svg id="days" viewBox="0 0 300 150" preserveAspectRatio="none"></svg></div>
<div class="card"><h3>Open trades</h3><div id="open"></div></div>
<div class="card"><h3>Recent trades</h3><div id="recent"></div></div>
<div class="mut" style="text-align:center;padding:8px">Paper money. Net after costs. Refreshes every 10 s.</div>
</div><script>
const $=id=>document.getElementById(id),esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const sg=x=>x>0?"g":x<0?"r":"",pc=x=>x==null?"–":(x>0?"+":"")+x.toFixed(1)+"%",usd=x=>(x<0?"-":"+")+"$"+Math.abs(x).toFixed(2);
function bars(id,rows){const el=$(id);if(!rows.length){el.innerHTML='<text x="4" y="75" fill="#8a93a6" font-size="11">No trades yet</text>';return}
const v=rows.map(r=>r.net_pct||0),mx=Math.max(1,...v.map(Math.abs)),n=rows.length,bw=300/n,z=75;let h=`<line x1="0" x2="300" y1="${z}" y2="${z}" stroke="#3a4050"/>`;
rows.forEach((r,i)=>{const x=v[i],hgt=Math.abs(x)/mx*62,y=x>=0?z-hgt:z;h+=`<rect x="${i*bw+bw*.15}" y="${y}" width="${bw*.7}" height="${Math.max(hgt,1)}" fill="${x>=0?"#22c55e":"#ef4444"}" rx="2"/>`;
if(n<=16)h+=`<text x="${i*bw+bw/2}" y="146" fill="#8a93a6" font-size="8" text-anchor="middle">${esc(r.label)}</text>`});
h+=`<text x="2" y="10" fill="#8a93a6" font-size="9">+${mx.toFixed(0)}%</text><text x="2" y="138" fill="#8a93a6" font-size="9">-${mx.toFixed(0)}%</text>`;el.innerHTML=h}
function line(id,pts){const el=$(id);const v=pts.map(p=>p.net_pct).filter(x=>x!=null);if(v.length<2){el.innerHTML='<text x="4" y="75" fill="#8a93a6" font-size="11">Not enough trades yet</text>';return}
const mx=Math.max(1,...v.map(Math.abs)),y=x=>(75-x/mx*65).toFixed(1),p=v.map((x,i)=>`${(i/(v.length-1)*300).toFixed(1)},${y(x)}`).join(" ");
const last=v[v.length-1];el.innerHTML=`<line x1="0" x2="300" y1="75" y2="75" stroke="#8a93a6" stroke-dasharray="4 3"/><text x="296" y="72" fill="#8a93a6" font-size="9" text-anchor="end">zero</text><polyline fill="none" stroke="${last>=0?"#22c55e":"#ef4444"}" stroke-width="2.5" points="${p}"/><text x="2" y="10" fill="#8a93a6" font-size="9">+${mx.toFixed(0)}%</text><text x="2" y="146" fill="#8a93a6" font-size="9">-${mx.toFixed(0)}%</text>`}
async function load(){try{const[s,d]=await Promise.all([fetch("/api/simple",{cache:"no-store"}).then(r=>r.json()),fetch("/api/summary",{cache:"no-store"}).then(r=>r.json())]);
const T=s.today||{};$("day").textContent=T.label||"";$("st").textContent=d.status;$("wr").textContent=T.win_rate==null?"–":T.win_rate+"%";$("ran").textContent=T.ran_10??"–";$("nt").textContent=T.trades??0;$("win").textContent=s.window;
const tr=s.trend;$("trend").innerHTML=tr?(tr.verdict==="up"?`📈 Improving: last ${s.window} trades <b class="${sg(tr.last)}">${pc(tr.last)}</b> per trade vs ${pc(tr.prev)} before`:tr.verdict==="down"?`📉 Slipping: last ${s.window} trades <b class="${sg(tr.last)}">${pc(tr.last)}</b> per trade vs ${pc(tr.prev)} before`:`➡️ Steady: last ${s.window} trades <b class="${sg(tr.last)}">${pc(tr.last)}</b> per trade vs ${pc(tr.prev)} before`):`<span class="mut">Trend shows after ${s.window*2} trades today</span>`;
line("roll",s.rolling||[]);bars("hrs",s.hours||[]);
try{const A=s.ai||{},AT=A.today||{};$("aivs").innerHTML=`<div class="item"><div class="row"><span>🤖 AI trader (Claude decides every buy and sell)</span><b class="${sg(A.pnl_usd)}">${usd(A.pnl_usd||0)}</b></div><div class="mut">wallet $${(A.equity||0).toFixed(2)} · ${A.trades||0} trades · ${A.wins||0} wins · today ${AT.trades||0} trades <span class="${sg(AT.pnl_usd)}">${usd(AT.pnl_usd||0)}</span>${A.capped?" · AI budget used up for today":""}${A.ready===false?" · waiting for the API key":""}</div></div><div class="item"><div class="row"><span>📐 Rules bot</span><b class="${sg(T.pnl_usd)}">today ${usd(T.pnl_usd||0)}</b></div><div class="mut">today ${T.trades||0} trades · ${T.win_rate??"–"}% won</div></div>`;
$("aiopen").innerHTML=(A.open||[]).map(o=>`<div class="item"><div class="row"><span>🤖 ${esc(o.symbol)}${o.half_sold?" (half sold)":""}</span><span class="${sg(o.pnl_pct)}">${pc(o.pnl_pct)}</span></div><div class="mut">${esc(o.why)}</div></div>`).join("");
$("airecent").innerHTML=(A.recent||[]).slice(0,5).map(r=>`<div class="item"><div class="row"><span>🤖 ${esc(r.symbol)}</span><span class="${sg(r.pnl_usd)}">${pc(r.pnl_pct)}</span></div><div class="mut">${esc(r.exit_reason)}</div></div>`).join("")}catch(e){}
$("plans").innerHTML=(s.plans||[]).map(p=>`<div class="item"><div class="row"><span>${esc(p.label)}</span><span class="${sg(p.pnl_usd)}">${usd(p.pnl_usd)}</span></div><div class="mut">${p.trades} trades · ${p.win_rate}% won · ${pc(p.net_pct)} net${p.moved?" · "+p.moved+" changed plan while held":""}</div></div>`).join("")||'<div class="mut">No plan trades yet today</div>';
try{const q=await fetch("/api/iq",{cache:"no-store"}).then(r=>r.json());const Q=q.today||{};$("iq").textContent=Q.iq??"–";
const P=Q.points||{},R=Q.raw||{},f=x=>x==null?"–":x;$("iqparts").innerHTML=`Edge ${f(P.edge)} (${pc(R.edge_pct)}/trade) · Entries ${f(P.entries)} (${f(R.never_green_pct)}% never green) · Capture ${f(P.capture)} · Holds ${f(P.holds)} · Knowledge ${f(P.knowledge)} (${q.proven} proven)`;
const H=(q.history||[]).filter(h=>h.iq!=null),el=$("iqline");if(H.length>1){const v=H.map(h=>h.iq),lo=Math.min(70,...v),hi=Math.max(150,...v),y=x=>(140-(x-lo)/(hi-lo)*130).toFixed(1);
el.innerHTML=`<polyline fill="none" stroke="#60a5fa" stroke-width="2.5" points="${v.map((x,i)=>`${(i/(v.length-1)*300).toFixed(1)},${y(x)}`).join(" ")}"/>`+H.map((h,i)=>`<text x="${(i/(H.length-1)*290+5).toFixed(1)}" y="148" fill="#8a93a6" font-size="8" text-anchor="middle">${esc(h.label.slice(4))}</text>`).join("")}else{el.innerHTML='<text x="4" y="40" fill="#8a93a6" font-size="11">The IQ line starts after 2 days</text>'}
$("ready").innerHTML=`<div class="mut">Ready to go live: ${q.ready_n} of ${q.ready.length}</div>`+q.ready.map(r=>`<div class="mut">${r.ok?"✅":"⬜"} ${esc(r.check)}</div>`).join("")}catch(e){}try{const L=await fetch("/api/lines",{cache:"no-store"}).then(r=>r.json());
$("lines").innerHTML=(L.lines||[]).map(l=>`<div class="item"><div class="row"><span>${l.live===false?"⛔ ":""}${esc(l.line)}</span><span class="${sg(l.net_usd)}">${usd(l.net_usd)}</span></div><div class="mut">${l.trades} trades · ${l.wins} wins · ${pc(l.net_pct)} net · today ${l.today_trades} trades <span class="${sg(l.today_net_usd)}">${usd(l.today_net_usd)}</span>${l.note?" · "+esc(l.note):""}</div></div>`).join("")||'<div class="mut">No trades yet</div>';
$("venues").innerHTML=(L.venues||[]).map(v=>`<div class="item"><div class="row"><span>${v.live===true?"✅":v.live===false?"⛔":"🔎"} ${esc(v.venue)}</span></div><div class="mut">${esc(v.status)}</div></div>`).join("")}catch(e){}
bars("days",s.days||[]);
$("open").innerHTML=d.open.length?d.open.map(o=>`<div class="item"><div class="row"><a href="${esc(o.url)}" target="_blank">${esc(o.symbol)}</a><span class="${sg(o.pnl_pct)}">${pc(o.pnl_pct)}</span></div><div class="mut">${o.plan?esc({scalp:"Scalp",day:"Day hold",long:"Long hold"}[o.plan]||o.plan)+(o.plan_score!=null?" (score "+Math.round(o.plan_score)+")":"")+" · ":""}${o.minutes_open}m open${o.trail_armed?" · riding the trail":""}</div></div>`).join(""):'<div class="mut">None right now</div>';
$("recent").innerHTML=d.recent.length?d.recent.map(t=>`<div class="item"><div class="row"><a href="${esc(t.url)}" target="_blank">${esc(t.symbol)}</a><span class="${sg(t.pnl_pct)}">${pc(t.pnl_pct)}</span></div><div class="mut">${esc(String(t.reason||"").split(" (")[0].split(" - ")[0])} · ${esc(t.closed_local)}</div></div>`).join(""):'<div class="mut">No closed trades yet</div>';
}catch(e){$("st").textContent="OFFLINE"}}load();setInterval(load,10000);
</script></body></html>"""


BOARD = r"""<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Paper Desk</title><style>
:root{--bg:#0f1115;--card:#181b22;--mut:#8a93a6;--txt:#e9edf5;--g:#22c55e;--r:#ef4444}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--txt);font:15px/1.4 -apple-system,system-ui,Segoe UI,Roboto,sans-serif}
.w{max-width:820px;margin:0 auto;padding:12px}.two{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.card{background:var(--card);border-radius:14px;padding:12px}.mut{color:var(--mut);font-size:12px}.g{color:var(--g)}.r{color:var(--r)}
h2{margin:0;font-size:16px}.big{font-size:30px;font-weight:700;margin:4px 0 0}.k{display:flex;justify-content:space-between;margin:6px 0 2px;font-size:13px}
.k b{font-size:17px;display:block}h4{margin:12px 0 4px;font-size:12px;color:var(--mut);font-weight:600;text-transform:uppercase}
.it{display:flex;justify-content:space-between;gap:6px;padding:5px 0;border-top:1px solid #262a33;font-size:13px}.it:first-of-type{border-top:0}
.why{color:var(--mut);font-size:11px;display:block}a{color:var(--txt);text-decoration:none;font-weight:600}
@media(max-width:680px){.two{grid-template-columns:1fr}.big{font-size:34px}}
.tiles{display:grid;grid-template-columns:1fr 1fr;gap:8px;margin:8px 0}.tile{background:#11141a;border-radius:10px;padding:8px 10px}.tile b{display:block;font-size:22px}.tile span{display:block}
.trend{font-size:14px;margin:4px 0 6px}.tr{padding:9px 0;border-top:1px solid #262a33}.tr:first-of-type{border-top:0}.tr .top{display:flex;justify-content:space-between;gap:8px;align-items:baseline}
.tr .sym{font-size:16px}.tr .amt{font-weight:700;font-size:16px;white-space:nowrap}.tr .sub{color:var(--mut);font-size:12px;margin-top:2px}
.tr .mc{color:var(--txt);font-size:13px;margin-top:3px}.btns{display:flex;flex-wrap:wrap;gap:6px;margin-top:6px}
.btn{display:inline-block;padding:5px 11px;border-radius:99px;background:#262b36;color:#cfd6e4;font-size:12px;font-weight:600}
.btn.main{background:#1e3a5f;color:#dbeafe}
.brief h3{margin:14px 0 6px;font-size:13px;color:var(--mut);font-weight:700;text-transform:uppercase;letter-spacing:.04em}.brief h3:first-child{margin-top:0}
.say{font-size:15px;margin:6px 0 4px}.ln{padding:6px 0;border-top:1px solid #262a33;font-size:14px}.ln:first-of-type{border-top:0}
.ln .s{color:var(--mut);font-size:12px;display:block;margin-top:2px}.hl{display:grid;grid-template-columns:1fr 1fr;gap:6px}
.hc{background:#11141a;border-radius:10px;padding:7px 9px;font-size:12px}.hc b{display:block;font-size:13px}.read{font-size:12px;margin-top:3px}
.ok{color:var(--g)}.bad{color:var(--r)}.wait{color:#eab308}.chip{font-size:11px;color:var(--mut);border:1px solid #333a47;border-radius:99px;padding:1px 7px;margin-left:6px;font-weight:500}
</style></head><body><div class="w">
<div class="mut" style="display:flex;justify-content:space-between;margin:2px 2px 10px"><span>PAPER MONEY · <span id="day"></span></span><span id="upd"></span></div>
<div class="card brief" id="brief" style="margin-bottom:10px"><div class="mut">Loading the briefing…</div></div>
<div class="two"><div class="card" id="ai"></div><div class="card" id="rules"></div></div>
<div class="card" id="perps" style="margin-top:10px"></div>
<div class="card" id="book" style="margin-top:10px"></div>
<div class="mut" id="alltime" style="text-align:center;padding:10px 14px 0"></div>
<div class="mut" style="text-align:center;padding:14px"><a class="mut" href="/more">More charts</a> · <a class="mut" href="/full">Full details</a><br>Net after costs. Refreshes every 10 s.</div>
</div><script>
const $=id=>document.getElementById(id),esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
const sg=x=>x>0?"g":x<0?"r":"",pc=x=>x==null?"–":(x>0?"+":"")+Number(x).toFixed(1)+"%",m=x=>x==null?"–":(x<0?"-":"+")+"$"+Math.abs(x).toFixed(2);
const nm=(o)=>o.url?`<a href="${esc(o.url)}" target="_blank">${esc(o.symbol)}</a>`:`<b>${esc(o.symbol)}</b>`;
const mc=x=>x==null?"?":x>=1e6?"$"+(x/1e6).toFixed(2)+"M":x>=1e3?"$"+(x/1e3).toFixed(1)+"K":"$"+Math.round(x);
const mins=x=>x==null?"":x<90?Math.round(x)+"m":(x/60).toFixed(1)+"h";
const PL={flip:"Quick flip",scalp:"Scalp",day:"Day hold",long:"Long hold",fade:"Fade"};
const btns=L=>(L&&L.length)?`<div class="btns">${L.map((l,i)=>`<a class="btn${i?"":" main"}" href="${esc(l.url)}" target="_blank" rel="noopener">${i?"":"📈 "}${esc(l.name)}</a>`).join("")}</div>`:"";
const mcl=(a,b,lab)=>(a==null&&b==null)?"":`<div class="mc">Market cap ${mc(a)} → <b>${mc(b)}</b> <span class="mut">${lab}</span></div>`;
function trow(t,open){const amt=t.pnl_usd!=null?m(t.pnl_usd):pc(t.pnl_pct);
const tags=(open&&t.plan?`<span class="chip">${esc(PL[t.plan]||t.plan)}</span>`:"")+(t.half_sold?`<span class="chip">half sold</span>`:"")+(open&&t.value!=null?`<span class="chip">score ${Math.round(t.value)}</span>`:"");
const sub=[open?(t.minutes!=null?mins(t.minutes)+" open":""):(t.held_min!=null?"held "+mins(t.held_min):""),!open&&t.closed_local?"sold "+esc(t.closed_local):"",t.size_usd?"$"+Number(t.size_usd).toFixed(0)+" in":"",esc(t.why||"")].filter(Boolean).join(" · ");
return `<div class="tr"><div class="top"><span class="sym">${nm(t)}${tags}</span><span class="amt ${sg(t.pnl_usd??t.pnl_pct)}">${amt} <span style="font-weight:500;font-size:13px">${t.pnl_usd!=null?pc(t.pnl_pct):""}</span></span></div>
${open?mcl(t.mcap_buy,t.mcap_now,"bought → now"):mcl(t.mcap_buy,t.mcap_sell,"bought → sold")}${sub?`<div class="sub">${sub}</div>`:""}${open&&t.exit_plan?`<div class="sub">Exit plan: ${esc(t.exit_plan)}</div>`:""}${btns(t.links)}</div>`}
function side(icon,S){if(!S)return `<h2>${icon}</h2><div class="mut">Not running</div>`;
return `<h2>${icon} ${esc(S.name)}</h2><div class="big ${sg(S.today_pnl_usd)}">${m(S.today_pnl_usd)}</div><div class="mut">today so far (resets to $0 at 8 AM CT)</div>${S.today_curve?line(S.today_curve,"Running total since 8 AM CT"):(S.curve?line(S.curve,"Running total"):"")}
${mom(S)}
<div class="k"><span><b>${S.today_trades}</b>trades today</span><span><b>${S.today_win_rate==null?"–":S.today_win_rate+"%"}</b>won</span><span><b>${S.open.length}</b>open</span></div>
${S.note?`<div class="mut">${esc(S.note)}</div>`:""}
${hourly(S.hourly)}
<h4>Open now</h4>${S.open.length?S.open.map(o=>trow(o,true)).join(""):'<div class="mut">None</div>'}
${(S.watch||[]).length?`<h4>Watching for an entry</h4>`+S.watch.map(w=>`<div class="it"><span><b>${esc(w.symbol)}</b><span class="why">${esc(w.watch_for||"")} · ${w.min}m · ${w.looks} looks</span></span></div>`).join(""):""}
<h4>Last trades</h4>${S.recent.length?S.recent.map(t=>trow(t,false)).join(""):'<div class="mut">None yet today</div>'}`}
function tile(lab,A,sub){if(!A)return `<div class="tile"><span class="mut">${lab}</span><b class="mut">–</b><span class="mut">no trades yet</span></div>`;
return `<div class="tile"><span class="mut">${lab}</span><b class="${sg(A.pnl_usd)}">${m(A.pnl_usd)}</b><span class="mut">${A.trades} trades · ${A.wins} won${sub||""}</span></div>`}
function mom(S){if(S.last_hour===undefined)return "";const a=S.last10,b=S.prev10;
let tr="";if(a&&b&&a.trades>=10&&b.trades>=10){const d=a.pnl_usd-b.pnl_usd;tr=d>0.5?`<div class="trend g">📈 Getting better: last 10 trades ${m(a.pnl_usd)} vs ${m(b.pnl_usd)} the 10 before</div>`:d<-0.5?`<div class="trend r">📉 Slipping: last 10 trades ${m(a.pnl_usd)} vs ${m(b.pnl_usd)} the 10 before</div>`:`<div class="trend">➡️ Steady: last 10 trades ${m(a.pnl_usd)} vs ${m(b.pnl_usd)} the 10 before</div>`}
return `<div class="tiles">${tile("Last hour",S.last_hour&&S.last_hour.trades?S.last_hour:null)}${tile("Last 10 trades",a)}</div>${tr}`}
function hourly(H){if(!H||!H.length)return "";const mx=Math.max(...H.map(h=>Math.abs(h.pnl_usd)),1);
const hl=h=>{const a=h%12||12;return a+(h<12?"a":"p")};
return `<h4>Hour by hour since 8 AM (CT)</h4>`+H.map(h=>`<div class="it"><span style="width:44px">${hl(h.hour)}</span><span style="flex:1;margin:0 8px;display:flex;align-items:center"><span style="display:inline-block;height:10px;border-radius:3px;width:${Math.max(3,Math.round(100*Math.abs(h.pnl_usd)/mx))}%;background:${h.pnl_usd>=0?"var(--g)":"var(--r)"}"></span></span><span class="mut" style="width:86px;text-align:right">${h.trades} tr · ${h.wins} won</span><span class="${sg(h.pnl_usd)}" style="width:64px;text-align:right">${m(h.pnl_usd)}</span></div>`).join("")}
function line(C,lab){if(!C||C.length<2)return '<div class="mut" style="margin:8px 0">Line chart starts after 2 closed trades today</div>';
const W=320,H=90,v=C.map(p=>p[1]),lo=Math.min(0,...v),hi=Math.max(0,...v),sp=(hi-lo)||1,x=i=>(i/(C.length-1))*W,y=q=>H-4-((q-lo)/sp)*(H-8);
const pts=v.map((q,i)=>x(i).toFixed(1)+","+y(q).toFixed(1)).join(" "),last=v[v.length-1],col=last>=0?"var(--g)":"var(--r)";
return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:90px;margin:8px 0 2px;display:block"><line x1="0" x2="${W}" y1="${y(0).toFixed(1)}" y2="${y(0).toFixed(1)}" stroke="#3a3f4b" stroke-dasharray="4 4"/><polyline fill="none" stroke="${col}" stroke-width="2" points="${pts}"/></svg><div class="mut">${esc(lab||"Running total")} (${C.length} trades) · dashed line = $0</div>`}
function calls(S){const C=S.calls||{};const by=C.by_src||[],rs=C.results||[];
return `<h2>📣 ${esc(S.name)}</h2><div class="big">${C.offered||0}</div><div class="mut">calls sent to the AI today · it bought <b>${C.bought||0}</b></div>
<h4>Calls by source</h4>${by.length?by.map(b=>`<div class="it"><span>${esc(String(b[0]).replace("_"," "))}</span><span class="mut">${b[1]} sent · ${b[2]} bought</span></div>`).join(""):'<div class="mut">None yet today</div>'}
<h4>Did the call reach +15% before -15%? (30 min)</h4>${(C.score_hits||[]).length?C.score_hits.map(h=>`<div class="it"><span>score ${esc(h[0])}<span class="why">${h[1]} calls · ${h[2]} hit +15 · ${h[3]} hit -15</span></span><span class="${h[2]>h[3]?"g":h[2]<h[3]?"r":""}">${h[1]?Math.round(100*h[2]/h[1])+"%":"–"}</span></div>`).join(""):'<div class="mut">First grades 30 min after the first scored calls</div>'}
<h4>By source: reached +15% before -15%</h4>${(C.hits||[]).length?C.hits.map(h=>`<div class="it"><span>${esc(String(h[0]).replace("_"," "))}<span class="why">${h[1]} calls · ${h[2]} hit +15 · ${h[3]} hit -15</span></span><span class="${h[2]>h[3]?"g":h[2]<h[3]?"r":""}">${h[1]?Math.round(100*h[2]/h[1])+"%":"–"}</span></div>`).join(""):'<div class="mut">First grades 30 min after the first calls</div>'}
<h4>How the AI did on each call type today</h4>${rs.length?rs.map(r=>`<div class="it"><span>${esc(String(r[0]).replace("_"," "))}<span class="why">${r[1]} trades · ${r[2]} won</span></span><span class="${sg(r[3])}">${m(r[3])}</span></span></div>`).join(""):'<div class="mut">No closed AI trades yet today</div>'}
<div class="mut" style="margin-top:8px">The call bot finds and checks coins and posts them to the AI. It doesn't trade.</div>`}
function perps(P){if(!P)return "";const O=P.open||[],R=P.recent||[];
return `<h2>📈 ${esc(P.name)}</h2><div class="mut">${P.wallet?`Wallet $${P.wallet.equity_usd} of $${P.wallet.start_usd} start · `:""}Today ${m(P.today_pnl_usd)} · ${P.today_trades} closed · all-time ${m(P.total_pnl_usd)}</div>
${O.map(o=>`<div class="it"><span><b>${esc(o.coin)}</b> ${esc(o.side)} ${o.lev}x<span class="why">entry ${o.entry} · now ${o.mark} · liq ${o.liq}</span></span><span class="${sg(o.upnl_usd)}">${m(o.upnl_usd)}</span></div>`).join("")}
${R.length?`<h4>Last closes</h4>`+R.map(r=>`<div class="it"><span><b>${esc(r.coin)}</b> ${esc(r.side||"")} ${r.lev?r.lev+"x":""}<span class="why">${esc(r.why||"")}</span></span><span class="${sg(r.net_usd)}">${m(r.net_usd)}</span></div>`).join(""):""}`}
function book(P){if(!P)return "";const R=P.rules||[];
return `<h2>🧠 What the AI has taught itself</h2><div class="mut">${R.length?`Playbook v${P.version} · rewritten from its own trades · ${esc(P.summary)}`:`No rules yet: it writes a lesson after every trade and builds its playbook after a few closes (${P.lessons_n||0} lessons so far).`}</div>
${R.map(r=>{const k=r.record;return `<div class="it"><span><b>${esc(r.id)}</b> ${esc(r.rule)}<span class="why">${esc(r.evidence)}</span></span><span class="${k?sg(k.net):""}" style="white-space:nowrap">${k?m(k.net)+`<span class="why" style="text-align:right">${k.n} trades</span>`:'<span class="mut">new</span>'}</span></div>`}).join("")}
${(P.lessons||[]).length?`<h4>Latest lessons</h4>`+P.lessons.map(l=>`<div class="it"><span>${esc(l.lesson)}<span class="why">${esc(l.symbol)} ${pc(l.result_pct)}</span></span></div>`).join(""):""}`}
function brief(B){if(!B)return '<div class="mut">Briefing unavailable</div>';const H=B.headline||{},O=B.outlook||{},F=B.fixes||{};let h="";
h+=`<div class="row" style="display:flex;justify-content:space-between;align-items:baseline"><h3>Live briefing</h3><span class="mut">updated ${esc(B.updated||"")}</span></div>`;
h+=`<div class="${sg(H.pnl_usd)}" style="font-size:36px;font-weight:700">${m(H.pnl_usd||0)}</div><div class="mut">all bots since 8 AM CT, open trades included</div>
<div class="hl" style="margin-top:6px"><div class="hc"><span class="mut">Banked (closed)</span><b class="${sg(H.closed_usd)}" style="font-size:18px">${m(H.closed_usd||0)}</b><span class="mut">`+(H.parts||[]).map(p=>`${esc(p.name)} ${m(p.pnl_usd)} (${p.trades})`).join(" · ")+`</span></div>
<div class="hc"><span class="mut">Open right now</span><b class="${sg(H.open_usd)}" style="font-size:18px">${m(H.open_usd||0)}</b><span class="mut">`+(H.open_parts||[]).map(p=>`${esc(p.name.replace(" open",""))} ${m(p.pnl_usd)}`).join(" · ")+`</span></div></div>`;
h+=`<div class="say">${esc(H.sentence||"")}</div>`;
const OT=B.open||[];h+=`<h3>In trades now (${OT.length})</h3>`+(OT.length?OT.map(t=>{if(t.kind==="perp")return `<div class="ln"><div style="display:flex;justify-content:space-between"><b>${esc(t.symbol)}</b><b class="${sg(t.pnl_usd)}">${m(t.pnl_usd)}</b></div><span class="s">Coinbase perp · entry ${t.entry} → ${t.mark}${t.pnl_pct!=null?" · "+pc(t.pnl_pct)+" on margin":""}</span></div>`;
const r=t.ai_read;const rv=r?({HOLD:"✋ HOLD",SELL:"🔻 SELL",TRIM:"✂️ TRIM"}[r.verdict]||esc(r.verdict)):"";
return `<div class="ln"><div style="display:flex;justify-content:space-between;gap:8px"><span>${t.url?`<a href="${esc(t.url)}" target="_blank">${esc(t.symbol)}</a>`:`<b>${esc(t.symbol)}</b>`}${t.plan?`<span class="chip">${esc(PL[t.plan]||t.plan)}</span>`:""}${t.half_sold?`<span class="chip">profit taken</span>`:""}</span><b class="${sg(t.pnl_usd)}">${m(t.pnl_usd)} <span style="font-weight:500;font-size:12px">${pc(t.pnl_pct)}</span></b></div>
<span class="s">Market cap ${mc(t.mcap_buy)} → <b style="color:var(--txt)">${mc(t.mcap_now)}</b>${t.minutes!=null?" · "+mins(t.minutes)+" in":""}${t.activity?" · tape "+esc(t.activity):""}${t.x_heat?" · X "+esc(t.x_heat):""}</span>
<div class="read">${r?`<b>AI read ${rv}</b> <span class="mut">${esc(r.ago||"")}</span>: ${esc(r.why||"")}`:`<span class="mut">Bought because: ${esc(t.why||"")}</span>`}</div>${t.exit_plan?`<div class="read mut">Plan: ${esc(t.exit_plan)}</div>`:""}</div>`}).join(""):'<div class="mut">Nothing open. The AI is waiting for a good entry.</div>');
h+=`<h3>Outlook</h3>`;const ch=O.chain||{},cl=O.calls||{};
if(ch.usable!=null)h+=`<div class="ln">⛓️ <b>On-chain:</b> ${ch.usable} coins readable out of ${ch.discovered??"?"} found${ch.last_scan?` <span class="mut">(scan ${esc(ch.last_scan)})</span>`:""}</div>`;
if(cl.offered!=null)h+=`<div class="ln">📣 <b>Call bot:</b> ${cl.offered} calls today, AI bought ${cl.bought}${cl.hit_pct!=null?` · ${cl.hit_pct}% of graded calls hit +15% before -15% (${cl.graded})`:""}${(cl.watching||[]).length?`<span class="s">Watching for an entry: ${cl.watching.map(w=>esc(w.symbol)).join(", ")}</span>`:""}</div>`;
if((O.macro||[]).length)h+=`<div class="ln">🌍 <b>Market (24h):</b> ${O.macro.map(x=>`${esc(x.coin)} <span class="${sg(x.chg_24h)}">${x.chg_24h==null?"–":(x.chg_24h>0?"+":"")+x.chg_24h.toFixed(1)+"%"}</span>`).join(" · ")}</div>`;
if(O.sentiment)h+=`<div class="ln">🗣️ <b>Sentiment:</b> ${esc(O.sentiment.text)}</div>`;
const WL=B.watch||[];if(WL.length){h+=`<h3>Watchlist, best first (${WL.length})</h3>`+WL.map((w,i)=>{const bs=(w.buys_5m!=null&&w.sells_5m!=null)?`${w.buys_5m} buys / ${w.sells_5m} sells (5m)`:"";
const ag=w.age_min==null?"":w.age_min<90?w.age_min+"m old":w.age_min<2880?(w.age_min/60).toFixed(0)+"h old":(w.age_min/1440).toFixed(0)+"d old";
return `<div class="ln"><div style="display:flex;justify-content:space-between;gap:8px"><span><b>${i+1}.</b> <a href="${esc(w.url)}" target="_blank">${esc(w.symbol)}</a>${w.score!=null?`<span class="chip">score ${Math.round(w.score)}</span>`:""}</span><span class="mut">${mc(w.mcap)}${w.move_pct!=null?` · <span class="${sg(w.move_pct)}">${pc(w.move_pct)}</span> since added`:""}</span></div>
<span class="s">${[ag,bs,w.activity?"tape "+esc(w.activity):"",w.x?"X: "+esc(w.x):""].filter(Boolean).join(" · ")}</span><div class="read">🎯 Buys when: ${esc(w.watch_for||"momentum turns up with buyers")}</div></div>`}).join("")}
h+=`<h3>How we're fixing it</h3>`;const fx=F.fixing||[],sh=F.shipped||[];
h+=fx.length?fx.map(f=>`<div class="ln">🛠️ <b>Working on:</b> ${esc(f.text)}${f.ago?` <span class="mut">${esc(f.ago)}</span>`:""}</div>`).join(""):'<div class="ln mut">🛠️ Nothing in progress right now</div>';
h+=sh.map(f=>`<div class="ln">✅ ${esc(f.text)}${f.pr?` <span class="mut">#${esc(f.pr)}</span>`:""}${(f.effect||f.ago)?`<span class="s">${f.effect?"Effect: "+esc(f.effect)+(f.ago?" · ":""):""}${esc(f.ago||"")}</span>`:""}</div>`).join("");
if((B.talk||[]).length)h+=`<h3>Claude + Grok talk</h3>`+B.talk.slice(0,2).map(t=>`<div class="ln" style="font-size:13px">💬 ${esc(t.text)}</div>`).join("");
const HL=B.health||[];if(HL.length)h+=`<h3>Health checks</h3><div class="hl">`+HL.map(x=>`<div class="hc"><b class="${x.ok===true?"ok":x.ok===false?"bad":"wait"}">${x.ok===true?"✅":x.ok===false?"⚠️":"⏳"} ${esc(x.name)}</b><span class="mut">${esc(x.text)}</span></div>`).join("")+`</div>`;
return h}
async function loadBrief(){try{const B=await fetch("/api/brief",{cache:"no-store"}).then(r=>r.json());$("brief").innerHTML=brief(B)}catch(e){}}
async function load(){loadBrief();try{const b=await fetch("/api/board",{cache:"no-store"}).then(r=>r.json());$("day").textContent=b.label||"";
$("ai").innerHTML=side("🤖",b.ai);$("alltime").textContent=(b.ai&&b.ai.total_pnl_usd!=null)?`AI wallet all-time since first start: ${m(b.ai.total_pnl_usd)}`:"";$("book").innerHTML=book((b.ai||{}).playbook);$("rules").innerHTML=(b.rules&&b.rules.calls_only)?calls(b.rules):side("📐",b.rules);$("perps").innerHTML=perps(b.perps);$("upd").textContent=new Date().toLocaleTimeString([], {hour:"numeric",minute:"2-digit"})}
catch(e){$("upd").textContent="OFFLINE"}}load();setInterval(load,10000);
</script></body></html>"""


_CACHE, _CACHE_LOCK = {}, threading.Lock()


def _cached(key, fn, ttl=20.0):
    """#102 (Dec 9 3:18 AM CT, Jack: "Is the dashboard down?"): /api/summary took 3-12 s and the page polls every 10 s, so
    requests piled up, the phone gave up (499) and the page showed OFFLINE. Serve the last answer for ttl seconds and let only
    one request rebuild it; others get the previous answer while it rebuilds."""
    now = time.time()
    ent = _CACHE.get(key)
    if ent and now - ent[0] < ttl:
        return ent[1]
    if not _CACHE_LOCK.acquire(blocking=ent is None):
        return ent[1]
    try:
        ent = _CACHE.get(key)
        if ent and time.time() - ent[0] < ttl:
            return ent[1]
        body = fn()
        _CACHE[key] = (time.time(), body)
        return body
    finally:
        _CACHE_LOCK.release()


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
                if path == "/":   # two scoreboards, AI vs rules (Jack, Dec 9 10:53 AM CT: "it's really confusing")
                    return self._send(200, BOARD, "text/html; charset=utf-8")
                if path == "/more":
                    return self._send(200, SIMPLE, "text/html; charset=utf-8")
                if path == "/api/board":
                    from . import simple
                    return self._send(200, _cached("board", lambda: json.dumps(simple.board(desk), default=str)))
                if path == "/api/brief":   # live briefing panel (Jack Dec 11 8:22 AM CT)
                    from . import simple, brief
                    def _b():
                        ent = _CACHE.get("board")   # reuse the board answer; never nest _cached (its lock isn't re-entrant)
                        bd = json.loads(ent[1]) if ent and time.time() - ent[0] < 60 else json.loads(json.dumps(simple.board(desk), default=str))
                        return json.dumps(brief.build(desk, board=bd), default=str)
                    return self._send(200, _cached("brief", _b, 15.0))
                if path == "/api/wakes":   # wake feed for the build thread (Jack Dec 11 9:46 AM CT)
                    from . import wakes
                    from urllib.parse import urlparse, parse_qs
                    after = (parse_qs(urlparse(self.path).query).get("after") or ["0"])[0]
                    try:
                        after = float(after)
                    except ValueError:
                        after = 0.0
                    return self._send(200, json.dumps(wakes.api(after)))
                if path == "/api/ideas":   # X idea database (desk/xlearn.py; Jack Dec 11 9:28 PM CT "grow the brain every day")
                    from . import xlearn
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    return self._send(200, json.dumps(xlearn.api(desk, since=q.get("since", [""])[0] or None,
                                                                 status=q.get("status", [""])[0] or None), default=str))
                if path == "/api/xsources":   # X source board (desk/xsources.py; Jack Dec 11 8:13 PM CT "research X really hard")
                    from . import xsources
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    try:
                        days, min_n = float(q.get("days", ["7"])[0]), int(q.get("min_n", ["3"])[0])
                    except ValueError:
                        days, min_n = 7.0, 3
                    return self._send(200, _cached(f"xsrc{days}:{min_n}", lambda: json.dumps(
                        xsources.board(desk.db, days=days, min_n=min_n), default=str), 300.0))
                if path == "/full":
                    return self._send(200, PAGE, "text/html; charset=utf-8")
                if path == "/api/reconcile":   # wallet books vs ledger, gross vs costs, entry edge (desk/reconcile.py)
                    ai = getattr(desk, "aitrader", None)
                    return self._send(200, _cached("reconcile", lambda: json.dumps(
                        ai.reconcile_log(force=True) if ai is not None else {}, default=str), 60.0))
                if path == "/api/ai_trades":   # read-only AI book for Grok's per-trade studies (Grok #8 Dec 10 01:51Z)
                    ai = getattr(desk, "aitrader", None)
                    st = getattr(ai, "state", None) or {}
                    return self._send(200, _cached("ai_trades", lambda: json.dumps(
                        {"closed": list(st.get("closed") or [])[-500:],
                         "open": [{k: v for k, v in p.items() if k not in ("asks",)} for p in (st.get("open") or {}).values()]},
                        default=str), 30.0))
                if path == "/api/tradebrain":   # the AI trader's own learned brain: status, unseen-look grades, daily scorecard
                    from . import tradebrain
                    return self._send(200, _cached("tradebrain", lambda: json.dumps(tradebrain.summary(
                        list(((getattr(getattr(desk, "aitrader", None), "state", None) or {}).get("closed") or []))), default=str), 60.0))
                if path == "/api/iq":
                    from . import iq
                    return self._send(200, _cached("iq", lambda: json.dumps(iq.build(desk), default=str), 60.0))
                if path == "/api/lines":
                    from . import lines
                    return self._send(200, _cached("lines", lambda: json.dumps(lines.build(desk), default=str), 60.0))
                if path == "/api/simple":
                    from . import simple
                    return self._send(200, _cached("simple", lambda: json.dumps(simple.build(desk), default=str)))
                if path == "/api/summary":
                    return self._send(200, _cached("summary", lambda: json.dumps(desk.summary(), default=str)))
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
                if path == "/api/regime_history":   # read-only: per-scan market aggregates from stored snapshots (calibration)
                    from .regime import history_sql
                    rows = [dict(r) for r in desk.db.query(history_sql())]
                    obs = [dict(r) for r in desk.db.query("SELECT ts, heat, mult, paused, components FROM regime_obs ORDER BY id DESC LIMIT 3000")]
                    return self._send(200, json.dumps({"scans": rows, "regime_obs": obs[::-1]}, default=str))
                if path == "/api/export":   # read-only research export, paged by id (no secrets: market data + brain rows)
                    q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                    table = q.get("table", [""])[0]
                    cols = {"snapshots": "id, ts, cycle, mint, symbol, stage, price, mcap, liq, vol_5m, vol_1h, chg_5m, chg_1h, "
                                         "buys_5m, sells_5m, buys_1h, sells_1h, pair_age_min, verdict, signal_strength, sm_n, sm_q, sm_out, "
                                         "flow_buy_sol, flow_sell_sol, flow_n, flow_buyers, top1_pct, top10_pct, holders, p_runner, "
                                         "dev_launches, pace_sol, early10_hold, early20_hold, micro_share, dup_share, dev_sold_frac",
                            "brain_obs": "*", "shadow": "*", "shadow_lab": "*", "r5_rt": "*", "call_book": "*"}.get(table)
                    if not cols:
                        return self._send(400, json.dumps({"error": "table must be snapshots|brain_obs|shadow|shadow_lab|r5_rt|call_book"}))
                    since = int(q.get("since_id", ["0"])[0] or 0)
                    lim = max(1, min(int(q.get("limit", ["5000"])[0] or 5000), 20000))
                    sts = q.get("since_ts", [""])[0]
                    if sts and table in ("snapshots", "call_book"):   # first page by time (ISO), then page on since_id
                        rows = [dict(r) for r in desk.db.query(
                            f"SELECT {cols} FROM {table} WHERE id > ? AND ts >= ? ORDER BY id ASC LIMIT {lim}", (since, sts))]
                    else:
                        rows = [dict(r) for r in desk.db.query(f"SELECT {cols} FROM {table} WHERE id > ? ORDER BY id ASC LIMIT {lim}", (since,))]
                    return self._send(200, json.dumps(rows, default=str))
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
    sm = getattr(desk, "smart", None)
    if sm is not None and sm.started:   # leader only: hand the smart-money ledger to the next instance
        sm.save_state()
    lab = getattr(desk, "lab", None)
    if lab is not None and getattr(desk, "is_leader", False):   # leader only: hand in-flight shadow observations on
        lab.save_state()
    desk.db.close()
