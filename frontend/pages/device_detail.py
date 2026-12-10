"""Device detail page: device data, assessment reasons, ticket history,
open-ticket form and close-ticket buttons."""

import pandas as pd
import streamlit as st

import api_client as api
from ui import TICKET_CATEGORIES, set_flash, show_flash, verdict_badge

st.title("Device detail")
show_flash()

try:
    devices = api.list_devices()
except api.ApiError as error:
    st.error(str(error))
    st.stop()

if not devices:
    st.info("There are no devices yet.")
    st.stop()

labels = {d["id"]: f"{d['asset_tag']} · {d['model']} ({d['location']})" for d in devices}
ids = list(labels)
selected = st.session_state.get("device_id")
device_id = st.selectbox(
    "Device",
    ids,
    index=ids.index(selected) if selected in ids else 0,
    format_func=labels.get,
)
st.session_state["device_id"] = device_id

try:
    device = api.get_device(device_id)
except api.ApiError as error:
    st.error(str(error))
    st.stop()

# ---- device data and assessment --------------------------------------------

col_verdict, col_status, col_bought, col_warranty = st.columns(4)
col_verdict.metric("Verdict", verdict_badge(device))
col_status.metric("Status", device["status"])
col_bought.metric("Purchased", device["purchase_date"])
col_warranty.metric("Warranty end", device["warranty_end"])
st.caption(f"{device['type']} · {device['model']} · serial {device['serial']}")

assessment = device["assessment"]
st.subheader("Why this verdict")
if assessment is None:
    st.write("Retired devices are not assessed.")
elif assessment["reasons"]:
    st.markdown("\n".join(f"- {reason}" for reason in assessment["reasons"]))
else:
    st.write("No risk factors: score 0.")

# ---- tickets --------------------------------------------------------------------

st.subheader("Tickets")
tickets = device["tickets"]
if not tickets:
    st.write("No tickets for this device.")
else:
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "#": t["id"],
                    "Category": t["category"],
                    "Description": t["description"],
                    "Opened (UTC)": t["opened_at"][:16].replace("T", " "),
                    "Closed (UTC)": (t["closed_at"] or "open")[:16].replace("T", " "),
                }
                for t in tickets
            ]
        ),
        hide_index=True,
        width="stretch",
    )

for ticket in (t for t in tickets if t["closed_at"] is None):
    col_text, col_button = st.columns([4, 1], vertical_alignment="center")
    col_text.write(f"Open ticket #{ticket['id']}: {ticket['category']}, {ticket['description']}")
    if col_button.button("Close ticket", key=f"close-{ticket['id']}"):
        try:
            api.close_ticket(ticket["id"])
        except api.ApiError as error:
            st.error(str(error))
        else:
            set_flash(f"Ticket #{ticket['id']} closed.")
            st.rerun()

# ---- open a new ticket ------------------------------------------------------------

st.subheader("Open a ticket")
if device["status"] == "retired":
    st.info("Retired devices cannot get new tickets.")
else:
    with st.form("open_ticket", clear_on_submit=True):
        category = st.selectbox("Category", TICKET_CATEGORIES)
        description = st.text_area("Description", max_chars=500)
        submitted = st.form_submit_button("Open ticket")
    if submitted:
        try:
            ticket = api.open_ticket(device_id, category, description)
        except api.ApiError as error:
            st.error(str(error))
        else:
            set_flash(f"Ticket #{ticket['id']} opened.")
            st.rerun()
