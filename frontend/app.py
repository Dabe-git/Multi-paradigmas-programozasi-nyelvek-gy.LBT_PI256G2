"""Streamlit entry point: page setup and navigation.

Run locally:  streamlit run frontend/app.py
"""

import logging

import streamlit as st

from api_client import base_url

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
)

st.set_page_config(page_title="IT Asset & Repair Tracker", page_icon="🖥️", layout="wide")

navigation = st.navigation(
    [
        st.Page("pages/devices.py", title="Devices", icon=":material/list:", default=True),
        st.Page("pages/device_detail.py", title="Device detail", icon=":material/build:"),
        st.Page("pages/add_device.py", title="Add device", icon=":material/add_circle:"),
        st.Page("pages/dashboard.py", title="Dashboard", icon=":material/bar_chart:"),
    ]
)

with st.sidebar:
    st.caption(f"API: {base_url()}")
    st.caption("All data is generated and fictional.")

navigation.run()
