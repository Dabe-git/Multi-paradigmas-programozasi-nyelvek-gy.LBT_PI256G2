"""FastAPI app: routers, error handling and app setup.

Run locally:  uvicorn backend.main:app --reload
"""

from __future__ import annotations

import logging
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from backend.config import Settings, get_settings
from backend.db import Base, get_session, make_engine, make_session_factory
from backend.logging_setup import setup_logging
from backend.maintenance_flag import MaintenanceFlag, get_flag, require_writable
from backend.models import Device, DeviceStatus, DeviceType
from backend.rules import Assessment, Verdict
from backend.schemas import (
    AssessmentOut,
    DeviceCheck,
    DeviceCreate,
    DeviceDetail,
    DeviceOut,
    ErrorOut,
    HealthOut,
    LocationStats,
    MaintenanceIn,
    MaintenanceOut,
    MonthCount,
    TicketCreate,
    TicketOut,
    VerifyOut,
)
from backend.services import (
    ConflictError,
    DeviceFilters,
    DeviceService,
    NotFoundError,
    RuleInputError,
)

logger = logging.getLogger("backend.api")


def today_utc() -> date:
    return datetime.now(UTC).date()


def get_service(session: Annotated[Session, Depends(get_session)]) -> DeviceService:
    return DeviceService(session)


ServiceDep = Annotated[DeviceService, Depends(get_service)]
WriteGuard = [Depends(require_writable)]


# ---- converting service results to API models ----------------------------


def to_assessment_out(assessment: Assessment | None) -> AssessmentOut | None:
    if assessment is None:
        return None
    return AssessmentOut(
        score=assessment.score,
        verdict=assessment.verdict,
        reasons=list(assessment.reasons),
    )


def to_device_out(device: Device, assessment: Assessment | None) -> DeviceOut:
    out = DeviceOut.model_validate(device)
    out.assessment = to_assessment_out(assessment)
    return out


# ---- application endpoints -------------------------------------------------

router = APIRouter()


@router.get("/devices", response_model=list[DeviceOut], tags=["devices"])
def list_devices(
    service: ServiceDep,
    location: str | None = None,
    device_type: Annotated[DeviceType | None, Query(alias="type")] = None,
    device_status: Annotated[DeviceStatus | None, Query(alias="status")] = None,
    verdict: Verdict | None = None,
) -> list[DeviceOut]:
    """List devices with their current assessment, optionally filtered."""
    filters = DeviceFilters(location, device_type, device_status, verdict)
    return [to_device_out(d, a) for d, a in service.list_devices(filters, today_utc())]


