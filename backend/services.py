"""DeviceService: all database reads and writes, plus applying the replacement rule.

The service owns the transaction: it commits on success and rolls back on any
error. The API layer only translates the exceptions below to HTTP status codes.
"""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from backend.models import Device, DeviceStatus, DeviceType, Ticket, TicketCategory
from backend.rules import (
    Assessment,
    DeviceFacts,
    TicketFacts,
    Verdict,
    assess_device,
    to_utc_date,
)
from backend.schemas import DeviceCheck, DeviceCreate, TicketCreate, VerifyOut, WriteCheckOut

logger = logging.getLogger("backend.service")


class NotFoundError(Exception):
    """The requested device or ticket does not exist (HTTP 404)."""


class ConflictError(Exception):
    """The request clashes with the current data (HTTP 409)."""


class RuleInputError(Exception):
    """Stored data cannot be assessed by the replacement rule (HTTP 422)."""


@dataclass(frozen=True)
class DeviceFilters:
    location: str | None = None
    type: DeviceType | None = None
    status: DeviceStatus | None = None
    verdict: Verdict | None = None


@dataclass(frozen=True)
class VerifyResult:
    as_of: date
    devices: int
    tickets: int
    open_tickets: int
    orphan_tickets: int
    max_device_id: int | None
    max_ticket_id: int | None
    checks: list[tuple[Device, Assessment | None]]


def utc_now() -> datetime:
    return datetime.now(UTC)


def month_keys(as_of: date, months: int) -> list[str]:
    """``months`` month labels like '2026-12', oldest first, ending with as_of's month."""
    year, month = as_of.year, as_of.month
    keys = []
    for _ in range(months):
        keys.append(f"{year:04d}-{month:02d}")
        year, month = (year - 1, 12) if month == 1 else (year, month - 1)
    return keys[::-1]


