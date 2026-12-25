#!/usr/bin/env python3
"""Find out why a calendar file imports wrong, see what it really schedules, and repair it.

  check FILE            findings with a code, a line, the reason and the fix
  expand FILE --from D  the real list of occurrences, with clock changes marked
  fix FILE              list safe repairs; --out NEW.ics writes them to a new file
  make SPEC.json --out  build a correct calendar from a short description
  diff OLD NEW          what changed in the schedule, ignoring how it is written
  codes [CODE]          explain findings
  doctor | tips         check this machine | show the first-use tips again

Exit codes: 0 fine, 1 problems or differences found, 2 bad input or refused, 3 something could not be established.
"""
import argparse
import datetime as dt
import json
import os
import sys
import tempfile

sys.dont_write_bytecode = True
import icsd_core as core
import icsd_events as ev
import icsd_tz as tz
from icsd_check import check
from icsd_codes import CODES
from icsd_diff import diff
from icsd_fix import Options, fixed_copy
from icsd_make import make

VERSION = "1.0.0"
DAY = dt.timedelta(days=1)


def emit(data):
    print(json.dumps(data, indent=2, ensure_ascii=False))


def count_line(findings):
    n = {}
    for f in findings:
        n[f.severity] = n.get(f.severity, 0) + 1
    return ", ".join("%d %s%s" % (n[s], s, "" if n[s] == 1 or s == "unknown" else "s") for s in ("error", "warning", "unknown", "note") if s in n) or "no findings"


def verdict(findings):
    levels = {f.severity for f in findings}
    return 1 if levels & {"error", "warning"} else 3 if "unknown" in levels else 0


def show_findings(findings, indent="", limit=8):
    """Group by code, so a file with one mistake in 500 events stays readable."""
    groups = {}
    for f in findings:
        groups.setdefault((f.severity, f.code), []).append(f)
    for (level, code), items in groups.items():
        _, why, cure = CODES[code]
        print("%s%s %s (%d)" % (indent, level.upper(), code, len(items)))
        for f in items[:limit]:
            print("%s  %s%s%s" % (indent, "line %d: " % f.line if f.line else "", f.message, "  [%s]" % f.event if f.event else ""))
        if len(items) > limit:
            print("%s  ... and %d more (--json lists all)" % (indent, len(items) - limit))
        print("%s  Why: %s" % (indent, why))
        print("%s  Fix: %s" % (indent, cure))


# --- commands ---------------------------------------------------------------------------------------------

def cmd_check(a):
    findings = check(core.read_document(a.file), a.zones)
    if a.json:
        emit({"file": a.file, "exit": verdict(findings), "summary": count_line(findings), "findings": [f.as_dict() for f in findings]})
    else:
        print("%s: %s" % (a.file, count_line(findings)))
        show_findings(findings)
        if not findings:
            print("None of the checks found a problem. They cover the format, identity, times, zones, repeats and reminders, not every rule of RFC 5545.")
            print("'expand' shows the dates the file schedules, which only you can compare with what was meant.")
    return verdict(findings)


def day(text):
    try:
        return dt.datetime.strptime(text, "%Y-%m-%d")
    except ValueError:
        raise argparse.ArgumentTypeError("%r is not a date like 2026-03-01" % text)


