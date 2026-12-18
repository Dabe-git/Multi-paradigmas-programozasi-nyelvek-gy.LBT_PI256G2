"""Maintenance controller: entry point, scheduled check and command line.

    python -m maintenance.controller info
    python -m maintenance.controller check
    python -m maintenance.controller run [--allow-swap POSTGRES_ID]
    python -m maintenance.controller swap --approve POSTGRES_ID [--dry-run]
    python -m maintenance.controller resume RUN_ID [--approve POSTGRES_ID]
    python -m maintenance.controller recover --from-backup FILE --approve POSTGRES_ID
    python -m maintenance.controller restore-local BACKUP_FILE

``run`` only checks and logs; it swaps by itself only with ``--allow-swap``
naming the exact active database id.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import signal
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.asyncio import AsyncIOScheduler

from backend.logging_setup import setup_logging
from maintenance import backup
from maintenance.backend_client import BackendClient, BackendError
from maintenance.config import MaintenanceSettings
from maintenance.render_client import RenderClient, RenderError
from maintenance.state import (
    ControllerLock,
    ControllerState,
    LockBusyError,
    SwapRun,
    active_postgres_id,
    new_run_id,
    utc_now,
)
from maintenance.swap import SwapContext, SwapStoppedError, run_swap

logger = logging.getLogger("maintenance.controller")


# ---- the swap decision (pure, unit tested) -----------------------------------------------


@dataclass(frozen=True)
class CheckResult:
    """What one scheduled check found."""

    ok: bool
    reason: str = ""
    expires_at: datetime | None = None
    device_count: int | None = None


@dataclass(frozen=True)
class Decision:
    swap: bool
    reason: str
    request_key: str | None = None


def _utc(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)


def decide_swap(
    now: datetime,
    check: CheckResult,
    planned_at: datetime | None,
    warn_days: int,
    completed_requests: list[str],
) -> Decision:
    """Should a swap start now? All times are compared in UTC."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware (UTC)")
    now = now.astimezone(UTC)
    if not check.ok:
        return Decision(False, f"check failed, no swap: {check.reason}")
    if check.device_count == 0:
        return Decision(False, "database has no devices, no swap (restore from backup instead)")

    planned_at, expires_at = _utc(planned_at), _utc(check.expires_at)
    if planned_at is not None and now >= planned_at:
        key, why = f"planned:{planned_at.isoformat()}", f"planned maintenance time {planned_at}"
    elif expires_at is not None and expires_at - now <= timedelta(days=warn_days):
        key, why = f"expiry:{expires_at.isoformat()}", f"database expires {expires_at}"
    else:
        return Decision(False, "no maintenance due")

    if key in completed_requests:
        return Decision(False, f"{why}: already completed")
    return Decision(True, why, key)


# ---- the scheduled check -----------------------------------------------------------------


async def run_check(settings: MaintenanceSettings, postgres_id: str) -> CheckResult:
    """Ask Render and the backend at the same time (async) and summarise."""
    async with (
        RenderClient(settings.render_api_key, settings.render_api_url) as render,
        BackendClient(settings.backend_url, settings.admin_token) as backend,
    ):
        instance, health, report = await asyncio.gather(
            render.get_postgres(postgres_id),
            backend.health(),
            backend.verify(datetime.now(UTC).date()),
            return_exceptions=True,
        )
    for name, value in (("render", instance), ("health", health), ("verify", report)):
        if isinstance(value, Exception):
            return CheckResult(False, f"{name}: {type(value).__name__}: {value}")
    if instance is None:
        return CheckResult(False, f"database {postgres_id} not found on Render")
    if health.get("status") != "ok":
        return CheckResult(False, f"backend health: {health}")
    expires = instance.get("expiresAt")
    return CheckResult(
        ok=True,
        reason=f"status {instance['status']}",
        expires_at=datetime.fromisoformat(expires) if expires else None,
        device_count=report["devices"],
    )


