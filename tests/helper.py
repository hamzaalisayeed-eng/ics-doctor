"""Shared test set-up: a small made-up time zone database, so results do not depend on the machine."""
import atexit
import contextlib
import io
import json
import os
import shutil
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(os.path.dirname(HERE), "skills", "ics-doctor", "scripts")
TMP = tempfile.mkdtemp(prefix="icsd-test-")
atexit.register(shutil.rmtree, TMP, ignore_errors=True)

# POSIX rules, valid for every year. These are today's rules for the real places of the same names.
RULES = {"America/New_York": "EST5EDT,M3.2.0,M11.1.0", "America/Denver": "MST7MDT,M3.2.0,M11.1.0",
         "America/Los_Angeles": "PST8PDT,M3.2.0,M11.1.0", "Europe/Berlin": "CET-1CEST,M3.5.0,M10.5.0/3",
         "Europe/London": "GMT0BST,M3.5.0/1,M10.5.0", "Asia/Tokyo": "JST-9", "Asia/Kolkata": "IST-5:30",
         "Asia/Jerusalem": "IST-2IDT,M3.4.4/26,M10.5.0", "Australia/Sydney": "AEST-10AEDT,M10.1.0,M4.1.0/3", "UTC": "UTC0", "EST": "EST5"}


def tzif(rule):
    name = rule.split("-")[0].rstrip("0123456789:") if "-" in rule.split(",")[0] else "".join(c for c in rule[:3])
    block = b"TZif2" + b"\0" * 15 + struct.pack(">6l", 0, 0, 0, 0, 1, len(name) + 1) + struct.pack(">lbB", 0, 0, 0) + name.encode() + b"\0"
    return block + block + b"\n" + rule.encode() + b"\n"


ZONES = os.path.join(TMP, "zoneinfo")
for key, rule in RULES.items():
    path = os.path.join(ZONES, *key.split("/"))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(tzif(rule))
os.environ["PYTHONTZPATH"] = ZONES
os.environ["ICS_DOCTOR_STATE"] = os.path.join(TMP, "state")
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.makedirs(os.environ["ICS_DOCTOR_STATE"])
open(os.path.join(os.environ["ICS_DOCTOR_STATE"], "tips-shown"), "w").close()
import zoneinfo  # noqa: E402
zoneinfo.reset_tzpath([ZONES])
zoneinfo.ZoneInfo.clear_cache()
sys.path.insert(0, SCRIPTS)
import ics_doctor  # noqa: E402
import icsd_core as core  # noqa: E402

# New York as RFC 5545 section 3.6.5 defines it, with the rules in force in each period.
NEW_YORK = """BEGIN:VTIMEZONE
TZID:America/New_York
BEGIN:DAYLIGHT
DTSTART:19870405T020000
RRULE:FREQ=YEARLY;BYMONTH=4;BYDAY=1SU;UNTIL=20060402T070000Z
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
TZNAME:EDT
END:DAYLIGHT
BEGIN:STANDARD
DTSTART:19671029T020000
RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU;UNTIL=20061029T060000Z
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
TZNAME:EST
END:STANDARD
BEGIN:DAYLIGHT
DTSTART:20070311T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=2SU
TZOFFSETFROM:-0500
TZOFFSETTO:-0400
TZNAME:EDT
END:DAYLIGHT
BEGIN:STANDARD
DTSTART:20071104T020000
RRULE:FREQ=YEARLY;BYMONTH=11;BYDAY=1SU
TZOFFSETFROM:-0400
TZOFFSETTO:-0500
TZNAME:EST
END:STANDARD
END:VTIMEZONE
"""
BERLIN = """BEGIN:VTIMEZONE
TZID:Europe/Berlin
BEGIN:DAYLIGHT
DTSTART:19810329T020000
RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU
TZOFFSETFROM:+0100
TZOFFSETTO:+0200
END:DAYLIGHT
BEGIN:STANDARD
DTSTART:19961027T030000
RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU
TZOFFSETFROM:+0200
TZOFFSETTO:+0100
END:STANDARD
END:VTIMEZONE
"""


def crlf(text):
    return text.replace("\n", "\r\n").encode("utf-8")


def event(body, uid="a", stamp="20260101T000000Z", title="Meeting"):
    lines = ["BEGIN:VEVENT"] + (["UID:" + uid] if uid else []) + (["DTSTAMP:" + stamp] if stamp else []) + (["SUMMARY:" + title] if title else [])
    return "\n".join(lines) + "\n" + body.strip("\n") + "\nEND:VEVENT\n"


def calendar(*parts, head="VERSION:2.0\nPRODID:-//test//EN\n"):
    return "BEGIN:VCALENDAR\n" + head + "".join(parts) + "END:VCALENDAR\n"


_n = [0]


def save(data, name=None):
    _n[0] += 1
    path = os.path.join(TMP, name or "f%d.ics" % _n[0])
    with open(path, "wb") as f:
        f.write(crlf(data) if isinstance(data, str) else data)
    return path


def run(*args):
    """(exit code, stdout, stderr) of one command, in this process."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = ics_doctor.main(list(args))
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


def run_json(*args):
    code, out, err = run(*args, "--json")
    return code, json.loads(out)


def codes(text, *extra):
    """The set of finding codes for a calendar."""
    _, result = run_json("check", save(text), *extra)
    return {f["code"] for f in result["findings"]}
