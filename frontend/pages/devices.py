"""Devices page: filterable list with a verdict badge per device."""

import pandas as pd
import streamlit as st

import api_client as api
from ui import DEVICE_STATUSES, DEVICE_TYPES, VERDICTS, open_device, show_flash, verdict_badge

ALL = "All"

st.title("Devices")
show_flash()

try:
    all_devices = api.list_devices()
except api.ApiError as error:
    st.error(str(error))
    st.stop()

locations = sorted({d["location"] for d in all_devices})
col_location, col_type, col_status, col_verdict = st.columns(4)
location = col_location.selectbox("Location", [ALL, *locations])
device_type = col_type.selectbox("Type", [ALL, *DEVICE_TYPES])
status = col_status.selectbox("Status", [ALL, *DEVICE_STATUSES])
verdict = col_verdict.selectbox("Verdict", [ALL, *VERDICTS])


def chosen(value: str) -> str | None:
    return None if value == ALL else value


try:
    devices = api.list_devices(
        location=chosen(location),
        device_type=chosen(device_type),
        status=chosen(status),
        verdict=chosen(verdict),
    )
except api.ApiError as error:
    st.error(str(error))
    st.stop()

if not devices:
    st.info("No devices match these filters")
    st.stop()

table = pd.DataFrame(
    [
        {
            "Asset tag": d["asset_tag"],
            "Verdict": verdict_badge(d),
            "Type": d["type"],
            "Model": d["model"],
            "Location": d["location"],
            "Status": d["status"],
            "Purchased": d["purchase_date"],
            "Warranty end": d["warranty_end"],
        }
        for d in devices
    ]
)

st.caption(f"{len(devices)} devices · select a row to open it")
event = st.dataframe(
    table,
    hide_index=True,
    width="stretch",
    on_select="rerun",
    selection_mode="single-row",
)
if event.selection.rows:
    open_device(devices[event.selection.rows[0]]["id"])