async def scheduled_check(settings: MaintenanceSettings, allow_swap: str | None) -> None:
    postgres_id = active_postgres_id(settings.state_dir, settings.render_postgres_id)
    check = await run_check(settings, postgres_id)
    state = ControllerState.load(settings.state_dir)
    decision = decide_swap(
        utc_now(),
        check,
        settings.planned_maintenance_at,
        settings.expiry_warn_days,
        state.completed_requests,
    )
    level = logging.WARNING if not check.ok else logging.INFO
    logger.log(
        level,
        "Check of %s: %s | expires %s | devices %s | decision: %s",
        postgres_id,
        check.reason or "ok",
        check.expires_at,
        check.device_count,
        decision.reason,
    )
    if not decision.swap:
        return
    if allow_swap != postgres_id:
        logger.warning(
            "Swap is due but not allowed. Run: python -m maintenance.controller swap --approve %s",
            postgres_id,
        )
        return
    run = SwapRun(new_run_id(), postgres_id, settings.state_dir, request_key=decision.request_key)
    await _execute(settings, run, approved_id=allow_swap)


# ---- running a swap ------------------------------------------------------------------------


async def _execute(settings: MaintenanceSettings, run: SwapRun, approved_id: str | None) -> None:
    log_file = settings.log_dir / f"run-{run.run_id}.log"
    _setup_logging(settings, log_file)
    logger.info("Logging to %s", log_file)
    async with (
        RenderClient(settings.render_api_key, settings.render_api_url) as render,
        BackendClient(settings.backend_url, settings.admin_token) as backend,
    ):
        ctx = SwapContext(settings, render, backend, run, approved_id=approved_id)
        await run_swap(ctx)


async def restore_local(settings: MaintenanceSettings, dump: Path) -> None:
    """Test-restore a backup into a throwaway local database."""
    sidecar = backup.load_checked_backup(dump)
    name = f"restore_test_{utc_now():%Y%m%d%H%M%S}"
    url = await asyncio.to_thread(backup.create_local_database, settings.local_pg_url, name)
    try:
        problems = await backup.restore_and_verify(dump, sidecar, url, settings.pg_bin_dir)
    finally:
        await asyncio.to_thread(backup.drop_local_database, settings.local_pg_url, name)
    if problems:
        raise SwapStoppedError("Restore check failed: " + "; ".join(problems))
    counts = sidecar["snapshot"]["verify"]
    logger.info(
        "Restore OK: %d devices, %d tickets, backup from %s",
        counts["devices"],
        counts["tickets"],
        sidecar["created_at"],
    )


async def show_info(settings: MaintenanceSettings) -> None:
    """Print the ids needed in .env."""
    async with RenderClient(settings.render_api_key, settings.render_api_url) as render:
        for owner in await render.list_owners():
            print(f"Workspace  {owner['name']:<30} RENDER_OWNER_ID={owner['id']}")
            for service in await render.list_services(owner["id"]):
                print(f"  Service  {service['name']:<30} RENDER_SERVICE_ID={service['id']}")
            for pg in await render.list_postgres(owner["id"]):
                print(
                    f"  Postgres {pg['name']:<30} RENDER_POSTGRES_ID={pg['id']}  "
                    f"status={pg['status']} version={pg['version']} "
                    f"expires={pg.get('expiresAt')}"
                )
    active = active_postgres_id(settings.state_dir, settings.render_postgres_id)
    print(f"Active database according to the controller: {active or '(not set)'}")


async def run_scheduler(settings: MaintenanceSettings, allow_swap: str | None) -> None:
    scheduler = AsyncIOScheduler(timezone=UTC)
    scheduler.add_job(
        scheduled_check,
        "interval",
        minutes=settings.check_interval_min,
        args=[settings, allow_swap],
        next_run_time=datetime.now(UTC),  # first check right away
        max_instances=1,
        coalesce=True,
    )
    scheduler.start()
    logger.info(
        "Scheduler running: check every %d min, swap %s. Ctrl+C to stop",
        settings.check_interval_min,
        f"allowed for {allow_swap}" if allow_swap else "NOT allowed (check only)",
    )
    try:
        await asyncio.Event().wait()
    finally:
        scheduler.shutdown(wait=False)


