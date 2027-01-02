from datetime import UTC, datetime

import pytest

from conftest import make_ics

TIMED_EVENT = """
    BEGIN:VEVENT
    UID:timed@test
    DTSTAMP:20260810T120000Z
    DTSTART:20260811T090000Z
    DTEND:20260811T100000Z
    SUMMARY:Morning briefing
    LOCATION:Tent A
    END:VEVENT
"""

# Started three days ago, still running - the event a "what's on now" board
# most needs, and the one the old start-based filter dropped.
IN_PROGRESS_MULTIDAY = """
    BEGIN:VEVENT
    UID:multiday@test
    DTSTAMP:20260805T120000Z
    DTSTART:20260808T080000Z
    DTEND:20260813T180000Z
    SUMMARY:Race week
    END:VEVENT
"""

FINISHED_EVENT = """
    BEGIN:VEVENT
    UID:finished@test
    DTSTAMP:20260101T120000Z
    DTSTART:20260101T090000Z
    DTEND:20260101T100000Z
    SUMMARY:Last year
    END:VEVENT
"""

ALL_DAY_EVENT = """
    BEGIN:VEVENT
    UID:allday@test
    DTSTAMP:20260810T120000Z
    DTSTART;VALUE=DATE:20260812
    DTEND;VALUE=DATE:20260813
    SUMMARY:Setup day
    END:VEVENT
"""

NOW = datetime(2026, 8, 11, 10, 0, tzinfo=UTC)


def test_name_mod_shortens_to_first_name_and_initials(calendar_data):
    assert calendar_data.name_mod("jan drozd novak") == "Jan D. N."
    assert calendar_data.name_mod("jan") == "Jan"
    assert calendar_data.name_mod("") == ""


def test_get_names_extracts_mentions(calendar_data):
    assert calendar_data.get_names("ping @jan and @petra") == ["Jan", "Petra"]
    assert calendar_data.get_names("mail me at foo@bar.com") == []
    assert calendar_data.get_names("") == []


def test_extract_organizer_shortens_configured_domain(calendar_data):
    organizer = "mailto:jan.novak@citytriathlon.cz"
    assert calendar_data.extract_organizer(organizer, "") == "Jan N."


def test_extract_organizer_passes_through_other_domains(calendar_data):
    assert calendar_data.extract_organizer("mailto:someone@example.com", "") == (
        "someone@example.com"
    )


def test_extract_organizer_falls_back_when_absent(calendar_data):
    assert calendar_data.extract_organizer(None, "") == "Unknown Organizer"


def test_finished_events_are_dropped(calendar_data):
    events = calendar_data.build_events(make_ics(FINISHED_EVENT), NOW)
    assert events == {}


def test_in_progress_multiday_event_is_kept(calendar_data):
    events = calendar_data.build_events(make_ics(IN_PROGRESS_MULTIDAY), NOW)
    names = [e["name"] for day in events.values() for e in day]
    assert names == ["Race week"]


def test_timed_event_is_grouped_and_formatted(calendar_data):
    events = calendar_data.build_events(make_ics(TIMED_EVENT), NOW)
    assert list(events) == ["11. 08. 2026"]

    entry = events["11. 08. 2026"][0]
    # 09:00Z is 11:00 in Europe/Prague (CEST).
    assert entry["begin"] == "11:00"
    assert entry["end"] == "12:00"
    assert entry["all_day"] is False
    assert entry["location"] == "Tent A"
    assert "11. 08. 2026" in entry["all_strings_date"]


def test_all_day_event_has_no_time_range_and_keeps_its_date(calendar_data):
    events = calendar_data.build_events(make_ics(ALL_DAY_EVENT), NOW)
    assert list(events) == ["12. 08. 2026"]

    entry = events["12. 08. 2026"][0]
    assert entry["all_day"] is True
    assert entry["begin"] == ""
    assert entry["end"] == ""


def test_epoch_values_are_millisecond_precision(calendar_data):
    events = calendar_data.build_events(make_ics(TIMED_EVENT), NOW)
    entry = events["11. 08. 2026"][0]
    assert entry["end_epoch"] - entry["begin_epoch"] == 3600 * 1000


def test_unknown_timezone_falls_back_rather_than_raising(monkeypatch):
    monkeypatch.setenv("TIMEZONE", "Not/AZone")
    from calendar_data import CalendarData

    assert str(CalendarData().local_tz) == "Europe/Prague"


