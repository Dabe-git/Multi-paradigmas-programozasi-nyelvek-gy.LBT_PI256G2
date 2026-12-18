"""Backups with pg_dump / pg_restore, the .json sidecar, and the restore check.

A restore counts as good only if:
- row counts, max ids and a checksum of every row match the sidecar,
- every ticket's device exists (no orphan tickets),
- the replacement rule gives the same result for every device (same as_of),
- a probe row can be written and gets an id above the old maximum.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
from datetime import date
from pathlib import Path

import psycopg
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from backend.config import sqlalchemy_url
from backend.db import Base, make_engine
from backend.logging_setup import register_secret
from backend.models import Device, Ticket
from backend.services import DeviceService

logger = logging.getLogger("maintenance.backup")


class BackupError(Exception):
    """A backup or restore problem; the swap must stop."""


# ---- PostgreSQL client tools --------------------------------------------------------


def pg_tool(pg_bin_dir: Path, name: str) -> str:
    """Path of pg_dump / pg_restore: from PG_BIN_DIR, else from PATH."""
    candidate = pg_bin_dir / name
    if candidate.exists():
        return str(candidate)
    found = shutil.which(name)
    if found is None:
        raise BackupError(f"{name} not found (set PG_BIN_DIR or install PostgreSQL 16 tools)")
    return found


async def tool_major_version(tool: str) -> int:
    output = await _run([tool, "--version"])
    match = re.search(r"(\d+)\.\d+", output)
    if not match:
        raise BackupError(f"Cannot read version from: {output.strip()}")
    return int(match.group(1))


def server_major_version(url: str) -> int:
    with _connect(url) as connection:
        return int(connection.execute("SHOW server_version_num").fetchone()[0]) // 10000


def _libpq(url: str) -> tuple[str, dict[str, str]]:
    """A libpq connection string without the password, and an env carrying it."""
    parsed = make_url(sqlalchemy_url(url))
    env = dict(os.environ)
    if parsed.password:
        register_secret(parsed.password)
        env["PGPASSWORD"] = parsed.password
    dsn = parsed.set(drivername="postgresql", password=None).render_as_string(hide_password=False)
    return dsn, env


def _connect(url: str, autocommit: bool = False) -> psycopg.Connection:
    dsn, env = _libpq(url)
    return psycopg.connect(dsn, password=env.get("PGPASSWORD"), autocommit=autocommit)


async def _run(args: list[str], env: dict[str, str] | None = None) -> str:
    process = await asyncio.create_subprocess_exec(
        *args,
        env=env,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await process.communicate()
    if process.returncode != 0:
        tool = Path(args[0]).name
        raise BackupError(f"{tool} failed ({process.returncode}): {stderr.decode()[-1500:]}")
    return stdout.decode()


async def dump_database(url: str, target: Path, pg_bin_dir: Path) -> None:
    """pg_dump in custom format, without owners and grants (the new DB has a new user)."""
    dsn, env = _libpq(url)
    target.parent.mkdir(parents=True, exist_ok=True)
    tool = pg_tool(pg_bin_dir, "pg_dump")
    await _run([tool, "-Fc", "--no-owner", "--no-acl", "-f", str(target), "-d", dsn], env)


async def restore_database(dump: Path, url: str, pg_bin_dir: Path) -> None:
    dsn, env = _libpq(url)
    tool = pg_tool(pg_bin_dir, "pg_restore")
    await _run([tool, "--no-owner", "--no-acl", "--exit-on-error", "-d", dsn, str(dump)], env)


# ---- snapshot: what must be identical before and after -------------------------------


def take_snapshot(url: str, as_of: date) -> dict:
    """Counts, rule results and row checksums of the app's tables."""
    engine = make_engine(sqlalchemy_url(url))
    try:
        with Session(engine) as session:
            report = DeviceService(session).verify_report(as_of).model_dump(mode="json")
            devices = [
                [
                    d.id,
                    d.asset_tag,
                    d.serial,
                    d.type.value,
                    d.model,
                    d.location,
                    d.purchase_date.isoformat(),
                    d.warranty_end.isoformat(),
                    d.status.value,
                ]
                for d in session.scalars(select(Device).order_by(Device.id))
            ]
            tickets = [
                [
                    t.id,
                    t.device_id,
                    t.category.value,
                    t.description,
                    t.opened_at.isoformat(),
                    t.closed_at.isoformat() if t.closed_at else None,
                ]
                for t in session.scalars(select(Ticket).order_by(Ticket.id))
            ]
    finally:
        engine.dispose()
    return {
        "verify": report,
        "row_checksums": {"devices": _checksum(devices), "tickets": _checksum(tickets)},
    }


