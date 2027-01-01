"""One background theme for every page, matching the Asset Scorecard."""
import streamlit as st
import streamlit.components.v1 as components

PAGE, BOX, LINE, HEAD = "#101010", "#101010", "#262a31", "#101010"

APP_CSS = f"""<style>
html body #root .stApp, html body #root [data-testid='stAppViewContainer'], html body #root [data-testid='stMain'],
html body #root [data-testid='stMainBlockContainer'], html body #root [data-testid='stHeader'] {{ background:{PAGE} !important; }}
html body #root [data-testid='stMain'] iframe {{ background:{PAGE} !important; }}
html body #root [data-testid='stMetric'], html body #root [data-testid='stExpander'] {{
    background:{BOX} !important; border:1px solid {LINE} !important; border-radius:8px; }}
html body #root .js-plotly-plot .main-svg {{ background:{BOX} !important; }}
html body #root .js-plotly-plot rect.bg {{ fill:{BOX} !important; }}
</style>"""

FRAME = f"""<style>
html, body, body.inf-body {{ background:{PAGE} !important; }}
.inf-card, .card, .panel {{ background:{BOX} !important; border:1px solid {LINE} !important; border-radius:8px !important; overflow:visible; }}
.inf-card > .top, .card > .top, .panel > .top-bar {{ background:{HEAD} !important; border-radius:8px 8px 0 0; }}
</style>
<script>
// chart boxes with other class names: any large, dark block gets the box colour
(function () {{
  function paint() {{
    document.querySelectorAll('body div, body section, body table').forEach(function (el) {{
      if (el.matches('.inf-card, .card, .panel, .top, .top-bar')) return;
      var c = getComputedStyle(el).backgroundColor.match(/[\\d.]+/g);
      if (!c || (c.length > 3 && +c[3] === 0) || Math.max(+c[0], +c[1], +c[2]) > 45) return;
      if (el.offsetWidth > window.innerWidth * 0.6 && el.offsetHeight > 150)
        el.style.setProperty('background', '{BOX}', 'important');
    }});
  }}
  paint(); setTimeout(paint, 800);
}})();
</script>"""


def apply():
    if not hasattr(components, "_plain_html"):
        components._plain_html = components.html

    def themed(html, *args, **kwargs):
        at = html.rfind("</body>")
        html = html[:at] + FRAME + html[at:] if at >= 0 else html + FRAME
        return components._plain_html(html, *args, **kwargs)

    components.html = themed
    st.markdown(APP_CSS, unsafe_allow_html=True)