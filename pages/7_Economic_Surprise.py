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
/* heatmap design */
*{box-sizing:border-box;margin:0;padding:0}
body{background:#101010;color:#e4e5e9;font:15px Inter,"Segoe UI",Roboto,sans-serif;font-variant-numeric:tabular-nums;overflow:hidden}
#page{padding:0 8px 10px}
.brand{display:flex;align-items:center;gap:10px;padding:8px 2px}
.brand b{display:block;font-size:18px;line-height:1.2}.brand i{display:block;font-size:12.5px;color:#b4b4bb}
.brand em{margin-left:auto;align-self:flex-end;font-size:12.5px;color:#8b8f98}
.grid{display:grid;grid-template-columns:33% minmax(0,1fr);gap:10px;align-items:start}
.grid>div{min-width:0}
select{color-scheme:dark;width:100%;height:38px;background:#1f1f22;color:#fff;border:1px solid #2a2a2e;border-radius:8px;padding:0 10px;font:600 15px Inter,"Segoe UI",sans-serif;cursor:pointer;margin-bottom:6px}
.card{border:1px solid #262626;border-radius:6px;overflow:hidden;margin-bottom:8px}
.band{text-align:center;font-size:17px;font-weight:600;color:#fff;padding:6px}
.blue{background:#3d46d1}.red{background:#f05f5e}.grey{background:#48474f}
.band.grey{background:#262626}
.dial{display:block;width:100%;max-width:200px;margin:0 auto;padding:10px 0}
#rows{padding:6px 4px 8px 10px}
.row{display:flex;justify-content:space-between;align-items:center;font-size:17px;height:28px}
.row b{width:29%;height:100%;line-height:28px;text-align:center;font-weight:400;color:#fff}
.history{padding:0 8px;margin-bottom:8px}.history svg{display:block;width:100%}
.htitle{text-align:center;font-style:italic;font-size:21px;color:#b4b4bb;padding:16px 0 12px}
.panel{border:2px solid #45444c;border-radius:2px;margin-bottom:8px;overflow:hidden}
.head{display:flex;justify-content:space-between;align-items:center;gap:10px;background:#3a3940;min-height:33px;padding:4px 8px;font-size:15.5px;font-style:italic;color:#d4d4da}
.head span{font-style:normal;font-size:14.5px;white-space:nowrap}
.body{padding:8px}.body svg{display:block;width:100%}
table{width:100%;border-collapse:collapse;text-align:center}
th{background:#3a3940;color:#d4d4da;font-size:15.5px;font-style:italic;font-weight:400;height:31px;padding:2px 4px;line-height:1.15}
th:first-child,td:first-child{text-align:left;padding-left:8px}
td{height:28px;font-size:14.5px;padding:1px 4px;white-space:nowrap}
tbody tr{cursor:pointer}tbody tr:hover,tr.on,tr.sel{background:#1f1f22}
tr.on td:first-child,tr.sel td:first-child{font-weight:700;box-shadow:inset 3px 0 #fff}
td.bias{color:#fff;font-weight:500;width:28%}
.up{color:#4cb8f5}.down{color:#f0565b}
@media(max-width:820px){.grid{grid-template-columns:minmax(0,1fr)}}
</style></head><body><div id="page">
<div class="brand">
__BRAND__
<div><b>Economic Surprise</b><i>Citi Economic Surprise Index via Yardeni. Above zero: data is beating forecasts</i></div>
<em>Latest reading: __LOADED__</em></div>
<div class="grid">
<div class="left"><select id="ccy"></select>
<div class="card"><div class="band" id="band"></div><div id="dial"></div><div id="rows"></div></div>
<div class="history"><div class="htitle">Score history</div><div id="bars"></div></div>
<div class="panel"><table><thead><tr><th>Currency pair</th><th>Bias</th><th>Eco score</th></tr></thead><tbody id="pairs"></tbody></table></div></div>
<div class="right">
<div class="panel"><table><thead><tr><th>Currency</th><th>Bias</th><th>Score</th><th>Change</th><th>Date</th></tr></thead><tbody id="all"></tbody></table></div>
</div></div>
<div class="panel wide"><div class="head"><div id="oddsTitle"></div><span id="oddsNow"></span></div><div class="body" id="odds"></div></div>
</div>
<script>
const D=__PAYLOAD__,$=id=>document.getElementById(id);
const NAMES={USD:'United States',EUR:'Eurozone',GBP:'United Kingdom',JPY:'Japan',AUD:'Australia',CAD:'Canada',CHF:'Switzerland'};
const zoneV=v=>v>=50?4:v>25?3:v<=-50?0:v<-25?1:2;
const word=v=>D.gauge.zones[zoneV(v)][0];
const tone=v=>zoneV(v)>2?'blue':zoneV(v)<2?'red':'grey';
const signed=v=>(v>0?'+':'')+v.toFixed(1);
const chg=d=>d==null?'-':d==0?'0.0':`<span class="${d>0?'up':'down'}">${signed(d)}</span>`;
const at=s=>Date.parse(s+'T00:00:00Z'),DAY=864e5;
const MON='Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split(' ');
const lab=s=>MON[+s.slice(5,7)-1]+' '+(+s.slice(8,10));
const text=(x,y,t,anchor,size,fill,extra='')=>`<text x="${x}" y="${y}" text-anchor="${anchor}" font-size="${size}" fill="${fill}" ${extra}>${t}</text>`;
function dial(v){
  const c=120,a=Math.max(-100,Math.min(100,v))*1.2;
  const pt=(deg,r)=>{const t=deg*Math.PI/180;return (c+r*Math.sin(t)).toFixed(1)+','+(c-r*Math.cos(t)).toFixed(1)};
  const arc=(p,q,col)=>`<path d="M${pt(p,90)}A90,90 0 0 1 ${pt(q,90)}" fill="none" stroke="${col}" stroke-width="20"/>`;
  let s=`<circle cx="${c}" cy="${c}" r="115" fill="#9a9ca1"/><circle cx="${c}" cy="${c}" r="111" fill="#fff"/>`
    +arc(-120,-30,'#e8453f')+arc(-30,30,'#d4d4d6')+arc(30,120,'#2f3fd0');
  for(let d=-120;d<=120;d+=12)s+=`<path d="M${pt(d,73)}L${pt(d,79)}" stroke="#555" stroke-width="1.2"/>`;
  const bold='font-weight="700"';
  s+=text(c,64,'Neutral','middle',13,'#101010',bold)+text(60,129,'Bear','middle',13,'#101010',bold)+text(182,129,'Bull','middle',13,'#101010',bold)
   +`<path d="M${pt(a-90,5)}L${pt(a,80)}L${pt(a+90,5)}Z" fill="#2f6fd8"/><circle cx="${c}" cy="${c}" r="13" fill="#2f6fd8" stroke="#1d4f9e" stroke-width="2"/>`
   +text(c,201,signed(v),'middle',34,'#101010',bold);
  return `<svg class="dial" viewBox="0 0 240 240">${s}</svg>`}
const byc=Object.fromEntries(D.rows.map(r=>[r.ccy,r]));
let cur=byc.USD?'USD':D.rows[0].ccy;
function barChart(c){
  // one bar per calendar day, sized to fill the space beside the gauge, with the same hover as the rate chart
  const box=$('bars');
  const byDay={};D.days.forEach((d,i)=>{if(D.series[c][i]!=null)byDay[d]=D.series[c][i]});
  const end=Math.max(Date.now()-Date.now()%DAY,at(D.days[D.days.length-1])),n=61,W=box.clientWidth||405,head=6,foot=50,step=W/n;
  const H=Math.round(W*275/405),mid=head+H/2;
  const top=Math.max(100,...Object.values(byDay).map(Math.abs)),y=v=>mid-v/top*H/2;
  let s=[[top,50,'#3f47cb'],[50,25,'#39419e'],[-25,-50,'#b65251'],[-50,-top,'#ed6261']]
    .map(z=>`<rect x="0" y="${y(z[0])}" width="${W}" height="${y(z[1])-y(z[0])}" fill="${z[2]}"/>`).join('');
  s+=[top,50,25,-25,-50,-top].map(v=>`<line x1="0" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="#c9c9d0" stroke-opacity=".45" stroke-dasharray="2 3"/>`).join('');
  let last=null;const pts=[],every=Math.max(6,Math.ceil(34/step));
  const first=Math.max(at(Object.keys(byDay).sort()[0]),end-(n-1)*DAY);
  D.days.forEach(d=>{if(at(d)<first&&byDay[d]!=null)last=byDay[d]});
  for(let i=0;i<n;i++){
    const d=new Date(first+i*DAY).toISOString().slice(0,10),x=i*step,fresh=byDay[d]!=null;
    if(fresh)last=byDay[d];
    if(last!=null&&at(d)<=end){pts.push({d,v:last,fresh,x:x+step/2});
      s+=`<rect x="${x}" y="${Math.min(y(last),mid)}" width="${step+.3}" height="${Math.max(1,Math.abs(y(last)-mid))}" fill="#bdbdbd" stroke="#d0d0d0" stroke-width=".5"/>`}
    if(!i)s+=text(0,head+H+16,lab(d),'start',11,'#b4b4bb');
    if(i>every&&i%every==0&&x>34)s+=text(0,0,lab(d),'end',11,'#b4b4bb',`transform="translate(${x+step/2},${head+H+14}) rotate(-30)"`)}
  box.style.position='relative';
  box.innerHTML=`<svg viewBox="0 0 ${W} ${head+H+foot}">${s}<g id="hcross" style="display:none"><line id="hvl" y1="${head}" y2="${head+H}" stroke="#fff"/><line id="hhl" x1="0" x2="${W}" stroke="#fff" stroke-opacity=".6"/><circle id="hdot" r="4" fill="#ffd24a" stroke="#222"/></g></svg><div id="htip" style="display:none;position:absolute;pointer-events:none;background:#fff;color:#222;border-radius:4px;padding:8px 12px;font-size:13px;white-space:nowrap;box-shadow:0 2px 10px #000a"></div>`;
  const svg=box.querySelector('svg'),tip=$('htip'),cross=$('hcross');
  const set=(id,o)=>Object.entries(o).forEach(([k,v])=>$(id).setAttribute(k,v));
  svg.style.touchAction='pan-y';
  svg.onpointermove=svg.onpointerdown=e=>{
    if(!pts.length)return;
    const r=svg.getBoundingClientRect(),mx=(e.clientX-r.left)*W/r.width,my=(e.clientY-r.top)*(head+H+foot)/r.height;
    const p=pts.reduce((m,q)=>Math.abs(q.x-mx)<Math.abs(m.x-mx)?q:m),hy=Math.max(head,Math.min(head+H,my));
    cross.style.display='';set('hvl',{x1:p.x,x2:p.x});set('hhl',{y1:hy,y2:hy});set('hdot',{cx:p.x,cy:y(p.v)});
    const day=new Date(at(p.d)).toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'short',year:'numeric',timeZone:'UTC'});
    tip.innerHTML=`<div style="color:#666;font-size:12px">${day}</div><div><span style="color:${p.v<0?'#f05a5a':'#3b45d0'}">&#9679;</span> ${c} Surprise Score: <b>${signed(p.v)}</b>${p.fresh?' (updated)':''}</div>`;
    tip.style.display='block';
    const o=box.getBoundingClientRect(),left=r.left-o.left+p.x*r.width/W,topPx=r.top-o.top+hy*r.height/(head+H+foot);
    tip.style.left=Math.max(0,left+tip.offsetWidth+14>box.clientWidth?left-tip.offsetWidth-14:left+14)+'px';
    tip.style.top=Math.max(0,Math.min(box.clientHeight-tip.offsetHeight,topPx-tip.offsetHeight/2))+'px'};
  svg.onpointerleave=()=>{cross.style.display='none';tip.style.display='none'}}
// redraw when the window width changes
let barW=0;
new ResizeObserver(()=>{const w=$('bars').clientWidth;if(w&&w!==barW){barW=w;barChart(cur);odds()}}).observe($('bars'));
// click a currency pair to see its score history
document.addEventListener('click',e=>{
  const row=e.target.closest('#pairs tr');
  if(!row)return;
  e.stopPropagation();
  const p=row.cells[0].textContent.trim().replace('/',''),a=D.series[p.slice(0,3)],b=D.series[p.slice(3)];
  if(!a||!b)return;
  let x=null,y=null;
  D.series[p]=D.days.map((d,i)=>{if(a[i]!=null)x=a[i];if(b[i]!=null)y=b[i];return x==null||y==null?null:Math.round((x-y)*10)/10});
  barChart(p);
  delete D.series[p];
  document.querySelector('.htitle').textContent=p+' score history';
},true);
document.addEventListener('change',()=>{document.querySelector('.htitle').textContent='Score history'});
// US dollar pairs: base currency's surprise score minus the quote currency's
function pairs(){
  const list=['USDCAD','USDJPY','USDCHF','EURUSD','NZDUSD','AUDUSD','GBPUSD']
    .map(p=>({p,b:byc[p.slice(0,3)],q:byc[p.slice(3)],other:p.replace('USD','')}))
    .filter(x=>x.b&&x.q).map(x=>({...x,v:Math.round(x.b.value-x.q.value)})).sort((a,b)=>b.v-a.v);
  $('pairs').innerHTML=list.map(x=>`<tr data-c="${x.other}" class="${x.other==cur?'sel':''}"><td>${x.p}</td><td class="bias ${tone(x.v)}">${word(x.v)}</td><td>${x.v}</td></tr>`).join('')}
const ODDS=__ODDS__;
function odds(){
  const who=ODDS[cur]?cur:'USD',rows=ODDS[who]||[],W=Math.max(320,($('odds').clientWidth||1116)-16),H=420,L=34,T=8,B=26;
  $('oddsTitle').textContent=who+' probability of next move: rate hike / cut (MacroMicro)';
  if(!rows.length){$('odds').textContent='No data yet';return}
  const a=at(rows[0][0]),span=Math.max(DAY,at(rows[rows.length-1][0])-a);
  const x=r=>L+(W-L-8)*(at(r[0])-a)/span,y=v=>T+(H-T-B)*(100-v)/100,last=rows[rows.length-1];
  let s=[0,25,50,75,100].map(v=>`<line x1="${L}" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="#2c2c33"/>`+text(L-6,y(v)+4,v,'end',11,'#9ca3af')).join('');
  for(let i=0;i<6;i++){const r=rows[Math.round(i*(rows.length-1)/5)];s+=text(x(r),H-8,lab(r[0])+' '+r[0].slice(2,4),i?i<5?'middle':'end':'start',11,'#9ca3af')}
  [[1,'#3fb0e0'],[2,'#ea5b43']].forEach(([k,c])=>s+=`<polyline fill="none" stroke="${c}" stroke-width="2" points="${rows.map(r=>x(r).toFixed(1)+','+y(r[k]).toFixed(1)).join(' ')}"/>`);
  $('oddsNow').innerHTML=`<b style="color:#3fb0e0">Hike ${last[1]}%</b> &nbsp; <b style="color:#ea5b43">Cut ${last[2]}%</b>`;
  const box=$('odds');box.style.position='relative';
  box.innerHTML=`<svg viewBox="0 0 ${W} ${H}">${s}<g id="cross" style="display:none"><line id="vl" y1="${T}" y2="${H-B}" stroke="#9ca3af"/><line id="hl" x1="${L}" x2="${W-8}" stroke="#6b7280"/><circle id="d1" r="4" fill="#3fb0e0"/><circle id="d2" r="4" fill="#ea5b43"/></g></svg><div id="tip" style="display:none;position:absolute;pointer-events:none;background:#fff;color:#222;border-radius:4px;padding:8px 12px;font-size:13px;white-space:nowrap;box-shadow:0 2px 10px #000a"></div>`;
  const svg=box.querySelector('svg'),tip=$('tip'),cross=$('cross');
  const set=(id,o)=>Object.entries(o).forEach(([k,v])=>$(id).setAttribute(k,v));
  svg.style.touchAction='pan-y';
  svg.onpointermove=svg.onpointerdown=e=>{
    const r=svg.getBoundingClientRect(),mx=(e.clientX-r.left)*W/r.width,my=(e.clientY-r.top)*H/r.height;
    const p=rows.reduce((m,q)=>Math.abs(x(q)-mx)<Math.abs(x(m)-mx)?q:m),px=x(p),hy=Math.max(T,Math.min(H-B,my));
    cross.style.display='';set('vl',{x1:px,x2:px});set('hl',{y1:hy,y2:hy});set('d1',{cx:px,cy:y(p[1])});set('d2',{cx:px,cy:y(p[2])});
    const day=new Date(at(p[0])).toLocaleDateString('en-GB',{weekday:'long',day:'numeric',month:'short',year:'numeric',timeZone:'UTC'});
    tip.innerHTML=`<div style="color:#666;font-size:12px">${day}</div><div><span style="color:#3fb0e0">&#9679;</span> Next Move Hike Probability: <b>${p[1]}</b></div><div><span style="color:#ea5b43">&#9679;</span> Next Move Cut Probability: <b>${p[2]}</b></div>`;
    tip.style.display='block';
    const o=box.getBoundingClientRect(),left=r.left-o.left+px*r.width/W,top=r.top-o.top+hy*r.height/H;
    tip.style.left=Math.max(0,left+tip.offsetWidth+14>box.clientWidth?left-tip.offsetWidth-14:left+14)+'px';
    tip.style.top=Math.max(0,Math.min(box.clientHeight-tip.offsetHeight,top-tip.offsetHeight/2))+'px'};
  svg.onpointerleave=()=>{cross.style.display='none';tip.style.display='none'}}
function show(){
  odds();
  pairs();
  const r=byc[cur],rank=D.rows.findIndex(x=>x.ccy==cur)+1;
  $('ccy').value=cur;$('band').className='band '+tone(r.value);$('band').textContent=word(r.value);$('dial').innerHTML=dial(r.value);
  $('rows').innerHTML=[['Surprise score',`<b class="${tone(r.value)}">${signed(r.value)}</b>`],['Change vs previous',`<b>${chg(r.d)}</b>`],
    ['Strength rank',`<b>${rank} of ${D.rows.length}</b>`],['Reading date',`<b>${lab(r.date)}</b>`]]
    .map(a=>`<div class="row"><span>${a[0]}</span>${a[1]}</div>`).join('');
  barChart(cur);
  $('all').innerHTML=D.rows.map(x=>`<tr data-c="${x.ccy}" class="${x.ccy==cur?'on':''}"><td>${x.ccy}</td><td class="bias ${tone(x.value)}">${word(x.value)}</td><td>${signed(x.value)}</td><td>${chg(x.d)}</td><td>${lab(x.date)}</td></tr>`).join('')}
$('ccy').innerHTML=Object.keys(NAMES).filter(c=>byc[c]).map(c=>`<option value="${c}">Symbol: ${c} - ${NAMES[c]}</option>`).join('');
$('ccy').onchange=e=>{cur=e.target.value;show()};
$('pairs').onclick=e=>{const t=e.target.closest('tr');if(t){cur=t.dataset.c;show()}};
$('all').onclick=e=>{const t=e.target.closest('tr');if(t){cur=t.dataset.c;show()}};
// the frame grows to fit the page, so nothing scrolls inside it
const fit=()=>{const f=window.frameElement;if(!f)return;const h=($('page').offsetHeight+4)+'px';f.style.height=h;
  if(f.parentElement){f.parentElement.style.height=h;f.parentElement.style.flex='0 0 auto'}};
new ResizeObserver(fit).observe($('page'));show();fit();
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
    st.markdown("<style>.stApp,[data-testid='stMain']{background:#101010 !important}"
                "[data-testid='stMainBlockContainer']{max-width:1340px !important;padding-left:28px !important;padding-right:28px !important}"
                "iframe{border:0;color-scheme:normal}</style>", unsafe_allow_html=True)
    latest = date.fromisoformat(data["days"][-1])
    html = __import__("live_charts").add(PAGE).replace("__BRAND__", __import__("brand").img(40)).replace("__LOADED__", f"{latest:%d %b %Y}").replace("__PAYLOAD__", json.dumps(data))
    saved = Path(__file__).resolve().parent.parent / "macromicro_odds.json"
    html = html.replace("__ODDS__", saved.read_text(encoding="utf-8") if saved.exists() else "{}")
    components.html(html, height=1100, scrolling=False)


if __name__ in ("__main__", "__page__"):
    main()
