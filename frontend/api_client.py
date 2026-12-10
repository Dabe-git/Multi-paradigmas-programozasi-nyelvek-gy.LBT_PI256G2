"""HTTP client for the backend API.

The frontend never touches the database: every page goes through these
functions. Every failure becomes an ``ApiError`` with a message that can be
shown to the user as is.
"""

from __future__ import annotations

import logging
import os
from datetime import date
from typing import Any

import requests
import streamlit as st
from streamlit.errors import StreamlitSecretNotFoundError

logger = logging.getLogger("frontend.api")

TIMEOUT_SECONDS = 10
DEFAULT_API_URL = "http://127.0.0.1:8000"

UNREACHABLE_MESSAGE = "Backend unreachable, it may be waking up (Render free tier), retry in ~1 min"
MAINTENANCE_MESSAGE = "Maintenance in progress, read-only"


class ApiError(Exception):
    """A failed API call; ``str(error)`` is the message for the user."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


def base_url() -> str:
    """API_BASE_URL from Streamlit secrets, else the environment, else localhost."""
    try:
        url = st.secrets.get("API_BASE_URL")
    except StreamlitSecretNotFoundError:
        url = None
    return (url or os.environ.get("API_BASE_URL") or DEFAULT_API_URL).rstrip("/")


def _error_detail(response: requests.Response) -> str:
    """The API's ``detail`` text; for 422 validation errors, one line per field."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    if isinstance(detail, list):  # FastAPI/Pydantic validation errors
        parts = []
        for item in detail:
            field = item.get("loc", ["", "request"])[-1]
            message = str(item.get("msg", "invalid value")).removeprefix("Value error, ")
            parts.append(f"{field}: {message}")
        return "; ".join(parts)
    return str(detail) if detail else f"Unexpected error (HTTP {response.status_code})"


def _request(method: str, path: str, **kwargs: Any) -> Any:
    url = base_url() + path
    try:
        response = requests.request(method, url, timeout=TIMEOUT_SECONDS, **kwargs)
    except requests.RequestException as exc:
        logger.warning("%s %s failed: %s", method, path, type(exc).__name__)
        raise ApiError(UNREACHABLE_MESSAGE) from exc

    if response.status_code == 503:
        raise ApiError(MAINTENANCE_MESSAGE, 503)
    if response.status_code >= 400:
        message = _error_detail(response)
        logger.warning("%s %s -> %s: %s", method, path, response.status_code, message)
        raise ApiError(message, response.status_code)
    return response.json()


# ---- reads (lists and stats are cached for 30 s) ----------------------------


@st.cache_data(ttl=30, show_spinner=False)
def list_devices(
    location: str | None = None,
    device_type: str | None = None,
    status: str | None = None,
    verdict: str | None = None,
) -> list[dict]:
    params = {"location": location, "type": device_type, "status": status, "verdict": verdict}
    return _request("GET", "/devices", params={k: v for k, v in params.items() if v})


def get_device(device_id: int) -> dict:
    return _request("GET", f"/devices/{device_id}")


@st.cache_data(ttl=30, show_spinner=False)
def replacement_stats(as_of: date) -> list[dict]:
    return _request("GET", "/stats/replacement", params={"as_of": as_of.isoformat()})


@st.cache_data(ttl=30, show_spinner=False)
def tickets_per_month(as_of: date) -> list[dict]:
    return _request("GET", "/stats/tickets-per-month", params={"as_of": as_of.isoformat()})


# ---- writes (clear the caches after success) ----------------------------------


def clear_cache() -> None:
    list_devices.clear()
    replacement_stats.clear()
    tickets_per_month.clear()


def create_device(data: dict) -> dict:
    device = _request("POST", "/devices", json=data)
    clear_cache()
    return device


def open_ticket(device_id: int, category: str, description: str) -> dict:
    ticket = _request(
        "POST",
        f"/devices/{device_id}/tickets",
        json={"category": category, "description": description},
    )
    clear_cache()
    return ticket


def close_ticket(ticket_id: int) -> dict:
    ticket = _request("PATCH", f"/tickets/{ticket_id}/close")
    clear_cache()
    return ticket
