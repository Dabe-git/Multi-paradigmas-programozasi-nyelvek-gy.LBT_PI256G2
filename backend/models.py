"""ORM models: devices and their repair tickets (one device has many tickets)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, String, TypeDecorator
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db import Base


class DeviceType(StrEnum):
    LAPTOP = "laptop"
    DESKTOP = "desktop"
    MONITOR = "monitor"


class DeviceStatus(StrEnum):
    ACTIVE = "active"
    IN_REPAIR = "in_repair"
    RETIRED = "retired"


class TicketCategory(StrEnum):
    BATTERY = "battery"
    DISPLAY = "display"
    MOTHERBOARD = "motherboard"
    SOFTWARE = "software"
    OTHER = "other"


def _string_enum(enum_cls: type[StrEnum]) -> SAEnum:
    """Store an enum as its lowercase value in a plain VARCHAR column."""
    return SAEnum(
        enum_cls,
        native_enum=False,
        length=20,
        values_callable=lambda members: [m.value for m in members],
        validate_strings=True,
    )


class UTCDateTime(TypeDecorator):
    """Timezone-aware UTC datetime on every database (SQLite drops the timezone)."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime given; use a UTC-aware datetime")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        CheckConstraint("warranty_end >= purchase_date", name="ck_warranty_after_purchase"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    asset_tag: Mapped[str] = mapped_column(String(32), unique=True)
    serial: Mapped[str] = mapped_column(String(64))
    type: Mapped[DeviceType] = mapped_column(_string_enum(DeviceType))
    model: Mapped[str] = mapped_column(String(100))
    location: Mapped[str] = mapped_column(String(100), index=True)
    purchase_date: Mapped[date]
    warranty_end: Mapped[date]
    status: Mapped[DeviceStatus] = mapped_column(
        _string_enum(DeviceStatus), default=DeviceStatus.ACTIVE
    )

    tickets: Mapped[list[Ticket]] = relationship(
        back_populates="device", order_by="Ticket.opened_at"
    )


class Ticket(Base):
    """A repair ticket. Tickets are closed (``closed_at`` set), never deleted."""

    __tablename__ = "tickets"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    device_id: Mapped[int] = mapped_column(
        ForeignKey("devices.id", ondelete="RESTRICT"), index=True
    )
    category: Mapped[TicketCategory] = mapped_column(_string_enum(TicketCategory))
    description: Mapped[str] = mapped_column(String(500))
    opened_at: Mapped[datetime] = mapped_column(UTCDateTime())
    closed_at: Mapped[datetime | None] = mapped_column(UTCDateTime(), nullable=True)

    device: Mapped[Device] = relationship(back_populates="tickets")
