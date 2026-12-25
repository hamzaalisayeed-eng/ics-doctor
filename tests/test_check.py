import datetime as dt
import re
import unittest

import helper
from helper import BERLIN, NEW_YORK, calendar, codes, event
from icsd_codes import CODES

NY = "DTSTART;TZID=America/New_York:20260302T090000\nDTEND;TZID=America/New_York:20260302T100000\n"
UTC = "DTSTART:20260302T090000Z\nDTEND:20260302T100000Z\n"
DAY = "DTSTART;VALUE=DATE:20260302\nDTEND;VALUE=DATE:20260303\n"


def one(body, *before, **kw):
    return calendar(*before, event(body, **kw))


# One small calendar per code. Bytes are used as they are; text gets CR LF line endings.
TRIGGERS = {
    "UTF16": one(UTC).encode("utf-16"),
    "NOT_UTF8": helper.crlf(one(UTC, title="Caf\u00e9")).replace("\u00e9".encode("utf-8"), b"\xe9"),
    "BOM": b"\xef\xbb\xbf" + helper.crlf(one(UTC)),
    "LINE_ENDINGS": one(UTC).encode(),
    "LONG_LINE": one(UTC + "DESCRIPTION:" + "x" * 80),
    "SPLIT_CHARACTER": helper.crlf(one(UTC + "DESCRIPTION:\u00e9")).replace("\u00e9".encode("utf-8"), b"\xc3\r\n \xa9"),
    "BLANK_LINE": one(UTC + "\nLOCATION:Here"),
    "BAD_LINE": one(UTC + "DESCRIPTION:Agenda\nsecond line of it\nLOCATION:Here"),
    "CONTROL_CHARACTER": one(UTC + "LOCATION:a\x0bb"),
    "BIG_FILE": one(UTC + "\n".join(["COMMENT:" + "x" * 60] * 16000)),
    "UNBALANCED": one(UTC).replace("END:VEVENT\n", ""),
    "OUTSIDE_CALENDAR": one(UTC) + event(UTC),
    "VERSION": calendar(event(UTC), head="PRODID:x\n"),
    "PRODID_MISSING": calendar(event(UTC), head="VERSION:2.0\n"),
    "NO_EVENTS": calendar(),
    "REPEATED_PROPERTY": one(UTC + "LOCATION:A\nLOCATION:B"),
    "UNKNOWN_PROPERTY": one(UTC + "Zoom:https://example.com"),
    "UID_MISSING": one(UTC, uid=None),
    "DTSTAMP_MISSING": one(UTC, stamp=None),
    "DTSTAMP_NOT_UTC": one(UTC, stamp="20260101T000000"),
    "DUPLICATE_UID": calendar(event(UTC), event(DAY, title="Other")),
    "DUPLICATE_EVENT": calendar(event(UTC), event(UTC, stamp="20260105T000000Z")),
    "OLDER_REVISION": calendar(event(UTC), event(DAY + "SEQUENCE:2")),
    "LOOKALIKE_EVENTS": calendar(event(UTC), event(UTC, uid="b")),
    "SEQUENCE_INVALID": one(UTC + "SEQUENCE:one"),
    "DTSTART_MISSING": one("LOCATION:Here"),
    "BAD_DATE": one("DTSTART:2026-03-02T09:00:00Z"),
    "DATE_WITHOUT_VALUE": one("DTSTART:20260302"),
    "VALUE_MISMATCH": one("DTSTART;VALUE=DATE:20260302T090000Z"),
    "END_BEFORE_START": one("DTSTART:20260302T090000Z\nDTEND:20260302T080000Z"),
    "ALLDAY_END_SAME": one("DTSTART;VALUE=DATE:20260302\nDTEND;VALUE=DATE:20260302"),
    "END_SAME": one("DTSTART:20260302T090000Z\nDTEND:20260302T090000Z"),
    "BAD_VALUE": one(UTC + "PRIORITY:99"),
    "END_TYPE": one("DTSTART;VALUE=DATE:20260302\nDTEND:20260302T080000Z"),
    "END_FORM": one("DTSTART:20260302T090000Z\nDTEND:20260302T100000"),
    "END_AND_DURATION": one(UTC + "DURATION:PT1H"),
    "BAD_DURATION": one("DTSTART:20260302T090000Z\nDURATION:1 hour"),
    "UTC_MIDNIGHT": one("DTSTART:20260302T000000Z\nDTEND:20260303T000000Z"),
    "TZID_UNKNOWN": one("DTSTART;TZID=Customized Time Zone:20260302T090000"),
    "TZID_NOT_DEFINED": one(NY),
    "WINDOWS_ZONE": one("DTSTART;TZID=W. Europe Standard Time:20260302T090000"),
    "WINDOWS_ZONE_DEFINED": one("DTSTART;TZID=W. Europe Standard Time:20260302T090000", BERLIN.replace("Europe/Berlin", "W. Europe Standard Time")),
    "ZONE_NAME": one("DTSTART;TZID=/example.org/20240101_1/Europe/Berlin:20260302T090000"),
    "FIXED_ZONE": one("DTSTART;TZID=EST:20260302T090000"),
    "TZID_ON_UTC": one("DTSTART;TZID=America/New_York:20260302T090000Z", NEW_YORK),
    "TZID_ON_DATE": one("DTSTART;VALUE=DATE;TZID=America/New_York:20260302", NEW_YORK),
    "ZONE_BROKEN": one(NY, NEW_YORK.replace("TZOFFSETTO:-0400\n", "")),
    "ZONE_DEFINED_TWICE": one(NY, NEW_YORK, NEW_YORK.replace("TZNAME:EDT", "TZNAME:X")),
    "ZONE_DISAGREES": one(NY + "RRULE:FREQ=WEEKLY", NEW_YORK.replace("BYMONTH=3;BYDAY=2SU", "BYMONTH=4;BYDAY=1SU")),
    "FLOATING_TIME": one("DTSTART:20260302T090000"),
    "TIME_SKIPPED": one("DTSTART;TZID=America/New_York:20260308T023000", NEW_YORK),
    "TIME_REPEATED": one("DTSTART;TZID=America/New_York:20261101T013000", NEW_YORK),
    "BAD_RRULE": one(UTC + "RRULE:FREQ=WEEKLY;BYDAY=1MO"),
    "UNTIL_FORM": one(NY + "RRULE:FREQ=WEEKLY;UNTIL=20260401", NEW_YORK),
    "UNTIL_BEFORE_START": one(NY + "RRULE:FREQ=WEEKLY;UNTIL=20250401T000000Z", NEW_YORK),
    "UNTIL_SAME_DAY": one(NY + "RRULE:FREQ=WEEKLY;UNTIL=20260316T000000Z", NEW_YORK),
    "START_NOT_IN_RULE": one(NY + "RRULE:FREQ=WEEKLY;BYDAY=TU", NEW_YORK),
    "UTC_RECURRENCE": one(UTC + "RRULE:FREQ=WEEKLY"),
    "SHORT_MONTHS": one("DTSTART;VALUE=DATE:20260131\nRRULE:FREQ=MONTHLY"),
    "EMPTY_SERIES": one(UTC + "RRULE:FREQ=WEEKLY;COUNT=1\nEXDATE:20260302T090000Z"),
    "EXDATE_FORM": one(NY + "RRULE:FREQ=WEEKLY\nEXDATE;VALUE=DATE:20260309", NEW_YORK),
    "EXDATE_WRONG_TIME": one(NY + "RRULE:FREQ=WEEKLY\nEXDATE;TZID=America/New_York:20260309T100000", NEW_YORK),
    "EXDATE_UNUSED": one(NY + "RRULE:FREQ=WEEKLY\nEXDATE;TZID=America/New_York:20260310T090000", NEW_YORK),
    "RECURRENCE_ID_FORM": calendar(NEW_YORK, event(NY + "RRULE:FREQ=WEEKLY"), event(NY + "RECURRENCE-ID;VALUE=DATE:20260309")),
    "RECURRENCE_ID_UNMATCHED": calendar(NEW_YORK, event(NY + "RRULE:FREQ=WEEKLY"), event(NY + "RECURRENCE-ID;TZID=America/New_York:20260310T090000")),
    "OVERRIDE_WITHOUT_SERIES": one(UTC + "RECURRENCE-ID:20260302T080000Z"),
    "NOT_EXPANDED": one(UTC + "RRULE:FREQ=HOURLY;COUNT=3"),
    "METHOD_INCOMPLETE": calendar(event(UTC), head="VERSION:2.0\nPRODID:x\nMETHOD:REQUEST\n"),
    "METHOD_MIXED_UIDS": calendar(event(UTC), event(DAY, uid="b"), head="VERSION:2.0\nPRODID:x\nMETHOD:REQUEST\n"),
    "METHOD_CANCEL": calendar(event(UTC), head="VERSION:2.0\nPRODID:x\nMETHOD:CANCEL\n"),
    "ADDRESS_FORM": one(UTC + "ORGANIZER:someone@example.com"),
    "BAD_STATUS": one(UTC + "STATUS:BUSY"),
    "BAD_ALARM": one(UTC + "BEGIN:VALARM\nACTION:DISPLAY\nEND:VALARM"),
    "UNESCAPED_TEXT": one(UTC + "LOCATION:Room 4, Building A"),
}

