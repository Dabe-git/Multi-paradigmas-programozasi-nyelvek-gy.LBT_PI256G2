"""Altair charts for the dashboard. Pure functions: API rows in, chart out."""

from __future__ import annotations

import altair as alt
import pandas as pd

from ui import VERDICT_COLORS, VERDICTS

LINE_COLOR = "#257de0"


def verdicts_per_location(stats: list[dict]) -> alt.Chart:
    """Stacked horizontal bars: OK / MONITOR / REPLACE device counts per location."""
    rows = pd.DataFrame(
        [
            {"Location": row["location"], "Verdict": verdict, "Devices": row[verdict.lower()]}
            for row in stats
            for verdict in VERDICTS
        ]
    )
    rows["Order"] = rows["Verdict"].map(VERDICTS.index)
    return (
        alt.Chart(rows)
        .mark_bar(size=28)
        .encode(
            y=alt.Y("Location:N", title=None),
            x=alt.X("Devices:Q", title="Devices", axis=alt.Axis(tickMinStep=1)),
            color=alt.Color(
                "Verdict:N",
                scale=alt.Scale(domain=VERDICTS, range=[VERDICT_COLORS[v] for v in VERDICTS]),
                legend=alt.Legend(orient="top", title=None),
            ),
            order=alt.Order("Order:Q"),
            tooltip=["Location", "Verdict", "Devices"],
        )
        .properties(height=60 * len(stats) + 40)
    )


def tickets_per_month(months: list[dict]) -> alt.Chart:
    """Line with markers: tickets opened in each month."""
    rows = pd.DataFrame(months).rename(columns={"opened": "Tickets opened"})
    # Plain text labels ("Jan 2026") in API order: no timezone shifts in the browser.
    rows["Month"] = pd.to_datetime(rows["month"], format="%Y-%m").dt.strftime("%b %Y")
    return (
        alt.Chart(rows)
        .mark_line(
            color=LINE_COLOR,
            strokeWidth=2,
            point=alt.OverlayMarkDef(size=64, color=LINE_COLOR),
        )
        .encode(
            x=alt.X("Month:O", sort=None, title=None, axis=alt.Axis(labelAngle=0)),
            y=alt.Y("Tickets opened:Q", title="Tickets", axis=alt.Axis(tickMinStep=1)),
            tooltip=["Month", "Tickets opened"],
        )
        .properties(height=280)
    )