RECURRING_EVENT = """
    BEGIN:VEVENT
    UID:recurring@test
    DTSTAMP:20260810T120000Z
    DTSTART:20260811T090000Z
    DTEND:20260811T100000Z
    SUMMARY:Weekly meeting
    RRULE:FREQ=WEEKLY;COUNT=3
    END:VEVENT
"""

RECURRING_WITH_EXDATE = """
    BEGIN:VEVENT
    UID:exdate@test
    DTSTAMP:20260810T120000Z
    DTSTART:20260811T090000Z
    DTEND:20260811T100000Z
    SUMMARY:Weekly meeting
    RRULE:FREQ=WEEKLY;COUNT=3
    EXDATE:20260818T090000Z
    END:VEVENT
"""

MOVED_RECURRING_EVENT = """
    BEGIN:VEVENT
    UID:moved@test
    DTSTAMP:20260810T120000Z
    DTSTART:20260811T090000Z
    DTEND:20260811T100000Z
    SUMMARY:Weekly meeting
    RRULE:FREQ=WEEKLY;COUNT=3
    END:VEVENT
    BEGIN:VEVENT
    UID:moved@test
    DTSTAMP:20260810T120000Z
    RECURRENCE-ID:20260811T090000Z
    DTSTART:20260812T110000Z
    DTEND:20260812T120000Z
    SUMMARY:Weekly meeting
    END:VEVENT
"""


def test_recurring_event_generates_all_occurrences(calendar_data):
    events = calendar_data.build_events(make_ics(RECURRING_EVENT), NOW)

    assert list(events) == [
        "11. 08. 2026",
        "18. 08. 2026",
        "25. 08. 2026",
    ]
    assert all(entry["name"] == "Weekly meeting" for day in events.values() for entry in day)


def test_exdate_skips_excluded_occurrence(calendar_data):
    events = calendar_data.build_events(make_ics(RECURRING_WITH_EXDATE), NOW)

    assert list(events) == [
        "11. 08. 2026",
        "25. 08. 2026",
    ]


def test_recurrence_id_moves_occurrence_without_duplicate(calendar_data):
    events = calendar_data.build_events(make_ics(MOVED_RECURRING_EVENT), NOW)

    assert list(events) == [
        "12. 08. 2026",
        "18. 08. 2026",
        "25. 08. 2026",
    ]

    moved_entry = events["12. 08. 2026"][0]
    assert moved_entry["begin"] == "13:00"
    assert moved_entry["end"] == "14:00"


def vtimezone(tzid: str) -> str:
    """Central European clock rules, under whatever name a feed gives the zone."""
    return f"""
        BEGIN:VTIMEZONE
        TZID:{tzid}
        BEGIN:DAYLIGHT
        TZOFFSETFROM:+0100
        TZOFFSETTO:+0200
        DTSTART:19700329T020000
        RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU
        END:DAYLIGHT
        BEGIN:STANDARD
        TZOFFSETFROM:+0200
        TZOFFSETTO:+0100
        DTSTART:19701025T030000
        RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU
        END:STANDARD
        END:VTIMEZONE
    """


def all_day_series(rrule: str, *extra_lines: str) -> str:
    """An all-day event on Wednesday 12 August 2026 that repeats."""
    return "\n".join(
        [
            "BEGIN:VEVENT",
            "UID:allday-series@test",
            "DTSTAMP:20260810T120000Z",
            "DTSTART;VALUE=DATE:20260812",
            "DTEND;VALUE=DATE:20260813",
            "SUMMARY:Course marking",
            f"RRULE:{rrule}",
            *extra_lines,
            "END:VEVENT",
        ]
    )


def zoned_series(tzid: str, *extra_lines: str) -> str:
    """Three Monday evenings from 19 October 2026, in the feed's own zone."""
    return "\n".join(
        [
            "BEGIN:VEVENT",
            "UID:zoned-series@test",
            "DTSTAMP:20260810T120000Z",
            f"DTSTART;TZID={tzid}:20261019T180000",
            f"DTEND;TZID={tzid}:20261019T190000",
            "SUMMARY:Evening swim",
            "RRULE:FREQ=WEEKLY;COUNT=3",
            *extra_lines,
            "END:VEVENT",
        ]
    )


# The clocks go back on 25 October 2026, between the first and second repeat.
BEFORE_CLOCK_CHANGE = datetime(2026, 10, 18, 10, 0, tzinfo=UTC)

