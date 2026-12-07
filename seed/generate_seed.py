"""Generate fictional seed data: devices.csv and tickets.csv.

All data is made up. A fixed random seed and a fixed reference date make
the output identical on every run, so the CSV files can be committed and
regenerated without changes.

Usage:
    python seed/generate_seed.py
"""

from __future__ import annotations

import csv
import random
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

RANDOM_SEED = 42
REFERENCE_DATE = date(2026, 12, 1)  # same as_of as the rule tests
DEVICE_COUNT = 30
TICKET_COUNT = 80
RETIRED_COUNT = 2
OPEN_TICKET_CHANCE = 0.15
RECENT_TICKET_SHARE = 0.5
RECENT_WINDOW_DAYS = 364  # inside the rule's 365-day window

OUTPUT_DIR = Path(__file__).resolve().parent

LOCATIONS = ("Building A", "Building B", "Remote")
TYPE_WEIGHTS = {"laptop": 0.5, "desktop": 0.3, "monitor": 0.2}
MODELS = {
    "laptop": ("Aster L14", "Aster L16", "Norvo Book 13"),
    "desktop": ("Corvo D5 Tower", "Corvo D3 Mini"),
    "monitor": ("Lumen 24F", "Lumen 27Q"),
}
WARRANTY_YEARS = {"laptop": 3, "desktop": 3, "monitor": 2}
# Which repair categories make sense for each device type.
CATEGORIES = {
    "laptop": ("battery", "display", "motherboard", "software", "other"),
    "desktop": ("motherboard", "software", "other"),
    "monitor": ("display", "other"),
}
DESCRIPTIONS = {
    "battery": ("Battery drains fast", "Battery not charging", "Battery swollen"),
    "display": ("Flickering screen", "Dead pixels", "No image"),
    "motherboard": ("Does not boot", "Random shutdowns", "USB ports dead"),
    "software": ("OS update failed", "Slow startup", "Driver crash"),
    "other": ("Loose hinge", "Keyboard keys stuck", "Power button broken"),
}


@dataclass
class Device:
    id: int
    asset_tag: str
    serial: str
    type: str
    model: str
    location: str
    purchase_date: date
    warranty_end: date
    status: str


@dataclass
class Ticket:
    id: int
    device_id: int
    category: str
    description: str
    opened_at: datetime
    closed_at: datetime | None


def add_years(day: date, years: int) -> date:
    """Same calendar day ``years`` later (Feb 29 becomes Feb 28)."""
    try:
        return day.replace(year=day.year + years)
    except ValueError:
        return day.replace(year=day.year + years, day=28)


def random_date(rng: random.Random, start: date, end: date) -> date:
    return start + timedelta(days=rng.randint(0, (end - start).days))


def random_utc_datetime(rng: random.Random, start: date, end: date) -> datetime:
    """A working-hours UTC datetime between ``start`` and ``end`` (inclusive)."""
    day = random_date(rng, start, end)
    clock = time(hour=rng.randint(7, 17), minute=rng.choice((0, 15, 30, 45)))
    return datetime.combine(day, clock, tzinfo=UTC)


def make_devices(rng: random.Random) -> list[Device]:
    devices = []
    types = list(TYPE_WEIGHTS)
    weights = list(TYPE_WEIGHTS.values())
    for device_id in range(1, DEVICE_COUNT + 1):
        device_type = rng.choices(types, weights)[0]
        purchase = random_date(rng, date(2019, 1, 1), date(2026, 6, 30))
        devices.append(
            Device(
                id=device_id,
                asset_tag=f"IT-{device_id:04d}",
                serial=f"SN{rng.randrange(16**8):08X}",
                type=device_type,
                model=rng.choice(MODELS[device_type]),
                location=rng.choice(LOCATIONS),
                purchase_date=purchase,
                warranty_end=add_years(purchase, WARRANTY_YEARS[device_type]),
                status="active",
            )
        )
    # The oldest devices are retired.
    for device in sorted(devices, key=lambda d: d.purchase_date)[:RETIRED_COUNT]:
        device.status = "retired"
    return devices


def make_tickets(rng: random.Random, devices: list[Device]) -> list[Ticket]:
    # Older devices break more often: weight = age in years + 0.5.
    weights = [(REFERENCE_DATE - d.purchase_date).days / 365.25 + 0.5 for d in devices]
    now = datetime.combine(REFERENCE_DATE, time(18), tzinfo=UTC)

    drafts = []
    for _ in range(TICKET_COUNT):
        device = rng.choices(devices, weights)[0]
        category = rng.choice(CATEGORIES[device.type])
        # About half of the tickets fall in the last year, so the rule's
        # 365-day window has data and every verdict appears in the demo.
        start = device.purchase_date
        if device.status != "retired" and rng.random() < RECENT_TICKET_SHARE:
            start = max(start, REFERENCE_DATE - timedelta(days=RECENT_WINDOW_DAYS))
        opened_at = random_utc_datetime(rng, start, REFERENCE_DATE)
        closed_at: datetime | None = opened_at + timedelta(
            days=rng.randint(1, 14), hours=rng.randint(0, 6)
        )
        is_open = closed_at > now or rng.random() < OPEN_TICKET_CHANCE
        if is_open and device.status != "retired":
            closed_at = None
        elif closed_at > now:
            closed_at = now
        drafts.append((device, category, opened_at, closed_at))

    drafts.sort(key=lambda draft: draft[2])  # ids follow opening time
    tickets = []
    for ticket_id, (device, category, opened_at, closed_at) in enumerate(drafts, 1):
        tickets.append(
            Ticket(
                id=ticket_id,
                device_id=device.id,
                category=category,
                description=rng.choice(DESCRIPTIONS[category]),
                opened_at=opened_at,
                closed_at=closed_at,
            )
        )
        if closed_at is None:
            device.status = "in_repair"
    return tickets


def to_csv_value(value: object) -> object:
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def write_csv(path: Path, rows: list[Device] | list[Ticket]) -> None:
    records = [{k: to_csv_value(v) for k, v in asdict(row).items()} for row in rows]
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.DictWriter(file, fieldnames=list(records[0]))
        writer.writeheader()
        writer.writerows(records)


def main() -> None:
    rng = random.Random(RANDOM_SEED)
    devices = make_devices(rng)
    tickets = make_tickets(rng, devices)

    write_csv(OUTPUT_DIR / "devices.csv", devices)
    write_csv(OUTPUT_DIR / "tickets.csv", tickets)

    open_count = sum(t.closed_at is None for t in tickets)
    print(
        f"Wrote {len(devices)} devices and {len(tickets)} tickets "
        f"({open_count} open) to {OUTPUT_DIR}"
    )


if __name__ == "__main__":
    main()
