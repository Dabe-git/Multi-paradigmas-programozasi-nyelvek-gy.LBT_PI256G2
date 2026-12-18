"""The database swap, written as a procedure: ten steps that run in order.

check_preconditions -> freeze_writes -> final_backup -> verify_locally ->
delete_old -> create_new -> restore_and_verify -> repoint_backend ->
post_check -> unfreeze

Each finished step is saved in the run state, so ``resume`` continues where
a run stopped. Nothing irreversible happens before the backup has been
restored and checked in a local database (step 4). If anything fails, the
run stops and stays frozen; the old database URL is never written back.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path

from backend.logging_setup import register_secret
from maintenance import backup
from maintenance.backend_client import BackendClient
from maintenance.config import MaintenanceSettings
from maintenance.render_client import RenderClient
from maintenance.state import STEPS, ControllerState, SwapRun, utc_now

logger = logging.getLogger("maintenance.swap")

DEPLOY_FAILED = {"build_failed", "update_failed", "canceled", "deactivated", "pre_deploy_failed"}


class SwapStoppedError(Exception):
    """Stop the swap safely. The state is kept; fix the cause, then ``resume``."""


@dataclass
class SwapContext:
    settings: MaintenanceSettings
    render: RenderClient
    backend: BackendClient
    run: SwapRun
    approved_id: str | None = None
    sleep: Callable[[float], Awaitable[None]] = field(default=asyncio.sleep)

    @property
    def sidecar(self) -> dict:
        return backup.load_checked_backup(Path(self.run.backup_path))


# ---- the procedure ------------------------------------------------------------------------


async def run_swap(ctx: SwapContext) -> None:
    """Run (or resume) all steps. Dry runs stop after the local verify."""
    steps = {
        "preconditions": check_preconditions,
        "freeze": freeze_writes,
        "final_backup": final_backup,
        "verify_locally": verify_locally,
        "delete_old": delete_old,
        "create_new": create_new,
        "restore_and_verify": restore_and_verify,
        "repoint_backend": repoint_backend,
        "post_check": post_check,
        "unfreeze": unfreeze,
    }
    run = ctx.run
    run.status, run.error = "running", None
    run.save()
    logger.info("Run %s (%s) for database %s", run.run_id, run.mode, run.source_postgres_id)

    for number, name in enumerate(STEPS, start=1):
        if run.mode == "dry_run" and name == "delete_old":
            logger.info("Dry run finished: backup made and verified, nothing changed on Render")
            run.status = "completed"
            run.save()
            return
        if run.is_done(name):
            logger.info("Step %d/10 %s: already done, skipped", number, name)
            continue
        if run.mode == "dry_run" and name == "freeze":
            logger.info("Step %d/10 freeze: skipped in a dry run (the app stays writable)", number)
            continue
        logger.info("Step %d/10 %s: start", number, name)
        try:
            await steps[name](ctx)
        except Exception as exc:
            run.status, run.error = "stopped", f"{name}: {exc}"
            run.save()
            logger.error("Step %d/10 %s FAILED: %s", number, name, exc)
            logger.error(
                "Run stopped safely. Writes stay frozen if they were. Fix the cause, then: "
                "python -m maintenance.controller resume %s --approve %s",
                run.run_id,
                run.source_postgres_id,
            )
            raise
        run.mark_done(name)
        logger.info("Step %d/10 %s: done", number, name)

    run.status = "completed"
    run.save()
    state = ControllerState.load(ctx.settings.state_dir)
    state.active_postgres_id = run.new_postgres_id
    state.last_run_id = run.run_id
    if run.request_key and run.request_key not in state.completed_requests:
        state.completed_requests.append(run.request_key)
    state.save()
    logger.info("Swap complete. Active database is now %s", run.new_postgres_id)


# ---- step 1 -------------------------------------------------------------------------------


async def check_preconditions(ctx: SwapContext) -> None:
    s, run = ctx.settings, ctx.run
    missing = s.missing(
        "render_api_key", "render_owner_id", "render_service_id", "backend_url", "admin_token"
    )
    if missing:
        raise SwapStoppedError(f"Missing settings in .env: {', '.join(missing)}")

    owners = await ctx.render.list_owners()  # also proves the API key works
    if s.render_owner_id not in {o["id"] for o in owners}:
        raise SwapStoppedError(f"Workspace {s.render_owner_id} is not reachable with this API key")

    service = await ctx.render.get_service(s.render_service_id)
    if service is None or service.get("ownerId") != s.render_owner_id:
        raise SwapStoppedError(f"Service {s.render_service_id} not found in the workspace")

    source = await ctx.render.get_postgres(run.source_postgres_id)
    if source is not None:
        if source["owner"]["id"] != s.render_owner_id:
            raise SwapStoppedError("The source database belongs to another workspace")
        if run.mode != "recover" and source["status"] != "available":
            raise SwapStoppedError(
                f"Source database status is {source['status']!r}, not 'available'"
            )
        if str(source["version"]) != s.new_db_version:
            raise SwapStoppedError(
                f"Source is PostgreSQL {source['version']}, config says {s.new_db_version}"
            )
        run.source_ip_allow_list = source.get("ipAllowList") or None
    elif run.mode != "recover":
        raise SwapStoppedError(f"Source database {run.source_postgres_id} does not exist")

    s.backup_dir.mkdir(parents=True, exist_ok=True)
    probe = s.backup_dir / ".write-test"
    try:
        probe.write_text("ok")
        probe.unlink()
    except OSError as exc:
        raise SwapStoppedError(f"Backup directory {s.backup_dir} is not writable: {exc}") from exc

    for tool in ("pg_dump", "pg_restore"):
        major = await backup.tool_major_version(backup.pg_tool(s.pg_bin_dir, tool))
        if str(major) != s.new_db_version:
            raise SwapStoppedError(f"{tool} is version {major}, need {s.new_db_version}")

    try:
        local_major = await asyncio.to_thread(backup.server_major_version, s.local_pg_url)
    except Exception as exc:
        raise SwapStoppedError(f"Local PostgreSQL not reachable at LOCAL_PG_URL: {exc}") from exc
    logger.info("Local PostgreSQL %s reachable for the verify step", local_major)

    health = await ctx.backend.health()
    logger.info("Backend health: %s", health)
    logger.info(
        "New database will be: plan=%s region=%s version=%s",
        s.new_db_plan,
        s.new_db_region,
        s.new_db_version,
    )
    run.save()


# ---- step 2 -------------------------------------------------------------------------------


async def freeze_writes(ctx: SwapContext) -> None:
    """Freeze now (admin endpoint) and after any restart (env var)."""
    s = ctx.settings
    await ctx.backend.set_maintenance(True)
    await ctx.render.set_env_var(s.render_service_id, "MAINTENANCE_MODE", "true")
    status = await ctx.backend.normal_write_status()
    if status != 503:
        raise SwapStoppedError(f"Test write returned {status}, expected 503: freeze not active")
    logger.info(
        "Writes frozen (test write got 503). Waiting %d s for in-flight writes",
        s.freeze_wait_seconds,
    )
    await ctx.sleep(s.freeze_wait_seconds)


async def ensure_frozen(ctx: SwapContext) -> None:
    """Re-assert the freeze, e.g. if the backend restarted in between."""
    health = await ctx.backend.health()
    if not health.get("maintenance"):
        logger.warning("Backend was not frozen any more; freezing again")
        await ctx.backend.set_maintenance(True)


# ---- step 3 -------------------------------------------------------------------------------


async def final_backup(ctx: SwapContext) -> None:
    s, run = ctx.settings, ctx.run
    if run.mode == "recover":
        logger.info("Recover mode: using the given backup %s", run.backup_path)
        return

    info = await ctx.render.connection_info(run.source_postgres_id)
    register_secret(info.get("password"))
    url = info["externalConnectionString"]

    server = await asyncio.to_thread(backup.server_major_version, url)
    tool = await backup.tool_major_version(backup.pg_tool(s.pg_bin_dir, "pg_dump"))
    if server != tool:
        raise SwapStoppedError(f"Server is PostgreSQL {server}, pg_dump is {tool}")

    as_of = datetime.now(UTC).date()
    snapshot = await asyncio.to_thread(backup.take_snapshot, url, as_of)
    if snapshot["verify"]["devices"] == 0:
        raise SwapStoppedError("Source database has no devices; refusing to back up an empty table")

    stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
    dump = s.backup_dir / f"{run.run_id}_{run.source_postgres_id}_{stamp}.dump"
    await backup.dump_database(url, dump, s.pg_bin_dir)
    side = backup.write_sidecar(
        dump,
        {
            "run_id": run.run_id,
            "source_postgres_id": run.source_postgres_id,
            "created_at": utc_now().isoformat(),
            "as_of": as_of.isoformat(),
            "snapshot": snapshot,
        },
    )
    run.backup_path, run.sidecar_path = str(dump), str(side)
    run.save()
    counts = snapshot["verify"]
    logger.info(
        "Backup %s written (%d devices, %d tickets)",
        dump.name,
        counts["devices"],
        counts["tickets"],
    )


# ---- step 4 -------------------------------------------------------------------------------


async def verify_locally(ctx: SwapContext) -> None:
    """Restore into a throwaway local database and check everything."""
    s, run = ctx.settings, ctx.run
    if not run.backup_path:
        raise SwapStoppedError("No backup recorded for this run")
    try:
        sidecar = ctx.sidecar
    except backup.BackupError as exc:
        raise SwapStoppedError(str(exc)) from exc

    created = datetime.fromisoformat(sidecar["created_at"])
    logger.info("Backup age: %s", utc_now() - created)

    name = f"verify_{run.run_id.replace('-', '_')}"
    url = await asyncio.to_thread(backup.create_local_database, s.local_pg_url, name)
    try:
        problems = await backup.restore_and_verify(
            Path(run.backup_path), sidecar, url, s.pg_bin_dir
        )
    finally:
        await asyncio.to_thread(backup.drop_local_database, s.local_pg_url, name)
    if problems:
        raise SwapStoppedError("Local restore check failed: " + "; ".join(problems))
    logger.info("Local restore check passed: rows, relations, rule results and ids match")


# ---- step 5 -------------------------------------------------------------------------------


async def delete_old(ctx: SwapContext) -> None:
    s, run = ctx.settings, ctx.run
    if ctx.approved_id != run.source_postgres_id:
        raise SwapStoppedError(
            f"Deleting {run.source_postgres_id} needs --approve {run.source_postgres_id}"
        )
    await ensure_frozen(ctx)
    if await ctx.render.get_postgres(run.source_postgres_id) is None:
        logger.info("Old database %s is already gone", run.source_postgres_id)
        return
    logger.warning("Deleting old database %s", run.source_postgres_id)
    await ctx.render.delete_postgres(run.source_postgres_id)
    await _wait_until(
        ctx,
        lambda: _is_gone(ctx, run.source_postgres_id),
        s.delete_timeout_seconds,
        f"database {run.source_postgres_id} to disappear",
    )


async def _is_gone(ctx: SwapContext, postgres_id: str) -> bool:
    return await ctx.render.get_postgres(postgres_id) is None


# ---- step 6 -------------------------------------------------------------------------------


async def create_new(ctx: SwapContext) -> None:
    """Create the new database, or adopt the one an interrupted run already created."""
    s, run = ctx.settings, ctx.run
    if run.new_postgres_id is None and run.create_requested:
        # An earlier create call may have succeeded without us hearing the answer.
        candidates = [
            p for p in await ctx.render.list_postgres(s.render_owner_id) if run.run_id in p["name"]
        ]
        if len(candidates) > 1:
            names = ", ".join(f"{p['name']} ({p['id']})" for p in candidates)
            raise SwapStoppedError(
                f"Several databases match run {run.run_id}: {names}. Clean up first"
            )
        if len(candidates) == 1:
            run.new_postgres_id = candidates[0]["id"]
            run.new_postgres_name = candidates[0]["name"]
            run.save()
            logger.info("Adopted database %s created by the interrupted call", run.new_postgres_id)

    if run.new_postgres_id is None:
        run.new_postgres_name = f"{s.new_db_name_prefix}-{run.run_id}"
        run.create_requested = True
        run.save()  # before the call: a timeout must not lead to a blind second create
        created = await ctx.render.create_postgres(
            name=run.new_postgres_name,
            owner_id=s.render_owner_id,
            plan=s.new_db_plan,
            region=s.new_db_region,
            version=s.new_db_version,
            ip_allow_list=run.source_ip_allow_list
            or [{"cidrBlock": s.new_db_ip_allow, "description": "controller default"}],
        )
        run.new_postgres_id = created["id"]
        run.save()  # immediately
        logger.info("Created database %s (%s)", run.new_postgres_name, run.new_postgres_id)

    await _wait_until(
        ctx,
        lambda: _is_available(ctx, run.new_postgres_id),
        s.create_timeout_seconds,
        f"database {run.new_postgres_id} to become available",
    )


async def _is_available(ctx: SwapContext, postgres_id: str) -> bool:
    instance = await ctx.render.get_postgres(postgres_id)
    status = instance["status"] if instance else "missing"
    logger.info("Database %s status: %s", postgres_id, status)
    return status == "available"


# ---- step 7 -------------------------------------------------------------------------------


async def restore_and_verify(ctx: SwapContext) -> None:
    """The same restore + check as step 4, now on the new Render database."""
    s, run = ctx.settings, ctx.run
    info = await ctx.render.connection_info(run.new_postgres_id)
    register_secret(info.get("password"))
    url = info["externalConnectionString"]
    # Only this run's own new database is ever cleaned, so a re-run cannot duplicate rows.
    await asyncio.to_thread(backup.drop_app_tables, url)
    problems = await backup.restore_and_verify(
        Path(run.backup_path), ctx.sidecar, url, s.pg_bin_dir
    )
    if problems:
        raise SwapStoppedError("Restore check on the new database failed: " + "; ".join(problems))
    logger.info("New database %s restored and verified", run.new_postgres_id)


# ---- step 8 -------------------------------------------------------------------------------


async def repoint_backend(ctx: SwapContext) -> None:
    """Point the backend at the new database (only DATABASE_URL changes) and redeploy."""
    s, run = ctx.settings, ctx.run
    info = await ctx.render.connection_info(run.new_postgres_id)
    register_secret(info.get("password"))
    await ctx.render.set_env_var(
        s.render_service_id, "DATABASE_URL", info["internalConnectionString"]
    )
    await ctx.render.set_env_var(s.render_service_id, "MAINTENANCE_MODE", "true")
    run.deploy_id = await _deploy_and_wait(ctx, run.deploy_id)
    run.save()


async def _deploy_and_wait(ctx: SwapContext, deploy_id: str | None) -> str:
    """Wait for ``deploy_id`` if it is still usable, else trigger a new deploy."""
    s = ctx.settings
    if deploy_id:
        status = (await ctx.render.get_deploy(s.render_service_id, deploy_id))["status"]
        if status in DEPLOY_FAILED:
            deploy_id = None
    if not deploy_id:
        deploy_id = (await ctx.render.trigger_deploy(s.render_service_id))["id"]
        logger.info("Deploy %s triggered", deploy_id)

    async def is_live() -> bool:
        status = (await ctx.render.get_deploy(s.render_service_id, deploy_id))["status"]
        logger.info("Deploy %s status: %s", deploy_id, status)
        if status in DEPLOY_FAILED:
            raise SwapStoppedError(f"Deploy {deploy_id} ended with {status}")
        return status == "live"

    await _wait_until(ctx, is_live, s.deploy_timeout_seconds, f"deploy {deploy_id}")
    return deploy_id


# ---- step 9 -------------------------------------------------------------------------------


async def post_check(ctx: SwapContext) -> None:
    sidecar = ctx.sidecar
    expected = sidecar["snapshot"]["verify"]

    health = await ctx.backend.health()
    if health.get("status") != "ok" or health.get("database") != "ok":
        raise SwapStoppedError(f"Backend unhealthy after repoint: {health}")
    if not health.get("maintenance"):
        raise SwapStoppedError("Backend is not frozen after the redeploy")

    report = await ctx.backend.verify(date.fromisoformat(sidecar["as_of"]))
    problems = backup.compare_snapshots({"verify": expected}, {"verify": report})
    if problems:
        raise SwapStoppedError("Backend data differs from the backup: " + "; ".join(problems))

    first = expected["checks"][0]
    device = await ctx.backend.get_device(first["id"])
    if device["asset_tag"] != first["asset_tag"]:
        raise SwapStoppedError(f"Device {first['id']} has asset tag {device['asset_tag']}")

    probe = await ctx.backend.write_check()
    if not probe["ok"]:
        raise SwapStoppedError(f"Admin write check failed: {probe}")
    if await ctx.backend.normal_write_status() != 503:
        raise SwapStoppedError("Normal writes are not blocked during the post-check")
    logger.info("Post-check passed: data matches, admin write works, normal writes frozen")


# ---- step 10 ------------------------------------------------------------------------------


async def unfreeze(ctx: SwapContext) -> None:
    s, run = ctx.settings, ctx.run
    await ctx.render.set_env_var(s.render_service_id, "MAINTENANCE_MODE", "false")
    run.unfreeze_deploy_id = await _deploy_and_wait(ctx, run.unfreeze_deploy_id)
    run.save()
    await ctx.backend.set_maintenance(False)
    health = await ctx.backend.health()
    if health.get("maintenance"):
        raise SwapStoppedError("Backend still reports maintenance mode")
    logger.info("Writes enabled again")


# ---- helpers --------------------------------------------------------------------------------


async def _wait_until(
    ctx: SwapContext,
    condition: Callable[[], Awaitable[bool]],
    timeout_seconds: int,
    what: str,
) -> None:
    waited = 0
    while not await condition():
        if waited >= timeout_seconds:
            raise SwapStoppedError(f"Timed out after {timeout_seconds} s waiting for {what}")
        await ctx.sleep(ctx.settings.poll_interval_seconds)
        waited += ctx.settings.poll_interval_seconds
