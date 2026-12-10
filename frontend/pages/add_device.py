"""Add device page. The form gives hints, but the API's validation decides."""

import re
from datetime import UTC, datetime, timedelta

import streamlit as st

import api_client as api
from ui import DETAIL_PAGE, DEVICE_TYPES

ASSET_TAG_PATTERN = re.compile(r"IT-\d{4}")

st.title("Add device")

try:
    locations = sorted({d["location"] for d in api.list_devices()})
except api.ApiError:
    locations = []  # the form still works; the API reports any real problem

today = datetime.now(UTC).date()

with st.form("add_device"):
    col_left, col_right = st.columns(2)
    asset_tag = col_left.text_input(
        "Asset tag", placeholder="IT-0031", help="IT- followed by 4 digits"
    )
    serial = col_right.text_input("Serial number")
    device_type = col_left.selectbox("Type", DEVICE_TYPES)
    model = col_right.text_input("Model", placeholder="Aster L14")
    location = col_left.selectbox(
        "Location",
        locations,
        index=None,
        accept_new_options=True,
        placeholder="Choose or type a new location",
    )
    purchase_date = col_left.date_input("Purchase date", value=today, max_value=today)
    warranty_end = col_right.date_input(
        "Warranty end", value=today + timedelta(days=3 * 365), help="On or after purchase"
    )
    submitted = st.form_submit_button("Add device")

if submitted:
    # Hints only: the request is sent anyway and the API has the last word.
    if not ASSET_TAG_PATTERN.fullmatch(asset_tag.strip()):
        st.warning("Hint: the asset tag should look like IT-0031.")
    if warranty_end < purchase_date:
        st.warning("Hint: the warranty end is before the purchase date.")

    try:
        device = api.create_device(
            {
                "asset_tag": asset_tag,
                "serial": serial,
                "type": device_type,
                "model": model,
                "location": location or "",
                "purchase_date": purchase_date.isoformat(),
                "warranty_end": warranty_end.isoformat(),
            }
        )
    except api.ApiError as error:
        st.error(str(error))
    else:
        st.session_state["device_id"] = device["id"]
        st.success(f"Added {device['asset_tag']} (id {device['id']}).")
        st.page_link(DETAIL_PAGE, label="Open its detail page", icon=":material/build:")
