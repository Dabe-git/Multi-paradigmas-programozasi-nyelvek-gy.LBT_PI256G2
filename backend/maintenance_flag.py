"""Write-freeze: while maintenance is on, every write endpoint returns 503.

The flag is kept in the app's memory, not in the database that gets swapped.
At startup it is read from the ``MAINTENANCE_MODE`` env var, so a freeze set
there survives a redeploy or a restart. ``POST /admin/maintenance`` turns it
on or off at runtime.
"""

import logging
from dataclasses import dataclass

from fastapi import HTTPException, Request, status

logger = logging.getLogger("backend.maintenance")


@dataclass
class MaintenanceFlag:
    enabled: bool = False
    retry_after_seconds: int = 120


def get_flag(request: Request) -> MaintenanceFlag:
    return request.app.state.maintenance


def require_writable(request: Request) -> None:
    """FastAPI dependency for write endpoints: 503 with Retry-After during maintenance."""
    flag = get_flag(request)
    if flag.enabled:
        logger.info("Write blocked during maintenance: %s %s", request.method, request.url.path)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Maintenance in progress, read-only",
            headers={"Retry-After": str(flag.retry_after_seconds)},
        )
