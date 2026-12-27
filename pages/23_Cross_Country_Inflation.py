import streamlit as st

st.title("Cross-Country Inflation")
st.caption("Compare inflation readings across major economies.")

st.page_link("pages/24_CC_CPI.py", label="CPI comparison", icon=":material/compare_arrows:")
st.page_link("pages/25_CC_Core_CPI.py", label="Core CPI comparison", icon=":material/compare_arrows:")
st.page_link("pages/26_CC_PPI.py", label="PPI comparison", icon=":material/compare_arrows:")