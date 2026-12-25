"""Faults found by an independent review, one group per fault."""
import json
import os
import time
import unittest

import helper
from helper import BERLIN, NEW_YORK, calendar, codes, event, run, run_json, save

NY = "DTSTART;TZID=America/New_York:20260302T090000\nDTEND;TZID=America/New_York:20260302T100000\n"
UTC = "DTSTART:20260302T090000Z\nDTEND:20260302T100000Z\n"
JOURNAL = "BEGIN:VJOURNAL\nUID:j\nDTSTAMP:20260101T000000Z\nDESCRIPTION:One\nDESCRIPTION:Two\nEND:VJOURNAL\n"


def one(body, *before, **kw):
    return calendar(*before, event(body, **kw))


def target():
    return save(b"", None) + ".new.ics"


class DiffReach(unittest.TestCase):
    def rules(self, a, b, *options):
        return run_json("diff", *(save(one(NY + ("RRULE:" + r if r else ""), NEW_YORK)) for r in (a, b)), *options)

    def test_differences_after_the_first_year(self):
        for a, b, words in (("FREQ=WEEKLY;COUNT=60", "FREQ=WEEKLY;COUNT=90", "is new: 2027-04-26"), ("FREQ=WEEKLY;COUNT=60", "FREQ=WEEKLY", "is new: 2027-04-26"),
                            ("FREQ=YEARLY", "FREQ=YEARLY;COUNT=2", "no longer happens: 2028-03-02"), ("FREQ=YEARLY;INTERVAL=2", "FREQ=YEARLY;INTERVAL=4", "no longer happens: 2028-03-02")):
            code, got = self.rules(a, b)
            self.assertEqual(code, 1, (a, b))
            self.assertIn(words, str(got["changes"]))

    def test_rule_change_beyond_the_window_is_unknown_not_same(self):
        code, got = self.rules("FREQ=YEARLY;COUNT=100", "FREQ=YEARLY;COUNT=200")
        self.assertEqual((code, got["changes"][0]["change"]), (3, "unknown"))
        self.assertIn("later ones were not compared", str(got["changes"]))
        code, got = self.rules("FREQ=WEEKLY;COUNT=60", "FREQ=WEEKLY;COUNT=90", "--to", "2026-06-01")
        self.assertEqual(code, 3)

    def test_window_is_stated(self):
        a, b = save(one(NY + "RRULE:FREQ=WEEKLY", NEW_YORK)), save(one(NY + "RRULE:FREQ=WEEKLY;INTERVAL=1;BYDAY=MO\nSEQUENCE:1", NEW_YORK))
        code, got = run_json("diff", a, b)
        self.assertEqual((code, got["changes"], got["compared_until"]), (0, [], "2027-04-06"))
        out = run("diff", a, b)[1]
        self.assertIn("same schedule as far as compared", out)
        self.assertIn("2027-04-06 only", out)
        self.assertIsNone(run_json("diff", a, a)[1]["compared_until"])


class Encoding(unittest.TestCase):
    TEXT = helper.crlf(one(UTC, title="Caf\u00e9")).replace("\u00e9".encode("utf-8"), b"\xe9")

    def test_wrong_encoding_is_refused_and_writes_nothing(self):
        cases = [(self.TEXT, e) for e in ("ascii", "utf-8", "utf-7", "idna", "punycode", "utf-16", "rot13", "hex", "nonsense", "unicode_escape")]
        cases += [(self.TEXT.replace(b"\xe9", x), "cp1252") for x in (b"\x81", b"\x90")] + [(self.TEXT.replace(b"\xe9", b"\x93"), "latin-1")]
        for data, encoding in cases:
            new = target()
            code, _, err = run("fix", save(data), "--encoding", encoding, "--out", new)
            self.assertEqual(code, 2, encoding)
            self.assertIn("error:", err)
            self.assertFalse(os.path.exists(new))

    def test_right_encoding(self):
        for encoding in ("cp1252", "latin-1"):
            new = target()
            run("fix", save(self.TEXT), "--encoding", encoding, "--out", new)
            with open(new, "rb") as f:
                self.assertIn("SUMMARY:Caf\u00e9\r\n".encode("utf-8"), f.read())


