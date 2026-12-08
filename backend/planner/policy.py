import ipaddress
import os
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone, tzinfo
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..campaign_calendar import iter_slots
from ..json_fit.contracts import LeadRequest
from .contracts import CampaignPlan, CampaignSchedule, PlannedSource, PlanProposal

CLOCK = re.compile(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]")
OFFSET = re.compile(r"(?:UTC|GMT)([+-])([0-9]{1,2})(?::?([0-9]{2}))?", re.IGNORECASE)
SCHEME = re.compile(r"^[a-z][a-z0-9+.-]*://|^(?:https?|ftp|file|javascript|data):", re.IGNORECASE)
ALL_DAYS = list(range(1, 8))


class ClarificationNeeded(Exception):
    pass


def resolve_timezone(value: str) -> tuple[str, tzinfo]:
    value = value.strip()
    aliases = {"utc": "UTC", "gmt": "UTC", "pkt": "Asia/Karachi", "pakistan standard time": "Asia/Karachi"}
    value = aliases.get(value.casefold(), value)
    match = OFFSET.fullmatch(value)
    if match:
        sign, hours, minutes = match.groups()
        hour, minute = int(hours), int(minutes or 0)
        if hour < 24 and minute < 60:
            offset = timedelta(hours=hour, minutes=minute) * (1 if sign == "+" else -1)
            return f"UTC{sign}{hour:02d}:{minute:02d}", timezone(offset)
    if value == "UTC" or "/" in value:
        try:
            return value, ZoneInfo(value)
        except (ValueError, ZoneInfoNotFoundError):
            pass
    raise ClarificationNeeded("Which time zone should I use? Please give a time zone such as Asia/Karachi or a UTC offset.")


def minutes_of(value: str) -> int:
    if CLOCK.fullmatch(value) is None:
        raise ClarificationNeeded("What local run time or collection window should I use?")
    hour, minute = map(int, value.split(":"))
    return 60 * hour + minute


@dataclass(frozen=True)
class PlannerPolicy:
    default_timezone: str = "Asia/Karachi"
    window_start: str = "09:00"
    window_end: str = "17:00"
    default_days: int = 7
    max_days: int = 90
    max_runs_per_day: int = 24
    default_leads_per_run: int = 50
    max_leads_per_run: int = 500

    def __post_init__(self) -> None:
        resolve_timezone(self.default_timezone)
        if minutes_of(self.window_start) > minutes_of(self.window_end):
            raise ValueError("Planner default collection window must stay within one local day")
        if not (1 <= self.default_days <= self.max_days):
            raise ValueError("Planner default duration must fit the configured duration limit")
        if not (1 <= self.max_runs_per_day <= 1440):
            raise ValueError("Planner maximum daily runs must be between 1 and 1440")
        if not (1 <= self.default_leads_per_run <= self.max_leads_per_run):
            raise ValueError("Planner default lead cap must fit the configured lead limit")

    @classmethod
    def from_environment(cls) -> "PlannerPolicy":
        return cls(
            default_timezone=os.getenv("LEADGEN_PLANNER_TIMEZONE", cls.default_timezone),
            window_start=os.getenv("LEADGEN_PLANNER_WINDOW_START", cls.window_start),
            window_end=os.getenv("LEADGEN_PLANNER_WINDOW_END", cls.window_end),
            default_days=int(os.getenv("LEADGEN_PLANNER_DEFAULT_DAYS", str(cls.default_days))),
            max_days=int(os.getenv("LEADGEN_PLANNER_MAX_DAYS", str(cls.max_days))),
            max_runs_per_day=int(os.getenv("LEADGEN_PLANNER_MAX_RUNS_PER_DAY", str(cls.max_runs_per_day))),
            default_leads_per_run=int(os.getenv("LEADGEN_PLANNER_DEFAULT_LEADS", str(cls.default_leads_per_run))),
            max_leads_per_run=int(os.getenv("LEADGEN_PLANNER_MAX_LEADS", str(cls.max_leads_per_run))),
        )


def to_source(reference: str, origin: str, reason: str) -> PlannedSource:
    reference = reference.strip()
    if not reference or len(reference) > 2048:
        raise ClarificationNeeded("Which public website, page, or directory should I use?")
    if not SCHEME.match(reference) and not reference.startswith("//"):
        return PlannedSource(reference=reference, kind="name", origin=origin, reason=reason)

    try:
        parts = urlsplit(reference)
        host = parts.hostname
        if (parts.scheme not in {"http", "https"} or not host or parts.username is not None
                or parts.password is not None or parts.port not in {None, 80, 443}
                or any(character.isspace() for character in reference)):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            hostname = host.rstrip(".").casefold()
            if "." not in hostname or hostname.endswith((".local", ".localhost", ".internal", ".test", ".invalid")):
                raise ValueError
        else:
            if not address.is_global or address.is_multicast:
                raise ValueError
    except ValueError:
        raise ClarificationNeeded("Please provide a public HTTP or HTTPS source URL, or the name of a public directory.") from None
    return PlannedSource(reference=reference, kind="url", origin=origin, reason=reason)


def _next_run(
    start: date, end: date, weekdays: list[int], run_times: list[str], tz: tzinfo, now: datetime,
) -> datetime:
    first = next(iter_slots(start, end, weekdays, run_times, tz, now), None)
    if first is None:
        raise ClarificationNeeded("There are no remaining runs under this schedule. What end date or run times should I use?")
    return first