def offset_text(delta):
    minutes = int(delta.total_seconds() // 60)
    return "%s%02d:%02d" % ("-" if minutes < 0 else "+", abs(minutes) // 60, abs(minutes) % 60)


def view(o, zone):
    """(start, end, shown zone or None) in the reader's zone; dates and floating times stay as they are."""
    if o.utc is None:
        return o.local, o.end_local, None
    if zone is None:
        return o.local, o.end_local, o.zone
    return zone.from_utc(o.utc), zone.from_utc(o.end_utc), zone


def cmd_expand(a):
    doc = core.read_document(a.file)
    zone = tz.named_zone(a.zone) if a.zone else None
    first, last = a.first, (a.to or a.first + 89 * DAY) + DAY
    if last <= first:
        raise core.IcsError("--to is before --from")
    rows, refused, others = [], [], 0
    now = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    for cal in doc.calendars:
        resolver = tz.Resolver(cal, a.zones)
        others += len(cal.children("VTODO")) + len(cal.children("VJOURNAL"))
        for s in ev.group(cal):
            name = ev.series_title(s)
            if (a.uid and s.uid != a.uid) or (a.title and a.title.lower() not in name.lower()):
                continue
            try:
                found, _ = ev.expand_series(s, resolver, last + 2 * DAY, first)
            except (ev.Refused, ValueError) as e:
                refused.append({"uid": s.uid or None, "title": name, "line": (s.master or s.overrides[0]).line, "reason": str(e)})
                continue
            for o in found:
                start, end, shown = view(o, zone)
                if start < last and (end > first or start >= first):
                    ev.zone_doubts(o, resolver, now)
                    rows.append((start, end, shown, o, s.uid))
    rows.sort(key=lambda r: (r[3].utc or r[0], r[0]))
    total, rows = len(rows), rows[:a.limit]
    unsure = [r for r in rows if not r[3].sure]
    status = 3 if refused or total > len(rows) or unsure or doc.problems or doc.odd.get("not-utf8") else 0
    if a.json:
        emit({"file": a.file, "from": str(first.date()), "to": str((last - DAY).date()), "zone": zone.name if zone else None, "exit": status,
              "total": total, "truncated": total > len(rows), "refused": refused, "structure_problems": len(doc.problems),
              "occurrences": [row_json(r) for r in rows]})
        return status
    print("%s, %s to %s, %s" % (a.file, first.date(), (last - DAY).date(), "times in " + zone.name if zone else "times in each event's own zone"))
    offsets = {}
    for start, end, shown, o, _ in rows:
        now = shown.offset(o.utc) if shown else None
        for z in {z.name: z for z in (o.zone, shown) if z and o.utc is not None}.values():
            offset, before = z.offset(o.utc), offsets.get(z.name)
            if before is not None and before != offset:
                print("  -- clocks changed in %s: UTC%s -> UTC%s" % (core.mask(core.clean(z.name)), offset_text(before), offset_text(offset)))
            offsets[z.name] = offset
        print("  " + row_text(start, end, shown, now, o))
        for note in o.notes:
            print("      %s %s" % ("note:" if o.sure else "UNSURE:", note))
    if not rows:
        print("  no occurrences in this period")
    if total > len(rows):
        print("  ... %d more not shown (--limit)" % (total - len(rows)))
    for r in refused:
        print("  NOT EXPANDED: %s (line %d): %s" % (r["title"], r["line"], r["reason"]))
    if doc.problems:
        print("  INCOMPLETE: the file's structure is damaged, so events may be missing. Run check.")
    if others:
        print("  %d to-do or journal entries are not listed" % others)
    return status


def row_text(start, end, shown, offset, o):
    if o.kind == "date":
        last = end - DAY
        when = start.strftime("%a %Y-%m-%d") + (" to " + last.strftime("%a %Y-%m-%d") if last > start else "") + "  all day"
    else:
        finish = end.strftime("%H:%M") if end.date() == start.date() else end.strftime("%a %Y-%m-%d %H:%M")
        when = start.strftime("%a %Y-%m-%d %H:%M") + ("-" + finish if end != start else "")
        if shown is None:
            when += "  floating (no zone)"
        else:
            when += "  %s UTC%s" % (core.mask(core.clean(shown.name)), offset_text(offset))
            if o.end_zone is not None and shown is o.zone and o.end_zone.name != o.zone.name:
                when += " (end is in %s)" % core.mask(core.clean(o.end_zone.name))
    marks = (["cancelled"] if o.cancelled else []) + (["changed from %s" % o.original] if o.changed else [])
    return "%s  %s%s" % (when, core.title(o.comp), "  <%s>" % "; ".join(marks) if marks else "")


def row_json(r):
    start, end, shown, o, uid = r
    if o.kind == "date":
        start, end = start.date(), end.date()
    return {"title": core.title(o.comp, 200), "uid": uid or None, "line": o.comp.line, "kind": o.kind,
            "start": start.isoformat(), "end": end.isoformat(), "zone": core.mask(shown.name) if shown else None,
            "zone_source": o.zone.source if o.zone else None, "offset": offset_text(shown.offset(o.utc)) if shown else None,
            "start_utc": o.utc.isoformat() + "Z" if o.utc else None, "end_utc": o.end_utc.isoformat() + "Z" if o.utc else None,
            "certain": o.sure, "cancelled": o.cancelled, "changed_from": str(o.original) if o.changed else None, "notes": o.notes}


def write_new(path, data, force=False):
    """Create a file in one step. Never replaces an existing one unless asked."""
    if os.path.lexists(path) and not force:
        raise core.IcsError("%s already exists; choose a new name" % path)
    folder = os.path.dirname(os.path.abspath(path))
    try:
        fd, temp = tempfile.mkstemp(prefix=".ics-doctor-", dir=folder)
    except OSError as e:
        raise core.IcsError("cannot write in %s: %s" % (folder, e.strerror))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(temp, 0o666 & ~mask)
        if force:
            os.replace(temp, path)
        else:
            try:
                os.link(temp, path)         # fails if the name was taken meanwhile
            except FileExistsError:
                raise core.IcsError("%s already exists; choose a new name" % path)
            except (OSError, NotImplementedError):
                if os.path.lexists(path):
                    raise core.IcsError("%s already exists; choose a new name" % path)
                os.replace(temp, path)      # file systems without hard links
    except OSError as e:
        raise core.IcsError("cannot write %s: %s" % (path, e.strerror))
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def pairs(items):
    out = {}
    for item in items or []:
        old, eq, new = item.rpartition("=")
        if not eq or not old or not new:
            raise core.IcsError("--map-tz needs OLD=NEW, for example \"Eastern Standard Time=America/New_York\"")
        out[old] = new
    return out


def cmd_fix(a):
    if a.encoding:
        core.check_encoding(a.encoding)
    doc = core.read_document(a.file, encoding=a.encoding)
    before = check(doc, a.zones)
    o = Options(encoding=a.encoding, map_tz=pairs(a.map_tz), floating_tz=a.floating_tz, z_with_tzid=a.z_with_tzid, until_day=a.until_day,
                new_uids=a.new_uids, refresh_zones=a.refresh_zones, drop_method=a.drop_method, midnight_to_allday=a.midnight_to_allday, match_by_day=a.match_by_day)
    new, changes = fixed_copy(doc, o)
    data = core.serialise(new.calendars)
    reread = core.parse_document(data)
    after = check(reread, a.zones)
    effect = diff(doc, reread, a.zones)
    if a.out:
        write_new(a.out, data)
    status = verdict(after)
    if a.json:
        emit({"file": a.file, "written": a.out, "exit": status, "changes": [c.as_dict() for c in changes], "effect_on_events": effect, "compared_until": str(effect.limit) if effect.limit else None,
              "before": count_line(before), "remaining": [f.as_dict() for f in after]})
        return status
    print("%s: %d repair%s%s" % (a.file, len(changes), "" if len(changes) == 1 else "s", "" if a.out else " possible (nothing written; add --out NEW.ics)"))
    for c in changes[:60]:
        print("  %s%s: %s%s" % ("line %d " % c.line if c.line else "", c.code, c.message, "  [%s]" % c.event if c.event else ""))
    if len(changes) > 60:
        print("  ... and %d more (--json lists all)" % (len(changes) - 60))
    print("Effect on the schedule, compared with how this tool read the original:")
    show_diff(effect, "  no event moves, appears or disappears")
    show_limit(effect)
    left = [f for f in after if f.severity != "note"]
    print("Still open: %s" % count_line(after))
    show_findings(left, "  ", 4)
    if a.out:
        print("Written to %s. The original is unchanged." % a.out)
    return status


def show_diff(entries, nothing):
    for e in entries:
        print("  %s: %s" % (e["change"].upper(), e["title"]))
        for d in e["details"]:
            print("      " + core.clean(d))
    if not entries:
        print(nothing)


def show_limit(result):
    if result.limit:
        print("  Changed series without an end, or ending later, were compared up to %s only." % result.limit)


def cmd_make(a):
    try:
        with open(a.spec, encoding="utf-8-sig") as f:
            spec = json.loads(f.read(core.MAX_BYTES))
    except OSError as e:
        raise core.IcsError("cannot read %s: %s" % (a.spec, e.strerror))
    except (ValueError, RecursionError) as e:
        raise core.IcsError("%s is not valid JSON: %s" % (a.spec, e))
    data, doc = make(spec)
    # A floating time in the description was asked for by name, so it is not a mistake here.
    findings = [f for f in check(doc) if f.severity != "note" and f.code != "FLOATING_TIME"]
    if findings:
        raise core.IcsError("the calendar did not pass its own check, so nothing was written: %s"
                            % "; ".join("%s: %s%s" % (f.code, f.message, " [%s]" % f.event if f.event else "") for f in findings))
    if a.out:
        write_new(a.out, data, a.force)
    preview = []
    resolver = tz.Resolver(doc.calendars[0])
    for s in ev.group(doc.calendars[0]):
        found, ex = ev.expand_series(s, resolver, ev.start_of(s.master).naive() + 400 * DAY)
        preview.append((s, found, ex))
    if a.json:
        emit({"written": a.out, "exit": 0, "events": [{"uid": s.uid, "title": ev.series_title(s), "first_dates": [row_json((o.local, o.end_local, o.zone, o, s.uid)) for o in found[:5]]}
                                                      for s, found, _ in preview], "ics": None if a.out else data.decode("utf-8")})
        return 0
    if not a.out:
        sys.stdout.write(data.decode("utf-8").replace("\r\n", "\n"))
        return 0
    print("Written to %s" % a.out)
    for s, found, ex in preview:
        print("%s  (uid %s)" % (ev.series_title(s), core.clean(s.uid)))
        for o in found[:5]:
            print("  " + row_text(o.local, o.end_local, o.zone, o.offset, o))
        more = len(found) - 5
        if more > 0 or not ex.complete:
            print("  ... %s" % ("%d more" % more if ex.complete else "and so on"))
    return 0


def cmd_diff(a):
    old, new = core.read_document(a.old), core.read_document(a.new)
    entries = diff(old, new, a.zones, a.to + DAY if a.to else None)
    damaged = bool(old.problems or new.problems)
    status = 1 if any(e["change"] != "unknown" for e in entries) else 3 if entries or damaged else 0
    if a.json:
        emit({"old": a.old, "new": a.new, "exit": status, "structure_problems": len(old.problems) + len(new.problems), "compared_until": str(entries.limit) if entries.limit else None, "changes": entries})
        return status
    print("%s -> %s: %s" % (a.old, a.new, "%d event%s differ%s" % (len(entries), "" if len(entries) == 1 else "s", "s" if len(entries) == 1 else "") if entries else "same schedule" + (" as far as compared" if entries.limit else "")))
    show_diff(entries, "  (line order, folding, time stamps and zone spelling are ignored)")
    show_limit(entries)
    if damaged:
        print("  INCOMPLETE: a file's structure is damaged, so events may be missing. Run check.")
    return status


def cmd_codes(a):
    wanted = {a.code.upper(): CODES.get(a.code.upper())} if a.code else CODES
    if None in wanted.values():
        raise core.IcsError("no such code: %s" % a.code)
    if a.json:
        emit({k: {"severity": v[0], "why": v[1], "fix": v[2]} for k, v in wanted.items()})
    else:
        for k, (level, why, cure) in wanted.items():
            print("%s (%s)\n  Why: %s\n  Fix: %s" % (k, level, why, cure))
    return 0


def database_version():
    try:
        import tzdata
        return "tzdata package " + tzdata.IANA_VERSION
    except (ImportError, AttributeError):
        pass
    for folder in getattr(tz.zoneinfo, "TZPATH", ()):
        for name in ("tzdata.zi", "+VERSION"):
            try:
                with open(os.path.join(folder, name), encoding="ascii", errors="replace") as f:
                    return "%s %s" % (folder, f.readline().strip().replace("# version ", "")[:30])
            except OSError:
                continue
    return "version not known"


def cmd_doctor(a):
    names = tz.iana_names()
    ok = sys.version_info >= (3, 9) and bool(names)
    if a.json:
        emit({"exit": 0 if ok else 3, "python": sys.version.split()[0], "zones": len(names), "database": database_version() if names else None})
        return 0 if ok else 3
    print("Python %s%s" % (sys.version.split()[0], "" if sys.version_info >= (3, 9) else " (3.9 or later is needed)"))
    if names:
        print("Time zone database: %d zones, %s" % (len(names), database_version()))
        print("Governments change rules every year; if ZONE_DISAGREES looks wrong, update with: python -m pip install -U tzdata")
    else:
        print("Time zone database: MISSING. " + tz.NO_DATABASE)
        print("Until then, only zones defined inside a file can be used, and the rest is reported as unknown.")
    return 0 if ok else 3


def tips():
    lines = ["ics-doctor tips (shown once; 'ics_doctor.py tips' repeats them):",
             "- 'check' finds the cause, 'expand --from DATE --zone Area/City' shows the dates the file really schedules.",
             "- 'fix' only lists repairs until you add --out NEW.ics, and never changes the original.",
             "- Try a repaired file in a new, empty calendar first; that calendar is easy to delete."]
    if not tz.iana_names():
        lines.append("- This Python has no time zone database. Run: python -m pip install tzdata")
    return "\n".join(lines)


def first_run_tips():
    """Once per user, on stderr. If that cannot be remembered, stay quiet rather than nag."""
    try:
        base = os.environ.get("ICS_DOCTOR_STATE") or (os.path.join(os.environ["LOCALAPPDATA"], "ics-doctor") if os.name == "nt" else os.path.join(
            os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state"), "ics-doctor"))
        os.makedirs(base, exist_ok=True)
        os.close(os.open(os.path.join(base, "tips-shown"), os.O_CREAT | os.O_EXCL | os.O_WRONLY))
        print(tips(), file=sys.stderr, flush=True)
    except (OSError, KeyError, ValueError):
        pass


def cmd_tips(a):
    print(tips())
    return 0


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=VERSION)
    sub = p.add_subparsers(dest="cmd", required=True)

    def command(name, run, text, zones=False):
        c = sub.add_parser(name, help=text, description=text)
        c.set_defaults(run=run)
        c.add_argument("--json", action="store_true", help="machine-readable output")
        c.add_argument("--show-private", action="store_true", help="show email addresses, links, places and text that are hidden by default")
        if zones:
            c.add_argument("--zones", choices=("auto", "file", "system"), default="auto",
                           help="which zone rules win: auto (system for names like Europe/Berlin, else the file), file (RFC 5545), system")
        return c

    c = command("check", cmd_check, "find what is wrong", True)
    c.add_argument("file")
    c = command("expand", cmd_expand, "list the real occurrences", True)
    c.add_argument("file")
    c.add_argument("--from", dest="first", type=day, required=True, metavar="YYYY-MM-DD")
    c.add_argument("--to", type=day, metavar="YYYY-MM-DD", help="last day, inclusive (default: 90 days in all)")
    c.add_argument("--zone", help="show times in this zone (default: each event's own)")
    c.add_argument("--uid", help="only this event")
    c.add_argument("--title", help="only titles containing this text")
    c.add_argument("--limit", type=int, default=200, help="most rows to print (default 200)")
    c = command("fix", cmd_fix, "repair into a new file; without --out only lists what it would do", True)
    c.add_argument("file")
    c.add_argument("--out", metavar="NEW.ics", help="write the repaired file here; must not exist")
    c.add_argument("--map-tz", action="append", metavar="OLD=NEW", help="replace a zone name (repeatable)")
    c.add_argument("--floating-tz", metavar="ZONE", help="zone for times that have none")
    c.add_argument("--z-with-tzid", choices=("utc", "local"), help="for values with both Z and TZID: which one is right")
    c.add_argument("--until-day", choices=("include", "exclude"), help="for a malformed UNTIL that falls on an occurrence")
    c.add_argument("--midnight-to-allday", action="store_true", help="turn midnight-to-midnight events into all-day ones")
    c.add_argument("--match-by-day", action="store_true", help="exceptions with the right day but the wrong time: use the day")
    c.add_argument("--new-uids", action="store_true", help="give different events that share a UID their own")
    c.add_argument("--refresh-zones", action="store_true", help="replace zone definitions with the system's rules")
    c.add_argument("--drop-method", action="store_true", help="remove METHOD, making it a plain calendar file")
    c.add_argument("--encoding", help="original encoding of lines that are not UTF-8, for example cp1252")
    c = command("make", cmd_make, "build a calendar from JSON (see references/make.md)")
    c.add_argument("spec")
    c.add_argument("--out", metavar="NEW.ics")
    c.add_argument("--force", action="store_true", help="replace the output file if it exists")
    c = command("diff", cmd_diff, "compare two calendars' schedules", True)
    c.add_argument("old")
    c.add_argument("new")
    c.add_argument("--to", type=day, metavar="YYYY-MM-DD", help="compare repeating events up to this day (default: 13 months from the start, longer if exceptions or an end date reach further, and up to 60 years if the rules differ)")
    c = command("codes", cmd_codes, "explain finding codes")
    c.add_argument("code", nargs="?")
    command("doctor", cmd_doctor, "check Python and the time zone database")
    command("tips", cmd_tips, "show the first-use tips")
    a = p.parse_args(argv)
    if getattr(a, "limit", 1) < 1:
        p.error("--limit must be 1 or more")
    if a.cmd in ("check", "expand", "fix", "make", "diff"):
        first_run_tips()
    core.Privacy.show = a.show_private
    try:
        return a.run(a)
    except (core.IcsError, tz.ZoneError, OverflowError) as e:
        if isinstance(e, OverflowError):
            e = "a date is too close to the year 1 or 9999 to work with"
        if a.json:
            emit({"exit": 2, "error": str(e)})
        print("error: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    try:
        sys.exit(main())
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
