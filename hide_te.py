"""Hides the Trading Economics buttons and error box: the data is fetched on the PC instead."""
import streamlit as st
from streamlit.delta_generator import DeltaGenerator

HIDDEN_BUTTONS = ("data now", "Open Chrome once")


def _button_filter(draw, label_at):
    def button(*args, **kwargs):
        label = str(args[label_at] if len(args) > label_at else kwargs.get("label", ""))
        if any(text in label for text in HIDDEN_BUTTONS):
            return False
        return draw(*args, **kwargs)
    return button


def _error_filter(draw, body_at):
    def error(*args, **kwargs):
        body = str(args[body_at] if len(args) > body_at else kwargs.get("body", ""))
        if body.startswith("Trading Economics"):
            return None
        return draw(*args, **kwargs)
    return error


if not getattr(st, "_te_hidden", False):
    st.button, st.error = _button_filter(st.button, 0), _error_filter(st.error, 0)
    DeltaGenerator.button = _button_filter(DeltaGenerator.button, 1)
    DeltaGenerator.error = _error_filter(DeltaGenerator.error, 1)
    st._te_hidden = True