"""Dukascopy's live chart, framed directly under the currency table."""
import json
from urllib.parse import quote

ANCHOR = '<tbody id="all"></tbody></table></div>'


def chart_url(pair):
    params = {"instrument": pair, "interval": "1D", "series": "CANDLES", "offer": "ASK", "theme": "light"}
    return "https://chart.dukascopy.com?init=" + quote(json.dumps(params, separators=(",", ":")), safe="")


PANEL = ('<div class="panel"><div class="head"><div id="liveTitle">EUR/USD live chart (Dukascopy)</div></div>'
         '<div style="padding:8px 10px;font-size:14.5px;font-weight:600;color:#fff;background:#262626">Follow the daily trend; enter on a pullback or break and retest (1H or 4H).</div>'
         '<iframe id="live" src="' + chart_url("EUR/USD") + '" '
         'style="display:block;width:100%;height:600px;border:0;background:#fff"></iframe></div>')

SCRIPT = r"""<script>
(()=>{
const frame=document.getElementById('live'),title=document.getElementById('liveTitle');
const urlOf=pair=>'https://chart.dukascopy.com?init='+encodeURIComponent(JSON.stringify({instrument:pair,interval:'1D',series:'CANDLES',offer:'ASK',theme:'light'}));
let shown='EUR/USD';
const draw=()=>{
  const s=document.getElementById('ccy'),left=document.querySelector('.left');
  if(left)frame.style.height=Math.max(600,Math.round(left.getBoundingClientRect().bottom-frame.getBoundingClientRect().top-10))+'px';
  const o=s&&s.options[s.selectedIndex];
  const m=o&&(o.value+' '+o.text).match(/EUR|GBP|AUD|NZD|JPY|CHF|CAD|USD/);
  if(!m)return;
  const c=m[0],pair=c==='USD'?'EUR/USD':['JPY','CHF','CAD'].includes(c)?'USD/'+c:c+'/USD';
  if(pair===shown)return;
  shown=pair;title.textContent=pair+' live chart (Dukascopy)';frame.src=urlOf(pair);
};
draw();setInterval(draw,500);
})();
</script>"""


def add(page):
    if ANCHOR in page:
        page = page.replace(ANCHOR, ANCHOR + PANEL, 1)
    else:
        page += PANEL
    return page + SCRIPT