RICH = calendar(
    NEW_YORK, BERLIN,
    event(NY + "RRULE:FREQ=WEEKLY;BYDAY=MO;UNTIL=20260601T130000Z\nEXDATE;TZID=America/New_York:20260309T090000\nEXDATE:20260323T130000Z\n"
          "DESCRIPTION:Bring slides\\, please\\; no \\\\ paths\\nThanks\nLOCATION:B\u00fcro \u6771\u4eac\nCONFERENCE;VALUE=URI:https://example.com/x\nX-ANYTHING;X-P=\"a:b;c\":1,2;3\n"
          "ORGANIZER;CN=\"Doe, Jane\":mailto:jane@example.com\nATTENDEE;ROLE=REQ-PARTICIPANT;RSVP=TRUE:mailto:joe@example.com\nSTATUS:CONFIRMED\nSEQUENCE:3\n"
          "BEGIN:VALARM\nACTION:DISPLAY\nDESCRIPTION:x\nTRIGGER;RELATED=START:-PT15M\nEND:VALARM", uid="series"),
    event("RECURRENCE-ID;TZID=America/New_York:20260316T090000\nDTSTART;TZID=America/New_York:20260317T090000\nDURATION:PT1H", uid="series"),
    event("RECURRENCE-ID:20260330T130000Z\nDTSTART:20260330T150000Z\nDTEND:20260330T160000Z", uid="series"),
    event("DTSTART;VALUE=DATE:20260401\nDTEND;VALUE=DATE:20260404\nTRANSP:TRANSPARENT", uid="trip", title="Trip"),
    event("DTSTART;VALUE=DATE:20260501", uid="holiday", title="Holiday"),
    event("DTSTART;TZID=Europe/Berlin:20260410T220000\nDTEND;TZID=America/New_York:20260411T010000", uid="flight", title="Flight"),
    event("DTSTART;VALUE=DATE:20200229\nRRULE:FREQ=YEARLY", uid="leap", title="Leap day"),
    "BEGIN:VTODO\nUID:t\nDTSTAMP:20260101T000000Z\nSUMMARY:Do it\nEND:VTODO\n",
    head="VERSION:2.0\nPRODID:-//test//EN\nCALSCALE:GREGORIAN\nMETHOD:PUBLISH\nX-WR-CALNAME:Work, mostly\n")


