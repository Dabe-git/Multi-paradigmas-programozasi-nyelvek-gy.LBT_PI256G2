"""Device replacement rule, written in a functional style.

Every function in this module is pure: no I/O, no database, no clock.
The reference date ``as_of`` is always passed in, so the same input
always gives the same output. This makes the rule easy to test and lets
the maintenance controller compare results before and after a restore.

Retired devices are not assessed; the caller (``DeviceService``) skips them.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from enum import StrEnum

DAYS_PER_YEAR = 365.25


class Verdict(StrEnum):
    """Result of the replacement rule."""

    OK = "OK"
    MONITOR = "MONITOR"
    REPLACE = "REPLACE"


@dataclass(frozen=True)
class RuleConfig:
    """Fixed thresholds of the replacement rule."""

    old_age_years: float = 5.0  # +2 points
    aging_age_years: float = 4.0  # +1 point
    window_days: int = 365
    many_tickets: int = 3  # +2 points
    some_tickets: int = 2  # +1 point
    hardware_tickets: int = 2  # +1 point
    hardware_categories: frozenset[str] = frozenset({"battery", "display", "motherboard"})
    monitor_min_score: int = 2
    replace_min_score: int = 4


DEFAULT_CONFIG = RuleConfig()


@dataclass(frozen=True)
class DeviceFacts:
    """The device data the rule needs."""

    purchase_date: date
    warranty_end: date


@dataclass(frozen=True)
class TicketFacts:
    """The ticket data the rule needs. ``opened_at`` is a UTC datetime."""

    category: str
    opened_at: datetime


@dataclass(frozen=True)
class Assessment:
    """Score, verdict and the human-readable reasons behind the score."""

    score: int
    verdict: Verdict
    reasons: tuple[str, ...]


def to_utc_date(moment: datetime | date) -> date:
    """Return the UTC calendar date of a datetime (naive values count as UTC)."""
    if isinstance(moment, datetime):
        if moment.tzinfo is not None:
            moment = moment.astimezone(UTC)
        return moment.date()
    return moment


def age_in_years(purchase_date: date, as_of: date) -> float:
    """Age in years: whole days between the two dates divided by 365.25."""
    return (as_of - purchase_date).days / DAYS_PER_YEAR


def tickets_in_window(
    tickets: Iterable[TicketFacts], as_of: date, window_days: int
) -> tuple[TicketFacts, ...]:
    """Tickets opened in the last ``window_days`` days.

    A ticket counts if its UTC date is after ``as_of - window_days``,
    so a ticket opened exactly ``window_days`` days ago does not count.
    """
    window_start = as_of - timedelta(days=window_days)
    return tuple(t for t in tickets if to_utc_date(t.opened_at) > window_start)


def validate_inputs(device: DeviceFacts, tickets: Iterable[TicketFacts], as_of: date) -> None:
    """Raise ``ValueError`` if the input cannot be assessed."""
    if device.purchase_date > as_of:
        raise ValueError(f"purchase_date {device.purchase_date} is after as_of {as_of}")
    if device.warranty_end < device.purchase_date:
        raise ValueError(
            f"warranty_end {device.warranty_end} is before purchase_date {device.purchase_date}"
        )
    for ticket in tickets:
        opened = to_utc_date(ticket.opened_at)
        if opened < device.purchase_date:
            raise ValueError(f"ticket opened {opened} before purchase_date {device.purchase_date}")
        if opened > as_of:
            raise ValueError(f"ticket opened {opened} after as_of {as_of}")


def _floor_one_decimal(value: float) -> str:
    """Format with one decimal, rounding down (4.99 -> '4.9', not '5.0')."""
    return f"{math.floor(value * 10) / 10:.1f}"


def score_points(
    age: float,
    warranty_expired: bool,
    recent_count: int,
    hardware_count: int,
    config: RuleConfig,
) -> tuple[tuple[int, str], ...]:
    """Return the (points, reason) pairs for every condition that applies."""
    points: list[tuple[int, str]] = []
    age_text = _floor_one_decimal(age)

    if age >= config.old_age_years:
        points.append((2, f"age {age_text} y ≥ {config.old_age_years:g}"))
    elif age >= config.aging_age_years:
        points.append((1, f"age {age_text} y ≥ {config.aging_age_years:g}"))

    if warranty_expired:
        points.append((1, "warranty expired"))

    window = config.window_days
    if recent_count >= config.many_tickets:
        points.append((2, f"{recent_count} tickets in last {window} days ≥ {config.many_tickets}"))
    elif recent_count == config.some_tickets:
        points.append((1, f"{recent_count} tickets in last {window} days"))

    if hardware_count >= config.hardware_tickets:
        points.append(
            (
                1,
                f"{hardware_count} hardware tickets in last {window} days "
                f"≥ {config.hardware_tickets}",
            )
        )

    return tuple(points)


def verdict_for_score(score: int, config: RuleConfig) -> Verdict:
    """Map a score to a verdict using the config thresholds."""
    if score >= config.replace_min_score:
        return Verdict.REPLACE
    if score >= config.monitor_min_score:
        return Verdict.MONITOR
    return Verdict.OK


def assess_device(
    device: DeviceFacts,
    tickets: Iterable[TicketFacts],
    as_of: date,
    config: RuleConfig = DEFAULT_CONFIG,
) -> Assessment:
    """Score one device and return OK, MONITOR or REPLACE with reasons.

    Raises ``ValueError`` for impossible input (see ``validate_inputs``).
    """
    tickets = tuple(tickets)
    validate_inputs(device, tickets, as_of)

    recent = tickets_in_window(tickets, as_of, config.window_days)
    hardware = tuple(t for t in recent if t.category in config.hardware_categories)

    points = score_points(
        age=age_in_years(device.purchase_date, as_of),
        warranty_expired=device.warranty_end < as_of,
        recent_count=len(recent),
        hardware_count=len(hardware),
        config=config,
    )
    score = sum(p for p, _ in points)
    return Assessment(
        score=score,
        verdict=verdict_for_score(score, config),
        reasons=tuple(reason for _, reason in points),
    )