def _checksum(rows: list[list]) -> str:
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


def compare_snapshots(expected: dict, actual: dict) -> list[str]:
    """Differences between two snapshots, as readable lines (empty = identical)."""
    problems = []
    exp, act = expected["verify"], actual["verify"]
    for key in ("devices", "tickets", "open_tickets", "max_device_id", "max_ticket_id"):
        if exp[key] != act[key]:
            problems.append(f"{key}: expected {exp[key]}, got {act[key]}")
    if act["orphan_tickets"]:
        problems.append(f"{act['orphan_tickets']} tickets point to a missing device")
    if exp["checks"] != act["checks"]:
        problems.append("rule results (score/verdict per device) differ")
    for table, checksum in expected.get("row_checksums", {}).items():
        if actual.get("row_checksums", {}).get(table) != checksum:
            problems.append(f"row contents of {table} differ")
    return problems


def write_check(url: str) -> dict:
    """Probe write (insert + delete) directly on a database."""
    engine = make_engine(sqlalchemy_url(url))
    try:
        with Session(engine) as session:
            return DeviceService(session).write_check().model_dump()
    finally:
        engine.dispose()


def drop_app_tables(url: str) -> None:
    """Remove the app's tables, e.g. before re-running a half-finished restore."""
    engine = make_engine(sqlalchemy_url(url))
    try:
        Base.metadata.drop_all(engine)
    finally:
        engine.dispose()


async def restore_and_verify(dump: Path, sidecar: dict, url: str, pg_bin_dir: Path) -> list[str]:
    """Restore ``dump`` into ``url`` and check it against the sidecar.

    Used both for the local test database and for the new Render database.
    Returns the list of problems (empty = good).
    """
    await restore_database(dump, url, pg_bin_dir)
    as_of = date.fromisoformat(sidecar["as_of"])
    actual = await asyncio.to_thread(take_snapshot, url, as_of)
    problems = compare_snapshots(sidecar["snapshot"], actual)
    probe = await asyncio.to_thread(write_check, url)
    if not probe["ok"]:
        problems.append(f"id sequences not past the max id: {probe}")
    return problems


# ---- backup files and sidecars ---------------------------------------------------------


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def sidecar_path(dump: Path) -> Path:
    return dump.with_suffix(".json")


def write_sidecar(dump: Path, data: dict) -> Path:
    path = sidecar_path(dump)
    full = {
        **data,
        "file": dump.name,
        "size_bytes": dump.stat().st_size,
        "sha256": sha256_file(dump),
    }
    path.write_text(json.dumps(full, indent=2), encoding="utf-8")
    return path


def load_checked_backup(dump: Path) -> dict:
    """The sidecar of a backup, after checking the file exists and is unchanged."""
    if not dump.exists():
        raise BackupError(f"Backup file missing: {dump}")
    side = sidecar_path(dump)
    if not side.exists():
        raise BackupError(f"Sidecar missing: {side}")
    sidecar = json.loads(side.read_text(encoding="utf-8"))
    actual = sha256_file(dump)
    if actual != sidecar.get("sha256"):
        raise BackupError(f"Checksum mismatch for {dump.name}: file was changed or damaged")
    return sidecar


# ---- a throwaway database on the local PostgreSQL server -------------------------------


def local_database_url(admin_url: str, name: str) -> str:
    return (
        make_url(sqlalchemy_url(admin_url)).set(database=name).render_as_string(hide_password=False)
    )


def create_local_database(admin_url: str, name: str) -> str:
    with _connect(admin_url, autocommit=True) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{name}"')
        connection.execute(f'CREATE DATABASE "{name}"')
    return local_database_url(admin_url, name)


def drop_local_database(admin_url: str, name: str) -> None:
    with _connect(admin_url, autocommit=True) as connection:
        connection.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
