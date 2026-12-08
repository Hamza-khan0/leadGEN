from collections.abc import Iterator
from datetime import date, datetime, time, timedelta, timezone, tzinfo


def iter_slots(
    start: date,
    end: date,
    weekdays: list[int],
    run_times: list[str],
    zone: tzinfo,
    after: datetime,
) -> Iterator[datetime]:
    """Yield future UTC slots once per configured local time."""
    day = max(start, after.astimezone(zone).date())
    times = [time.fromisoformat(clock) for clock in run_times]
    while day <= end:
        if day.isoweekday() in weekdays:
            for clock in times:
                local = datetime.combine(day, clock)
                utc = local.replace(tzinfo=zone, fold=0).astimezone(timezone.utc)
                if utc > after and utc.astimezone(zone).replace(tzinfo=None) == local:
                    yield utc
        if day == end:
            break
        day += timedelta(days=1)
