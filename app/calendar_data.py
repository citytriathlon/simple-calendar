import asyncio
import logging
import os
import re
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import aiohttp
from dateutil.rrule import rrulestr
from ics import Calendar, Event

logger = logging.getLogger(__name__)

DATE_FORMAT = "%d. %m. %Y"
DEFAULT_TIMEZONE = "Europe/Prague"
RECURRENCE_DAYS_AHEAD = 365


class CalendarData:
    def __init__(self, update_interval: int | None = None) -> None:
        self.data: dict[str, list[dict[str, Any]]] = {}
        self.update_interval = update_interval or int(os.environ.get("UPDATE_INTERVAL", "60"))
        self.url = os.environ.get("ICS_URL")
        self.organizer_domain = os.environ.get("ORGANIZER_DOMAIN", "")
        self.request_timeout = int(os.environ.get("FETCH_TIMEOUT", "30"))
        self.started_at = datetime.now(UTC)
        self.last_success: datetime | None = None
        self.timezone = os.environ.get("TIMEZONE", DEFAULT_TIMEZONE)
        self.local_tz = self.load_timezone(self.timezone)

    @staticmethod
    def load_timezone(name: str) -> ZoneInfo:
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning(
                "Unknown TIMEZONE %r, falling back to %s",
                name,
                DEFAULT_TIMEZONE,
            )
            return ZoneInfo(DEFAULT_TIMEZONE)

    async def update_data(self) -> None:
        while True:
            try:
                self.data = await self.fetch_calendar_data()
                self.last_success = datetime.now(UTC)
                logger.info("Calendar refreshed: %d day(s) of events", len(self.data))
            except Exception:
                logger.exception(
                    "Failed to refresh calendar data from %s",
                    self.url,
                )
            await asyncio.sleep(self.update_interval)

    async def fetch_calendar_data(self) -> dict[str, list[dict[str, Any]]]:
        if not self.url:
            raise RuntimeError("ICS_URL is not set")

        timeout = aiohttp.ClientTimeout(total=self.request_timeout)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(self.url) as response:
                response.raise_for_status()
                text = await response.text()

        return self.build_events(text, datetime.now(UTC))

    @staticmethod
    def get_rrule(event: Event) -> str | None:
        """Read the RRULE stored in the event's extra ContentLines."""
        for item in event.extra:
            if getattr(item, "name", "").upper() == "RRULE":
                return str(item.value).strip()
        return None

    def build_events(
        self,
        ics_text: str,
        now: datetime,
    ) -> dict[str, list[dict[str, Any]]]:
        cutoff = now - timedelta(days=1)
        recurrence_limit = now + timedelta(days=RECURRENCE_DAYS_AHEAD)
        output: dict[str, list[dict[str, Any]]] = {}

        calendar = Calendar(ics_text)

        for event in calendar.timeline:
            original_start = event.begin.datetime
            original_end = event.end.datetime
            duration = original_end - original_start

            rule_text = self.get_rrule(event)

            if not rule_text:
                # Einzeltermine bleiben wie bisher zeitlich unbegrenzt erhalten,
                # sofern sie nicht bereits vollständig vergangen sind.
                if original_end <= cutoff:
                    continue

                self.add_event(
                    output,
                    event,
                    original_start,
                    original_end,
                )
                continue

            # Wiederholungen nur im gewünschten Zeitfenster erzeugen.
            # Der Rückblick um die Ereignisdauer berücksichtigt auch laufende
            # mehrtägige Wiederholungen.
            lower_bound = cutoff - duration

            try:
                rule = rrulestr(rule_text, dtstart=original_start)
                occurrences = rule.between(
                    lower_bound,
                    recurrence_limit,
                    inc=True,
                )
            except Exception:
                logger.exception(
                    "Could not expand RRULE %r for event %r",
                    rule_text,
                    event.name,
                )
                # Bei fehlerhafter RRULE wenigstens den Originaltermin behalten.
                if original_end > cutoff:
                    self.add_event(
                        output,
                        event,
                        original_start,
                        original_end,
                    )
                continue

            for occurrence_start in occurrences:
                occurrence_end = occurrence_start + duration

                if occurrence_end <= cutoff:
                    continue

                self.add_event(
                    output,
                    event,
                    occurrence_start,
                    occurrence_end,
                )

        # Alle Termine eines Tages gemeinsam chronologisch sortieren.
        for entries in output.values():
            entries.sort(
                key=lambda entry: (
                    entry["begin_epoch"],
                    entry["end_epoch"],
                )
            )

        return dict(sorted(
            output.items(),
            key=lambda item: datetime.strptime(item[0], DATE_FORMAT).date()
        ))

    def add_event(
        self,
        output: dict[str, list[dict[str, Any]]],
        event: Event,
        begin: datetime,
        end: datetime,
    ) -> None:
        day_key, entry = self.process_event(event, begin, end)
        output.setdefault(day_key, []).append(entry)

    def process_event(
        self,
        event: Event,
        begin_datetime: datetime | None = None,
        end_datetime: datetime | None = None,
    ) -> tuple[str, dict[str, Any]]:
        all_day = bool(getattr(event, "all_day", False))

        if begin_datetime is None:
            begin_datetime = event.begin.datetime
        if end_datetime is None:
            end_datetime = event.end.datetime

        begin = begin_datetime.astimezone(self.local_tz)
        end = end_datetime.astimezone(self.local_tz)

        # Bei Ganztagsterminen das Datum des ursprünglichen Kalendertages
        # verwenden, statt es durch eine Zeitzonenumrechnung zu verschieben.
        key_date: date = (
            begin_datetime.date() if all_day else begin.date()
        )
        day_key = key_date.strftime(DATE_FORMAT)

        hue = (
            key_date.day * 10
            if key_date.day % 2 == 0
            else 360 - key_date.day * 10
        )
        organizer = self.extract_organizer(
            event.organizer,
            event.description,
        )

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
            str(entry[k])
            for k in (
                "name",
                "location",
                "organizer",
                "begin",
                "end",
                "description",
            )
        )
        entry["all_strings"] = all_strings
        entry["all_strings_date"] = f"{all_strings} {day_key}"

        return day_key, entry

    def extract_organizer(
        self,
        organizer: str | None,
        description: str | None,
    ) -> str:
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
