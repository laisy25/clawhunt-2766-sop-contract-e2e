"""工作日历：按「自然日推进 + 只数工作日」，保留触发时刻的本地钟点。

规则：
- 工作日 = 周一至周五，且不在 holiday 例外里；
- 调休上班日（workday 例外）即使落在周末也算工作日；
- 截止时刻的时分秒与触发时刻完全一致（如周五 16:00 + 3 个工作日 = 下周三 16:00）；
- 全部计算在客户时区（缺省 Asia/Shanghai）内进行，对外存储用 UTC。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

MAX_LOOKAHEAD_DAYS = 3660


@dataclass(frozen=True)
class BusinessCalendar:
    tz: ZoneInfo
    workdays: frozenset[int] = frozenset({0, 1, 2, 3, 4})
    holidays: frozenset[date] = frozenset()
    makeup_workdays: frozenset[date] = frozenset()

    def is_workday(self, day: date) -> bool:
        if day in self.makeup_workdays:
            return True
        if day in self.holidays:
            return False
        return day.weekday() in self.workdays

    def add_business_days(self, moment: datetime, days: int) -> datetime:
        """在本地时区把 moment 往后推 days 个工作日，钟点不变。"""

        if days < 0:
            raise ValueError("business days must be >= 0")
        local = self.to_local(moment)
        cursor = local
        remaining = days
        looked = 0
        while remaining > 0:
            cursor = cursor + timedelta(days=1)
            looked += 1
            if looked > MAX_LOOKAHEAD_DAYS:
                raise ValueError("business day calculation exceeded lookahead window")
            if self.is_workday(cursor.date()):
                remaining -= 1
        return cursor

    def business_days_between(self, start: datetime, end: datetime) -> int:
        """(start, end] 区间内的工作日数量；用于核对截止时间。"""

        start_local = self.to_local(start)
        end_local = self.to_local(end)
        if end_local < start_local:
            raise ValueError("end must not be before start")
        cursor = start_local.date()
        end_day = end_local.date()
        count = 0
        while cursor < end_day:
            cursor += timedelta(days=1)
            if self.is_workday(cursor):
                count += 1
        return count

    def to_local(self, moment: datetime) -> datetime:
        if moment.tzinfo is None:
            return moment.replace(tzinfo=self.tz)
        return moment.astimezone(self.tz)


def calendar_for_session(session, org_id, tz: ZoneInfo) -> BusinessCalendar:
    """从 calendar_exception 表读取该 org 的节假日/调休例外。"""

    from sqlalchemy import select

    from app.models import CalendarException

    rows = session.execute(
        select(CalendarException).where(
            CalendarException.org_id == org_id,
            CalendarException.deleted_at.is_(None),
        )
    ).scalars()
    holidays: set[date] = set()
    makeup: set[date] = set()
    for row in rows:
        if row.kind == "holiday":
            holidays.add(row.day)
        elif row.kind == "workday":
            makeup.add(row.day)
        else:
            raise ValueError(f"unknown calendar exception kind: {row.kind}")
    return BusinessCalendar(
        tz=tz,
        holidays=frozenset(holidays),
        makeup_workdays=frozenset(makeup),
    )