class DeviceService:
    """Queries and writes for devices and tickets, within one database session."""

    def __init__(self, session: Session, clock: Callable[[], datetime] = utc_now) -> None:
        self._session = session
        self._clock = clock

    # ---- reading -------------------------------------------------------

    def assess(self, device: Device, as_of: date) -> Assessment | None:
        """Assess a device as it was on ``as_of``.

        Returns None for retired devices and for devices bought after ``as_of``.
        Tickets opened after ``as_of`` are ignored.
        """
        if device.status == DeviceStatus.RETIRED or device.purchase_date > as_of:
            return None
        tickets = [
            TicketFacts(t.category.value, t.opened_at)
            for t in device.tickets
            if to_utc_date(t.opened_at) <= as_of
        ]
        try:
            return assess_device(
                DeviceFacts(device.purchase_date, device.warranty_end), tickets, as_of
            )
        except ValueError as exc:
            logger.warning("Device %s cannot be assessed: %s", device.asset_tag, exc)
            raise RuleInputError(f"Device {device.asset_tag}: {exc}") from exc

    def list_devices(
        self, filters: DeviceFilters, as_of: date
    ) -> list[tuple[Device, Assessment | None]]:
        query = select(Device).options(selectinload(Device.tickets)).order_by(Device.id)
        if filters.location:
            query = query.where(Device.location == filters.location)
        if filters.type:
            query = query.where(Device.type == filters.type)
        if filters.status:
            query = query.where(Device.status == filters.status)

        results = [(d, self.assess(d, as_of)) for d in self._session.scalars(query)]
        if filters.verdict:
            results = [(d, a) for d, a in results if a and a.verdict == filters.verdict]
        return results

    def get_device(self, device_id: int, as_of: date) -> tuple[Device, Assessment | None]:
        device = self._session.get(Device, device_id, options=[selectinload(Device.tickets)])
        if device is None:
            raise NotFoundError(f"Device {device_id} not found")
        return device, self.assess(device, as_of)

    def replacement_stats(self, as_of: date) -> dict[str, Counter[Verdict]]:
        """Verdict counts per location, for devices that existed on ``as_of``."""
        stats: dict[str, Counter[Verdict]] = defaultdict(Counter)
        for device, assessment in self.list_devices(DeviceFilters(), as_of):
            if assessment is not None:
                stats[device.location][assessment.verdict] += 1
        return dict(sorted(stats.items()))

    def tickets_per_month(self, as_of: date, months: int = 12) -> list[tuple[str, int]]:
        """Tickets opened per calendar month (UTC), for the ``months`` months up to
        and including the month of ``as_of``. Months without tickets count 0."""
        keys = month_keys(as_of, months)
        first_year, first_month = (int(part) for part in keys[0].split("-"))
        start = datetime(first_year, first_month, 1, tzinfo=UTC)
        end = datetime.combine(as_of + timedelta(days=1), time(), tzinfo=UTC)

        opened = self._session.scalars(
            select(Ticket.opened_at).where(Ticket.opened_at >= start, Ticket.opened_at < end)
        )
        counts = Counter(f"{moment:%Y-%m}" for moment in opened)
        return [(key, counts[key]) for key in keys]

    def verify(self, as_of: date) -> VerifyResult:
        """Counts and rule results the restore check compares before/after a swap."""
        session = self._session
        orphan_query = (
            select(func.count(Ticket.id))
            .outerjoin(Device, Ticket.device_id == Device.id)
            .where(Device.id.is_(None))
        )
        return VerifyResult(
            as_of=as_of,
            devices=session.scalar(select(func.count(Device.id))) or 0,
            tickets=session.scalar(select(func.count(Ticket.id))) or 0,
            open_tickets=session.scalar(
                select(func.count(Ticket.id)).where(Ticket.closed_at.is_(None))
            )
            or 0,
            orphan_tickets=session.scalar(orphan_query) or 0,
            max_device_id=session.scalar(select(func.max(Device.id))),
            max_ticket_id=session.scalar(select(func.max(Ticket.id))),
            checks=self.list_devices(DeviceFilters(), as_of),
        )

    def verify_report(self, as_of: date) -> VerifyOut:
        """``verify`` as a plain API model: used by ``GET /admin/verify`` and by the
        maintenance controller, so both compare exactly the same numbers."""
        result = self.verify(as_of)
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

    # ---- writing -------------------------------------------------------

    def write_check(self) -> WriteCheckOut:
        """Insert one probe device + ticket, commit, then delete both.

        Proves the database accepts writes and that the id sequences continue
        past the highest existing id (the classic problem after a restore).
        """
        session = self._session
        max_device_id = session.scalar(select(func.max(Device.id))) or 0
        max_ticket_id = session.scalar(select(func.max(Ticket.id))) or 0
        now = self._clock()
        try:
            device = Device(
                asset_tag="WRITE-CHECK",
                serial="-",
                type=DeviceType.LAPTOP,
                model="write check",
                location="-",
                purchase_date=now.date(),
                warranty_end=now.date(),
                status=DeviceStatus.RETIRED,
            )
            session.add(device)
            session.flush()
            ticket = Ticket(
                device_id=device.id,
                category=TicketCategory.OTHER,
                description="write check",
                opened_at=now,
                closed_at=now,
            )
            session.add(ticket)
            session.commit()
            device_id, ticket_id = device.id, ticket.id

            session.delete(ticket)
            session.delete(device)
            session.commit()
        except SQLAlchemyError:
            session.rollback()
            raise
        result = WriteCheckOut(
            ok=device_id > max_device_id and ticket_id > max_ticket_id,
            device_id=device_id,
            ticket_id=ticket_id,
            max_device_id_before=max_device_id,
            max_ticket_id_before=max_ticket_id,
        )
        logger.info("Write check: %s", result.model_dump())
        return result

    def create_device(self, data: DeviceCreate) -> Device:
        device = Device(**data.model_dump(), status=DeviceStatus.ACTIVE)
        try:
            self._session.add(device)
            self._session.commit()
        except IntegrityError as exc:
            self._session.rollback()
            logger.warning("Duplicate asset_tag %s", data.asset_tag)
            raise ConflictError(f"Asset tag {data.asset_tag} already exists") from exc
        except SQLAlchemyError:
            self._session.rollback()
            raise
        logger.info("Created device %s (id %s)", device.asset_tag, device.id)
        return device

    def open_ticket(self, device_id: int, data: TicketCreate) -> Ticket:
        """Open a ticket now; the device goes to ``in_repair``."""
        try:
            device = self._session.get(Device, device_id)
            if device is None:
                raise NotFoundError(f"Device {device_id} not found")
            if device.status == DeviceStatus.RETIRED:
                raise ConflictError(f"Device {device.asset_tag} is retired")

            ticket = Ticket(
                device_id=device.id,
                category=data.category,
                description=data.description,
                opened_at=self._clock(),
            )
            device.status = DeviceStatus.IN_REPAIR
            self._session.add(ticket)
            self._session.commit()
        except (NotFoundError, ConflictError, SQLAlchemyError):
            self._session.rollback()
            raise
        logger.info("Opened ticket %s for device %s", ticket.id, device.asset_tag)
        return ticket

    def close_ticket(self, ticket_id: int) -> Ticket:
        """Close a ticket; the device is active again once no ticket is open."""
        try:
            ticket = self._session.get(Ticket, ticket_id)
            if ticket is None:
                raise NotFoundError(f"Ticket {ticket_id} not found")
            if ticket.closed_at is not None:
                raise ConflictError(f"Ticket {ticket_id} is already closed")

            ticket.closed_at = self._clock()
            device = ticket.device
            still_open = any(t.closed_at is None for t in device.tickets)
            if device.status == DeviceStatus.IN_REPAIR and not still_open:
                device.status = DeviceStatus.ACTIVE
            self._session.commit()
        except (NotFoundError, ConflictError, SQLAlchemyError):
            self._session.rollback()
            raise
        logger.info("Closed ticket %s", ticket_id)
        return ticket