def make_plan(
    request: LeadRequest, proposal: PlanProposal, policy: PlannerPolicy, now: datetime,
    zone_name: str, zone: tzinfo,
) -> CampaignPlan:
    if proposal.question:
        raise ClarificationNeeded(proposal.question)

    assumptions = []
    business_type = request.business_type or (proposal.business_type or "").strip()
    if not business_type:
        raise ClarificationNeeded("What kind of business or lead should I look for?")
    if not request.business_type:
        assumptions.append(f"Inferred business type: {business_type}")

    locations = request.locations or list(dict.fromkeys(item.strip() for item in proposal.locations if item.strip()))
    if not request.locations:
        assumptions.append("Inferred locations: " + ", ".join(locations) if locations else "No geographic filter specified.")

    if request.requested_sources:
        sources = [to_source(item, "user", "Named in the request.") for item in request.requested_sources]
    else:
        sources = []
        for suggestion in proposal.sources:
            try:
                source = to_source(suggestion.reference, "planner", suggestion.reason.strip())
            except ClarificationNeeded:
                continue
            if source.reason and source.reference not in {existing.reference for existing in sources}:
                sources.append(source)
        if not sources:
            raise ClarificationNeeded("Which public source or directory should I use for these leads?")
        assumptions.append("The planner suggested sources based on the requested lead criteria.")

    if request.timezone is None:
        assumptions.append(f"Used the configured time zone {zone_name}.")

    use_notes = bool(request.schedule_notes)
    today = now.astimezone(zone).date()
    start = request.start_date_local or (proposal.start_date_local if use_notes else None)
    end = request.end_date_local or (proposal.end_date_local if use_notes else None)
    if start is None:
        start = today
        assumptions.append(f"Start date defaults to {start.isoformat()} in the campaign time zone.")
    if end is None:
        if (date.max - start).days < policy.default_days:
            raise ClarificationNeeded("What end date should I use within the supported date range?")
        end = start + timedelta(days=policy.default_days - 1)
        assumptions.append(f"Used the default duration of {policy.default_days} local calendar days.")
    if end == date.max or end < start or (end - start).days + 1 > policy.max_days:
        raise ClarificationNeeded(f"What start and end dates should I use within {policy.max_days} local calendar days?")
    if use_notes:
        assumptions.append("Interpreted the supplied relative schedule or timing notes.")

    weekdays = sorted(set(proposal.weekdays)) if use_notes and proposal.weekdays else ALL_DAYS
    if any(day < 1 or day > 7 for day in weekdays):
        raise ClarificationNeeded("On which days of the week should the campaign run?")

    times = request.run_times_local or (proposal.run_times_local if use_notes else [])
    local_times = sorted(set(times), key=minutes_of)
    frequency = request.runs_per_day
    if frequency is None and request.run_times_local:
        frequency = len(request.run_times_local)
    if frequency is None and use_notes:
        frequency = proposal.runs_per_day
    if frequency is None:
        frequency = len(local_times) or 1
        if not local_times:
            assumptions.append("Used one run per day.")
    if not 1 <= frequency <= policy.max_runs_per_day:
        raise ClarificationNeeded(f"How many times per day should it run, up to {policy.max_runs_per_day}?")
    if local_times and len(local_times) != frequency:
        raise ClarificationNeeded("Should I use the daily frequency or the specific times you listed?")

    explicit_window_start = proposal.window_start_local if use_notes else None
    explicit_window_end = proposal.window_end_local if use_notes else None
    if not local_times:
        lower = minutes_of(explicit_window_start or policy.window_start)
        upper = minutes_of(explicit_window_end or policy.window_end)
        if upper - lower + 1 < frequency:
            raise ClarificationNeeded("What wider time window or lower daily frequency should I use?")
        interval_count = max(1, frequency - 1)
        minutes = [lower + (upper - lower) * index // interval_count for index in range(frequency)]
        local_times = [f"{minute // 60:02d}:{minute % 60:02d}" for minute in minutes]
        assumptions.append("Spaced runs across the local collection window.")
    elif (
        explicit_window_start and minutes_of(local_times[0]) < minutes_of(explicit_window_start)
        or explicit_window_end and minutes_of(local_times[-1]) > minutes_of(explicit_window_end)
    ):
        raise ClarificationNeeded("The listed run times fall outside the requested time window. Which should I use?")

    max_leads = request.max_leads_per_run
    if max_leads is None:
        max_leads = policy.default_leads_per_run
        assumptions.append(f"Used the default limit of {max_leads} leads per run.")
    if not 1 <= max_leads <= policy.max_leads_per_run:
        raise ClarificationNeeded(f"What lead limit should I use per run, up to {policy.max_leads_per_run}?")

    try:
        first_run = _next_run(start, end, weekdays, local_times, zone, now)
        end_at = datetime.combine(end + timedelta(days=1), time.min, zone).astimezone(timezone.utc)
    except OverflowError:
        raise ClarificationNeeded("What earlier end date should I use within the supported date range?") from None

    return CampaignPlan(
        business_type=business_type,
        locations=locations,
        sources=sources,
        lead_criteria=request.lead_criteria,
        additional_requirements=request.additional_requirements,
        max_leads_per_run=max_leads,
        assumptions=assumptions,
        schedule=CampaignSchedule(
            timezone=zone_name,
            start_date_local=start,
            end_date_local=end,
            weekdays=weekdays,
            runs_per_day=frequency,
            run_times_local=local_times,
            first_run_at_utc=first_run,
            end_at_utc=end_at,
        ),
    )
