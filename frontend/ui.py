"""Small UI helpers shared by the pages."""

from __future__ import annotations

import streamlit as st

DEVICE_TYPES = ["laptop", "desktop", "monitor"]
DEVICE_STATUSES = ["active", "in_repair", "retired"]
TICKET_CATEGORIES = ["battery", "display", "motherboard", "software", "other"]
VERDICTS = ["OK", "MONITOR", "REPLACE"]

# Status colors (good / warning / critical). Each one is always shown together
# with an icon and the verdict name, never as color alone.
VERDICT_COLORS = {"OK": "#0aac23", "MONITOR": "#fbb315", "REPLACE": "#dc3c3d"}
VERDICT_ICONS = {"OK": "✅", "MONITOR": "⚠️", "REPLACE": "⛔"}

DETAIL_PAGE = "pages/device_detail.py"


def verdict_badge(device: dict) -> str:
    """'⛔ REPLACE (5)', or '— retired' for devices that are not assessed."""
    assessment = device.get("assessment")
    if assessment is None:
        return "— retired"
    verdict = assessment["verdict"]
    return f"{VERDICT_ICONS[verdict]} {verdict} ({assessment['score']})"


def set_flash(message: str) -> None:
    """Remember a success message to show after the next rerun."""
    st.session_state["flash"] = message


def show_flash() -> None:
    message = st.session_state.pop("flash", None)
    if message:
        st.success(message)


def open_device(device_id: int) -> None:
    """Go to the detail page of a device."""
    st.session_state["device_id"] = device_id
    st.switch_page(DETAIL_PAGE)
