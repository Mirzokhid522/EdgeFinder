from pathlib import Path
import streamlit.components.v1 as components
panel = components.declare_component("yield_2y_panel", path=str(Path(__file__).resolve().parent))
