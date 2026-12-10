"""Dashboard: verdicts per location and tickets opened per month, as of a date."""

from datetime import UTC, datetime

import pandas as pd
import streamlit as st

import api_client as api
import charts
from ui import VERDICT_ICONS, VERDICTS

st.title("Dashboard")

today = datetime.now(UTC).date()
as_of = st.date_input("As of", value=today, help="The state of the data on this day")

try:
    stats = api.replacement_stats(as_of)
    months = api.tickets_per_month(as_of)
except api.ApiError as error:
    st.error(str(error))
    st.stop()

if not stats:
    st.info("No devices existed on this date.")
    st.stop()

# Headline numbers
totals = {v: sum(row[v.lower()] for row in stats) for v in VERDICTS}
columns = st.columns(len(VERDICTS) + 1)
columns[0].metric("Assessed devices", sum(totals.values()))
for column, verdict in zip(columns[1:], VERDICTS, strict=True):
    column.metric(f"{VERDICT_ICONS[verdict]} {verdict}", totals[verdict])

st.subheader("Verdicts per location")
st.altair_chart(charts.verdicts_per_location(stats), width="stretch")

st.subheader("Tickets opened per month")
st.caption("Last 12 months up to the chosen date (UTC)")
st.altair_chart(charts.tickets_per_month(months), width="stretch")

with st.expander("Show data"):
    st.dataframe(
        pd.DataFrame(stats).rename(columns=str.capitalize), hide_index=True, width="stretch"
    )
    st.dataframe(
        pd.DataFrame(months).rename(columns=str.capitalize), hide_index=True, width="stretch"
    )
