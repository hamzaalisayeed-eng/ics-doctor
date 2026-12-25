import json
import os
import subprocess
import sys
import unittest

import helper
from helper import BERLIN, NEW_YORK, calendar, codes, event
from test_check import NY, RICH, TRIGGERS, UTC, one

FIXED_BY_DEFAULT = """UTF16 BOM LINE_ENDINGS LONG_LINE SPLIT_CHARACTER BLANK_LINE BAD_LINE CONTROL_CHARACTER VERSION PRODID_MISSING UID_MISSING DTSTAMP_MISSING
DTSTAMP_NOT_UTC DUPLICATE_EVENT BAD_DATE DATE_WITHOUT_VALUE VALUE_MISMATCH ALLDAY_END_SAME END_SAME END_AND_DURATION TZID_NOT_DEFINED WINDOWS_ZONE ZONE_NAME
TZID_ON_DATE ZONE_BROKEN UNTIL_FORM EXDATE_FORM RECURRENCE_ID_FORM ADDRESS_FORM UNESCAPED_TEXT""".split()
WITH_OPTION = {"NOT_UTF8": ["--encoding", "cp1252"], "DUPLICATE_UID": ["--new-uids"], "UTC_MIDNIGHT": ["--midnight-to-allday"],
               "TZID_UNKNOWN": ["--map-tz", "Customized Time Zone=Europe/Berlin"], "WINDOWS_ZONE_DEFINED": ["--map-tz", "W. Europe Standard Time=Europe/Berlin"],
               "FIXED_ZONE": ["--map-tz", "EST=America/New_York"], "TZID_ON_UTC": ["--z-with-tzid", "local"], "ZONE_DISAGREES": ["--refresh-zones"],
               "FLOATING_TIME": ["--floating-tz", "Asia/Tokyo"], "METHOD_INCOMPLETE": ["--drop-method"], "METHOD_MIXED_UIDS": ["--drop-method"]}
_n = [0]


def new_name(ext="ics"):
    _n[0] += 1
    return os.path.join(helper.TMP, "new%d.%s" % (_n[0], ext))


def fix(text, *options):
    source, target = helper.save(text), new_name()
    with open(source, "rb") as f:
        before = f.read()
    code, got = helper.run_json("fix", source, "--out", target, *options)
    with open(source, "rb") as f:
        assert f.read() == before, "the original was changed"
    with open(target, "rb") as f:
        return code, got, f.read()


