import asyncio
import logging
import os
import re
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
from dateutil.rrule import rrulestr
from ics import Calendar, Event

logger = logging.getLogger(__name__)

DATE_FORMAT = "%d. %m. %Y"
DEFAULT_TIMEZONE = "Europe/Prague"
# How far ahead a repeating event is expanded; one-off events are never cut off.
RECURRENCE_DAYS_AHEAD = 93
UNTIL_PATTERN = re.compile(r"UNTIL=(\d{8})(?:T(\d{6}))?(Z)?", re.IGNORECASE)


class CalendarData:
    def __init__(self, update_interval: int | None = None) -> None:
        self.data: dict[str, list[dict[str, Any]]] = {}
        self.update_interval = update_interval or int(os.environ.get("UPDATE_INTERVAL", "60"))
        self.url = os.environ.get("ICS_URL")
        # Domain whose organizer addresses get shortened to "First L.".
        self.organizer_domain = os.environ.get("ORGANIZER_DOMAIN", "")
        self.request_timeout = int(os.environ.get("FETCH_TIMEOUT", "30"))
        self.started_at = datetime.now(UTC)
        self.last_success: datetime | None = None
        self.timezone = os.environ.get("TIMEZONE", DEFAULT_TIMEZONE)
        self.local_tz = self.load_timezone(self.timezone)

    @staticmethod
    def load_timezone(name: str) -> ZoneInfo:
        """Resolve a tz name, falling back rather than crashing at import time."""
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("Unknown TIMEZONE %r, falling back to %s", name, DEFAULT_TIMEZONE)
            return ZoneInfo(DEFAULT_TIMEZONE)

    async def update_data(self) -> None:
        while True:
            try:
                self.data = await self.fetch_calendar_data()
                self.last_success = datetime.now(UTC)
                logger.info("Calendar refreshed: %d day(s) of events", len(self.data))
            except Exception:
                # Keep serving the last good data rather than blanking the board.
                logger.exception("Failed to refresh calendar data from %s", self.url)
            await asyncio.sleep(self.update_interval)

    async def fetch_calendar_data(self) -> dict[str, list[dict[str, Any]]]:
        if not self.url:
            raise RuntimeError("ICS_URL is not set")

        timeout = aiohttp.ClientTimeout(total=self.request_timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(self.url) as response:
                response.raise_for_status()
                text = await response.text()

        # Parsing is CPU-bound; do it after the connection is released.
        return self.build_events(text, datetime.now(UTC))

    def build_events(self, ics_text: str, now: datetime) -> dict[str, list[dict[str, Any]]]:
        cutoff = now - timedelta(days=1)
        horizon = now + timedelta(days=RECURRENCE_DAYS_AHEAD)
        output: dict[str, list[dict[str, Any]]] = {}

        calendar = Calendar(ics_text)
        replaced = self.replaced_occurrences(calendar)

        for event in calendar.timeline:
            begin = event.begin.datetime
            duration = event.end.datetime - begin
            try:
                starts = self.occurrence_starts(
                    event, cutoff - duration, horizon, replaced.get(event.uid, set())
                )
            except Exception:
                # One odd event must not stop the whole board from refreshing.
                logger.exception("Could not expand recurrence of event %r", event.name)
                starts = [begin]

            for start in starts:
                end = start + duration
                # Filter on the end so multi-day events still in progress survive.
                if end <= cutoff:
                    continue
                day_key, entry = self.process_event(event, start, end)
                output.setdefault(day_key, []).append(entry)

        # A series that began long ago is expanded before later one-off events,
        # so put the days, and the events within each day, back in order.
        for entries in output.values():
            entries.sort(key=lambda entry: (entry["begin_epoch"], entry["end_epoch"]))
        return dict(sorted(output.items(), key=lambda day: datetime.strptime(day[0], DATE_FORMAT)))

    def occurrence_starts(
        self, event: Event, after: datetime, before: datetime, replaced: set[datetime]
    ) -> list[datetime]:
        """Start of the event itself, or of each of its repeats between the two bounds."""
        begin = event.begin.datetime
        rules = self.extra_lines(event, "RRULE")
        if not rules:
            return [begin]

        rule = rrulestr(self.until_as_utc(rules[0].value, begin.tzinfo), dtstart=begin)
        starts = rule.between(after, before, inc=True)
        skipped = replaced | self.extra_datetimes(event, "EXDATE", begin.tzinfo)

        if event.all_day:
            # All-day dates carry no zone, so only the calendar day can be compared.
            skipped_days = {moment.date() for moment in skipped}
            return [start for start in starts if start.date() not in skipped_days]
        return [start for start in starts if start not in skipped]

    def replaced_occurrences(self, calendar: Calendar) -> dict[str, set[datetime]]:
        """Original starts of the repeats that a separate VEVENT moves or edits, by UID."""
        replaced: dict[str, set[datetime]] = {}
        for event in calendar.timeline:
            try:
                moments = self.extra_datetimes(event, "RECURRENCE-ID", event.begin.datetime.tzinfo)
            except ValueError:
                logger.warning("Ignoring unreadable RECURRENCE-ID of event %r", event.name)
                continue
            if moments:
                replaced.setdefault(event.uid, set()).update(moments)
        return replaced

    @staticmethod
    def extra_lines(event: Event, name: str) -> list[Any]:
        """Properties that ics keeps verbatim instead of interpreting, such as RRULE."""
        return [line for line in event.extra if getattr(line, "name", "").upper() == name]

    def extra_datetimes(
        self, event: Event, name: str, default_zone: tzinfo | None
    ) -> set[datetime]:
        """Every date-time listed in a property such as EXDATE or RECURRENCE-ID."""
        moments: set[datetime] = set()
        for line in self.extra_lines(event, name):
            zone = self.named_zone(line.params.get("TZID"), default_zone)
            for value in line.value.split(","):
                moments.add(self.parse_ical_datetime(value.strip(), zone))
        return moments

    @staticmethod
    def named_zone(tzid: list[str] | None, default_zone: tzinfo | None) -> tzinfo | None:
        # Feeds may name zones the tz database does not know (Outlook does). Such a
        # property almost always shares the zone of the event's own start.
        try:
            return ZoneInfo(tzid[0]) if tzid else default_zone
        except (ZoneInfoNotFoundError, ValueError):
            return default_zone

    @staticmethod
    def parse_ical_datetime(value: str, zone: tzinfo | None) -> datetime:
        """Read an iCalendar DATE or DATE-TIME; only a trailing Z carries its own zone."""
        if value.endswith("Z"):
            return datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
        pattern = "%Y%m%dT%H%M%S" if "T" in value else "%Y%m%d"
        return datetime.strptime(value, pattern).replace(tzinfo=zone)

    @staticmethod
    def until_as_utc(rule_text: str, zone: tzinfo | None) -> str:
        """Rewrite UNTIL in UTC, the only form dateutil accepts next to an aware start.

        Feeds also send a bare date (all-day series) or a local time.
        """

        def as_utc(match: re.Match[str]) -> str:
            day, clock, utc = match.groups()
            if utc:
                return match.group(0)
            # A bare date includes the whole of that day.
            until = datetime.strptime(day + (clock or "235959"), "%Y%m%d%H%M%S")
            return f"UNTIL={until.replace(tzinfo=zone).astimezone(UTC):%Y%m%dT%H%M%SZ}"

        return UNTIL_PATTERN.sub(as_utc, rule_text)

    def process_event(
        self, event: Event, start: datetime, finish: datetime
    ) -> tuple[str, dict[str, Any]]:
        """Build the board entry for one occurrence of the event."""
        all_day = bool(getattr(event, "all_day", False))
        begin = start.astimezone(self.local_tz)
        end = finish.astimezone(self.local_tz)

        # All-day events carry no meaningful time, and converting them across
        # zones can push them onto the wrong calendar day.
        key_date: date = start.date() if all_day else begin.date()
        day_key = key_date.strftime(DATE_FORMAT)

        hue = key_date.day * 10 if key_date.day % 2 == 0 else 360 - key_date.day * 10
        organizer = self.extract_organizer(event.organizer, event.description)

        entry: dict[str, Any] = {
            "begin": "" if all_day else begin.strftime("%H:%M"),
            "end": "" if all_day else end.strftime("%H:%M"),
            "all_day": all_day,
            "name": event.name or "",
            "description": event.description or "",
            "location": event.location or "",
            "hue": hue,
            "organizer": organizer,
            "begin_epoch": int(begin.timestamp() * 1000),
            "end_epoch": int(end.timestamp() * 1000),
        }

        all_strings = " ".join(
            str(entry[k]) for k in ("name", "location", "organizer", "begin", "end", "description")
        )
        entry["all_strings"] = all_strings
        entry["all_strings_date"] = f"{all_strings} {day_key}"

        return day_key, entry

    def extract_organizer(self, organizer: str | None, description: str | None) -> str:
        names = self.get_names(description or "")
        if names:
            return ", ".join(names)

        if not organizer:
            return "Unknown Organizer"

        address = str(organizer).split(":")[-1]
        if self.organizer_domain and self.organizer_domain in address:
            name = " ".join(address.split("@")[0].split("."))
            return self.name_mod(name)

        return address

    @staticmethod
    def get_names(description: str) -> list[str]:
        if not description:
            return []
        matches = re.findall(r"(?<!\w)@(\w+)", description, re.MULTILINE)
        return [match.capitalize() for match in matches]

    @staticmethod
    def name_mod(name_in: str) -> str:
        parts = [p for p in name_in.split(" ") if p]
        if not parts:
            return ""
        first_name = parts[0].capitalize()
        last_initials = [f"{p[0].upper()}." for p in parts[1:]]
        return " ".join([first_name] + last_initials)

    def get_recent_events(self) -> dict[str, list[dict[str, Any]]]:
        return self.data
