"""工作日历单测：周末跳过、节假日跳过、调休上班日计入、钟点与周次保持。"""

from __future__ import annotations

from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.calendar import BusinessCalendar, calendar_for_session
from app.models import CalendarException
from app.polling import poll_company_tasks
from app.seed import DEMO_ORG_ID, DEMO_SITE_ID

TZ = ZoneInfo("Asia/Shanghai")
PLAIN = BusinessCalendar(tz=TZ)


def _dt(*args) -> datetime:
    return datetime(*args, tzinfo=TZ)


def test_friday_1600_plus_three_business_days_is_next_wednesday_1600():
    due = PLAIN.add_business_days(_dt(2026, 12, 4, 16, 0), 3)
    assert due == _dt(2026, 12, 9, 16, 0)
    assert due.weekday() == 2
    assert due.hour == 16 and due.minute == 0


def test_monday_0930_plus_three_lands_on_thursday_0930():
    due = PLAIN.add_business_days(_dt(2026, 11, 30, 9, 30), 3)
    assert due == _dt(2026, 12, 3, 9, 30)


def test_wednesday_2300_plus_three_crosses_weekend_to_monday():
    due = PLAIN.add_business_days(_dt(2026, 12, 2, 23, 0), 3)
    assert due == _dt(2026, 12, 7, 23, 0)


def test_friday_1800_plus_one_is_monday_1800():
    due = PLAIN.add_business_days(_dt(2026, 12, 4, 18, 0), 1)
    assert due == _dt(2026, 12, 7, 18, 0)


def test_holiday_is_skipped():
    calendar = BusinessCalendar(tz=TZ, holidays=frozenset({date(2026, 12, 7)}))
    due = calendar.add_business_days(_dt(2026, 12, 4, 16, 0), 3)
    assert due == _dt(2026, 12, 10, 16, 0)


def test_makeup_saturday_counts_as_workday():
    calendar = BusinessCalendar(tz=TZ, makeup_workdays=frozenset({date(2026, 12, 5)}))
    due = calendar.add_business_days(_dt(2026, 12, 4, 16, 0), 3)
    assert due == _dt(2026, 12, 8, 16, 0)


def test_start_on_saturday_counts_from_next_workday():
    due = PLAIN.add_business_days(_dt(2026, 12, 5, 10, 0), 3)
    assert due == _dt(2026, 12, 9, 10, 0)


def test_time_of_day_including_seconds_is_preserved():
    due = PLAIN.add_business_days(_dt(2026, 12, 4, 16, 0, 30, 500000), 3)
    assert due == _dt(2026, 12, 9, 16, 0, 30, 500000)


def test_utc_input_keeps_same_instant_and_local_clock():
    trigger_utc = datetime(2026, 12, 4, 8, 0, tzinfo=timezone.utc)
    due = PLAIN.add_business_days(trigger_utc, 3)
    assert due.astimezone(timezone.utc) == datetime(2026, 12, 9, 8, 0, tzinfo=timezone.utc)
    assert due.astimezone(TZ) == _dt(2026, 12, 9, 16, 0)


def test_business_days_between_counts_only_workdays():
    assert PLAIN.business_days_between(_dt(2026, 12, 4, 16, 0), _dt(2026, 12, 9, 16, 0)) == 3
    assert PLAIN.business_days_between(_dt(2026, 12, 4, 16, 0), _dt(2026, 12, 8, 16, 0)) == 2
    assert PLAIN.business_days_between(_dt(2026, 12, 4, 16, 0), _dt(2026, 12, 4, 16, 0)) == 0
    with pytest.raises(ValueError):
        PLAIN.business_days_between(_dt(2026, 12, 9, 16, 0), _dt(2026, 12, 4, 16, 0))


def test_zero_days_returns_same_instant():
    trigger = _dt(2026, 12, 4, 16, 0)
    assert PLAIN.add_business_days(trigger, 0) == trigger


def test_negative_days_rejected():
    with pytest.raises(ValueError):
        PLAIN.add_business_days(_dt(2026, 12, 4, 16, 0), -1)


def test_calendar_exceptions_loaded_from_table(ctx):
    with ctx.db() as session:
        session.add(
            CalendarException(
                org_id=DEMO_ORG_ID,
                site_id=DEMO_SITE_ID,
                created_by="qa.e2e",
                day=date(2026, 12, 5),
                kind="workday",
                note="虚构调休",
            )
        )
        session.commit()
        calendar = calendar_for_session(session, DEMO_ORG_ID, TZ)
    assert calendar.is_workday(date(2026, 12, 5)) is True
    # Sat 调休上班(1)、Sun 跳过、Mon(2)、Tue(3) → 周二 16:00
    assert calendar.add_business_days(_dt(2026, 12, 4, 16, 0), 3) == _dt(2026, 12, 8, 16, 0)


def test_unknown_exception_kind_is_rejected(ctx):
    with ctx.db() as session:
        session.add(
            CalendarException(
                org_id=DEMO_ORG_ID,
                site_id=DEMO_SITE_ID,
                created_by="qa.e2e",
                day=date(2026, 12, 7),
                kind="fog",
                note="非法类型",
            )
        )
        session.commit()
        with pytest.raises(ValueError):
            calendar_for_session(session, DEMO_ORG_ID, TZ)


async def test_holiday_exception_shifts_dispatch_deadline(ctx, client):
    with ctx.db() as session:
        session.add(
            CalendarException(
                org_id=DEMO_ORG_ID,
                site_id=DEMO_SITE_ID,
                created_by="qa.e2e",
                day=date(2026, 12, 7),
                kind="holiday",
                note="虚构节假日",
            )
        )
        session.commit()

    await client.post("/api/events", json=ctx.event())
    outcome = await poll_company_tasks(client, ctx.company_id)
    instance = outcome.body["instances"][0]
    assert instance["due_at"] == "2026-12-10T16:00:00+08:00"
    assert {task["due_at"] for task in outcome.body["tasks"]} == {"2026-12-10T16:00:00+08:00"}
