import pandas as pd
import plotly.graph_objects as go
import streamlit as st

BAR, LINE = "#3ba7db", "#ef5a3c"
RECESSIONS = [("1980-01-01","1980-07-01"),("1981-07-01","1982-11-01"),("1990-07-01","1991-03-01"),
              ("2001-03-01","2001-11-01"),("2007-12-01","2009-06-01"),("2020-02-01","2020-04-01")]

@st.cache_data(ttl=3600)
def load():
    def get(sid):
        d = pd.read_csv("https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + sid)
        return pd.Series(pd.to_numeric(d[sid], errors="coerce").values, index=pd.to_datetime(d.iloc[:, 0]))
    df = pd.DataFrame({"qoq": get("A191RL1Q225SBEA"), "yoy": get("A191RO1Q156NBEA")})
    return df.loc["1980-01-01":].dropna()

@st.cache_data(ttl=3600)
def load_parts():
    ids = {"Consumer spending": "DPCERY2Q224SBEA", "Business and housing investment": "A006RY2Q224SBEA",
           "Net exports": "A019RY2Q224SBEA", "Government": "A822RY2Q224SBEA", "Real GDP": "A191RL1Q225SBEA"}
    out = {}
    for name, sid in ids.items():
        d = pd.read_csv("https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + sid)
        out[name] = pd.Series(pd.to_numeric(d[sid], errors="coerce").values, index=pd.to_datetime(d.iloc[:, 0]))
    return pd.DataFrame(out).loc["1980-01-01":].dropna()

def render():
    st.markdown("""<style>
    .st-key-gdpcard,.st-key-gdpcard2{background:#111;border:1px solid #2a2a2a;border-radius:12px;padding:22px}
    .st-key-gdpcard h3,.st-key-gdpcard p,.st-key-gdpcard2 h3,.st-key-gdpcard2 p{color:#eee}
    .gdp-leg{display:flex;flex-wrap:wrap;gap:24px;color:#eee;border-top:1px solid #262626;padding-top:14px}
    .gdp-leg i{display:inline-block;width:16px;height:16px;margin-right:8px;vertical-align:-3px}
    .gdp-note{text-align:right;color:#999;font-style:italic;font-size:14px}
    </style>""", unsafe_allow_html=True)
    st.header("Real GDP Growth Rate")
    with st.container(key="gdpcard"):
        st.subheader("Gross Domestic Product (GDP) Growth Rate")
        try:
            df = load()
        except Exception as e:
            st.error(f"Could not load FRED data. Check your connection and reload. ({e})")
            return
        def q(d):
            return f"Q{d.quarter} {d.year}"
        def span(n):
            return f"{q(df.index[-n])} - {q(df.index[-1])}"
        sizes = {span(len(df)): len(df), **{span(n): n for n in (40, 20, 12, 8)}}
        c1, c2, c3 = st.columns([2, 1, 2], vertical_alignment="center")
        c1.markdown("Latest Release: **Dec 23, 2026**  \nNext Release: **Jan 28, 2027**")
        c2.selectbox("Country", ["USD"], key="gdp_country", label_visibility="collapsed")
        choice = c3.selectbox("Date range", list(sizes), key="gdp_range", label_visibility="collapsed")
        df = df.tail(sizes[choice])
        short = len(df) <= 20
        x = [q(d) for d in df.index]
        st.markdown(f'''<div class="gdp-note">% change, real GDP (FRED)</div>
    <div class="gdp-leg"><span><i style="background:{BAR}"></i>Quarter on quarter, annualized (left)</span>
    <span><i style="background:{LINE}"></i>Year on year (right)</span>
    <span><i style="background:#555"></i>Recession</span></div>''', unsafe_allow_html=True)
        fig = go.Figure()
        fig.add_bar(x=x, y=df.qoq, name="QoQ", marker_color=BAR,
                    text=[f"<b>{v:.1f}%</b>" for v in df.qoq] if short else None,
                    textposition="inside", textfont=dict(color="white"))
        fig.add_scatter(x=x, y=df.yoy, name="YoY", yaxis="y2", mode="lines", line=dict(color=LINE, width=3))
        for a, b in RECESSIONS:
            hit = [i for i, d in enumerate(df.index) if pd.Timestamp(a) <= d < pd.Timestamp(b)]
            if hit:
                fig.add_vrect(x0=hit[0] - 0.5, x1=hit[-1] + 0.5, fillcolor="#888", opacity=0.18, line_width=0)
        top = max(df.qoq.abs().max(), df.yoy.abs().max() * 2.53) * 1.09
        axis = dict(ticksuffix="%", zerolinecolor="#444")
        fig.update_layout(height=420, showlegend=False, paper_bgcolor="#111", plot_bgcolor="#111",
            font=dict(color="#aaa"), margin=dict(l=10, r=10, t=10, b=10), hovermode="x unified",
            xaxis=dict(type="category", nticks=24),
            yaxis=dict(range=[-top, top], showgrid=False, title="Quarter on quarter", **axis),
            yaxis2=dict(range=[-top / 2.53, top / 2.53], overlaying="y", side="right",
                        showgrid=False, title="Year on year", **axis))
        st.plotly_chart(fig, use_container_width=True, theme=None)
    _components()

def _components():
    with st.container(key="gdpcard2"):
        st.subheader("GDP by Component")
        try:
            df = load_parts()
        except Exception as e:
            st.error(f"Could not load FRED data. Check your connection and reload. ({e})")
            return
        def q(d):
            return f"Q{d.quarter} {d.year}"
        def span(n):
            return f"{q(df.index[-n])} - {q(df.index[-1])}"
        sizes = {span(n): n for n in (12, 8, 20, 40)}
        sizes[span(len(df))] = len(df)
        c1, c2, c3 = st.columns([2, 1, 2], vertical_alignment="center")
        c1.markdown("Latest Release: **Dec 23, 2026**  \nNext Release: **Jan 28, 2027**")
        c2.selectbox("Country", ["USD"], key="part_country", label_visibility="collapsed")
        choice = c3.selectbox("Date range", list(sizes), key="part_range", label_visibility="collapsed")
        df = df.tail(sizes[choice])
        x = [q(d) for d in df.index]
        colors = [BAR, "#1a73e8", "#9bd3f0", "#56708a"]
        keys = "".join(f'<span><i style="background:{c}"></i>{n}</span>' for n, c in zip(df.columns, colors))
        st.markdown(f'<div class="gdp-note">Percentage points of annualized real GDP growth</div>'
                    f'<div class="gdp-leg">{keys}<span><i style="background:{LINE}"></i>Real GDP</span></div>',
                    unsafe_allow_html=True)
        fig = go.Figure()
        for name, color in zip(df.columns, colors):
            fig.add_bar(x=x, y=df[name], name=name, marker_color=color)
        fig.add_scatter(x=x, y=df["Real GDP"], name="Real GDP", mode="lines+markers",
                        line=dict(color=LINE, width=3))
        # invisible trace so the right axis is drawn
        fig.add_scatter(x=x, y=df["Real GDP"], yaxis="y2", opacity=0, hoverinfo="skip")
        for a, b in RECESSIONS:
            hit = [i for i, d in enumerate(df.index) if pd.Timestamp(a) <= d < pd.Timestamp(b)]
            if hit:
                fig.add_vrect(x0=hit[0] - 0.5, x1=hit[-1] + 0.5, fillcolor="#888", opacity=0.18, line_width=0)
        parts = df.drop(columns="Real GDP")
        top = max(parts.clip(lower=0).sum(axis=1).max(), -parts.clip(upper=0).sum(axis=1).min(),
                  df["Real GDP"].abs().max()) * 1.1
        axis = dict(range=[-top, top], ticksuffix="%", zerolinecolor="#444", showgrid=False)
        fig.update_layout(height=420, barmode="relative", showlegend=False, paper_bgcolor="#111",
            plot_bgcolor="#111", font=dict(color="#aaa"), margin=dict(l=10, r=10, t=10, b=10),
            hovermode="x unified", xaxis=dict(type="category", nticks=24), yaxis=axis,
            yaxis2=dict(overlaying="y", side="right", **axis))
        st.plotly_chart(fig, use_container_width=True, theme=None)