class Fix(unittest.TestCase):
    def test_each_repair_removes_its_finding_and_is_stable(self):
        cases = {c: [] for c in FIXED_BY_DEFAULT}
        cases.update(WITH_OPTION)
        for code, options in cases.items():
            with self.subTest(code):
                _, got, data = fix(TRIGGERS[code], *options)
                self.assertTrue(got["changes"])
                self.assertNotIn(code, codes(data))
                self.assertFalse(codes(data) - {f["code"] for f in helper.run_json("check", helper.save(TRIGGERS[code]))[1]["findings"]}, "a new problem appeared")
                _, again, second = fix(data)
                self.assertEqual((again["changes"], second), ([], data))

    def test_line_format(self):
        _, _, data = fix(one(UTC + "DESCRIPTION:" + "\u6771\u4eac\U0001f600" * 60))
        for line in data.split(b"\r\n"):
            self.assertLessEqual(len(line), 75)
            line.decode("utf-8")
        self.assertNotIn(b"\n", data.replace(b"\r\n", b""))
        self.assertIn("\u6771\u4eac\U0001f600" * 60, data.replace(b"\r\n ", b"").decode("utf-8"))

    def test_untouched_content_survives(self):
        source = "\r\n".join(p for line in RICH.splitlines() for p in helper.core.fold(line)).encode("utf-8") + b"\r\n"
        _, got, data = fix(source)
        self.assertEqual((got["changes"], data), ([], source))

    def test_reports_effect_on_schedule(self):
        _, got, _ = fix(TRIGGERS["EXDATE_FORM"])
        self.assertIn("no longer happens: 2026-03-09 09:00", got["effect_on_events"][0]["details"][0])
        _, got, _ = fix(TRIGGERS["LONG_LINE"])
        self.assertEqual(got["effect_on_events"], [])

    def test_undecided_things_are_left_and_reported(self):
        for code in ("TZID_ON_UTC", "DUPLICATE_UID", "TZID_UNKNOWN", "END_BEFORE_START", "REPEATED_PROPERTY"):
            status, got, data = fix(TRIGGERS[code])
            self.assertIn(code, {f["code"] for f in got["remaining"]})
            self.assertEqual(status, 1)

    def test_until_on_an_occurrence_needs_a_decision(self):
        text = one(NY + "RRULE:FREQ=WEEKLY;UNTIL=20260316", NEW_YORK)
        self.assertIn("UNTIL_FORM", codes(fix(text)[2]))
        for choice, last in (("include", "2026-03-16T09:00:00"), ("exclude", "2026-03-09T09:00:00")):
            data = fix(text, "--until-day", choice)[2]
            self.assertNotIn("UNTIL_FORM", codes(data))
            _, got = helper.run_json("expand", helper.save(data), "--from", "2026-03-01")
            self.assertEqual(got["occurrences"][-1]["start"], last)

    def test_broken_text_is_rejoined_in_order(self):
        text = one(UTC + "DESCRIPTION:Agenda\n1) hello; world\nZoom: https://example.com\n(end)\nLOCATION:Here")
        data = fix(text)[2]
        self.assertIn(b"DESCRIPTION:Agenda\\n1) hello\\; world\\nZoom: https://example.com\\n(end)\r\nLOCATION:Here", data.replace(b"\r\n ", b""))

    def test_text_that_looks_like_properties(self):
        text = one(UTC + "DESCRIPTION:Bring badge.\n\nParking: Lot C, level 2\nContact: ext 4411\nCLASS:PUBLIC")
        self.assertIn("BAD_LINE", codes(text))
        self.assertIn(b"DESCRIPTION:Bring badge.\\nParking: Lot C\\, level 2\\nContact: ext 4411\r\nCLASS:PUBLIC", fix(text)[2].replace(b"\r\n ", b""))

    def test_real_extension_properties_are_left_alone(self):
        text = one(UTC + "DESCRIPTION:Hello\nVENDOR-THING:1\nContact:Joe")
        self.assertNotIn("BAD_LINE", codes(text))
        self.assertIn(b"VENDOR-THING:1\r\nContact:Joe\r\n", fix(text)[2])

    def test_match_by_day(self):
        text = calendar(NEW_YORK, event(NY + "RRULE:FREQ=WEEKLY;COUNT=4\nEXDATE;TZID=America/New_York:20260309T000000"),
                        event("RECURRENCE-ID;TZID=America/New_York:20260316T080000\nDTSTART;TZID=America/New_York:20260317T090000"))
        self.assertEqual({"EXDATE_WRONG_TIME", "RECURRENCE_ID_UNMATCHED"} - codes(fix(text)[2]), set())
        data = fix(text, "--match-by-day")[2]
        self.assertFalse({"EXDATE_WRONG_TIME", "RECURRENCE_ID_UNMATCHED"} & codes(data))
        _, got = helper.run_json("expand", helper.save(data), "--from", "2026-03-01")
        self.assertEqual([o["start"][:10] for o in got["occurrences"]], ["2026-03-02", "2026-03-17", "2026-03-23"])

    def test_new_uids_leave_the_schedule_alone(self):
        _, got, _ = fix(TRIGGERS["DUPLICATE_UID"], "--new-uids")
        self.assertEqual([(e["change"], e["title"]) for e in got["effect_on_events"]], [("new-uid", "Other")])

    def test_missing_uid_is_the_same_every_time(self):
        self.assertEqual(*[[line for line in fix(TRIGGERS["UID_MISSING"])[2].splitlines() if line.startswith(b"UID")] for _ in range(2)])

    def test_midnight_series_becomes_all_day(self):
        text = calendar(event("DTSTART:20260302T000000Z\nDTEND:20260303T000000Z\nRRULE:FREQ=WEEKLY;UNTIL=20260330T000000Z\nEXDATE:20260309T000000Z"))
        data = fix(text, "--midnight-to-allday")[2]
        for part in (b"DTSTART;VALUE=DATE:20260302", b"DTEND;VALUE=DATE:20260303", b"UNTIL=20260330\r\n", b"EXDATE;VALUE=DATE:20260309"):
            self.assertIn(part, data)

    def test_dry_run_writes_nothing_and_existing_files_are_safe(self):
        source = helper.save(TRIGGERS["BOM"])
        listing = sorted(os.listdir(helper.TMP))
        self.assertIn("nothing written", helper.run("fix", source)[1])
        self.assertEqual(sorted(os.listdir(helper.TMP)), listing)
        for target in (source, helper.save(b"keep me")):
            with open(target, "rb") as f:
                before = f.read()
            code, _, err = helper.run("fix", source, "--out", target)
            self.assertEqual(code, 2)
            self.assertIn("already exists", err)
            with open(target, "rb") as f:
                self.assertEqual(f.read(), before)

    def test_refuses_damaged_structure_and_unknown_encoding(self):
        for code in ("UNBALANCED", "NOT_UTF8", "OUTSIDE_CALENDAR"):
            target = new_name()
            self.assertEqual(helper.run("fix", helper.save(TRIGGERS[code]), "--out", target)[0], 2)
            self.assertFalse(os.path.exists(target))
        self.assertEqual(helper.run("fix", helper.save(TRIGGERS["BOM"]), "--floating-tz", "Mars/Base")[0], 2)
        self.assertEqual(helper.run("fix", helper.save(TRIGGERS["BOM"]), "--map-tz", "nonsense")[0], 2)