# ---- command line ---------------------------------------------------------------------------


def _setup_logging(settings: MaintenanceSettings, log_file: Path | None = None) -> None:
    setup_logging(
        settings.log_level,
        secrets=[settings.render_api_key, settings.admin_token],
        log_file=log_file,
    )
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # one line per request is noise


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m maintenance.controller")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("info", help="list workspaces, services and databases (ids for .env)")
    commands.add_parser("check", help="run one check now and show the decision")
    run = commands.add_parser("run", help="scheduler: check every CHECK_INTERVAL_MIN")
    run.add_argument("--allow-swap", metavar="POSTGRES_ID")
    swap = commands.add_parser("swap", help="back up, recreate and restore the database")
    swap.add_argument("--approve", metavar="POSTGRES_ID", required=True)
    swap.add_argument("--dry-run", action="store_true", help="only backup + local verify")
    resume = commands.add_parser("resume", help="continue a stopped run")
    resume.add_argument("run_id")
    resume.add_argument("--approve", metavar="POSTGRES_ID")
    recover = commands.add_parser("recover", help="source is gone: restore from a backup")
    recover.add_argument("--from-backup", type=Path, required=True)
    recover.add_argument("--approve", metavar="POSTGRES_ID", required=True)
    local = commands.add_parser("restore-local", help="test a backup in a local database")
    local.add_argument("backup", type=Path)
    return parser


async def main_async(args: argparse.Namespace, settings: MaintenanceSettings) -> None:
    if args.command == "info":
        await show_info(settings)
        return
    if args.command == "restore-local":
        await restore_local(settings, args.backup)
        return
    if args.command == "check":
        await scheduled_check(settings, allow_swap=None)
        return

    with ControllerLock(settings.state_dir):
        if args.command == "run":
            await run_scheduler(settings, args.allow_swap)
        elif args.command == "swap":
            postgres_id = active_postgres_id(settings.state_dir, settings.render_postgres_id)
            if args.approve != postgres_id:
                raise SwapStoppedError(f"--approve must be the active database id {postgres_id}")
            mode = "dry_run" if args.dry_run else "swap"
            planned = settings.planned_maintenance_at
            request = f"planned:{planned.isoformat()}" if planned else None
            run = SwapRun(new_run_id(), postgres_id, settings.state_dir, mode, request_key=request)
            await _execute(settings, run, approved_id=args.approve)
        elif args.command == "resume":
            run = SwapRun.load(settings.state_dir, args.run_id)
            if run.status == "completed":
                logger.info("Run %s is already completed", run.run_id)
                return
            await _execute(settings, run, approved_id=args.approve)
        elif args.command == "recover":
            sidecar = backup.load_checked_backup(args.from_backup)
            age = utc_now() - datetime.fromisoformat(sidecar["created_at"])
            logger.warning("Recovering from %s, which is %s old", args.from_backup.name, age)
            run = SwapRun(new_run_id(), args.approve, settings.state_dir, "recover")
            run.backup_path = str(args.from_backup)
            run.sidecar_path = str(backup.sidecar_path(args.from_backup))
            await _execute(settings, run, approved_id=args.approve)


def _stop_on_sigterm(_signum: int, _frame: object) -> None:
    raise KeyboardInterrupt  # same clean shutdown as Ctrl+C (the lock file is removed)


def main(argv: list[str] | None = None) -> int:
    signal.signal(signal.SIGTERM, _stop_on_sigterm)
    args = build_parser().parse_args(argv)
    settings = MaintenanceSettings()
    _setup_logging(settings)
    try:
        asyncio.run(main_async(args, settings))
    except KeyboardInterrupt:
        logger.info("Stopped by user")
    except (SwapStoppedError, LockBusyError, RenderError, BackendError, backup.BackupError) as exc:
        logger.error("%s", exc)
        return 1
    except Exception:
        logger.exception("Unexpected error")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
