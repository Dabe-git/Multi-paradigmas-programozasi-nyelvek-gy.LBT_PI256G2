"""Async client for our own backend: health, write-freeze and the admin checks.

The free Render backend may be asleep, so the timeout is long enough for it
to wake up (about a minute).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import date
from typing import Any

import httpx2 as httpx

logger = logging.getLogger("maintenance.backend")


class BackendError(Exception):
    """The backend could not be reached or answered unexpectedly."""


class BackendClient:
    def __init__(
        self,
        base_url: str,
        admin_token: str,
        *,
        timeout: float = 90.0,
        retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )
        self._admin = {"X-Admin-Token": admin_token}
        self._retries = retries
        self._sleep = sleep

    async def __aenter__(self) -> BackendClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._client.aclose()

    async def _send(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        """Send a request; retry only when the backend cannot be reached at all."""
        for attempt in range(self._retries + 1):
            try:
                return await self._client.request(method, path, **kwargs)
            except httpx.TransportError as exc:
                if attempt == self._retries:
                    raise BackendError(f"{method} {path}: {type(exc).__name__}") from exc
                logger.warning("%s %s: %s, retrying", method, path, type(exc).__name__)
                await self._sleep(5 * (attempt + 1))
        raise AssertionError("unreachable")

    async def _json(self, method: str, path: str, **kwargs: Any) -> Any:
        response = await self._send(method, path, **kwargs)
        if response.status_code >= 400:
            raise BackendError(
                f"{method} {path}: HTTP {response.status_code} {response.text[:200]}"
            )
        return response.json()

    async def health(self) -> dict:
        """The /health body; also returned when the database is down (HTTP 503)."""
        response = await self._send("GET", "/health")
        try:
            body = response.json()
        except ValueError as exc:
            raise BackendError(f"/health: HTTP {response.status_code}, not JSON") from exc
        body["http_status"] = response.status_code
        return body

    async def set_maintenance(self, enabled: bool) -> None:
        await self._json(
            "POST", "/admin/maintenance", json={"enabled": enabled}, headers=self._admin
        )

    async def verify(self, as_of: date) -> dict:
        return await self._json(
            "GET", "/admin/verify", params={"as_of": as_of.isoformat()}, headers=self._admin
        )

    async def write_check(self) -> dict:
        return await self._json("POST", "/admin/write-check", headers=self._admin)

    async def get_device(self, device_id: int) -> dict:
        return await self._json("GET", f"/devices/{device_id}")

    async def normal_write_status(self) -> int:
        """Status of a normal write attempt with an empty body.

        It never creates anything: 503 while frozen, 422 (invalid body) otherwise.
        """
        response = await self._send("POST", "/devices", json={})
        return response.status_code