def make(spec, *options):
    path = helper.save(json.dumps(spec).encode("utf-8"), "spec%d.json" % len(os.listdir(helper.TMP)))
    target = new_name()
    code, out, err = helper.run("make", path, "--out", target, *options)
    return code, err, target


class Make(unittest.TestCase):
    GOOD = {"name": "Team", "zone": "America/New_York", "events": [
        {"title": "Stand-up; daily, caf\u00e9", "start": "2026-03-02T09:00", "minutes": 15, "location": "Room 4\nFloor 2", "reminder_minutes": 10,
         "repeat": {"every": "week", "on": ["MO", "WE"], "until": "2026-03-25"}, "skip": ["2026-03-09"],
         "changes": [{"occurrence": "2026-03-11", "start": "2026-03-12T10:00"}, {"occurrence": "2026-03-16", "cancelled": True}]},
        {"title": "Offsite", "start": "2026-04-01", "last_day": "2026-04-03"},
        {"title": "Payday", "start": "2026-01-31", "repeat": {"every": "month", "days": [-1], "count": 3}},
        {"title": "Call", "start": "2026-03-05T17:00", "end": "2026-03-05T18:00", "zone": "Europe/Berlin"},
        {"title": "Lunch", "start": "2026-03-05T12:00", "minutes": 30, "zone": "floating"}]}

    def test_good_spec(self):
        code, err, target = make(self.GOOD)
        self.assertEqual((code, err), (0, ""))
        code, got = helper.run_json("check", target)
        self.assertEqual([f["code"] for f in got["findings"] if f["severity"] != "note" and f["code"] != "FLOATING_TIME"], [])
        _, got = helper.run_json("expand", target, "--from", "2026-01-01", "--to", "2026-12-31")
        dates = [(o["start"], o["title"][:5]) for o in got["occurrences"] if not o["cancelled"]]
        self.assertEqual(dates, [("2026-01-31", "Payda"), ("2026-02-28", "Payda"), ("2026-03-02T09:00:00", "Stand"), ("2026-03-04T09:00:00", "Stand"),
                                 ("2026-03-05T12:00:00", "Lunch"), ("2026-03-05T17:00:00", "Call"), ("2026-03-12T10:00:00", "Stand"), ("2026-03-18T09:00:00", "Stand"),
                                 ("2026-03-23T09:00:00", "Stand"), ("2026-03-25T09:00:00", "Stand"), ("2026-03-31", "Payda"), ("2026-04-01", "Offsi")])
        with open(target, "rb") as f:
            data = f.read()
        for part in (b"DTEND;VALUE=DATE:20260404", b"SUMMARY:Stand-up\\; daily\\, caf", b"Room 4\\nFloor 2", b"TZID:Europe/Berlin", b"UNTIL=20260326T035959Z"):
            self.assertIn(part, data)

    def test_same_spec_same_uids(self):
        uids = []
        for _ in range(2):
            with open(make(self.GOOD)[2], "rb") as f:
                uids.append([line for line in f.read().splitlines() if line.startswith(b"UID")])
        self.assertEqual(*uids)

    def test_refusals(self):
        base = {"title": "x", "start": "2026-03-02T09:00", "zone": "America/New_York"}
        week = {"every": "week"}
        for change, words in (({"zone": None}, "no zone"), ({"zone": "Mars/Base"}, "not a known name"), ({"zone": "Eastern Standard Time"}, "America/New_York"),
                              ({"start": "2026-03-08T02:30"}, "does not exist"), ({"start": "2026-02-30"}, "not a real date"), ({"start": "2026-03-02T09:00Z"}, "must look like"),
                              ({"end": "2026-03-02T08:00"}, "after the start"), ({"end": "2026-03-02T10:00", "minutes": 5}, "only one"), ({"color": "red"}, "unknown keys"),
                              ({"repeat": {"every": "week", "on": ["TU"]}}, "not one of the repeating dates"), ({"repeat": week, "skip": ["2026-03-10"]}, "not an occurrence"),
                              ({"start": "2026-01-31T09:00", "repeat": {"every": "month"}}, "would be skipped"), ({"minutes": True}, "whole number"),
                              ({"start": "2026-03-02", "end": "2026-03-03"}, "last_day"), ({"uid": "a\nATTENDEE:x"}, "plain text"), ({"url": "x\r\nY:1"}, "full address")):
            code, err, target = make({"events": [{**base, **change}]})
            self.assertEqual(code, 2, change)
            self.assertIn(words, err)
            self.assertFalse(os.path.exists(target))

    def test_text_cannot_inject_lines(self):
        _, _, target = make({"events": [{"title": "a\r\nBEGIN:VALARM\x00", "start": "2026-03-02"}]})
        with open(target, "rb") as f:
            self.assertIn(b"SUMMARY:a\\nBEGIN:VALARM\r\n", f.read())


