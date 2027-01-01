"""Dukascopy's own live chart, under the currency table."""

SCRIPT = r"""<script>
(()=>{
const pairOf=c=>c==='USD'?'EUR/USD':['JPY','CHF','CAD'].includes(c)?'USD/'+c:c+'/USD';
document.querySelector('.right').insertAdjacentHTML('beforeend',
  `<div class="panel"><div class="head"><div id="liveTitle"></div></div><iframe id="live" style="display:block;width:100%;height:600px;border:0;background:#fff"></iframe></div>`);
let shown='';
const draw=()=>{
  if(cur===shown)return;
  shown=cur;
  const pair=pairOf(cur),cfg={type:'chart',theme:'light',lang:'en',params:{instrument:pair,interval:'1D',series:'CANDLES',offer:'ASK'}};
  document.getElementById('liveTitle').textContent=pair+' live chart (Dukascopy)';
  document.getElementById('live').srcdoc='<body style="margin:0;height:600px"><script src="https://widgets.dukascopy.com/embed/embed.js" async>'+JSON.stringify(cfg)+'<\/script></body>';
};
draw();setInterval(draw,400);
})();
</script>"""


def add(page):
    return page + SCRIPT
