"""Create the tables and load the seed CSVs into the database in DATABASE_URL.

Usage (from the project folder):
    python -m scripts.init_db            # only if the database is empty
    python -m scripts.init_db --reset    # drop all tables, recreate, reload
"""

from __future__ import annotations

import argparse
import csv
import logging
from datetime import date, datetime
from pathlib import Path

from sqlalchemy import Engine, func, select, text
from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.db import Base, make_engine
from backend.logging_setup import setup_logging
from backend.models import Device, DeviceStatus, DeviceType, Ticket, TicketCategory

SEED_DIR = Path(__file__).resolve().parents[1] / "seed"

logger = logging.getLogger("scripts.init_db")


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(newline="", encoding="utf-8") as file:
        return list(csv.DictReader(file))


def device_from_row(row: dict[str, str]) -> Device:
    return Device(
        id=int(row["id"]),
        asset_tag=row["asset_tag"],
        serial=row["serial"],
        type=DeviceType(row["type"]),
        model=row["model"],
        location=row["location"],
        purchase_date=date.fromisoformat(row["purchase_date"]),
        warranty_end=date.fromisoformat(row["warranty_end"]),
        status=DeviceStatus(row["status"]),
    )


def ticket_from_row(row: dict[str, str]) -> Ticket:
    return Ticket(
        id=int(row["id"]),
        device_id=int(row["device_id"]),
        category=TicketCategory(row["category"]),
        description=row["description"],
        opened_at=datetime.fromisoformat(row["opened_at"]),
        closed_at=datetime.fromisoformat(row["closed_at"]) if row["closed_at"] else None,
    )


def reset_sequences(engine: Engine) -> None:
    """After inserting explicit ids, move Postgres id sequences past the max id."""
    if engine.dialect.name != "postgresql":
        return  # SQLite continues from the highest rowid by itself
    with engine.begin() as connection:
        for table in ("devices", "tickets"):
            connection.execute(
                text(
                    f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {table}), 0) + 1, false)"
                )
            )


def load_seed(engine: Engine) -> tuple[int, int]:
    devices = [device_from_row(r) for r in read_csv(SEED_DIR / "devices.csv")]
    tickets = [ticket_from_row(r) for r in read_csv(SEED_DIR / "tickets.csv")]
    with Session(engine) as session, session.begin():
        session.add_all(devices)
        session.flush()  # devices first, so the tickets' foreign keys exist
        session.add_all(tickets)
    reset_sequences(engine)
    return len(devices), len(tickets)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reset", action="store_true", help="drop and recreate all tables")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level, secrets=[settings.admin_token])
    engine = make_engine(settings.database_url)

    if args.reset:
        logger.warning("Dropping all tables (%s)", engine.dialect.name)
        Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)

    with Session(engine) as session:
        existing = session.scalar(select(func.count(Device.id))) or 0
    if existing:
        logger.info("Database already has %d devices; nothing loaded (use --reset)", existing)
        return

    device_count, ticket_count = load_seed(engine)
    logger.info("Loaded %d devices and %d tickets from %s", device_count, ticket_count, SEED_DIR)


if __name__ == "__main__":
    main()
