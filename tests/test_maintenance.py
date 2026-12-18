"""Unit tests for the maintenance controller. Render is always a mock: no network."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx2 as httpx
import pytest

from maintenance import backup
from maintenance.config import MaintenanceSettings
from maintenance.controller import CheckResult, decide_swap
from maintenance.render_client import (
    RenderAuthError,
    RenderClient,
    RenderQuotaError,
    RenderUnavailableError,
)
from maintenance.state import SwapRun
from maintenance.swap import SwapContext, SwapStoppedError, create_new, verify_locally


async def no_sleep(_seconds: float) -> None:
    return None


def mock_render(handler) -> RenderClient:
    return RenderClient(
        "test-key",
        "https://render.test/v1",
        transport=httpx.MockTransport(handler),
        sleep=no_sleep,
    )


# ---- retry and stop decisions of the Render client -------------------------------------

TIMEOUT = "timeout"


@pytest.mark.parametrize(
    ("responses", "expected", "expected_calls"),
    [
        pytest.param([503, 200], "ok", 2, id="503-then-ok-retried"),
        pytest.param([429, 429, 200], "ok", 3, id="429-twice-then-ok-retried"),
        pytest.param([TIMEOUT, 200], "ok", 2, id="timeout-then-ok-retried"),
        pytest.param([503, 503, 503, 503], RenderUnavailableError, 4, id="503-gives-up-after-3"),
        pytest.param([401], RenderAuthError, 1, id="401-stops-without-retry"),
        pytest.param([403], RenderAuthError, 1, id="403-stops-without-retry"),
        pytest.param([("quota", 400)], RenderQuotaError, 1, id="quota-stops-without-retry"),
    ],
)
def test_maintenance_decisions(responses, expected, expected_calls):
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        response = responses[len(calls) - 1]
        if response == TIMEOUT:
            raise httpx.ReadTimeout("timed out", request=request)
        if isinstance(response, tuple):
            return httpx.Response(response[1], json={"message": "free tier quota limit reached"})
        return httpx.Response(response, json={"id": "dpg-1", "status": "available"})

    async def call():
        async with mock_render(handler) as render:
            return await render.get_postgres("dpg-1")

    if expected == "ok":
        assert asyncio.run(call())["status"] == "available"
    else:
        with pytest.raises(expected):
            asyncio.run(call())
    assert len(calls) == expected_calls


def test_create_is_never_retried():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        raise httpx.ReadTimeout("timed out", request=request)

    async def call():
        async with mock_render(handler) as render:
            await render.create_postgres(
                name="x",
                owner_id="o",
                plan="free",
                region="frankfurt",
                version="16",
                ip_allow_list=[],
            )

    with pytest.raises(RenderUnavailableError):
        asyncio.run(call())
    assert len(calls) == 1


# ---- a missing or changed backup stops the swap ------------------------------------------


def make_backup(tmp_path: Path) -> Path:
    dump = tmp_path / "run_dpg-1.dump"
    dump.write_bytes(b"pretend this is a pg_dump file")
    backup.write_sidecar(dump, {"created_at": datetime.now(UTC).isoformat(), "as_of": "2026-12-01"})
    return dump


def context_for(tmp_path: Path, run: SwapRun, render=None) -> SwapContext:
    settings = MaintenanceSettings(
        _env_file=None,
        state_dir=tmp_path / "state",
        render_owner_id="owner-1",
        poll_interval_seconds=1,
    )
    return SwapContext(settings, render, backend=None, run=run, sleep=no_sleep)


@pytest.mark.parametrize("damage", ["file-missing", "sidecar-missing", "checksum-wrong"])
def test_swap_stops_on_bad_backup(tmp_path, damage):
    dump = make_backup(tmp_path)
    if damage == "file-missing":
        dump.unlink()
    elif damage == "sidecar-missing":
        backup.sidecar_path(dump).unlink()
    else:
        dump.write_bytes(b"changed after the backup was taken")

    run = SwapRun("20261218-100000", "dpg-1", tmp_path / "state", backup_path=str(dump))
    with pytest.raises(SwapStoppedError):
        asyncio.run(verify_locally(context_for(tmp_path, run)))


# ---- resume after a timed-out create: adopt, never create a second one --------------------

NEW_NAME = "tracker-db-20261218-100000"


@pytest.mark.parametrize(
    ("create_requested", "existing_names", "expected"),
    [
        pytest.param(True, [NEW_NAME], "adopted", id="timeout-then-adopt"),
        pytest.param(
            True, ["tracker-db-20261218-100000"] * 2, SwapStoppedError, id="ambiguous-stops"
        ),
        pytest.param(False, [], "created", id="first-run-creates-once"),
    ],
)
def test_create_step_after_interrupted_run(tmp_path, create_requested, existing_names, expected):
    posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/v1/postgres":
            items = [
                {"postgres": {"id": f"dpg-new-{i}", "name": name}, "cursor": str(i)}
                for i, name in enumerate(existing_names)
            ]
            return httpx.Response(200, json=items)
        if request.method == "POST" and request.url.path == "/v1/postgres":
            posts.append(json.loads(request.content))
            return httpx.Response(201, json={"id": "dpg-created", "status": "creating"})
        if request.method == "GET" and request.url.path.startswith("/v1/postgres/"):
            return httpx.Response(200, json={"id": request.url.path, "status": "available"})
        return httpx.Response(404, json={"message": "unexpected call"})

    run = SwapRun(
        "20261218-100000", "dpg-old", tmp_path / "state", create_requested=create_requested
    )

    async def step():
        async with mock_render(handler) as render:
            await create_new(context_for(tmp_path, run, render))

    if expected is SwapStoppedError:
        with pytest.raises(SwapStoppedError):
            asyncio.run(step())
        assert posts == []
        return

    asyncio.run(step())
    saved = SwapRun.load(tmp_path / "state", run.run_id)
    if expected == "adopted":
        assert posts == []
        assert saved.new_postgres_id == "dpg-new-0"
    else:
        assert len(posts) == 1
        assert posts[0]["plan"] == "free" and posts[0]["version"] == "16"
        assert posts[0]["name"] == "tracker-db-20261218-100000"
        assert saved.new_postgres_id == "dpg-created"


# ---- when does the scheduler start a swap? -----------------------------------------------

NOW = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
HEALTHY = CheckResult(ok=True, expires_at=NOW + timedelta(days=20), device_count=30)


@pytest.mark.parametrize(
    ("check", "planned_at", "completed", "expected_swap"),
    [
        pytest.param(HEALTHY, None, [], False, id="nothing-due"),
        pytest.param(HEALTHY, NOW - timedelta(minutes=1), [], True, id="planned-time-reached"),
        pytest.param(HEALTHY, NOW + timedelta(hours=1), [], False, id="planned-time-not-yet"),
        pytest.param(
            CheckResult(ok=True, expires_at=NOW + timedelta(days=2), device_count=30),
            None,
            [],
            True,
            id="expiry-within-warn-days",
        ),
        pytest.param(
            CheckResult(ok=False, reason="ConnectError"),
            NOW - timedelta(minutes=1),
            [],
            False,
            id="connection-error-no-swap",
        ),
        pytest.param(
            CheckResult(ok=True, expires_at=NOW + timedelta(days=1), device_count=0),
            None,
            [],
            False,
            id="empty-table-no-swap",
        ),
        pytest.param(
            HEALTHY,
            NOW - timedelta(minutes=1),
            [f"planned:{(NOW - timedelta(minutes=1)).isoformat()}"],
            False,
            id="already-completed-no-swap",
        ),
        pytest.param(
            # 13:30 in Budapest (UTC+1) is 12:30 UTC: still in the future at 12:00 UTC.
            HEALTHY,
            datetime.fromisoformat("2026-12-18T13:30:00+01:00"),
            [],
            False,
            id="utc-comparison-other-timezone",
        ),
    ],
)
def test_swap_trigger_logic(check, planned_at, completed, expected_swap):
    decision = decide_swap(NOW, check, planned_at, warn_days=3, completed_requests=completed)
    assert decision.swap is expected_swap, decision.reason