class ExpandDoubts(unittest.TestCase):
    def test_unmatched_copy_of_an_endless_series(self):
        for rid, start, first in (("20260310T090000", "20260311T090000", "2026-03-01"), ("20290310T090000", "20260311T090000", "2026-03-01")):
            text = calendar(NEW_YORK, event(NY + "RRULE:FREQ=WEEKLY"), event("RECURRENCE-ID;TZID=America/New_York:%s\nDTSTART;TZID=America/New_York:%s" % (rid, start)))
            code, got = run_json("expand", save(text), "--from", first)
            self.assertEqual((code, [o["certain"] for o in got["occurrences"] if o["changed_from"]]), (3, [False]))

    def test_matched_copy_far_from_its_original_is_certain(self):
        text = calendar(NEW_YORK, event(NY + "RRULE:FREQ=WEEKLY"), event("RECURRENCE-ID;TZID=America/New_York:20270301T090000\nDTSTART;TZID=America/New_York:20260311T090000"))
        code, got = run_json("expand", save(text), "--from", "2026-03-01")
        self.assertEqual((code, [o["certain"] for o in got["occurrences"] if o["changed_from"]]), (0, [True]))

    def test_definition_that_contradicts_its_name(self):
        wrong = BERLIN.replace("+0100", "+0900").replace("+0200", "+0900")
        body = "DTSTART;TZID=Europe/Berlin:20270302T090000"
        for zones in ("auto", "file", "system"):
            code, got = run_json("expand", save(one(body, wrong)), "--from", "2027-03-01", "--zones", zones)
            self.assertEqual((code, got["occurrences"][0]["certain"]), (3, False))
            self.assertIn("2027-03-02 00:00 UTC", str(got["occurrences"][0]["notes"]))
        self.assertEqual(run_json("expand", save(one(body, BERLIN)), "--from", "2027-03-01")[0], 0)


class FalseAlarms(unittest.TestCase):
    def test_start_is_optional_in_replies(self):
        people = "ORGANIZER:mailto:a@example.com\nATTENDEE:mailto:b@example.com"
        for method, expected in (("REPLY", False), ("CANCEL", False), ("REQUEST", True), ("PUBLISH", True), (None, True)):
            head = "VERSION:2.0\nPRODID:x\n" + ("METHOD:%s\n" % method if method else "")
            self.assertEqual("DTSTART_MISSING" in codes(calendar(event(people), head=head)), expected, method)

    def test_journal_may_have_several_descriptions(self):
        self.assertNotIn("REPEATED_PROPERTY", codes(calendar(event(UTC), JOURNAL)))
        self.assertIn("REPEATED_PROPERTY", codes(calendar(event(UTC), JOURNAL.replace("DESCRIPTION", "SUMMARY"))))


class MissedFaults(unittest.TestCase):
    ALARM = "BEGIN:VALARM\n%s\nEND:VALARM"

    def test_reported(self):
        for body, code in (("DTSTART:20260302T090000Z\nDTEND:20260302T090000Z", "END_SAME"), (UTC + "CREATED:yesterday", "BAD_VALUE"), (UTC + "CREATED:20260101T000000", "BAD_VALUE"),
                           (UTC + "PRIORITY:99", "BAD_VALUE"), (UTC + "GEO:abc", "BAD_VALUE"), (UTC + "GEO:95.0;10.0", "BAD_VALUE"), (UTC + "TRANSP:MAYBE", "BAD_VALUE"),
                           (UTC + self.ALARM % "ACTION:DISPLAY\nTRIGGER:-PT5M", "BAD_ALARM"), (UTC + self.ALARM % "ACTION:AUDIO\nTRIGGER;VALUE=DATE-TIME:soon", "BAD_ALARM"),
                           (UTC + self.ALARM % "ACTION:AUDIO\nTRIGGER;VALUE=DATE-TIME:20260302T080000", "BAD_ALARM"), (UTC + self.ALARM % "ACTION:AUDIO\nTRIGGER:-PT5M\nREPEAT:2", "BAD_ALARM")):
            self.assertIn(code, codes(one(body)), body)

    def test_valid_values_stay_quiet(self):
        body = UTC + "CREATED:20260101T000000Z\nPRIORITY:0\nGEO:-37.386013;-122.082932\nTRANSP:TRANSPARENT\n"
        for alarm in ("ACTION:AUDIO\nTRIGGER:-PT5M\nREPEAT:2\nDURATION:PT5M", "ACTION:DISPLAY\nDESCRIPTION:x\nTRIGGER;VALUE=DATE-TIME:20260302T080000Z",
                      "ACTION:X-CUSTOM\nTRIGGER;RELATED=END:PT0S"):
            self.assertEqual(codes(one(body + self.ALARM % alarm)), set())

    def test_all_clear_does_not_claim_conformance(self):
        out = run("check", save(one(UTC).replace("\n", "\r\n").encode()))[1]
        self.assertNotIn("Nothing here breaks", out)
        self.assertIn("not every rule", out)