class Diff(unittest.TestCase):
    def diff(self, a, b, *options):
        return helper.run_json("diff", helper.save(a), helper.save(b), *options)

    def test_same_instant_written_differently_is_the_same(self):
        a = one(NY, NEW_YORK)
        code, got = self.diff(a, one("DTSTART:20260302T140000Z\nDURATION:PT1H", stamp="20270101T000000Z"))
        self.assertEqual((code, got["changes"]), (0, []))

    def test_one_occurrence_and_text(self):
        a = one(NY + "RRULE:FREQ=WEEKLY", NEW_YORK)
        b = one(NY + "RRULE:FREQ=WEEKLY\nEXDATE;TZID=America/New_York:20260309T090000\nLOCATION:Hall\nSEQUENCE:1", NEW_YORK)
        code, got = self.diff(a, b)
        self.assertEqual((code, len(got["changes"])), (1, 1))
        self.assertEqual(got["changes"][0]["details"], ["no longer happens: 2026-03-09 09:00 America/New_York (60 min)", "LOCATION changed"])

    def test_moved_added_removed_new_uid(self):
        a = calendar(event(UTC), event(UTC, uid="b", title="Old"), event(UTC, uid="c", title="Same"))
        b = calendar(event(UTC.replace("T09", "T08").replace("T10", "T09")), event(UTC, uid="d", title="New"), event(UTC, uid="e", title="Same"))
        _, got = self.diff(a, b)
        self.assertEqual({(c["change"], c["title"]) for c in got["changes"]}, {("changed", "Meeting"), ("removed", "Old"), ("added", "New"), ("new-uid", "Same")})
        self.assertIn("SEQUENCE was not raised", str(got["changes"]))

    def test_a_file_equals_itself(self):
        for code, text in TRIGGERS.items():
            if code not in ("BIG_FILE", "UNBALANCED", "NO_EVENTS"):
                self.assertEqual(self.diff(text, text)[1]["changes"], [], code)

    def test_unknown_is_exit_3(self):
        code, got = self.diff(one(UTC + "RRULE:FREQ=HOURLY;COUNT=2"), one(UTC + "RRULE:FREQ=HOURLY;COUNT=3"))
        self.assertEqual((code, got["changes"][0]["change"]), (3, "unknown"))


