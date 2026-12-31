# Economic Surprise: gauges, table and history chart from surprise_index.json
import json
from datetime import date, timedelta
from pathlib import Path

CURRENCIES = ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF"]
DATA_FILE = Path(__file__).resolve().parents[1] / "surprise_index.json"
COLORS = {"USD": "#2b83e6", "EUR": "#a5aa2a", "GBP": "#1c9c7c", "JPY": "#ee6b3b",
          "AUD": "#6f73e0", "CAD": "#f2b01e", "CHF": "#e0e0e0"}
ZONES = [["Very Bearish", "#e02f36"], ["Bearish", "#f8605f"], ["Neutral", "#c9ccd6"],
         ["Bullish", "#5a5ae0"], ["Very Bullish", "#7a7aff"]]

PAGE = r"""<!DOCTYPE html><html><head><meta charset="utf-8"><style>
:root{--card:#101010;--head:#1a1a21;--txt:#e4e4ea;--mut:#9ca3af;--blue:#4040c0;--red:#f8605f;--grey:#23232b}
*{box-sizing:border-box;margin:0;padding:0}
body{background:transparent;color:var(--txt);font:13px/1.35 Roboto,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;overflow:hidden}
#page{background:var(--card);border-radius:8px;padding:14px 16px 16px}
.bar{display:flex;justify-content:space-between;align-items:center;gap:14px;flex-wrap:wrap;padding-bottom:10px;margin-bottom:10px;border-bottom:1px solid #222228}
h2{font-size:20px;font-weight:700;letter-spacing:.2px;color:#fff}.sub{font-size:11.5px;color:var(--mut)}
.meta{text-align:center;line-height:1.25;font-size:11px;color:var(--mut);font-variant-numeric:tabular-nums}
.meta b{display:block;font-size:11.5px;font-weight:600;color:#d1d5db}
.top{display:flex;gap:16px;align-items:stretch;flex-wrap:wrap}
#gauges{flex:1 1 100%;display:grid;grid-template-columns:repeat(4,minmax(0,1fr));align-content:center;justify-items:center;gap:14px 6px;background:#101010;border:1px solid #262a31;border-radius:8px;padding:12px}
.gc{width:100%;max-width:160px;text-align:center}
.gl{font-size:13px;font-weight:700;color:#fff;letter-spacing:.5px;margin-bottom:2px}
#gauges svg{width:100%;display:block;margin:0 auto}
.g-needle{transform:rotate(var(--a));animation:gsweep .9s cubic-bezier(.2,.8,.2,1)}
@keyframes gsweep{from{transform:rotate(-90deg)}}
@media(max-width:900px){#gauges{grid-template-columns:repeat(3,minmax(0,1fr))}}
#gtip{position:fixed;display:none;z-index:50;pointer-events:none;white-space:pre-line;max-width:320px;background:#000000;color:#ffffff;border:1px solid #1f2320;border-radius:8px;padding:8px 11px;font-size:12px;line-height:1.5}
[data-tip]{cursor:help}
#tbl{flex:1 1 100%;border:1px solid #262a31;border-collapse:collapse;text-align:center;font-variant-numeric:tabular-nums;background:#101010;border-radius:8px;overflow:hidden}
#tbl th{height:52px;background:#101010;color:#9aa0a0;font-size:12.5px;font-weight:600;line-height:1.25;cursor:pointer;user-select:none;border-bottom:1px solid #1f2626}
#tbl th:hover{color:#d1d5db}
#tbl td{height:38px;padding:0 6px;font-size:13.5px;font-weight:500;color:#fff;border:0}
#tbl th:first-child,#tbl td.chg{width:130px}
#tbl td.chg{background:#101010}
#tbl td u{text-decoration:underline;text-underline-offset:3px}
.blue{background:var(--blue)}.red{background:var(--red)}.grey{background:var(--grey)}
.up{color:#6a6af0}.down{color:#f0565b}.z{color:#8b9090}
.hist{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;margin-top:18px;padding-top:14px;border-top:1px solid #222228}
.legend{display:flex;flex-wrap:wrap;gap:6px 20px;margin-top:10px;font-size:12px;color:#e5e7eb}
.legend span{display:inline-flex;align-items:center;gap:6px}
.legend i{display:inline-block;width:22px;height:3px}
select{color-scheme:dark;background:#222227;color:#e5e7eb;border:1px solid #34343c;border-radius:4px;height:30px;width:230px;padding:0 9px;font:500 11.5px Roboto,"Segoe UI",sans-serif;cursor:pointer;outline:none}
#chart{position:relative;width:100%;height:330px;background:#101010}
#tip{position:absolute;display:none;background:#141418;border:1px solid #2f2f38;border-radius:4px;padding:8px 10px;font-size:12px;pointer-events:none;line-height:1.55}
#chart svg{display:block}#chart svg text{fill:#d3d1d7;font-size:12px}
.gc{width:100%;max-width:170px;text-align:center;border:1px solid #262a31;border-radius:6px;overflow:hidden;padding-bottom:6px}
.gl{padding:4px 0}
.band{font-size:12.5px;font-weight:700;color:#fff;padding:3px 0;margin-bottom:6px}
#gauges .gc svg{width:92%}
.hgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px;margin-top:18px}
.hcard{border:1px solid #262a31;border-radius:8px;padding:10px 10px 4px}
.hcard h3{font-size:13px;font-weight:600;text-align:center;color:#d1d5db;margin-bottom:6px}
.hcard svg{width:100%;display:block}.hcard svg text{fill:#9ca3af;font-size:10px}
</style></head><body><div id="page">
<div class="bar">
<div><h2>Economic Surprise - Latest</h2><div class="sub">Citi Economic Surprise Index via Yardeni. Above zero: data is beating forecasts</div></div>
<div class="meta"><b>Latest Reading</b>__LOADED__</div>
</div>
<div class="top"><div id="gauges"></div><table id="tbl"></table></div>
<div class="hgrid" id="bars"></div>
<div class="hist"><div><h2>Economic Surprise - History</h2><div class="legend" id="legend"></div></div>
<select id="range"><option value="30">Last 1 month</option><option value="182" selected>Last 6 months</option><option value="365">Last 1 year</option><option value="730">Last 2 years</option></select></div>
<div id="chart"><svg id="svg"></svg><div id="tip"></div></div>
</div>
<script>
const D=__PAYLOAD__,$=id=>document.getElementById(id);
// ---- gauge: the Asset Scorecard dial (half circle, radial strokes, neon rim, red needle)
const G=D.gauge, CX=120, CY=118;
const gp=(theta,rad)=>{const a=theta*Math.PI/180;return (CX+rad*Math.sin(a)).toFixed(1)+','+(CY-rad*Math.cos(a)).toFixed(1)};
const garc=(a0,a1,rad)=>`M${gp(a0,rad)}A${rad},${rad} 0 0 1 ${gp(a1,rad)}`;
const toDeg=p=>(p-50)/50*90;                           // position 0-100 -> -90..+90 degrees, 0 points straight up
const zoneV=v=>v>0?3:v<0?1:2;
const zoneOf=p=>zoneV((p-50)*2);
const signed=v=>(v>0?'+':'')+v.toFixed(1);
function gauge(r){
  // round dial: white face, red bear arc, blue bull arc, -100 at bottom left, +100 at bottom right
  const v=Math.max(-100,Math.min(100,r.value)), a=v*1.35, cx=120, cy=120;
  const pt=(deg,rad)=>{const t=deg*Math.PI/180;return (cx+rad*Math.sin(t)).toFixed(1)+','+(cy-rad*Math.cos(t)).toFixed(1)};
  const arc=(a0,a1,rad)=>`M${pt(a0,rad)}A${rad},${rad} 0 ${a1-a0>180?1:0} 1 ${pt(a1,rad)}`;
  const word=(deg,rad,text)=>{const q=pt(deg,rad).split(',');return `<text x="${q[0]}" y="${q[1]}" font-size="11" font-weight="600" fill="#333" text-anchor="middle">${text}</text>`};
  let o=`<svg viewBox="0 0 240 240">
   <circle cx="${cx}" cy="${cy}" r="115" fill="#a9abb0"/><circle cx="${cx}" cy="${cy}" r="111" fill="#e4e5e8"/>
   <circle cx="${cx}" cy="${cy}" r="104" fill="#ffffff"/>
   <path d="${arc(-135,-45,90)}" fill="none" stroke="#f0504a" stroke-width="20"/>
   <path d="${arc(45,135,90)}" fill="none" stroke="#3b45c4" stroke-width="20"/>`;
  for(let d=-135;d<=135;d+=13.5)o+=`<path d="M${pt(d,d%135==0?72:74)}L${pt(d,79)}" stroke="#555" stroke-width="1.2"/>`;
  o+=`<path d="M${pt(0,86)}L${pt(0,101)}" stroke="#555" stroke-width="1.6"/>
   ${word(0,57,'Neutral')}${word(-58,60,'Bear')}${word(58,60,'Bull')}${word(-128,62,'-100')}${word(128,62,'+100')}
   <g class="g-needle" style="--a:${a.toFixed(1)}deg;transform-origin:${cx}px ${cy}px">
   <path d="M${cx-5},${cy}L${cx},${cy-84}L${cx+5},${cy}L${cx},${cy+16}Z" fill="#e8622f"/></g>
   <circle cx="${cx}" cy="${cy}" r="14" fill="#4a86ee"/>
   <text x="${cx}" y="197" font-size="28" font-weight="700" fill="#111" text-anchor="middle">${signed(r.value)}</text></svg>`;
  const tip=`${r.ccy}\nScore: ${signed(r.value)}\n${r.date}`;
  return `<div class="gc" data-tip="${tip}"><div class="gl">${r.ccy}</div><div class="band ${r.value>0?"blue":r.value<0?"red":"grey"}">${G.zones[zoneV(r.value)][0]}</div>${o}</div>`;
}
const order=['USD','EUR','GBP','JPY','AUD','CAD','CHF'],byc=Object.fromEntries(D.rows.map(r=>[r.ccy,r]));
$('gauges').innerHTML=order.filter(c=>byc[c]).map(c=>gauge(byc[c])).join('');
// hover tooltip, same style as the Asset Scorecard
const gtip=document.createElement('div');gtip.id='gtip';document.body.appendChild(gtip);
$('gauges').addEventListener('mousemove',e=>{
  const t=e.target.closest('[data-tip]');
  if(!t){gtip.style.display='none';return}
  gtip.textContent=t.dataset.tip;gtip.style.display='block';
  let x=e.clientX+14,y=e.clientY+16;
  if(x+gtip.offsetWidth>innerWidth-6)x=e.clientX-gtip.offsetWidth-14;
  if(y+gtip.offsetHeight>innerHeight-6)y=e.clientY-gtip.offsetHeight-12;
  gtip.style.left=Math.max(6,x)+'px';gtip.style.top=Math.max(6,y)+'px'});
$('gauges').addEventListener('mouseleave',()=>gtip.style.display='none');
const tone=v=>{const z=zoneV(v);return z>2?'blue':z<2?'red':'grey'};
const chg=d=>{if(d==null)return '<span class="z">-</span>';
  return d==0?'<span class="z">0.0</span>':`<span class="${d>0?'up':'down'}">${d>0?'\u25b2':'\u25bc'}</span> ${Math.abs(d).toFixed(1)}`};
let sk='value',dir=-1;
function table(){const key=sk=='bias'?'value':sk,rs=[...D.rows].sort((a,b)=>((a[key]??-1e9)>(b[key]??-1e9)?1:-1)*dir);
  const mark=k=>k==sk?(dir<0?' \u25bc':' \u25b2'):'';
  $('tbl').innerHTML='<tr>'+[['d','Change vs<br>Previous'],['ccy','Symbol'],['bias','Bias'],['value','Score']].map(c=>`<th data-k="${c[0]}">${c[1]}${mark(c[0])}</th>`).join('')+'</tr>'
   +rs.map(r=>{const t=tone(r.value);return `<tr><td class="chg">${chg(r.d)}</td><td class="${t}"><u>${r.ccy}</u></td><td class="${t}">${G.zones[zoneV(r.value)][0]}</td><td class="${t}">${signed(r.value)}</td></tr>`}).join('');
  $('tbl').querySelectorAll('th').forEach(th=>th.onclick=()=>{const k=th.dataset.k;dir=k==sk?-dir:(k=='ccy'?1:-1);sk=k;table()})}
function curve(p){let d='M'+p[0];for(let i=1;i<p.length;i++){const mx=(p[i-1][0]+p[i][0])/2;d+=`C${mx},${p[i-1][1]} ${mx},${p[i][1]} ${p[i][0]},${p[i][1]}`}return d}
const MON="Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(' ');
let long=false;                                          // ranges over ~6 months show the year on the dates
const lab=iso=>{const p=iso.split('-');return long?MON[+p[1]-1]+" '"+p[0].slice(2):MON[+p[1]-1]+' '+(+p[2])};
const day=iso=>{const p=iso.split('-');return MON[+p[1]-1]+' '+(+p[2])+(long?', '+p[0]:'')};
function rangeDays(){const last=new Date(D.days[D.days.length-1]),min=last-(+$('range').value)*864e5;
  return Math.max(1,D.days.filter(d=>new Date(d)>=min).length)}
let view=null;
function draw(){const W=$('chart').clientWidth||900,H=330,L=44,R=20,T=14,B=34,n=rangeDays(),from=D.days.length-n,days=D.days.slice(from);
  long=n>200;
  const all=D.rows.flatMap(r=>D.series[r.ccy].slice(from)).filter(v=>v!=null);
  const lim=Math.max(50,Math.ceil(Math.max(...all.map(Math.abs))/25)*25);
  const x=i=>days.length<2?(L+W-R)/2:L+(W-L-R)*i/(days.length-1),y=v=>T+(H-T-B)*(lim-v)/(2*lim);let s='';
  [-lim,-lim/2,0,lim/2,lim].forEach(v=>s+=`<text x="${L-8}" y="${y(v)+4}" text-anchor="end">${v}</text><line x1="${L}" x2="${W-R}" y1="${y(v)}" y2="${y(v)}" stroke="#ffffff${v==0?'55':'18'}"/>`);
  [...new Set([0,1,2,3,4,5].map(k=>Math.round(k*(days.length-1)/5)))].forEach(i=>s+=`<text x="${x(i)}" y="${H-10}" text-anchor="middle">${lab(days[i])}</text>`);
  D.rows.forEach(r=>{const pts=D.series[r.ccy].slice(from).map((v,i)=>v==null?null:[x(i),y(v)]).filter(Boolean);
    if(pts.length>1)s+=`<path d="${curve(pts)}" fill="none" stroke="${D.colors[r.ccy]}" stroke-width="2.4"/>`;
    if(n<=60)pts.forEach(p=>s+=`<circle cx="${p[0]}" cy="${p[1]}" r="3.5" fill="${D.colors[r.ccy]}"/>`)});
  $('svg').setAttribute('width',W);$('svg').setAttribute('height',H);s+=`<line id="vl" y1="${T}" y2="${H-B}" stroke="#fff" stroke-opacity=".5" style="display:none"/>`;
  $('svg').innerHTML=s;view={W,L,R,from,days,x}}
$('chart').onmousemove=e=>{const px=e.clientX-$('chart').getBoundingClientRect().left,v=view;
  if(!v||px<v.L||px>v.W-v.R)return $('chart').onmouseleave();
  const i=Math.max(0,Math.min(v.days.length-1,Math.round((px-v.L)/(v.W-v.L-v.R)*(v.days.length-1))||0));
  const vl=$('vl');vl.setAttribute('x1',v.x(i));vl.setAttribute('x2',v.x(i));vl.style.display='';
  const lines=D.rows.map(r=>[r.ccy,D.series[r.ccy][v.from+i]]).filter(a=>a[1]!=null).sort((a,b)=>b[1]-a[1])
    .map(a=>`<span style="color:${D.colors[a[0]]}">\u25a0</span> ${a[0]} ${a[1].toFixed(1)}`).join('<br>');
  const tip=$('tip');tip.innerHTML=`<b>${day(v.days[i])}</b><br>${lines}`;tip.style.display='block';
  tip.style.left=(px>v.W/2?px-tip.offsetWidth-14:px+14)+'px';tip.style.top='20px'};
$('chart').onmouseleave=()=>{$('tip').style.display='none';const vl=$('vl');if(vl)vl.style.display='none'};
$('legend').innerHTML=D.rows.map(r=>`<span><i style="background:${D.colors[r.ccy]}"></i>${r.ccy}</span>`).join('');
$('range').onchange=draw;
// score history: one bar chart per currency, one column per day (last reading carried forward)
function bars(){
  const W=360,H=200,L=28,T=4,B=34,ms=864e5,at=s=>Date.parse(s+'T00:00:00Z');
  const end=at(D.days[D.days.length-1]),start=Math.max(at(D.days[0]),end-89*ms);
  const slots=Math.max(30,Math.round((end-start)/ms)+1),first=end-(slots-1)*ms;
  const y=v=>T+(H-T-B)*(100-Math.max(-100,Math.min(100,v)))/200,w=(W-L)/slots;
  const zones=[[100,50,'#3f48cc'],[50,25,'#363d9e'],[-25,-50,'#a84a4f'],[-50,-100,'#e55d5d']];
  $('bars').innerHTML=order.filter(c=>byc[c]).map(c=>{
    let s=zones.map(z=>`<rect x="${L}" y="${y(z[0])}" width="${W-L}" height="${y(z[1])-y(z[0])}" fill="${z[2]}"/>`).join(''),last=null;
    for(let i=0;i<slots;i++){
      const iso=new Date(first+i*ms).toISOString().slice(0,10),k=D.days.indexOf(iso);
      if(k>=0&&D.series[c][k]!=null)last=D.series[c][k];
      if(last!=null&&at(iso)>=start)s+=`<rect x="${L+i*w}" y="${Math.min(y(0),y(last))}" width="${w+.3}" height="${Math.abs(y(last)-y(0))}" fill="#d4d4d8" fill-opacity=".92"><title>${lab(iso)}: ${signed(last)}</title></rect>`;
      if((slots-1-i)%5==0)s+=`<text transform="translate(${L+i*w+w/2},${H-B+12}) rotate(-35)" text-anchor="end">${lab(iso)}</text>`;
    }
    [100,50,0,-50,-100].forEach(v=>s+=`<text x="${L-5}" y="${y(v)+3}" text-anchor="end">${v}</text>`);
    s+=`<line x1="${L}" x2="${W}" y1="${y(0)}" y2="${y(0)}" stroke="#777"/>`;
    return `<div class="hcard"><h3>${c} score history</h3><svg viewBox="0 0 ${W} ${H}">${s}</svg></div>`}).join('')}
bars();
// the frame grows to fit the page, so nothing scrolls inside it
const fit=()=>{const f=window.frameElement;if(!f)return;const h=($('page').offsetHeight+4)+'px';f.style.height=h;
  if(f.parentElement){f.parentElement.style.height=h;f.parentElement.style.flex='0 0 auto'}};
new ResizeObserver(()=>{draw();fit()}).observe($('page'));table();draw();fit();
</script></body></html>"""


