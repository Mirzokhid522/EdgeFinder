"""Dukascopy's own live chart, filling the space under the currency table."""

ANCHOR = '<tbody id="all"></tbody></table></div>'
PANEL = ('<div class="panel"><div class="head"><div id="liveTitle">Live chart loading</div></div>'
         '<iframe id="live" style="display:block;width:100%;height:600px;border:0;background:#fff"></iframe></div>')

SCRIPT = r"""<script>
(()=>{
const pairOf=c=>c==='USD'?'EUR/USD':['JPY','CHF','CAD'].includes(c)?'USD/'+c:c+'/USD';
const frame=document.getElementById('live'),left=document.querySelector('.left');
let shown='',tall=600;
const draw=()=>{
  const h=Math.max(600,Math.round(left.getBoundingClientRect().bottom-frame.getBoundingClientRect().top-10));
  if(cur===shown&&Math.abs(h-tall)<20)return;
  shown=cur;tall=h;frame.style.height=h+'px';
  const pair=pairOf(cur),cfg={type:'chart',theme:'light',lang:'en',params:{instrument:pair,interval:'1D',series:'CANDLES',offer:'ASK'}};
  document.getElementById('liveTitle').textContent=pair+' live chart (Dukascopy)';
  frame.srcdoc='<body style="margin:0;height:'+h+'px"><script src="https://widgets.dukascopy.com/embed/embed.js" async>'+JSON.stringify(cfg)+'<\/script></body>';
};
draw();setInterval(draw,500);
})();
</script>"""


def add(page):
    if ANCHOR in page:
        page = page.replace(ANCHOR, ANCHOR + PANEL, 1)
    else:                      # layout changed: still show the chart, at the end of the page
        page += PANEL
    return page + SCRIPT
