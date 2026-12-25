import datetime as dt
import unittest
from unittest import mock

import helper
from helper import BERLIN, NEW_YORK, calendar, event
import icsd_check
import icsd_fix
import icsd_tz as tz
from icsd_core import parse_document


def zone_from(text):
    return tz.FileZone(parse_document(helper.crlf(calendar(text))).calendars[0].children("VTIMEZONE")[0])


def starts(text, *args, key="start"):
    _, got = helper.run_json("expand", helper.save(text), *args)
    return [o[key] for o in got["occurrences"]]


class Zones(unittest.TestCase):
    def test_gap_and_repeat_examples_from_the_rfc(self):
        """RFC 5545 3.3.5: 2007-11-04 01:30 New York is EDT; 2007-03-11 02:30 is 03:30 EDT."""
        for zone in (zone_from(NEW_YORK), tz.SystemZone("America/New_York")):
            self.assertEqual(zone.to_utc(dt.datetime(2007, 11, 4, 1, 30)), (dt.datetime(2007, 11, 4, 5, 30), "ambiguous"))
            self.assertEqual(zone.to_utc(dt.datetime(2007, 3, 11, 2, 30)), (dt.datetime(2007, 3, 11, 7, 30), "gap"))
            self.assertEqual(zone.from_utc(dt.datetime(2007, 3, 11, 7, 30)), dt.datetime(2007, 3, 11, 3, 30))

    def test_file_zone_equals_system_zone(self):
        a, b = zone_from(NEW_YORK), tz.SystemZone("America/New_York")
        at = dt.datetime(2024, 1, 1)
        while at < dt.datetime(2027, 1, 1):
            self.assertEqual(a.offset(at), b.offset(at), at)
            self.assertEqual(a.to_utc(at), b.to_utc(at), at)
            at += dt.timedelta(minutes=30)

    def test_written_definitions_match_the_database(self):
        for name in helper.RULES:
            made = tz.FileZone(tz.make_vtimezone(name, 2025, 2030))
            real = tz.SystemZone(name)
            at = dt.datetime(2025, 1, 1)
            while at < dt.datetime(2050, 1, 1):
                self.assertEqual(made.offset(at), real.offset(at), (name, at))
                at += dt.timedelta(hours=37)

    def test_real_database_if_there_is_one(self):
        """Zones with irregular changes; the helper's small database hides the machine's, so switch back for this."""
        import sysconfig
        import zoneinfo
        places = sysconfig.get_config_var("TZPATH") or ""
        zoneinfo.reset_tzpath([p for p in places.split(helper.os.pathsep) if p])
        try:
            zoneinfo.ZoneInfo.clear_cache()
            for name in ("Africa/Casablanca", "Europe/Dublin", "America/Sao_Paulo", "Asia/Tehran", "Australia/Lord_Howe"):
                try:
                    zoneinfo.ZoneInfo(name)
                except zoneinfo.ZoneInfoNotFoundError:
                    self.skipTest("this machine has no time zone database")
                tz.make_vtimezone(name, 2015, 2027)     # checks itself for every half day and raises if wrong
        finally:
            zoneinfo.reset_tzpath([helper.ZONES])
            zoneinfo.ZoneInfo.clear_cache()

    def test_windows_names(self):
        self.assertEqual(tz.windows_to_iana("W. Europe Standard Time"), "Europe/Berlin")
        self.assertEqual(tz.windows_to_iana("eastern standard time"), "America/New_York")
        self.assertGreater(len(tz.WINDOWS_ZONES), 130)

    def test_definition_in_file_wins_for_private_names(self):
        text = calendar(NEW_YORK.replace("America/New_York", "Office"), event("DTSTART;TZID=Office:20260702T090000"))
        self.assertEqual(starts(text, "--from", "2026-07-01", key="start_utc"), ["2026-07-02T13:00:00Z"])

    def test_missing_database(self):
        spec = helper.save('{"events":[{"title":"x","start":"2026-01-01T09:00","zone":"Europe/Berlin"}]}', "nodb.json")
        none = frozenset
        with mock.patch.object(tz, "iana_names", none), mock.patch.object(tz, "_iana_lower", dict), \
                mock.patch.object(icsd_check, "iana_names", none), mock.patch.object(icsd_fix, "iana_names", none):
            text = calendar(event("DTSTART;TZID=Europe/Berlin:20260302T090000"))
            code, got = helper.run_json("expand", helper.save(text), "--from", "2026-03-01")
            self.assertEqual((code, got["occurrences"]), (3, []))
            self.assertIn("pip install tzdata", got["refused"][0]["reason"])
            code, got = helper.run_json("check", helper.save(text))
            self.assertEqual(code, 3)
            code, got = helper.run_json("expand", helper.save(calendar(BERLIN, event("DTSTART;TZID=Europe/Berlin:20260302T090000"))), "--from", "2026-03-01")
            self.assertEqual((code, got["occurrences"][0]["start_utc"]), (0, "2026-03-02T08:00:00Z"))
            code, _, err = helper.run("make", spec)
            self.assertEqual(code, 2)
            self.assertIn("tzdata", err)
            self.assertEqual(helper.run("doctor")[0], 3)