def load():
    if not DATA_FILE.is_file():
        return {}
    data = json.loads(DATA_FILE.read_text(encoding="utf-8"))["currencies"]
    return {c: sorted(data[c], key=lambda p: p["date"]) for c in CURRENCIES if data.get(c)}


def index_on(series, day):
    """(value,) of the last reading on or before day, or None."""
    seen = [p["value"] for p in series if p["date"] <= day.isoformat()]
    return (seen[-1],) if seen else None


def compute(today):
    """Used by the Risk Data page: (demo, days, {day: {currency: (value,) or None}})."""
    data = load()
    days = [today - timedelta(days=89 - i) for i in range(90)]
    return False, days, {d: {c: index_on(data.get(c, []), d) for c in CURRENCIES} for d in days}


def payload():
    data = load()
    days = sorted({p["date"] for s in data.values() for p in s})
    rows = [{"ccy": c, "value": s[-1]["value"], "date": s[-1]["date"],
             "score": max(0, min(100, 50 + s[-1]["value"] / 2)),
             "d": round(s[-1]["value"] - s[-2]["value"], 1) if len(s) > 1 else None}
            for c, s in data.items()]
    rows.sort(key=lambda r: -r["value"])
    lookup = {c: {p["date"]: p["value"] for p in s} for c, s in data.items()}
    return {"rows": rows, "days": days, "colors": COLORS,
            "series": {c: [lookup[c].get(d) for d in days] for c in data},
            "gauge": {"strokes": 60, "zones": ZONES}}


def main():
    import streamlit as st
    import streamlit.components.v1 as components
    data = payload()
    if not data["rows"]:
        st.info("No data yet. Run surprise_update.py")
        return
    st.markdown("<style>.stApp,[data-testid='stMain']{background:#000 !important}"
                "[data-testid='stMainBlockContainer']{max-width:1500px !important;padding-top:2.5rem !important}"
                "iframe{border:0;color-scheme:normal}</style>", unsafe_allow_html=True)
    latest = date.fromisoformat(data["days"][-1])
    html = PAGE.replace("__LOADED__", f"{latest:%d %b %Y}").replace("__PAYLOAD__", json.dumps(data))
    components.html(html, height=1100, scrolling=False)


if __name__ in ("__main__", "__page__"):
    main()
