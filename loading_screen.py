"""The "ONE SECOND" loading screen, shown each time a page is opened."""
import time

import streamlit as st

STYLE = """<style>
@property --load { syntax: "<integer>"; initial-value: 0; inherits: true; }
@keyframes load { 0% {--load: 0} 30% {--load: 60} 60% {--load: 85} 100% {--load: 99} }
.one-second { position: fixed; inset: 0; z-index: 9999999; background: #0f1012; color: #fff; display: flex;
  flex-direction: column; align-items: center; justify-content: center; gap: 18px;
  font: 700 20px Arial, Helvetica, sans-serif; animation: load 8s linear forwards; }
.one-second .track { width: min(460px, 80vw); height: 22px; border: 1px solid #8a8a8a; border-radius: 4px; padding: 1px; }
.one-second .fill { height: 100%; width: calc(var(--load) * 1%); overflow: hidden; }
.one-second .fill::before { content: ""; display: block; height: 100%; width: min(456px, calc(80vw - 4px));
  background: linear-gradient(90deg, #c05c36, #3b5a69); }
.one-second .percent { font-size: 16px; counter-reset: load var(--load); }
.one-second .percent::after { content: counter(load) "%"; }
</style>"""
SCREEN = ('<div class="one-second"><div>ONE SECOND</div><div class="track"><div class="fill"></div></div>'
          '<div class="percent"></div></div>')

if not getattr(st, "_loading_screen", False):
    _navigation = st.navigation

    def navigation(*args, **kwargs):
        page = _navigation(*args, **kwargs)
        run = page.run

        def run_with_screen():
            if st.session_state.get("_shown_page") == page.url_path:
                return run()                     # a click or refresh on the same page: no screen
            st.markdown(STYLE, unsafe_allow_html=True)
            screen = st.empty()
            screen.markdown(SCREEN, unsafe_allow_html=True)
            st.session_state["_shown_page"] = page.url_path
            started = time.time()
            run()
            time.sleep(max(0.0, 1.0 - (time.time() - started)))     # long enough to be seen
            screen.empty()

        page.run = run_with_screen
        return page

    st.navigation = navigation
    st._loading_screen = True