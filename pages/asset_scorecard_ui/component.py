from pathlib import Path
import streamlit.components.v1 as components
component = components.declare_component("asset_scorecard_ui", path=str(Path(__file__).parent))