class Occurrences(unittest.TestCase):
    NY = "DTSTART;TZID=America/New_York:20260302T090000\nDTEND;TZID=America/New_York:20260302T100000\n"

    def test_clock_change_seen_from_another_zone(self):
        text = calendar(NEW_YORK, event(self.NY + "RRULE:FREQ=WEEKLY"))
        self.assertEqual(starts(text, "--from", "2026-03-01", "--to", "2026-04-06", "--zone", "Europe/Berlin"),
                         ["2026-03-02T15:00:00", "2026-03-09T14:00:00", "2026-03-16T14:00:00", "2026-03-23T14:00:00", "2026-03-30T15:00:00", "2026-04-06T15:00:00"])
        _, out, _ = helper.run("expand", helper.save(text), "--from", "2026-03-01", "--to", "2026-04-06", "--zone", "Europe/Berlin")
        self.assertIn("clocks changed in America/New_York: UTC-05:00 -> UTC-04:00", out)
        self.assertIn("clocks changed in Europe/Berlin: UTC+01:00 -> UTC+02:00", out)

    def test_exceptions(self):
        text = calendar(NEW_YORK, event(self.NY + "RRULE:FREQ=DAILY;COUNT=6\nEXDATE;TZID=America/New_York:20260303T090000\nEXDATE:20260304T140000Z\nRDATE;TZID=America/New_York:20260320T120000"),
                        event("RECURRENCE-ID;TZID=America/New_York:20260305T090000\nDTSTART;TZID=America/New_York:20260305T150000"),
                        event("RECURRENCE-ID;TZID=America/New_York:20260306T090000\nDTSTART;TZID=America/New_York:20260306T090000\nSTATUS:CANCELLED"))
        code, got = helper.run_json("expand", helper.save(text), "--from", "2026-03-01")
        self.assertEqual([(o["start"], o["cancelled"]) for o in got["occurrences"]],
                         [("2026-03-02T09:00:00", False), ("2026-03-05T15:00:00", False), ("2026-03-06T09:00:00", True), ("2026-03-07T09:00:00", False), ("2026-03-20T12:00:00", False)])
        self.assertEqual(code, 0)

    def test_window_does_not_change_the_answer(self):
        text = calendar(NEW_YORK, event(self.NY + "RRULE:FREQ=WEEKLY;INTERVAL=2;BYDAY=MO,TH;COUNT=100\nEXDATE;TZID=America/New_York:20270318T090000"))
        path = helper.save(text)
        _, whole = helper.run_json("expand", path, "--from", "2026-01-01", "--to", "2030-01-01")
        _, part = helper.run_json("expand", path, "--from", "2027-02-01", "--to", "2030-01-01")
        self.assertEqual(part["occurrences"], [o for o in whole["occurrences"] if o["start"] >= "2027-02-01"])
        self.assertEqual(len(whole["occurrences"]), 99)

    def test_wrong_exdate_form_is_marked_unsure(self):
        text = calendar(NEW_YORK, event(self.NY + "RRULE:FREQ=WEEKLY;COUNT=3\nEXDATE;VALUE=DATE:20260309"))
        code, got = helper.run_json("expand", helper.save(text), "--from", "2026-03-01")
        self.assertEqual((code, [o["certain"] for o in got["occurrences"]]), (3, [True, False, True]))

    def test_malformed_until_is_marked_unsure_only_where_it_matters(self):
        text = calendar(NEW_YORK, event(self.NY + "RRULE:FREQ=WEEKLY;UNTIL=20260316"))
        _, got = helper.run_json("expand", helper.save(text), "--from", "2026-03-01")
        self.assertEqual([o["certain"] for o in got["occurrences"]], [True, True, False])

    def test_all_day_end_is_exclusive(self):
        text = calendar(event("DTSTART;VALUE=DATE:20260302\nDTEND;VALUE=DATE:20260305"))
        self.assertIn("Mon 2026-03-02 to Wed 2026-03-04  all day", helper.run("expand", helper.save(text), "--from", "2026-03-01")[1])
        self.assertEqual(starts(text, "--from", "2026-03-04"), ["2026-03-02"])
        self.assertEqual(starts(text, "--from", "2026-03-05"), [])

    def test_duration_over_a_clock_change(self):
        """Hours in DTEND and DURATION are elapsed time, days in DURATION are calendar days."""
        base = "DTSTART;TZID=America/New_York:20260307T120000\n"
        for tail, end in (("DURATION:P1D", "2026-03-08T12:00:00"), ("DURATION:PT24H", "2026-03-08T13:00:00"),
                          ("DTEND;TZID=America/New_York:20260308T120000", "2026-03-08T12:00:00")):
            self.assertEqual(starts(calendar(NEW_YORK, event(base + tail)), "--from", "2026-03-01", key="end"), [end])

    def test_floating_is_not_converted(self):
        _, got = helper.run_json("expand", helper.save(calendar(event("DTSTART:20260302T090000"))), "--from", "2026-03-01", "--zone", "Asia/Tokyo")
        self.assertEqual((got["occurrences"][0]["start"], got["occurrences"][0]["start_utc"]), ("2026-03-02T09:00:00", None))

    def test_refusals(self):
        for body in (self.NY + "RRULE:FREQ=DAILY\nRRULE:FREQ=WEEKLY", self.NY + "EXRULE:FREQ=DAILY\nRRULE:FREQ=DAILY", "DTSTART;TZID=Nowhere/City:20260302T090000",
                     "DTSTART;VALUE=DATE:20260302\nRDATE:20260303T090000Z"):
            code, got = helper.run_json("expand", helper.save(calendar(NEW_YORK, event(body))), "--from", "2026-03-01")
            self.assertEqual((code, got["occurrences"], len(got["refused"])), (3, [], 1), body)
        text = calendar(NEW_YORK, event(self.NY + "RRULE:FREQ=WEEKLY"), event("RECURRENCE-ID;RANGE=THISANDFUTURE;TZID=America/New_York:20260309T090000\n" + self.NY))
        self.assertEqual(helper.run_json("expand", helper.save(text), "--from", "2026-03-01")[0], 3)

    def test_limit_is_reported(self):
        code, got = helper.run_json("expand", helper.save(calendar(NEW_YORK, event(self.NY + "RRULE:FREQ=DAILY"))), "--from", "2026-03-01", "--limit", "5")
        self.assertEqual((code, got["truncated"], len(got["occurrences"])), (3, True, 5))


if __name__ == "__main__":
    unittest.main()
