"""Unit tests for the replacement rule (backend/rules.py).

All expected values are written out by hand from the rule table in
PROJECT_PLAN.md, with as_of = 2026-12-01.
"""

from datetime import UTC, date, datetime, timedelta

import pytest

from backend.rules import DeviceFacts, TicketFacts, Verdict, assess_device

AS_OF = date(2026, 12, 1)


def device(purchase: str, warranty_end: str) -> DeviceFacts:
    return DeviceFacts(date.fromisoformat(purchase), date.fromisoformat(warranty_end))


def ticket(category: str, opened: str) -> TicketFacts:
    """Ticket opened at 10:00 UTC on the given day, or at an exact ISO datetime."""
    if "T" in opened:
        return TicketFacts(category, datetime.fromisoformat(opened))
    day = date.fromisoformat(opened)
    return TicketFacts(category, datetime(day.year, day.month, day.day, 10, tzinfo=UTC))


@pytest.mark.parametrize(
    ("dev", "tickets", "expected_score", "expected_verdict"),
    [
        pytest.param(
            device("2025-06-01", "2028-06-01"),
            [],
            0,
            Verdict.OK,
            id="normal-new-laptop",
        ),
        pytest.param(
            # age 6.08 (+2), warranty expired (+1), 3 recent (+2), 2 hardware (+1)
            device("2020-11-01", "2023-11-01"),
            [
                ticket("battery", "2026-02-10"),
                ticket("display", "2026-06-15"),
                ticket("software", "2026-09-20"),
            ],
            6,
            Verdict.REPLACE,
            id="normal-worn-laptop",
        ),
        pytest.param(
            # age 4.5 (+1), warranty expired (+1)
            device("2022-06-01", "2025-06-01"),
            [],
            2,
            Verdict.MONITOR,
            id="normal-monitor",
        ),
        pytest.param(
            # 1461 days / 365.25 = 4.0 exactly (+1)
            device("2022-12-01", "2027-12-01"),
            [],
            1,
            Verdict.OK,
            id="edge-exactly-4-years",
        ),
        pytest.param(
            # 1826 days / 365.25 = 4.9993, so 5 calendar years is still < 5 (+1 only)
            device("2021-12-01", "2027-12-01"),
            [],
            1,
            Verdict.OK,
            id="edge-5-calendar-years-is-under-5",
        ),
        pytest.param(
            # age 5.5 (+2), warranty expired (+1), 2 software tickets (+1), no hardware
            device("2021-06-01", "2024-06-01"),
            [ticket("software", "2026-03-01"), ticket("software", "2026-08-01")],
            4,
            Verdict.REPLACE,
            id="edge-score-exactly-4",
        ),
        pytest.param(
            # warranty_end == as_of is not expired
            device("2025-06-01", "2026-12-01"),
            [],
            0,
            Verdict.OK,
            id="edge-warranty-ends-on-as-of",
        ),
        pytest.param(
            # 2025-12-01 is exactly 365 days ago: not counted, so 2 recent (+1)
            device("2025-06-01", "2028-06-01"),
            [
                ticket("software", "2025-12-01"),
                ticket("software", "2026-03-01"),
                ticket("software", "2026-06-01"),
            ],
            1,
            Verdict.OK,
            id="edge-ticket-365-days-ago-not-counted",
        ),
        pytest.param(
            # 2025-12-02 is 364 days ago: counted, so 3 recent (+2)
            device("2025-06-01", "2028-06-01"),
            [
                ticket("software", "2025-12-02"),
                ticket("software", "2026-03-01"),
                ticket("software", "2026-06-01"),
            ],
            2,
            Verdict.MONITOR,
            id="edge-ticket-364-days-ago-counted",
        ),
        pytest.param(
            # 2026-12-02 00:30 at +02:00 is 2026-12-01 22:30 UTC: valid, counted
            device("2025-06-01", "2028-06-01"),
            [
                ticket("battery", "2026-12-02T00:30:00+02:00"),
                ticket("display", "2026-11-01"),
            ],
            2,
            Verdict.MONITOR,
            id="edge-ticket-on-as-of-in-other-timezone",
        ),
    ],
)
def test_assess_device_cases(dev, tickets, expected_score, expected_verdict):
    result = assess_device(dev, tickets, AS_OF)

    assert result.score == expected_score
    assert result.verdict == expected_verdict
    assert bool(result.reasons) == (expected_score > 0)


@pytest.mark.parametrize(
    ("dev", "tickets"),
    [
        pytest.param(
            device("2024-06-01", "2024-05-31"),
            [],
            id="warranty-before-purchase",
        ),
        pytest.param(
            device("2026-12-02", "2029-12-02"),
            [],
            id="purchase-after-as-of",
        ),
        pytest.param(
            device("2025-06-01", "2028-06-01"),
            [ticket("battery", "2025-05-31")],
            id="ticket-before-purchase",
        ),
        pytest.param(
            device("2025-06-01", "2028-06-01"),
            [TicketFacts("battery", datetime(2026, 12, 1, tzinfo=UTC) + timedelta(days=1))],
            id="ticket-after-as-of",
        ),
    ],
)
def test_assess_device_rejects_invalid(dev, tickets):
    with pytest.raises(ValueError):
        assess_device(dev, tickets, AS_OF)
