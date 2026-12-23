"""Odin 4.41.0's tests/test_time_parser.py: the cases his 4.37.0 to 4.41.0 changed or added."""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from src.tools.time_parser import parse_time

# 2026-03-18 is a Wednesday.
NOW = datetime(2026, 3, 18, 12, 0, tzinfo=ZoneInfo("UTC"))


class TestExplicitTimezone:
    @pytest.mark.parametrize("suffix, expected", [
        ("UTC+02:00", "2026-03-19T09:00:00+02:00"),
        ("in UTC-03:30", "2026-03-18T09:00:00-03:30"),
        ("utc-00:30", "2026-03-19T09:00:00-00:30"),
        ("UTC+2", "2026-03-19T09:00:00+02:00"),
        ("UTC+02", "2026-03-19T09:00:00+02:00"),
        ("UTC+0530", "2026-03-19T09:00:00+05:30"),
        ("UTC+5:30", "2026-03-19T09:00:00+05:30"),
        ("UTC +02:00", "2026-03-19T09:00:00+02:00"),
        ("GMT+02:00", "2026-03-19T09:00:00+02:00"),
        ("GMT-3", "2026-03-18T09:00:00-03:00"),
        ("+02:00", "2026-03-19T09:00:00+02:00"),
    ])
    def test_fixed_offset_resolves_tomorrow_in_requested_zone(self, suffix, expected):
        now = datetime(2026, 3, 18, 1, tzinfo=UTC)
        assert parse_time(f"tomorrow at 9am {suffix}", now) == expected

    @pytest.mark.parametrize("suffix", [
        "Pacific Time", "pacific time", "Mars Standard Time", "London time", "Pacific",
        "Australian Eastern Time", "Australian Eastern", "UTC+24:00", "UTC-03:60",
        "UTC+530", "UTC+", "PST time",
    ])
    def test_rejects_unsupported_zone_suffix(self, suffix):
        with pytest.raises(ValueError, match="timezone|Timezone"):
            parse_time(f"tomorrow at 9am {suffix}", NOW)

    @pytest.mark.parametrize("expression", [
        "tomorrow at 9am in Pacific Time UTC+02:00", "tomorrow at 9am Pacific GMT+1",
    ])
    def test_an_unsupported_zone_before_a_supported_one_is_rejected(self, expression):
        with pytest.raises(ValueError, match="Unrecognized timezone 'Pacific"):
            parse_time(expression, NOW)

    def test_a_misspelled_iana_zone_before_an_offset_is_rejected(self):
        with pytest.raises(ValueError, match="Unknown timezone: Europe/Londen"):
            parse_time("tomorrow at 9am in Europe/Londen UTC+2", NOW)

    def test_in_before_an_offset_ignores_case(self):
        now = datetime(2026, 3, 18, 1, tzinfo=UTC)
        assert parse_time("tomorrow at noon In +02:00", now) == "2026-03-19T12:00:00+02:00"

    def test_in_before_a_zone_alias_with_time(self):
        now = datetime(2026, 3, 18, 1, tzinfo=UTC)
        assert parse_time("tomorrow at noon in ET time", now) == "2026-03-18T12:00:00-04:00"

    @pytest.mark.parametrize("expression", [
        "tomorrow at 9am in CEST UTC-5", "tomorrow at 9am in UTC and UTC-5",
        "tomorrow at 9am CEST UTC-5", "tomorrow at 9am in Mars UTC+2",
        "tomorrow in the morning at 9am in Asia/Tokyo and UTC-5",
        "tomorrow in the morning at 9am in Tokyo UTC-5",
        "tomorrow in the morning at 9am Tokyo UTC-5",
        "tomorrow at 9am PT in UTC-5", "tomorrow at 9am CT in UTC-5",
        "tomorrow at 9am MSK in UTC-5", "9am Europe/Berlin tomorrow UTC+2",
        "tomorrow UTC 9am +02:00", "tomorrow at 9am Eastern Time, in UTC-5",
        "tomorrow at 9am +02:00, in UTC-5", "9am Eastern Time tomorrow in UTC-5",
        "9am +02:00 tomorrow in UTC-5", "in the morning at 9am Tokyo in UTC-5",
        "tomorrow at 9am in UTC and ET time", "tomorrow at 9am in ET and UTC time",
        "tomorrow at 9am in Asia/Tokyo and ET time", "tomorrow at 9am+02:00 in UTC-5",
        "tomorrow at 9am - 02:00 in UTC-5", "tomorrow at 9am 東京 in UTC-5",
        "tomorrow at 9am Москва in UTC-5", "Friday in UTC at 9am UTC-5",
        "next Friday in Asia/Tokyo at 9am UTC-5", "Friday +02:00 at 9am in UTC-5",
        "Friday in UTC at 9am ET time", "at 9am\nin UTC and UTC-5",
        "next Friday at 9am\nin Asia/Tokyo and UTC-5",
    ])
    def test_an_unsupported_zone_before_an_offset_is_refused(self, expression):
        # Final review of PR #850: the offset must not hide the zone in front of it.
        with pytest.raises(ValueError, match="timezone|Timezone|Cannot parse"):
            parse_time(expression, NOW)

    @pytest.mark.parametrize("expression,expected", [
        ("in 2 HOURS UTC", "2026-03-18T14:00:00+00:00"),
        ("in 10 MIN UTC", "2026-03-18T12:10:00+00:00"),
        ("in 2 DAYS ET", "2026-03-20T08:00:00-04:00"),
        ("next friday in the afternoon at 3:30 pm UTC+1", "2026-03-20T15:30:00+01:00"),
        ("at 9 in the morning tomorrow UTC+2", "2026-03-19T09:00:00+02:00"),
        ("tomorrow in the morning at 9 a.m. UTC", "2026-03-19T09:00:00+00:00"),
        ("next friday in the afternoon at 3:30 p.m. America/New_York",
         "2026-03-20T15:30:00-04:00"),
        ("tomorrow in the afternoon at noon ET", "2026-03-19T12:00:00-04:00"),
        ("TOMORROW AT 9AM UTC+2", "2026-03-19T09:00:00+02:00"),
        ("NEXT FRI AT 9 AM UTC", "2026-03-20T09:00:00+00:00"),
        ("IN 2 HOURS TIME UTC", "2026-03-18T14:00:00+00:00"),
        ("IN 1 DAY AT THE SAME TIME ET", "2026-03-19T08:00:00-04:00"),
        ("IN 2 HOURS FROM NOW ET", "2026-03-18T10:00:00-04:00"),
        ("9am in the morning, tomorrow UTC", "2026-03-19T09:00:00+00:00"),
        ("9am in the morning, on Friday UTC", "2026-03-20T09:00:00+00:00"),
        ("at 3pm in the afternoon, tomorrow ET", "2026-03-19T15:00:00-04:00"),
        ("IN 2 HOURS TIME UTC+2", "2026-03-18T16:00:00+02:00"),
        ("9am in the morning, tomorrow UTC+2", "2026-03-19T09:00:00+02:00"),
        ("tomorrow at 3 p.m. UTC-5", "2026-03-19T15:00:00-05:00"),
        ("next friday in the afternoon at 3:30 p.m. UTC+2", "2026-03-20T15:30:00+02:00"),
        ("in 1 day at 3 p.m. GMT+5", "2026-03-19T15:00:00+05:00"),
        ("in 1 day at the same time UTC+2", "2026-03-19T14:00:00+02:00"),
        ("in 2 hours from now GMT-3", "2026-03-18T11:00:00-03:00"),
        ("tomorrow at 9am ET time", "2026-03-19T09:00:00-04:00"),
        ("at 9am\non Friday in UTC-5", "2026-03-20T09:00:00-05:00"),
        ("Friday evening at 9pm UTC+2", "2026-03-20T21:00:00+02:00"),
        ("Friday in the morning at 9 UTC+2", "2026-03-20T09:00:00+02:00"),
        ("Friday evening at 9:00 in UTC+2", "2026-03-20T21:00:00+02:00"),
        ("next Friday afternoon at 3:30 in UTC-5", "2026-03-20T15:30:00-05:00"),
        ("next Friday, in the afternoon at 3:30 in ET time", "2026-03-20T15:30:00-04:00"),
    ])
    def test_units_and_day_parts_before_a_zone_are_not_zones(self, expression, expected):
        # Re-review of PR #850: capitalized units and a lone day part are not a zone.
        assert parse_time(expression, NOW) == expected

    def test_a_day_part_contradicting_its_clock_before_an_offset_is_refused(self):
        # Sixth re-review of PR #850: the day part is read with the clock, not dropped.
        with pytest.raises(ValueError, match="contradicts"):
            parse_time("Friday evening at 9am in UTC+2", NOW)

    def test_rejection_names_the_zone_it_did_not_recognize(self):
        with pytest.raises(ValueError, match="'Central European Summer Time'"):
            parse_time("tomorrow at 9am Central European Summer Time", NOW)

    @pytest.mark.parametrize("expression", [
        "tomorrow at 9am EST UTC+02:00", "tomorrow at 9am Europe/Berlin +01:00",
        "tomorrow at 9am in UTC+2 ET time", "tomorrow at 9am UTC+2 ET",
        "tomorrow at 9am EST America/New_York", "tomorrow at 9am PST UTC+02:00",
        "tomorrow at 9am UTC+2 in ET time", "tomorrow at 9am ET in +02:00",
        "tomorrow at 9am ET IN +02:00", "tomorrow at 9am Eastern UTC+2",
        "tomorrow at 9am UTC UTC-5",
    ])
    def test_two_explicit_zones_are_rejected(self, expression):
        with pytest.raises(ValueError, match="Conflicting timezones"):
            parse_time(expression, NOW)

    @pytest.mark.parametrize("expression, expected", [
        ("9am FRI UTC+02:00", "2026-03-20T09:00:00+02:00"),
        ("in 2 days in the morning at 8 UTC+02:00", "2026-03-20T08:00:00+02:00"),
    ])
    def test_day_and_daypart_words_before_an_offset_are_not_zones(self, expression, expected):
        now = datetime(2026, 3, 18, 1, tzinfo=UTC)
        assert parse_time(expression, now) == expected

    @pytest.mark.parametrize("expression, same_as", [
        ("in 2 days at this exact time", "in 2 days"),
        ("in 2 hours time", "in 2 hours"),
        ("in 10 minutes time", "in 10 minutes"),
        ("in 3 days time", "in 3 days"),
        ("in 1 day at the same time", "in 1 day"),
        ("tomorrow at 9am on time", "tomorrow at 9am"),
        ("tomorrow at 9am local time", "tomorrow at 9am"),
        ("tomorrow at 9am UTC time", "tomorrow at 9am UTC"),
        ("tomorrow at 9am EST time", "tomorrow at 9am EST"),
    ])
    def test_time_word_that_names_no_new_zone_keeps_its_meaning(self, expression, same_as):
        assert parse_time(expression, NOW) == parse_time(same_as, NOW)

    @pytest.mark.parametrize("expression", [
        "tomorrow at 9am eastern time", "tomorrow at 9am Eastern", "tomorrow at noon Eastern Time",
    ])
    def test_eastern_on_its_own_still_means_new_york(self, expression):
        assert parse_time(expression, NOW).endswith("-04:00")