BROKEN_RRULE_EVENT = """
    BEGIN:VEVENT
    UID:broken@test
    DTSTAMP:20260810T120000Z
    DTSTART:20260812T090000Z
    DTEND:20260812T100000Z
    SUMMARY:Odd repeat
    RRULE:FREQ=SOMETIMES
    END:VEVENT
"""

DAILY_OPEN_ENDED = """
    BEGIN:VEVENT
    UID:daily@test
    DTSTAMP:20260701T120000Z
    DTSTART:20260701T090000Z
    DTEND:20260701T100000Z
    SUMMARY:Daily check
    RRULE:FREQ=DAILY
    END:VEVENT
"""

# Tuesdays, starting five weeks before NOW.
LONG_RUNNING_SERIES = """
    BEGIN:VEVENT
    UID:tuesdays@test
    DTSTAMP:20260701T120000Z
    DTSTART:20260707T090000Z
    DTEND:20260707T100000Z
    SUMMARY:Tuesday run
    RRULE:FREQ=WEEKLY
    END:VEVENT
"""

LATER_ONE_OFF = """
    BEGIN:VEVENT
    UID:thursday@test
    DTSTAMP:20260810T120000Z
    DTSTART:20260813T090000Z
    DTEND:20260813T100000Z
    SUMMARY:Thursday briefing
    END:VEVENT
"""


def test_all_day_series_repeats_on_its_own_dates(calendar_data):
    events = calendar_data.build_events(make_ics(all_day_series("FREQ=WEEKLY;COUNT=3")), NOW)

    assert list(events) == ["12. 08. 2026", "19. 08. 2026", "26. 08. 2026"]
    entries = [entry for day in events.values() for entry in day]
    assert all(entry["all_day"] and entry["begin"] == "" for entry in entries)


@pytest.mark.parametrize("until", ["20260819", "20260819T000000Z", "20260819T000000"])
def test_all_day_series_includes_its_last_day(calendar_data, until):
    ics_text = make_ics(all_day_series(f"FREQ=WEEKLY;UNTIL={until}"))
    events = calendar_data.build_events(ics_text, NOW)

    assert list(events) == ["12. 08. 2026", "19. 08. 2026"]


def test_all_day_exdate_skips_that_day(calendar_data):
    ics_text = make_ics(all_day_series("FREQ=WEEKLY;COUNT=3", "EXDATE;VALUE=DATE:20260819"))
    events = calendar_data.build_events(ics_text, NOW)

    assert list(events) == ["12. 08. 2026", "26. 08. 2026"]


def test_zoned_series_keeps_its_local_time_across_the_clock_change(calendar_data):
    ics_text = make_ics(vtimezone("Europe/Prague"), zoned_series("Europe/Prague"))
    events = calendar_data.build_events(ics_text, BEFORE_CLOCK_CHANGE)

    assert list(events) == ["19. 10. 2026", "26. 10. 2026", "02. 11. 2026"]
    assert [day[0]["begin"] for day in events.values()] == ["18:00", "18:00", "18:00"]


def test_exdate_in_a_zone_unknown_to_tzdata_is_still_applied(calendar_data):
    # Outlook names zones its own way and defines them in the feed's VTIMEZONE.
    tzid = "Central Europe Standard Time"
    series = zoned_series(tzid, f"EXDATE;TZID={tzid}:20261026T180000")
    events = calendar_data.build_events(make_ics(vtimezone(tzid), series), BEFORE_CLOCK_CHANGE)

    assert list(events) == ["19. 10. 2026", "02. 11. 2026"]


def test_unreadable_rrule_shows_the_event_once_and_keeps_the_rest(calendar_data):
    events = calendar_data.build_events(make_ics(TIMED_EVENT, BROKEN_RRULE_EVENT), NOW)

    names = [entry["name"] for day in events.values() for entry in day]
    assert names == ["Morning briefing", "Odd repeat"]


def test_open_ended_series_stops_at_the_recurrence_window(calendar_data):
    days = list(calendar_data.build_events(make_ics(DAILY_OPEN_ENDED), NOW))

    assert days[0] == "11. 08. 2026"
    # 93 days after NOW.
    assert days[-1] == "12. 11. 2026"


def test_days_stay_in_date_order_when_a_series_began_before_other_events(calendar_data):
    events = calendar_data.build_events(make_ics(LONG_RUNNING_SERIES, LATER_ONE_OFF), NOW)

    assert list(events)[:3] == ["11. 08. 2026", "13. 08. 2026", "18. 08. 2026"]
