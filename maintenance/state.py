"""Run state on disk: what each swap run has done, the active database id, and a lock.

Every step result is written to ``maintenance/state/run-<run_id>.json`` right
away, so an interrupted run can be resumed and never repeats a finished step.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

STEPS = (
    "preconditions",
    "freeze",
    "final_backup",
    "verify_locally",
    "delete_old",
    "create_new",
    "restore_and_verify",
    "repoint_backend",
    "post_check",
    "unfreeze",
)


def utc_now() -> datetime:
    return datetime.now(UTC)


def new_run_id() -> str:
    return utc_now().strftime("%Y%m%d-%H%M%S")


def _write_json(path: Path, data: dict) -> None:
    """Write atomically: a crash never leaves a half-written file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, default=str), encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class SwapRun:
    """State of one swap run. ``save()`` after every change."""

    run_id: str
    source_postgres_id: str
    state_dir: Path
    mode: str = "swap"  # swap | dry_run | recover
    status: str = "running"  # running | stopped | completed
    created_at: str = field(default_factory=lambda: utc_now().isoformat())
    completed_steps: list[str] = field(default_factory=list)
    request_key: str | None = None
    error: str | None = None
    # facts collected on the way
    source_ip_allow_list: list[dict] | None = None
    backup_path: str | None = None
    sidecar_path: str | None = None
    create_requested: bool = False
    new_postgres_id: str | None = None
    new_postgres_name: str | None = None
    deploy_id: str | None = None
    unfreeze_deploy_id: str | None = None

    @property
    def path(self) -> Path:
        return run_path(self.state_dir, self.run_id)

    def save(self) -> None:
        data = asdict(self)
        data.pop("state_dir")
        _write_json(self.path, data)

    @classmethod
    def load(cls, state_dir: Path, run_id: str) -> SwapRun:
        path = run_path(state_dir, run_id)
        if not path.exists():
            raise FileNotFoundError(f"No run state {path}")
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(state_dir=state_dir, **data)

    def is_done(self, step: str) -> bool:
        return step in self.completed_steps

    def mark_done(self, step: str) -> None:
        if step not in self.completed_steps:
            self.completed_steps.append(step)
        self.save()


def run_path(state_dir: Path, run_id: str) -> Path:
    return state_dir / f"run-{run_id}.json"


@dataclass
class ControllerState:
    """Long-lived facts: which database is active and which requests are done."""

    state_dir: Path
    active_postgres_id: str | None = None
    completed_requests: list[str] = field(default_factory=list)
    last_run_id: str | None = None

    @property
    def path(self) -> Path:
        return self.state_dir / "controller.json"

    @classmethod
    def load(cls, state_dir: Path) -> ControllerState:
        path = state_dir / "controller.json"
        if not path.exists():
            return cls(state_dir=state_dir)
        return cls(state_dir=state_dir, **json.loads(path.read_text(encoding="utf-8")))

    def save(self) -> None:
        data = asdict(self)
        data.pop("state_dir")
        _write_json(self.path, data)


def active_postgres_id(state_dir: Path, configured_id: str) -> str:
    """The database in use now: the last swap's result, else the configured id."""
    return ControllerState.load(state_dir).active_postgres_id or configured_id


class LockBusyError(Exception):
    """Another scheduler or swap is already running."""


class ControllerLock:
    """A lock file so that only one scheduler or swap runs at a time."""

    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / "controller.lock"

    def __enter__(self) -> ControllerLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists() and not _pid_alive(self._owner_pid()):
            self.path.unlink()  # left behind by a crashed run
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise LockBusyError(
                f"Another controller is running (pid {self._owner_pid()}, lock {self.path})"
            ) from exc
        with os.fdopen(fd, "w") as file:
            file.write(str(os.getpid()))
        return self

    def __exit__(self, *_exc: object) -> None:
        self.path.unlink(missing_ok=True)

    def _owner_pid(self) -> int | None:
        try:
            return int(self.path.read_text().strip())
        except (OSError, ValueError):
            return None


def _pid_alive(pid: int | None) -> bool:
    if pid is None:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