class Documentation(unittest.TestCase):
    def test_readme_example_is_real_output(self):
        root = os.path.dirname(helper.HERE)
        with open(os.path.join(root, "README.md"), encoding="utf-8") as f:
            text = f.read().split("\n```\n")[1]
        path = os.path.join(root, "examples", "standup.ics")
        shown = helper.run("check", path)[1] + helper.run("expand", path, "--from", "2026-03-01", "--to", "2026-03-31", "--zone", "Europe/Berlin")[1]
        for line in text.splitlines():
            if line and not line.startswith("$"):
                self.assertIn(line.replace("standup.ics", path) if line.startswith("standup.ics") else line, shown)

    def test_make_reference_example_works(self):
        with open(os.path.join(os.path.dirname(helper.SCRIPTS), "references", "make.md"), encoding="utf-8") as f:
            spec = json.loads(f.read().split("```json\n")[1].split("```")[0])
        self.assertEqual(make(spec)[0], 0)


class CommandLine(unittest.TestCase):
    def test_real_process_with_accents_and_spaces(self):
        path = helper.save(one(UTC, title="Caf\u00e9 \u6771\u4eac"), "my caf\u00e9 file.ics")
        p = subprocess.run([sys.executable, os.path.join(helper.SCRIPTS, "ics_doctor.py"), "expand", path, "--from", "2026-03-01"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual((p.returncode, p.stderr), (0, b""))
        self.assertIn("Caf\u00e9 \u6771\u4eac", p.stdout.decode("utf-8"))

    def test_tips_once_and_on_stderr_only(self):
        env = dict(os.environ, ICS_DOCTOR_STATE=os.path.join(helper.TMP, "fresh"))
        runs = [subprocess.run([sys.executable, os.path.join(helper.SCRIPTS, "ics_doctor.py"), "check", "--json", helper.save(one(UTC))], stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, timeout=60)
                for _ in range(2)]
        self.assertIn(b"tips", runs[0].stderr)
        self.assertEqual(runs[1].stderr, b"")
        self.assertEqual([json.loads(r.stdout)["exit"] for r in runs], [0, 0])

    def test_bad_input(self):
        for data in (b"", b"PK\x03\x04rest", b"\xff\xfe\x00", b"hello", b"BEGIN:X\r\n" * 50, b"\x00" * 100, b"BEGIN:VCALENDAR"):
            for args in (["check"], ["expand", "--from", "2026-01-01"], ["fix"]):
                code, _, _ = helper.run(args[0], helper.save(data), *args[1:])
                self.assertIn(code, (1, 2, 3), (data[:20], args))
        self.assertEqual(helper.run("check", os.path.join(helper.TMP, "missing.ics"))[0], 2)

    def test_web_page_saved_as_calendar(self):
        code, _, err = helper.run("check", helper.save(b"<!DOCTYPE html><html>Sign in</html>"))
        self.assertEqual(code, 2)
        self.assertIn("web page", err)

    def test_output_is_safe_to_print(self):
        text = one(UTC + "LOCATION:x", title="a\x1b[31mred\u202e")
        for args in (["check"], ["expand", "--from", "2026-03-01"], ["fix"]):
            out = helper.run(args[0], helper.save(text), *args[1:])[1]
            self.assertNotIn("\x1b", out)
            self.assertNotIn("\u202e", out)

    def test_extreme_dates_do_not_crash(self):
        for body in ("DTSTART;TZID=America/New_York:00010101T000000", "DTSTART;TZID=Asia/Tokyo:00010101T000000\nRRULE:FREQ=DAILY;UNTIL=00010105T000000Z",
                     "DTSTART;TZID=America/New_York:99991231T235959\nRRULE:FREQ=YEARLY\nDURATION:P9999W", "DTSTART;VALUE=DATE:99991231\nRRULE:FREQ=DAILY",
                     "DTSTART;VALUE=DATE:99991231\nDTEND;VALUE=DATE:99991231"):
            path = helper.save(one(body, NEW_YORK))
            for args in (["check", path], ["expand", path, "--from", "9999-01-01", "--to", "9999-12-01"], ["expand", path, "--from", "0001-01-01", "--to", "0001-02-01"],
                         ["fix", path], ["diff", path, helper.save(one(UTC))]):
                self.assertIn(helper.run(*args)[0], (0, 1, 2, 3), (body, args[0]))


if __name__ == "__main__":
    unittest.main()