class Codes(unittest.TestCase):
    def test_every_code_has_a_trigger(self):
        self.assertEqual(sorted(TRIGGERS), sorted(CODES))

    def test_triggers(self):
        for code, text in TRIGGERS.items():
            with self.subTest(code):
                exit_code, got = helper.run_json("check", helper.save(text))
                hits = [f for f in got["findings"] if f["code"] == code]
                self.assertTrue(hits, sorted({f["code"] for f in got["findings"]}))
                want = 1 if CODES[code][0] in ("error", "warning") else None
                self.assertTrue(want is None or exit_code == want)
                self.assertTrue(hits[0]["why"] and hits[0]["fix"])

    def test_documented_options_exist(self):
        _, help_text, _ = helper.run("fix", "--help")
        for code, (_, _, cure) in CODES.items():
            for option in re.findall(r"--[a-z-]+[a-z]", cure):
                self.assertIn(option, help_text, code)


class Valid(unittest.TestCase):
    """False alarms are bugs too."""

    def quiet(self, text, allowed=()):
        self.assertEqual(codes(text) - set(allowed), set())

    def test_rich_calendar(self):
        folded = "\r\n".join(part for line in RICH.splitlines() for part in helper.core.fold(line)) + "\r\n"
        self.quiet(folded.encode("utf-8"))

    def test_rfc_examples_of_whole_objects(self):
        """From RFC 5545 section 4, with the elements it leaves out for brevity in place."""
        self.quiet("BEGIN:VCALENDAR\nPRODID:-//xyz Corp//NONSGML PDA Calendar Version 1.0//EN\nVERSION:2.0\nBEGIN:VEVENT\nDTSTAMP:19960704T120000Z\n"
                   "UID:uid1@example.com\nORGANIZER:mailto:jsmith@example.com\nDTSTART:19960918T143000Z\nDTEND:19960920T220000Z\nSTATUS:CONFIRMED\n"
                   "CATEGORIES:CONFERENCE\nSUMMARY:Networld+Interop Conference\nDESCRIPTION:Networld+Interop Conference\n  and Exhibit\\nAtlanta World Congress Center\\n\n"
                   " Atlanta\\, Georgia\nEND:VEVENT\nEND:VCALENDAR\n")

    def test_small_variations(self):
        for body in (UTC, DAY, "DTSTART:20260302T090000Z\nDURATION:P1W", "DTSTART;VALUE=DATE:20260302\nDURATION:P2D",
                     "DTSTART;VALUE=DATE-TIME:20260302T090000Z", "dtstart:20260302T090000Z\nsummary:x".replace("\nsummary:x", ""),
                     "DTSTART;VALUE=DATE:20260302\nRRULE:FREQ=WEEKLY;UNTIL=20260401\nEXDATE;VALUE=DATE:20260309,20260316",
                     UTC + "RDATE;VALUE=PERIOD:20260305T090000Z/PT2H,20260306T090000Z/20260306T100000Z"):
            with self.subTest(body):
                self.quiet(one(body))

    def test_quoted_zone(self):
        self.quiet(one(NY.replace("TZID=America/New_York", 'TZID="America/New_York"'), NEW_YORK))

    def test_multiple_exdates_for_same_date(self):
        self.quiet(one(NY + "RRULE:FREQ=WEEKLY;COUNT=5\nEXDATE;TZID=America/New_York:20260309T090000\nEXDATE:20260309T130000Z", NEW_YORK))

    def test_definition_for_old_rules_is_fine(self):
        """A file with the pre-2007 rules is right about 2005 and must not be blamed for the system's simplified table."""
        self.assertNotIn("ZONE_DISAGREES", {f["code"] for f in helper.run_json("check", helper.save(one(
            "DTSTART;TZID=America/New_York:20050715T090000", NEW_YORK)))[1]["findings"]})


class Unknown(unittest.TestCase):
    def test_unsupported_rule_gives_exit_3_not_0(self):
        code, _ = helper.run_json("check", helper.save(TRIGGERS["NOT_EXPANDED"]))
        self.assertEqual(code, 3)

    def test_exit_0_when_only_notes(self):
        self.assertEqual(helper.run_json("check", helper.save(TRIGGERS["UTC_RECURRENCE"]))[0], 0)

    def test_text_output(self):
        text = TRIGGERS["EXDATE_FORM"]
        line = text.splitlines().index("EXDATE;VALUE=DATE:20260309") + 1
        code, out, _ = helper.run("check", helper.save(text))
        self.assertEqual(code, 1)
        self.assertIn("WARNING EXDATE_FORM", out)
        self.assertIn("line %d:" % line, out)


if __name__ == "__main__":
    unittest.main()
