"""Async wrapper around the Render REST API (https://api-docs.render.com).

Failure policy:
- 429, 5xx, timeouts and connection errors: up to 3 retries with backoff,
  then ``RenderUnavailableError``.
- 401 / 403: ``RenderAuthError`` at once, no retry.
- Quota or plan limits: ``RenderQuotaError`` at once. The controller never
  upgrades a plan to get around a limit.
- Creating a database is never retried: a timed-out create may still have
  happened, and the swap looks for it by name instead (see swap.create_new).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

import httpx2 as httpx

logger = logging.getLogger("maintenance.render")

RETRYABLE_STATUS = {429, 500, 502, 503, 504}
QUOTA_WORDS = ("quota", "limit", "payment", "upgrade", "maximum")


class RenderError(Exception):
    """Base class of all Render API errors."""


class RenderAuthError(RenderError):
    """The API key is wrong or lacks access (401/403)."""


class RenderQuotaError(RenderError):
    """A plan or quota limit was hit."""


class RenderUnavailableError(RenderError):
    """Render kept failing (429/5xx/timeout) after all retries."""


class RenderRequestError(RenderError):
    """Any other refused request (4xx)."""


class RenderClient:
    """The Render API calls the controller needs, with retries and clear errors."""

    def __init__(
        self,
        api_key: str,
        base_url: str = "https://api.render.com/v1",
        *,
        timeout: float = 15.0,
        max_retries: int = 3,
        backoff_seconds: float = 2.0,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
            timeout=timeout,
            transport=transport,
        )
        self._max_retries = max_retries
        self._backoff = backoff_seconds
        self._sleep = sleep

    async def __aenter__(self) -> RenderClient:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._client.aclose()

    # ---- core request with the failure policy ------------------------------

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict | None = None,
        params: dict | None = None,
        retry: bool = True,
        not_found_ok: bool = False,
    ) -> Any:
        attempts = self._max_retries + 1 if retry else 1
        for attempt in range(1, attempts + 1):
            what = f"{method} {path}"
            try:
                response = await self._client.request(method, path, json=json, params=params)
            except httpx.TransportError as exc:
                problem = f"{type(exc).__name__}"
                retry_after = None
            else:
                status = response.status_code
                if status in RETRYABLE_STATUS:
                    problem = f"HTTP {status}"
                    retry_after = _retry_after_seconds(response)
                else:
                    return self._handle(response, what, not_found_ok)

            if attempt == attempts:
                raise RenderUnavailableError(f"{what} failed after {attempt} attempt(s): {problem}")
            delay = retry_after or self._backoff * 2 ** (attempt - 1)
            logger.warning(
                "%s: %s, retry %d/%d in %.0f s", what, problem, attempt, attempts - 1, delay
            )
            await self._sleep(delay)
        raise AssertionError("unreachable")

    @staticmethod
    def _handle(response: httpx.Response, what: str, not_found_ok: bool) -> Any:
        status = response.status_code
        if status < 400:
            return response.json() if response.content else None
        message = _error_message(response)
        if status in (401, 403):
            raise RenderAuthError(f"{what}: HTTP {status} {message}")
        if status == 404 and not_found_ok:
            return None
        if status == 402 or any(word in message.lower() for word in QUOTA_WORDS):
            raise RenderQuotaError(f"{what}: HTTP {status} {message}")
        raise RenderRequestError(f"{what}: HTTP {status} {message}")

    async def _paginate(self, path: str, key: str, params: dict | None = None) -> list[dict]:
        items: list[dict] = []
        params = {**(params or {}), "limit": 100}
        while True:
            page = await self._request("GET", path, params=params)
            items.extend(entry[key] for entry in page)
            if len(page) < 100:
                return items
            params["cursor"] = page[-1]["cursor"]

    # ---- workspaces and services ------------------------------------------------

    async def list_owners(self) -> list[dict]:
        return await self._paginate("/owners", "owner")

    async def list_services(self, owner_id: str | None = None) -> list[dict]:
        params = {"ownerId": owner_id} if owner_id else None
        return await self._paginate("/services", "service", params)

    async def get_service(self, service_id: str) -> dict | None:
        return await self._request("GET", f"/services/{service_id}", not_found_ok=True)

    async def set_env_var(self, service_id: str, key: str, value: str) -> None:
        """Add or update one env var; the other variables stay as they are."""
        await self._request("PUT", f"/services/{service_id}/env-vars/{key}", json={"value": value})

    async def trigger_deploy(self, service_id: str) -> dict:
        return await self._request(
            "POST", f"/services/{service_id}/deploys", json={"clearCache": "do_not_clear"}
        )

    async def get_deploy(self, service_id: str, deploy_id: str) -> dict:
        return await self._request("GET", f"/services/{service_id}/deploys/{deploy_id}")

    # ---- Postgres --------------------------------------------------------------------

    async def get_postgres(self, postgres_id: str) -> dict | None:
        """The instance, or None if it does not exist (any more)."""
        return await self._request("GET", f"/postgres/{postgres_id}", not_found_ok=True)

    async def list_postgres(self, owner_id: str | None = None) -> list[dict]:
        params = {"ownerId": owner_id} if owner_id else None
        return await self._paginate("/postgres", "postgres", params)

    async def create_postgres(
        self,
        *,
        name: str,
        owner_id: str,
        plan: str,
        region: str,
        version: str,
        ip_allow_list: list[dict],
    ) -> dict:
        body = {
            "name": name,
            "ownerId": owner_id,
            "plan": plan,
            "region": region,
            "version": version,
            "ipAllowList": ip_allow_list,
        }
        return await self._request("POST", "/postgres", json=body, retry=False)

    async def delete_postgres(self, postgres_id: str) -> None:
        """Delete an instance. Already gone (404) counts as success."""
        await self._request("DELETE", f"/postgres/{postgres_id}", not_found_ok=True)

    async def connection_info(self, postgres_id: str) -> dict:
        return await self._request("GET", f"/postgres/{postgres_id}/connection-info")


def _retry_after_seconds(response: httpx.Response) -> float | None:
    try:
        return float(response.headers["Retry-After"])
    except (KeyError, ValueError):
        return None


def _error_message(response: httpx.Response) -> str:
    try:
        return str(response.json().get("message", "")) or response.reason_phrase
    except ValueError:
        return response.text[:200] or response.reason_phrase
