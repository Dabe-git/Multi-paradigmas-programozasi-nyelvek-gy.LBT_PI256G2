"""Pydantic models for API input and output."""

from datetime import UTC, date, datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from backend.models import DeviceStatus, DeviceType, TicketCategory
from backend.rules import Verdict


class ErrorOut(BaseModel):
    detail: str


class DeviceCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    asset_tag: str = Field(pattern=r"^IT-\d{4}$", examples=["IT-0031"])
    serial: str = Field(min_length=1, max_length=64)
    type: DeviceType
    model: str = Field(min_length=1, max_length=100)
    location: str = Field(min_length=1, max_length=100, examples=["Building A"])
    purchase_date: date
    warranty_end: date

    @model_validator(mode="after")
    def check_dates(self) -> "DeviceCreate":
        if self.purchase_date > datetime.now(UTC).date():
            raise ValueError("purchase_date cannot be in the future")
        if self.warranty_end < self.purchase_date:
            raise ValueError("warranty_end must be on or after purchase_date")
        return self


class AssessmentOut(BaseModel):
    score: int
    verdict: Verdict
    reasons: list[str]


class DeviceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    asset_tag: str
    serial: str
    type: DeviceType
    model: str
    location: str
    purchase_date: date
    warranty_end: date
    status: DeviceStatus
    assessment: AssessmentOut | None = Field(
        default=None, description="Empty for retired devices, which are not assessed."
    )


class TicketCreate(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    category: TicketCategory
    description: str = Field(min_length=1, max_length=500)


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    device_id: int
    category: TicketCategory
    description: str
    opened_at: datetime
    closed_at: datetime | None


class DeviceDetail(DeviceOut):
    tickets: list[TicketOut] = Field(description="Newest first.")


class LocationStats(BaseModel):
    location: str
    ok: int
    monitor: int
    replace: int


class MonthCount(BaseModel):
    month: str = Field(examples=["2026-12"])
    opened: int


class HealthOut(BaseModel):
    status: str
    database: str
    maintenance: bool


class MaintenanceIn(BaseModel):
    enabled: bool


class MaintenanceOut(BaseModel):
    enabled: bool


class DeviceCheck(BaseModel):
    id: int
    asset_tag: str
    ticket_count: int
    score: int | None
    verdict: Verdict | None


class VerifyOut(BaseModel):
    """Everything the restore check compares between the old and the new database."""

    as_of: date
    devices: int
    tickets: int
    open_tickets: int
    orphan_tickets: int
    max_device_id: int | None
    max_ticket_id: int | None
    checks: list[DeviceCheck]


class WriteCheckOut(BaseModel):
    """Result of the admin write check: the probe rows got ids above the old maximum."""

    ok: bool
    device_id: int
    ticket_id: int
    max_device_id_before: int
    max_ticket_id_before: int