@router.post(
    "/devices",
    response_model=DeviceOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=WriteGuard,
    responses={409: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    tags=["devices"],
)
def create_device(data: DeviceCreate, service: ServiceDep) -> DeviceOut:
    device = service.create_device(data)
    device, assessment = service.get_device(device.id, today_utc())
    return to_device_out(device, assessment)


@router.get(
    "/devices/{device_id}",
    response_model=DeviceDetail,
    responses={404: {"model": ErrorOut}},
    tags=["devices"],
)
def get_device(device_id: int, service: ServiceDep) -> DeviceDetail:
    """One device with its ticket history (newest first) and assessment."""
    device, assessment = service.get_device(device_id, today_utc())
    tickets = sorted(device.tickets, key=lambda t: t.opened_at, reverse=True)
    return DeviceDetail(
        **to_device_out(device, assessment).model_dump(),
        tickets=[TicketOut.model_validate(t) for t in tickets],
    )


@router.post(
    "/devices/{device_id}/tickets",
    response_model=TicketOut,
    status_code=status.HTTP_201_CREATED,
    dependencies=WriteGuard,
    responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    tags=["tickets"],
)
def open_ticket(device_id: int, data: TicketCreate, service: ServiceDep) -> TicketOut:
    return TicketOut.model_validate(service.open_ticket(device_id, data))


@router.patch(
    "/tickets/{ticket_id}/close",
    response_model=TicketOut,
    dependencies=WriteGuard,
    responses={404: {"model": ErrorOut}, 409: {"model": ErrorOut}, 503: {"model": ErrorOut}},
    tags=["tickets"],
)
def close_ticket(ticket_id: int, service: ServiceDep) -> TicketOut:
    return TicketOut.model_validate(service.close_ticket(ticket_id))


@router.get("/stats/replacement", response_model=list[LocationStats], tags=["stats"])
def replacement_stats(service: ServiceDep, as_of: date | None = None) -> list[LocationStats]:
    """Verdict counts per location as of a date (default: today, UTC)."""
    stats = service.replacement_stats(as_of or today_utc())
    return [
        LocationStats(
            location=location,
            ok=counts[Verdict.OK],
            monitor=counts[Verdict.MONITOR],
            replace=counts[Verdict.REPLACE],
        )
        for location, counts in stats.items()
    ]


@router.get("/stats/tickets-per-month", response_model=list[MonthCount], tags=["stats"])
def tickets_per_month(
    service: ServiceDep,
    as_of: date | None = None,
    months: Annotated[int, Query(ge=1, le=36)] = 12,
) -> list[MonthCount]:
    """Tickets opened per month, for the last ``months`` months up to ``as_of``."""
    rows = service.tickets_per_month(as_of or today_utc(), months)
    return [MonthCount(month=month, opened=opened) for month, opened in rows]


@router.get(
    "/health",
    response_model=HealthOut,
    responses={503: {"model": HealthOut}},
    tags=["ops"],
)
def health(
    session: Annotated[Session, Depends(get_session)],
    flag: Annotated[MaintenanceFlag, Depends(get_flag)],
) -> HealthOut | JSONResponse:
    """Liveness and database reachability."""
    try:
        session.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.error("Health check: database unreachable", exc_info=True)
        body = HealthOut(status="error", database="unreachable", maintenance=flag.enabled)
        return JSONResponse(status_code=503, content=body.model_dump())
    return HealthOut(status="ok", database="ok", maintenance=flag.enabled)


# ---- admin endpoints (shared token) ----------------------------------------


def require_admin(request: Request, x_admin_token: Annotated[str | None, Header()] = None) -> None:
    """Allow the request only with the right ``X-Admin-Token`` header."""
    expected: str = request.app.state.settings.admin_token
    given = x_admin_token or ""
    if not expected or not secrets.compare_digest(given.encode(), expected.encode()):
        logger.warning("Rejected admin request to %s", request.url.path)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Invalid admin token")


admin_router = APIRouter(
    prefix="/admin",
    dependencies=[Depends(require_admin)],
    responses={401: {"model": ErrorOut}},
    tags=["admin"],
)


@admin_router.get("/verify", response_model=VerifyOut)
def admin_verify(service: ServiceDep, as_of: date | None = None) -> VerifyOut:
    """Row counts, relation check and rule results, for the restore check."""
    result = service.verify(as_of or today_utc())
    return VerifyOut(
        as_of=result.as_of,
        devices=result.devices,
        tickets=result.tickets,
        open_tickets=result.open_tickets,
        orphan_tickets=result.orphan_tickets,
        max_device_id=result.max_device_id,
        max_ticket_id=result.max_ticket_id,
        checks=[
            DeviceCheck(
                id=device.id,
                asset_tag=device.asset_tag,
                ticket_count=len(device.tickets),
                score=assessment.score if assessment else None,
                verdict=assessment.verdict if assessment else None,
            )
            for device, assessment in result.checks
        ],
    )


@admin_router.post("/maintenance", response_model=MaintenanceOut)
def admin_maintenance(
    body: MaintenanceIn, flag: Annotated[MaintenanceFlag, Depends(get_flag)]
) -> MaintenanceOut:
    """Turn the write-freeze on or off."""
    flag.enabled = body.enabled
    logger.warning("Maintenance mode %s", "ON" if body.enabled else "OFF")
    return MaintenanceOut(enabled=flag.enabled)


# ---- error handling ---------------------------------------------------------


def _error(status_code: int, detail: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"detail": detail})


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(RequestValidationError)
    async def on_validation_error(request: Request, exc: RequestValidationError):
        logger.info("Invalid request to %s %s", request.method, request.url.path)
        return await request_validation_exception_handler(request, exc)

    @app.exception_handler(NotFoundError)
    async def on_not_found(request: Request, exc: NotFoundError):
        logger.info("%s", exc)
        return _error(404, str(exc))

    @app.exception_handler(ConflictError)
    async def on_conflict(request: Request, exc: ConflictError):
        return _error(409, str(exc))

    @app.exception_handler(RuleInputError)
    async def on_rule_input(request: Request, exc: RuleInputError):
        return _error(422, str(exc))

    @app.exception_handler(SQLAlchemyError)
    async def on_database_error(request: Request, exc: SQLAlchemyError):
        logger.error("Database error on %s %s", request.method, request.url.path, exc_info=exc)
        return _error(500, "Internal database error")


# ---- app factory ------------------------------------------------------------


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the app. Tests pass their own settings (e.g. a temporary SQLite file)."""
    settings = settings or get_settings()
    setup_logging(settings.log_level, secrets=[settings.admin_token])
    engine = make_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        Base.metadata.create_all(engine)  # creates missing tables only
        logger.info(
            "Backend started (database: %s, maintenance: %s)",
            engine.dialect.name,
            settings.maintenance_mode,
        )
        yield
        engine.dispose()

    app = FastAPI(title="IT Asset & Repair Tracker", version="0.2.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.session_factory = make_session_factory(engine)
    app.state.maintenance = MaintenanceFlag(
        enabled=settings.maintenance_mode,
        retry_after_seconds=settings.retry_after_seconds,
    )
    app.include_router(router)
    app.include_router(admin_router)
    register_error_handlers(app)
    return app


app = create_app()