def make(event_spec, **more):
    new = target()
    code, out, err = run("make", save(json.dumps(dict({"events": [event_spec]}, **more)).encode()), "--out", new)
    data = b""
    if code == 0:
        with open(new, "rb") as f:
            data = f.read()
    return code, err, data


class Make(unittest.TestCase):
    BASE = {"title": "Yoga", "start": "2026-03-02T09:00", "zone": "America/New_York", "minutes": 60, "repeat": {"every": "week"}}

    def test_changed_copy_keeps_reminder_and_status(self):
        spec = dict(self.BASE, reminder_minutes=10, status="tentative", changes=[{"occurrence": "2026-03-09", "start": "2026-03-10T09:00", "title": "Moved"}])
        copy = make(spec)[2].split(b"RECURRENCE-ID")[1]
        for part in (b"TRIGGER:-PT10M", b"STATUS:TENTATIVE", b"DESCRIPTION:Moved"):
            self.assertIn(part, copy)
        copy = make(dict(self.BASE, status="cancelled", changes=[{"occurrence": "2026-03-09", "title": "x"}]))[2].split(b"RECURRENCE-ID")[1]
        self.assertIn(b"STATUS:CANCELLED", copy)
        copy = make(dict(spec, changes=[{"occurrence": "2026-03-09", "cancelled": True}]))[2].split(b"RECURRENCE-ID")[1]
        self.assertEqual((copy.count(b"STATUS:"), copy.count(b"STATUS:CANCELLED")), (1, 1))

    def test_one_instruction_per_occurrence(self):
        change = {"occurrence": "2026-03-09", "title": "x"}
        for more in ({"changes": [change, change]}, {"skip": ["2026-03-09"], "changes": [change]}, {"skip": ["2026-03-09", "2026-03-09"]}):
            code, err, _ = make(dict(self.BASE, **more))
            self.assertEqual(code, 2)
            self.assertIn("already has", err)

    def test_all_day_change_can_set_its_length(self):
        spec = {"title": "Camp", "start": "2026-03-02", "last_day": "2026-03-03", "repeat": {"every": "week"},
                "changes": [{"occurrence": "2026-03-09", "last_day": "2026-03-12"}, {"occurrence": "2026-03-16", "start": "2026-03-17"}]}
        code, err, data = make(spec)
        self.assertEqual((code, err), (0, ""))
        self.assertIn(b"DTEND;VALUE=DATE:20260313", data)
        self.assertIn(b"DTEND;VALUE=DATE:20260319", data)

    def test_wrong_types_are_errors_not_crashes(self):
        for more in ({"zone": 5}, {"zone": []}, {"repeat": {"every": []}}, {"repeat": {"every": {}}}, {"repeat": 5}, {"skip": 5}, {"skip": [5]}, {"skip": {}}, {"changes": 5},
                     {"changes": [5]}, {"changes": [{"occurrence": []}]}, {"status": 5}, {"uid": 5}, {"title": []}, {"start": 5}, {"url": 5}, {"location": {}}, {"minutes": "5"},
                     {"reminder_minutes": "x"}, {"sequence": -1}, {"repeat": {"every": "week", "on": [[]]}}, {"repeat": {"every": "month", "days": [{}]}}, {"repeat": {"every": "week", "until": 5}}):
            self.assertEqual(make(dict(self.BASE, **more))[0], 2, more)
        for more in ({"zone": 5}, {"name": 5}):
            spec = {k: v for k, v in self.BASE.items() if k != "zone"}
            self.assertEqual(make(spec, **more)[0], 2, more)


def storm(rule, start="19700101T000000"):
    return "BEGIN:VTIMEZONE\nTZID:Europe/Berlin\nBEGIN:STANDARD\nDTSTART:%s\nRRULE:%s\nTZOFFSETFROM:+0100\nTZOFFSETTO:+0200\nEND:STANDARD\nEND:VTIMEZONE\n" % (start, rule)


class Bounded(unittest.TestCase):
    """Limits are far above what these take, and far below what they took before."""

    def timed(self, seconds, *args):
        began = time.time()
        code = run(*args)[0]
        self.assertLess(time.time() - began, seconds, args[0])
        return code

    def test_hostile_zone_definitions(self):
        for zone in (storm("FREQ=DAILY", "10010101T000000"), storm("FREQ=DAILY;BYHOUR=%s;BYMINUTE=0,15,30,45" % ",".join(map(str, range(22))))):
            path = save(one("DTSTART;TZID=Europe/Berlin:20260302T090000", zone))
            self.assertIn("ZONE_BROKEN", codes(one("DTSTART;TZID=Europe/Berlin:20260302T090000", zone)))
            for args in (["check", path], ["fix", path], ["expand", path, "--from", "2026-03-01", "--zones", "file"]):
                self.assertIn(self.timed(40, *args), (0, 1, 3))

    def cost(self, code, *args):
        began = time.process_time()
        self.assertEqual(run(*args)[0], code)
        return time.process_time() - began

    def test_many_events_in_an_unknown_zone(self):
        files = [save(calendar(*[event(start, uid=str(n), title="T%d" % n) for n in range(4000)]))
                 for start in ("DTSTART:20260302T090000Z", "DTSTART;TZID=Nowhere:20260302T090000")]
        plain, unknown = self.cost(0, "check", files[0]), self.cost(1, "check", files[1])
        self.assertLess(unknown, 4 * plain + 1)

    def test_repair_reads_the_zones_once_not_per_event(self):
        import icsd_fix
        from unittest import mock
        body = NY + "RRULE:FREQ=WEEKLY;BYDAY=MO,WE\nEXDATE;TZID=America/New_York:20260309T090000"
        path = save(calendar(NEW_YORK, *[event(body, uid=str(n), title="T%d" % n) for n in range(50)]))
        with mock.patch.object(icsd_fix, "Resolver", wraps=icsd_fix.Resolver) as made:
            self.assertEqual(run("fix", path)[0], 0)
        self.assertLess(made.call_count, 10)

    def test_many_new_uids_with_the_same_title(self):
        def feed(prefix, minute):
            return save(calendar(*[event("DTSTART:2026%02d%02dT%02d%02d00Z" % (n // 672 + 1, n % 672 // 24 + 1, n % 24, minute), uid="%s%d" % (prefix, n)) for n in range(1000)]))
        first = feed("a", 0)
        moved, renamed = self.cost(1, "diff", first, feed("a", 30)), self.cost(1, "diff", first, feed("b", 0))
        self.assertLess(renamed, 4 * moved + 1)


class Privacy(unittest.TestCase):
    TEXT = one(UTC + "ATTENDEE:jane.doe@secret.example\nORGANIZER:Jane Doe 555\nDESCRIPTION:Join\nhttps://meet.example/j/1?pwd=hunter2\nMeeting code 998877\nPasscode: hunter3\n",
               title="Call jane.doe@secret.example https://u:p4ss@meet.example/j/1?pwd=hunter2 meet.example/j/2?pwd=hunter2")
    SECRETS = ("jane.doe", "Jane Doe", "hunter2", "998877", "hunter3", "p4ss", "Elm Street")

    def test_hidden_by_default_everywhere(self):
        a = save(self.TEXT)
        b = save(self.TEXT.replace("DESCRIPTION", "LOCATION:1 Elm Street\nURL:https://meet.example/x?pwd=hunter2\nDESCRIPTION"))
        for args in (["check", a], ["fix", a], ["expand", a, "--from", "2026-03-01"], ["diff", a, b]):
            for tail in ([], ["--json"]):
                code, out, err = run(*args, *tail)
                for secret in self.SECRETS:
                    self.assertNotIn(secret, out + err, (args[0], secret))
        self.assertIn("jane.doe@secret.example", run("check", a, "--show-private")[1])
        self.assertIn("1 Elm Street", run("diff", a, b, "--show-private")[1])
        self.assertNotIn("jane.doe", run("check", a)[1])


class Identity(unittest.TestCase):
    def fix(self, data):
        new = target()
        run("fix", save(data), "--out", new)
        with open(new, "rb") as f:
            return f.read()

    def test_identical_events_without_uid_all_survive(self):
        for events in ([event(UTC, uid=None)] * 3, [event(UTC, uid=None), event(UTC, uid=None, stamp="20260105T000000Z"), event(UTC, uid=None, title="Other")]):
            first = self.fix(calendar(*events))
            self.assertEqual(first.count(b"BEGIN:VEVENT"), 3)
            self.assertEqual(len({line for line in first.splitlines() if line.startswith(b"UID:")}), 3)
            self.assertEqual(self.fix(first), first)
            self.assertEqual(self.fix(calendar(*events)), first)


class Wording(unittest.TestCase):
    def test_erratum_number(self):
        with open(os.path.join(os.path.dirname(helper.SCRIPTS), "references", "behaviour.md"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn("4271", text)
        self.assertNotIn("6109", text)


OLD_NEW_YORK = """BEGIN:VTIMEZONE
TZID:America/New_York
BEGIN:DAYLIGHT
DTSTART:19870405T020000
RRULE:FREQ=YEARLY;BYMONTH=4;BYDAY=1SU
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
END:DAYLIGHT
BEGIN:STANDARD
DTSTART:19671029T020000
RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
END:STANDARD
END:VTIMEZONE
"""
EVERY_SECOND = "FREQ=DAILY;BYHOUR=%s;BYMINUTE=%s;BYSECOND=%s" % tuple(",".join(map(str, range(n))) for n in (24, 60, 60))
EVERY_SECOND = "\n ".join(EVERY_SECOND[n:n + 60] for n in range(0, len(EVERY_SECOND), 60))


class WholeSeries(unittest.TestCase):
    """check has to look at every date of a series, not only at the first."""

    def test_outdated_rules_in_the_file(self):
        body = "DTSTART;TZID=America/New_York:20260202T090000\nRRULE:FREQ=WEEKLY;"
        for end in ("COUNT=10", "UNTIL=20260430T130000Z", "BYDAY=MO"):
            path = save(one(body + end, OLD_NEW_YORK))
            for command in ("check", "fix"):
                self.assertIn("ZONE_DISAGREES", run(command, path)[1], (command, end))
            self.assertEqual(run("check", path)[0], 1)
            self.assertNotIn("ZONE_DISAGREES", codes(one(body + end, NEW_YORK)))

    def test_difference_late_in_a_counted_series(self):
        ends = NEW_YORK.replace("RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU;UNTIL=20320401T000000Z")
        body = "DTSTART;TZID=America/New_York:20260202T090000\nRRULE:FREQ=WEEKLY;COUNT=%d"
        self.assertIn("ZONE_DISAGREES", codes(one(body % 400, ends)))
        self.assertNotIn("ZONE_DISAGREES", codes(one(body % 300, ends)))

    def test_change_on_the_right_day_at_the_wrong_hour(self):
        late = BERLIN.replace("DTSTART:19810329T020000", "DTSTART:19810329T050000")
        self.assertIn("ZONE_DISAGREES", codes(one("DTSTART;TZID=Europe/Berlin:20260301T043000\nRRULE:FREQ=WEEKLY;COUNT=10", late)))
        self.assertNotIn("ZONE_DISAGREES", codes(one("DTSTART;TZID=Europe/Berlin:20260301T060000\nRRULE:FREQ=WEEKLY;COUNT=10", late)))

    def test_utc_series_of_every_kind(self):
        for rule in ("FREQ=MONTHLY", "FREQ=YEARLY", "FREQ=WEEKLY;COUNT=40", "FREQ=WEEKLY", "FREQ=MONTHLY;COUNT=12"):
            self.assertIn("UTC_RECURRENCE", codes(one(UTC + "RRULE:" + rule)), rule)
        self.assertNotIn("UTC_RECURRENCE", codes(one(UTC + "RRULE:FREQ=WEEKLY;COUNT=4")))

    def test_every_second_for_sixty_years(self):
        for zones, zone in (((OLD_NEW_YORK,), ";TZID=America/New_York"), ((), "")):
            start = "DTSTART%s:20260302T000000%s\nRRULE:" % (zone, "" if zone else "Z")
            path = save(one(start + EVERY_SECOND + ";UNTIL=20860101T000000Z", *zones))
            for args in (["check", path], ["fix", path], ["expand", path, "--from", "2080-01-01"]):
                began = time.process_time()
                code, out, _ = run(*args)
                self.assertLess(time.process_time() - began, 20, args[0])
                self.assertIn("NOT_EXPANDED" if args[0] != "expand" else "NOT EXPANDED", out)
                self.assertNotIn("no findings", out)
                self.assertEqual(code, 3, args[0])

    def test_partial_zone_comparison_is_reported(self):
        # 100 dates a day: the first 13 months can be listed, the years up to today plus two cannot.
        rule = "FREQ=DAILY;BYHOUR=%s;\n BYMINUTE=0,12,24,36,48" % ",".join(map(str, range(20)))
        code, got = run_json("check", save(one("DTSTART;TZID=America/New_York:20200302T000000\nRRULE:" + rule, OLD_NEW_YORK)))
        self.assertEqual({f["code"] for f in got["findings"]}, {"ZONE_DISAGREES", "NOT_EXPANDED"})
        self.assertIn("compared up to", str(got["findings"]))


class SecondReview(unittest.TestCase):
    def test_make_cancelled_finite_series_with_a_change(self):
        spec = dict(Make.BASE, status="cancelled", repeat={"every": "week", "count": 3})
        for more in ({}, {"changes": [{"occurrence": "2026-03-09", "title": "x"}]}):
            code, err, _ = make(dict(spec, **more))
            self.assertEqual((code, err), (0, ""))
        path = save(json.dumps({"events": [dict(spec, status="confirmed", skip=["2026-03-02", "2026-03-09", "2026-03-16"])]}).encode())
        code, got = run_json("make", path)
        self.assertEqual(code, 2)
        self.assertIn("EMPTY_SERIES: every occurrence is excluded", got["error"])

    def test_addresses_in_malformed_values(self):
        jane = "jane.doe.with.a.long.name@secret.example"
        bodies = ["RRULE:" + jane, "RRULE:FREQ=" + jane, "RRULE:FREQ=WEEKLY;BYDAY=" + jane, "RRULE:FREQ=WEEKLY;COUNT=" + jane, "RRULE:FREQ=WEEKLY;UNTIL=" + jane,
                  "RRULE:FREQ=WEEKLY;WKST=" + jane, "RRULE:FREQ=DAILY;BYMONTH=" + jane, "RRULE:FREQ=WEEKLY;%s=1" % jane, "DURATION:" + jane, "STATUS:" + jane, "SEQUENCE:" + jane,
                  "PRIORITY:" + jane, "EXDATE:" + jane, "EXDATE;VALUE=%s:20260302" % jane, "%s:x" % jane.replace(".", "-"), "BEGIN:%s\nEND:%s" % (jane, jane), "END:" + jane]
        texts = [one("DTSTART:20260302T090000Z\n" + b) for b in bodies]
        texts += [one("DTSTART;TZID=%s:20260302T090000" % jane), one("DTSTART;TZID=%s:20260302T090000" % jane, BERLIN.replace("Europe/Berlin", jane)),
                  one("DTSTART;TZID=%s:20260302T090000" % jane, BERLIN.replace("Europe/Berlin", jane).replace("TZOFFSETTO:+0100", "TZOFFSETTO:" + jane)),
                  one(UTC).replace("VERSION:2.0", "VERSION:" + jane), one(UTC).replace("PRODID:", "METHOD:%s\nPRODID:" % jane), one(UTC).replace("PRODID:", "X-WR-TIMEZONE:%s\nPRODID:" % jane),
                  one(UTC) + "BEGIN:%s\n" % jane]
        plain = save(one("DTSTART:20260303T090000Z"))
        for text in texts:
            path = save(text)
            for args in (["check", path], ["fix", path, "--drop-method"], ["expand", path, "--from", "2026-03-01"], ["diff", plain, path]):
                for tail in ([], ["--json"]):
                    _, out, err = run(*args, *tail)
                    self.assertNotIn("jane", (out + err).lower(), (args[0], text))

    def test_rules_written_differently_with_the_same_dates(self):
        base = "DTSTART;TZID=America/New_York:20260302T090000\n"
        for x, y in (("RRULE:FREQ=WEEKLY;INTERVAL=2", "RRULE:FREQ=WEEKLY;INTERVAL=2;WKST=SU"), ("RRULE:FREQ=DAILY;INTERVAL=7", "RRULE:FREQ=WEEKLY"),
                     ("RRULE:FREQ=DAILY;BYDAY=MO,TU,WE,TH,FR", "RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"), ("RRULE:FREQ=HOURLY\nLOCATION:x", "LOCATION:x\nRRULE:FREQ=HOURLY")):
            self.assertEqual(run_json("diff", save(one(base + x, NEW_YORK)), save(one(base + y, NEW_YORK)))[0], 0, (x, y))
        for x, y in (("FREQ=WEEKLY;INTERVAL=2;BYDAY=SU,MO", "FREQ=WEEKLY;INTERVAL=2;BYDAY=SU,MO;WKST=SU"), ("FREQ=DAILY;INTERVAL=7", "FREQ=WEEKLY;COUNT=5000"), ("FREQ=HOURLY", "FREQ=HOURLY;INTERVAL=2")):
            self.assertNotEqual(run_json("diff", save(one(base + "RRULE:" + x, NEW_YORK)), save(one(base + "RRULE:" + y, NEW_YORK)))[0], 0, (x, y))


def zone_text(tzid, extra, *parts):
    body = "".join("BEGIN:%s\nDTSTART:%s\nRRULE:%s\nTZOFFSETFROM:%s\nTZOFFSETTO:%s\nEND:%s\n" % (p + (p[0],)) for p in parts)
    return "BEGIN:VTIMEZONE\nTZID:%s\n%s%sEND:VTIMEZONE\n" % (tzid, extra, body)


class VendorStyles(unittest.TestCase):
    """Files shaped like common exports. Ordinary events in them must be certain."""
    GOOGLE = zone_text("America/New_York", "X-LIC-LOCATION:America/New_York\n", ("DAYLIGHT", "19700308T020000", "FREQ=YEARLY;BYMONTH=3;BYDAY=2SU", "-0500", "-0400"),
                       ("STANDARD", "19701101T020000", "FREQ=YEARLY;BYMONTH=11;BYDAY=1SU", "-0400", "-0500"))
    EXCHANGE = zone_text("%s", "", ("STANDARD", "16010101T020000", "FREQ=YEARLY;INTERVAL=1;BYDAY=1SU;BYMONTH=11", "-0400", "-0500"),
                         ("DAYLIGHT", "16010101T020000", "FREQ=YEARLY;INTERVAL=1;BYDAY=2SU;BYMONTH=3", "-0500", "-0400"))
    APPLE = zone_text("Europe/Berlin", "", ("DAYLIGHT", "19810329T020000", "FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU", "+0100", "+0200"),
                      ("STANDARD", "19961027T030000", "FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU", "+0200", "+0100"))
    SERIES = "DTSTART;TZID=%s:20260302T090000\nDTEND;TZID=%s:20260302T100000\nRRULE:FREQ=WEEKLY;%sBYDAY=MO\nEXDATE;TZID=%s:20260316T090000"
    MOVED = "RECURRENCE-ID;TZID=%s:20260309T090000\nDTSTART;TZID=%s:20260310T090000\nDTEND;TZID=%s:20260310T100000"

    def test_no_doubts(self):
        for tzid, zone, wkst, head in (("America/New_York", self.GOOGLE, "WKST=SU;", "PRODID:-//Google Inc//Google Calendar 70.9054//EN\nVERSION:2.0\nCALSCALE:GREGORIAN\nMETHOD:PUBLISH\nX-WR-TIMEZONE:America/New_York\n"),
                                       ("Eastern Standard Time", self.EXCHANGE % "Eastern Standard Time", "INTERVAL=1;WKST=SU;", "METHOD:PUBLISH\nPRODID:Microsoft Exchange Server 2010\nVERSION:2.0\n"),
                                       ("Europe/Berlin", self.APPLE, "", "CALSCALE:GREGORIAN\nPRODID:-//Apple Inc.//macOS 15.0//EN\nVERSION:2.0\n")):
            text = calendar(zone, event(self.SERIES % (tzid, tzid, wkst, tzid)), event(self.MOVED % (tzid, tzid, tzid)),
                            event("DTSTART;VALUE=DATE:20260401\nDTEND;VALUE=DATE:20260402", uid="b"), event("DTSTART:20260402T090000Z\nDTEND:20260402T100000Z", uid="c"), head=head)
            path = save(text)
            for zones in ("auto", "file", "system"):
                code, got = run_json("expand", path, "--from", "2026-02-01", "--to", "2026-12-31", "--zones", zones)
                self.assertEqual((code, [o for o in got["occurrences"] if not o["certain"]]), (0, []), (tzid, zones))
                self.assertGreater(got["total"], 40)
            _, got = run_json("check", path)
            self.assertEqual([f for f in got["findings"] if f["severity"] not in ("note",)], [], tzid)


if __name__ == "__main__":
    unittest.main()
