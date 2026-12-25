"""Finds what makes a calendar import wrong. Reads only; every finding has a code from icsd_codes."""
import datetime as dt
import re

import icsd_events as ev
from icsd_codes import CODES, severity
from icsd_core import BadLine, KNOWN_PROPS, TEXT_PROPS, broken_text, clean, mask, parse_duration, parse_when, private, prop_when, prop_whens, title
from icsd_rrule import BadRule, Rule
from icsd_tz import (DAY, FIXED_NAMES, FileZone, Resolver, UTC_NAMES, ZoneError, iana_like, iana_names, windows_to_iana)

JOURNAL_ONCE = {"CLASS", "CREATED", "DTSTAMP", "DTSTART", "LAST-MODIFIED", "ORGANIZER", "RECURRENCE-ID", "SEQUENCE", "STATUS",
                "SUMMARY", "UID", "URL"}
ONCE = {"CLASS", "CREATED", "DESCRIPTION", "DTEND", "DTSTAMP", "DTSTART", "DURATION", "GEO", "LAST-MODIFIED", "LOCATION",
        "ORGANIZER", "PRIORITY", "RECURRENCE-ID", "SEQUENCE", "STATUS", "SUMMARY", "TRANSP", "UID", "URL"}
HALF_HOUR = dt.timedelta(minutes=30)
# RFC 5545 3.6.1 lets DTSTART be absent when there is a METHOD; RFC 5546 still requires it for these.
NEEDS_START = ("", "PUBLISH", "REQUEST", "ADD", "COUNTER")
DATED = ("DTSTART", "DTEND", "RECURRENCE-ID", "DUE", "EXDATE", "RDATE")
ISO = re.compile(r"\d{4}-\d\d-\d\d([T ]\d\d:\d\d(:\d\d(\.0+)?)?Z?)?\Z", re.ASCII)
BYTES = {"utf16": "UTF16", "not-utf8": "NOT_UTF8", "bom": "BOM", "eol": "LINE_ENDINGS", "long": "LONG_LINE",
         "split-char": "SPLIT_CHARACTER", "blank": "BLANK_LINE", "control": "CONTROL_CHARACTER"}


class Finding:
    def __init__(self, code, line, message, event=None, uid=None, level=None):
        self.code, self.line, self.message, self.event, self.uid = code, line, mask(message), event, uid
        self.severity = level or severity(code)

    def as_dict(self):
        _, why, fix = CODES[self.code]
        return {"code": self.code, "severity": self.severity, "line": self.line, "event": self.event, "uid": self.uid,
                "message": self.message, "why": why, "fix": fix}


def check(doc, prefer="auto", now=None):
    """Findings for a whole document, worst first."""
    now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)
    out = []
    for kind, lines in doc.odd.items():
        if kind in BYTES:
            shown = ", ".join(map(str, lines[:5])) + (" and %d more" % (len(lines) - 5) if len(lines) > 5 else "")
            text = "on line%s %s" % ("" if len(lines) == 1 else "s", shown) if kind not in ("utf16", "bom") else "at the start of the file"
            out.append(Finding(BYTES[kind], lines[0], text))
    if doc.size > 1000000:
        out.append(Finding("BIG_FILE", None, "%.1f MB" % (doc.size / 1e6)))
    for code, line, text in doc.problems:
        out.append(Finding(code, line, text))
    for item in doc.stray:
        out.append(Finding("OUTSIDE_CALENDAR", item.line, "%s is outside BEGIN:VCALENDAR" % (clean(item.name) if item.name else "a line")))
    for cal in doc.calendars:
        _Calendar(cal, out, prefer, now).run()
    rank = {"error": 0, "warning": 1, "unknown": 2, "note": 3}
    out.sort(key=lambda f: (rank[f.severity], f.line or 0))
    return out


class _Calendar:
    def __init__(self, cal, out, prefer, now):
        self.cal, self.out, self.now = cal, out, now
        self.resolver = Resolver(cal, prefer)
        self.zones_used = {}        # tzid -> first property using it
        self.differences = {}
        self.error_lines = set()
        self.method_name = (cal.value("METHOD") or "").strip().upper()
        self.xwr = (cal.value("X-WR-TIMEZONE") or "").strip()

    def add(self, code, where, message, comp=None, level=None):
        line = where if isinstance(where, int) else getattr(where, "line", None)
        f = Finding(code, line, message, title(comp) if comp else None,
                                clean(comp.value("UID") or "") or None if comp else None, level)
        self.out.append(f)
        if f.severity == "error":
            self.error_lines.add(line)

    def run(self):
        cal = self.cal
        version = cal.get("VERSION")
        if version is None:
            self.add("VERSION", cal, "VERSION is missing")
        elif version.value.strip() != "2.0":
            self.add("VERSION", version, "VERSION is %s" % mask(clean(version.value))[:20])
        if cal.get("PRODID") is None:
            self.add("PRODID_MISSING", cal, "PRODID is missing")
        events = cal.children("VEVENT")
        if not events:
            others = sorted({c.name for c in cal.children() if c.name != "VTIMEZONE"})
            self.add("NO_EVENTS", cal, "no VEVENT" + (" (it does contain %s)" % ", ".join(others) if others else ""))
        self.lines(cal, None)
        self.zone_definitions()
        for c in cal.children():
            if c.name in ("VEVENT", "VTODO", "VJOURNAL"):
                self.common(c)
            if c.name == "VEVENT":
                self.event(c)
        self.zones()
        self.floating(events)
        self.identity()
        self.method(events)
        for s in ev.group(cal):
            try:
                self.series(s)
            except OverflowError:
                self.add("NOT_EXPANDED", s.master, "its dates run outside the years 1 to 9999", s.master)

    # --- lines and single properties

    def lines(self, comp, owner):
        previous = None
        broken = {}
        for base, i, j in broken_text(comp.items):
            broken.update((id(item), base.name) for item in comp.items[i:j])
        for item in comp.items:
            if id(item) in broken:
                self.add("BAD_LINE", item, "cut off from the %s above: %s" % (broken[id(item)], private(item.raw)), owner)
            elif isinstance(item, BadLine):
                self.add("BAD_LINE", item, "not NAME:value%s: %s" % (", after %s" % previous if previous else "", private(item.raw)), owner)
            elif hasattr(item, "params"):
                previous = item.name
                if item.name not in KNOWN_PROPS and not item.name.startswith("X-"):
                    self.add("UNKNOWN_PROPERTY", item, "%s: %s" % (clean(item.name), private(item.value, 40)), owner)
            elif item.name != "VTIMEZONE" and comp.name != "VCALENDAR":
                self.lines(item, owner)

    def common(self, c):
        self.lines(c, c)
        if not (c.value("UID") or "").strip():
            self.add("UID_MISSING", c, "no UID", c)
        stamp = c.get("DTSTAMP")
        if stamp is None:
            self.add("DTSTAMP_MISSING", c, "no DTSTAMP", c)
        else:
            try:
                if prop_when(stamp).kind != "utc":
                    self.add("DTSTAMP_NOT_UTC", stamp, "DTSTAMP is %s" % mask(clean(stamp.value))[:60], c)
            except ValueError as e:
                self.add("BAD_DATE", stamp, "DTSTAMP: %s" % e, c)
        for name in sorted(JOURNAL_ONCE if c.name == "VJOURNAL" else ONCE | {"DUE", "COMPLETED", "PERCENT-COMPLETE"}):
            found = c.props(name)
            if len(found) > 1:
                self.add("REPEATED_PROPERTY", found[1], "%s appears %d times (first on line %d)" % (name, len(found), found[0].line), c)
        seq = c.get("SEQUENCE")
        if seq is not None and not re.fullmatch(r"[0-9]{1,9}", seq.value.strip()):
            self.add("SEQUENCE_INVALID", seq, "SEQUENCE is %r" % mask(clean(seq.value))[:20], c)
        for name in DATED:
            for p in c.props(name):
                self.dated(p, c)
        for p in c.props():
            if p.name in TEXT_PROPS and re.search("[;,]", re.sub(r"\\.", "", p.value, flags=re.S)):
                self.add("UNESCAPED_TEXT", p, "%s has an unescaped comma or semicolon" % p.name, c)
            if p.name in ("ORGANIZER", "ATTENDEE") and not re.match(r"[A-Za-z][A-Za-z0-9+.-]*:.", p.value.strip()):
                self.add("ADDRESS_FORM", p, "%s is not an address: %s" % (p.name, private(p.value, 40)), c)
            wrong = wrong_value(p)
            if wrong:
                self.add("BAD_VALUE", p, "%s %s" % (p.name, wrong), c)
        for a in c.children("VALARM"):
            wrong = wrong_alarm(a)
            if wrong:
                self.add("BAD_ALARM", a, wrong, c)

    def dated(self, p, c):
        """Form of one date property. Returns nothing; unreadable values are reported once, here."""
        value = (p.param("VALUE") or "DATE-TIME").upper()
        tzid = p.param("TZID")
        try:
            whens = prop_whens(p) if p.name in ("EXDATE", "RDATE") else [(prop_when(p), None)]
        except ValueError as e:
            self.add("BAD_DATE", p, "%s: %s" % (p.name, e), c)
            return
        kinds = {w.kind for w, _ in whens}
        if "date" in kinds:
            if value == "DATE-TIME" and p.param("VALUE") is None:
                self.add("DATE_WITHOUT_VALUE", p, "%s:%s" % (p.name, mask(clean(p.value))[:40]), c)
            elif value != "DATE":
                self.add("VALUE_MISMATCH", p, "%s says VALUE=%s but holds a date" % (p.name, clean(value)), c)
            if tzid is not None:
                self.add("TZID_ON_DATE", p, "%s has TZID=%s" % (p.name, clean(tzid)), c)
            return
        if value == "DATE" or (value == "PERIOD") != any(e for _, e in whens):
            self.add("VALUE_MISMATCH", p, "%s says VALUE=%s but holds %s" % (p.name, clean(value), "a period" if whens[0][1] else "a date and time"), c)
        if tzid is None:
            return
        if "utc" in kinds:
            if tzid.strip().upper() in UTC_NAMES:
                return
            self.add("TZID_ON_UTC", p, "%s;TZID=%s:%s" % (p.name, clean(tzid), mask(clean(p.value))[:40]), c)
        else:
            self.zones_used.setdefault(tzid, (p, c))

    def event(self, c):
        start_prop = c.get("DTSTART")
        if start_prop is None:
            if self.method_name in NEEDS_START:
                self.add("DTSTART_MISSING", c, "no DTSTART", c)
            return
        status = c.get("STATUS")
        if status is not None and status.value.strip().upper() not in ("TENTATIVE", "CONFIRMED", "CANCELLED"):
            self.add("BAD_STATUS", status, "STATUS is %s" % mask(clean(status.value))[:30], c)
        end_prop, dur_prop = c.get("DTEND"), c.get("DURATION")
        try:
            start = prop_when(start_prop)
            end = prop_when(end_prop) if end_prop else None
        except ValueError:
            return
        if start.kind == "zoned":
            self.exists(start, start_prop, c)
        duration = None
        if dur_prop:
            try:
                duration = parse_duration(dur_prop.value)
                if start.kind == "date" and duration.has_time:
                    self.add("BAD_DURATION", dur_prop, "an all-day event needs a duration in days or weeks, not %s" % clean(dur_prop.value), c)
                elif duration.days < 0 or duration.seconds < 0:
                    self.add("BAD_DURATION", dur_prop, "the duration is negative", c)
                elif duration.mixed_weeks:
                    self.add("BAD_DURATION", dur_prop, "weeks cannot be combined with other units", c, "warning")
            except ValueError as e:
                self.add("BAD_DURATION", dur_prop, str(e), c)
            if end_prop:
                self.add("END_AND_DURATION", dur_prop, "DTEND is on line %d" % end_prop.line, c)
        if end is None:
            return
        if (start.kind == "date") != (end.kind == "date"):
            self.add("END_TYPE", end_prop, "starts %s, ends %s" % (start, end), c)
            return
        if start.kind == "date":
            if end.dt < start.dt:
                self.add("END_BEFORE_START", end_prop, "starts %s, ends %s" % (start, end), c)
            elif end.dt == start.dt:
                self.add("ALLDAY_END_SAME", end_prop, "DTSTART and DTEND are both %s" % start, c)
            return
        if (start.kind == "floating") != (end.kind == "floating"):
            self.add("END_FORM", end_prop, "starts %s, ends %s" % (start, end), c)
            return
        try:
            a, b = (ev.instant(start, self.resolver), ev.instant(end, self.resolver)) if start.kind != "floating" else (start.dt, end.dt)
        except (ZoneError, OverflowError):
            return
        if b < a:
            self.add("END_BEFORE_START", end_prop, "starts %s, ends %s" % (start, end), c)
        elif b == a:
            self.add("END_SAME", end_prop, "DTSTART and DTEND are both %s" % start, c)
        midnight = dt.time()
        if start.dt.time() == end.dt.time() == midnight and b - a >= dt.timedelta(hours=23) and not \
                (c.value("X-MICROSOFT-CDO-ALLDAYEVENT") or "").strip().upper() == "TRUE":
            self.add("UTC_MIDNIGHT", start_prop, "starts %s, ends %s" % (start, end), c)

    def exists(self, when, prop, c):
        try:
            _, state = self.resolver.resolve(when.tzid).to_utc(when.dt)
        except (ZoneError, OverflowError):
            return
        if state == "gap":
            self.add("TIME_SKIPPED", prop, "%s does not exist" % when, c)
        elif state == "ambiguous":
            self.add("TIME_REPEATED", prop, "%s happens twice" % when, c)

    # --- time zones

    def zone_definitions(self):
        seen = {}
        self.broken = set()
        for z in self.cal.children("VTIMEZONE"):
            tzid = (z.value("TZID") or "").strip()
            if not tzid:
                self.add("ZONE_BROKEN", z, "a VTIMEZONE has no TZID; Exchange rejects the whole file for this")
                continue
            try:
                if tzid.lower() in seen:
                    FileZone(z)
                else:
                    self.resolver.file_zone(tzid)
            except (ZoneError, OverflowError) as e:
                self.broken.add(tzid.lower())
                self.add("ZONE_BROKEN", z, "%s: %s" % (clean(tzid), e))
            body = [i for i in z.lines()]
            if tzid.lower() in seen and seen[tzid.lower()] != body:
                self.add("ZONE_DEFINED_TWICE", z, clean(tzid))
            seen.setdefault(tzid.lower(), body)

    def zones(self):
        for tzid, (p, c) in sorted(self.zones_used.items(), key=lambda kv: kv[1][0].line):
            shown = "TZID=%s, first used on line %d" % (clean(tzid), p.line)
            defined = tzid.strip().lower() in self.resolver.defs
            windows = windows_to_iana(tzid)
            iana = iana_like(tzid)
            if tzid in FIXED_NAMES and not defined:
                self.add("FIXED_ZONE", p, "%s; did you mean %s?" % (shown, FIXED_NAMES[tzid]))
            if windows and not iana:
                if defined:
                    self.add("WINDOWS_ZONE_DEFINED", p, shown)
                else:
                    self.add("WINDOWS_ZONE", p, "%s; it usually means %s" % (shown, windows))
            elif defined:
                pass
            elif tzid.strip().upper() in UTC_NAMES:
                self.add("TZID_NOT_DEFINED", p, shown + "; writing the time with Z is clearer", None, "note")
            elif iana == tzid:
                self.add("TZID_NOT_DEFINED", p, shown)
            elif iana:
                self.add("ZONE_NAME", p, "%s; it means %s" % (shown, iana))
            elif not iana_names():
                self.add("TZID_NOT_DEFINED", p, shown + "; this machine has no time zone database, so the name could not be checked", None, "unknown")
            else:
                self.add("TZID_UNKNOWN", p, shown)

    def disagreement(self, tzid, first, last):
        """Days on which the file's definition and the system database differ, as (day, day after)."""
        key = (tzid, first.year, last.year)
        if key in self.differences:
            return self.differences[key]
        spans = []
        try:
            mine = self.resolver.file_zone(tzid)
            theirs = self.resolver.system_zone(tzid) if mine else None
        except ZoneError:
            mine = theirs = None
        if mine and theirs and not (tzid in FIXED_NAMES):
            day, stop = dt.datetime(max(first.year, 2), 1, 1) - DAY, dt.datetime(min(last.year, 9997) + 1, 1, 2)
            while day < stop:
                if mine.offset(day) != theirs.offset(day):
                    if spans and spans[-1][1] == day:
                        spans[-1][1] = day + DAY
                    else:
                        spans.append([day, day + DAY])
                elif mine.offset(day + DAY) != mine.offset(day) and any(
                        mine.offset(day + n * HALF_HOUR) != theirs.offset(day + n * HALF_HOUR) for n in range(1, 48)):
                    spans.append([day, day + DAY])      # both change on this day, but at different hours
                day += DAY
        self.differences[key] = (mine, theirs, spans)
        return self.differences[key]

    def compare_zone(self, occurrences, tzid, prop, comp, first, last):
        mine, theirs, spans = self.disagreement(tzid, first, last)
        if not spans:
            return
        hits = []
        for o in occurrences:
            if o.kind != "zoned" or o.changed or not any(a - 2 * DAY <= o.local <= b + 2 * DAY for a, b in spans):
                continue
            wall = o.local
            x, y = mine.to_utc(wall)[0], theirs.to_utc(wall)[0]
            if x != y:
                hits.append((wall, y - x))
        if hits:
            recent = [h for h in hits if h[0] > self.now - 366 * DAY]
            wall, gap = (recent or hits)[0]
            minutes = int(gap.total_seconds() // 60)
            self.add("ZONE_DISAGREES", prop, "%s: %d of the occurrences checked, for example %s, differ by %d minutes between the file's definition and the system's"
                     % (clean(tzid), len(hits), wall, abs(minutes)), comp, None if recent else "note")

    def floating(self, events):
        found = []
        zoned = bool(self.zones_used)
        for c in events:
            p = c.get("DTSTART")
            try:
                if p is not None and prop_when(p).kind == "floating":
                    found.append((p, c))
            except ValueError:
                pass
        if not found:
            return
        suspicious = zoned or self.xwr or self.cal.children("VTIMEZONE")
        why = "; other parts of the file do name a time zone, so it was probably forgotten here" if suspicious else ""
        if self.xwr:
            why = "; X-WR-TIMEZONE is %s, which some programs apply and others ignore" % clean(self.xwr)
        for p, c in found[:20]:
            self.add("FLOATING_TIME", p, "starts %s with no time zone%s" % (clean(p.value), why), c, "warning" if suspicious else None)
        if len(found) > 20:
            self.add("FLOATING_TIME", found[20][0], "%d more events have no time zone" % (len(found) - 20), None, "warning" if suspicious else None)

    # --- identity and scheduling

    def identity(self):
        looks = {}
        for s in ev.group(self.cal):
            first = content(s.master) if s.twins else None
            for twin in s.twins:
                same = content(twin) == first
                self.add("DUPLICATE_EVENT" if same else "DUPLICATE_UID", twin,
                         "same UID as the event on line %d%s" % (s.master.line, "" if same else " (%s)" % title(s.master, 40)), twin)
            current = {tuple(content(x)) for x in [s.master] + s.overrides if x is not None} if s.superseded else ()
            for old in s.superseded:
                if tuple(content(old)) in current:
                    self.add("DUPLICATE_EVENT", old, "an identical copy is also in the file", old)
                else:
                    self.add("OLDER_REVISION", old, "a version with a higher SEQUENCE or DTSTAMP is also in the file", old)
            if s.master is None and s.overrides and s.uid:
                self.add("OVERRIDE_WITHOUT_SERIES", s.overrides[0], "%d changed occurrence%s, no series"
                         % (len(s.overrides), "" if len(s.overrides) == 1 else "s"), s.overrides[0])
            if s.master is not None:
                try:
                    start = prop_when(s.master.get("DTSTART")) if s.master.get("DTSTART") else None
                    moment = start and (ev.instant(start, self.resolver) or start.dt)
                except (ValueError, OverflowError):
                    continue
                name = (s.master.value("SUMMARY") or "").strip().lower()
                if start and name:
                    looks.setdefault((name, start.kind == "date", moment), []).append(s.master)
        for same in looks.values():
            if len(same) > 1:
                self.add("LOOKALIKE_EVENTS", same[1], "%d events with this title start at the same time (lines %s)"
                         % (len(same), ", ".join(str(c.line) for c in same[:6])), same[1])

    def method(self, events):
        p = self.cal.get("METHOD")
        method = (p.value if p else "").strip().upper()
        if method == "CANCEL":
            self.add("METHOD_CANCEL", p, "METHOD:CANCEL")
        if method not in ("REQUEST", "CANCEL", "REPLY", "ADD", "COUNTER"):
            return
        need = ["ORGANIZER"] + (["ATTENDEE"] if method in ("REQUEST", "REPLY", "COUNTER") else [])
        for c in events:
            missing = [n for n in need if c.get(n) is None]
            if missing:
                self.add("METHOD_INCOMPLETE", c, "METHOD:%s but no %s" % (method, " or ".join(missing)), c)
        if len({(c.value("UID") or "").strip() for c in events}) > 1:
            self.add("METHOD_MIXED_UIDS", p, "METHOD:%s with several different events" % method)

    # --- recurrence

    def series(self, s):
        c = s.master
        if c is None or c.get("DTSTART") is None:
            return
        rules = c.props("RRULE")
        rule = None
        start = None
        try:
            start = prop_when(c.get("DTSTART"))
        except ValueError:
            return
        for p in rules:
            try:
                rule = Rule(p.value)
            except BadRule as e:
                self.add("BAD_RRULE", p, str(e), c)
                return
        if rule and rule.until and not self.until(rule, rules[-1], start, c):
            return
        repeating = bool(rules or c.props("RDATE") or c.props("EXDATE") or s.overrides)
        horizon = horizon_for(rule, start, c, s.overrides)
        try:
            ex = ev.expand_component(c, self.resolver, horizon, s.overrides)
        except (ev.Refused, ValueError) as e:
            already = any(p.line in self.error_lines for p in c.props())
            if repeating or not already:
                self.add("NOT_EXPANDED", rules[0] if rules else c, str(e), c)
            return
        if start.kind == "zoned":
            self.zone_of_series(c, start, ex, s, rule)
        if not repeating:
            return
        if rule:
            self.rule(rule, rules[0], start, ex, c)
        if ex.complete and all(o.cancelled for o in ex.occurrences) and (c.value("STATUS") or "").strip().upper() != "CANCELLED":
            self.add("EMPTY_SERIES", c, "every occurrence is excluded or cancelled", c)
        self.exceptions(c, s, ex, horizon, start)

    def until(self, rule, p, start, c):
        try:
            u = parse_when(rule.until)
        except ValueError as e:
            self.add("BAD_RRULE", p, "UNTIL: %s" % e, c)
            return False
        want = {"date": "date", "floating": "floating"}.get(start.kind, "utc")
        if u.kind != want:
            words = {"date": "a date", "floating": "a local time", "utc": "a UTC time ending in Z"}
            self.add("UNTIL_FORM", p, "UNTIL=%s is %s; with this DTSTART it must be %s" % (rule.until, words[u.kind], words[want]), c)
        try:
            z = ev.zone_of(start, self.resolver)
            first = z.to_utc(start.dt)[0] if z else start.naive()
            if ev.until_bounds(rule, start, z)[1] < first:
                self.add("UNTIL_BEFORE_START", p, "UNTIL=%s, but the event starts %s" % (rule.until, start), c)
        except (ZoneError, OverflowError):
            pass
        return True

    def rule(self, rule, p, start, ex, c):
        if not ex.in_rule:
            self.add("START_NOT_IN_RULE", p, "DTSTART %s (%s) does not fit %s" % (start, start.dt.strftime("%A"), mask(clean(rule.text))[:80]), c)
        if ex.cut_by_until:
            self.add("UNTIL_SAME_DAY", p, "UNTIL=%s excludes the repeat at %s" % (rule.until, ex.cut_by_until[0].local), c)
        if start.kind == "utc" and not (c.value("X-WR-TIMEZONE") or "") and (ex.occurrences and (ex.occurrences[-1].local - ex.occurrences[0].local) > 120 * DAY):
            self.add("UTC_RECURRENCE", p, "starts %s and repeats" % start, c)
        days = rule.nums("BYMONTHDAY") or ([start.dt.day] if not (rule.byday or rule.nums("BYYEARDAY") or rule.nums("BYWEEKNO")) else [])
        if rule.freq == "MONTHLY" and not rule.byday and len(days) == 1 and abs(days[0]) > 28 and not rule.nums("BYSETPOS"):
            self.add("SHORT_MONTHS", p, "repeats on day %d of the month" % days[0], c)

    def exceptions(self, c, s, ex, horizon, start):
        table = {}
        for o in ex.occurrences:
            if not o.changed:
                table.setdefault(o.local.date(), o)
        for p in c.props("EXDATE"):
            for n, (when, _) in enumerate(prop_whens(p)):
                tag = (p, n)
                if tag in ex.ex_used:
                    continue
                if tag in ex.ex_loose:
                    self.add("EXDATE_FORM", p, "%s should exclude %s, but DTSTART is %s" % (when, ex.ex_loose[tag][0].local, start), c)
                    continue
                near = self.same_day(when, ex, table)
                if near is not None and (when.kind == "date") == (start.kind == "date"):
                    self.add("EXDATE_WRONG_TIME", p, "%s is excluded, but that day's occurrence starts %s" % (when, near.local), c)
                elif ex.complete or when.naive() <= horizon:
                    self.add("EXDATE_UNUSED", p, "%s matches no occurrence" % when, c)
        for o in s.overrides:
            rid = o.get("RECURRENCE-ID")
            if o in ex.rid_used:
                continue
            when = prop_when(rid)
            if o in ex.rid_loose:
                self.add("RECURRENCE_ID_FORM", rid, "%s stands for %s, but DTSTART is %s" % (when, ex.rid_loose[o][0].local, start), o)
            else:
                near = self.same_day(when, ex, table)
                self.add("RECURRENCE_ID_UNMATCHED", rid, "%s is not an occurrence%s" % (when, "; that day's starts %s" % near.local if near else ""), o)

    def same_day(self, when, ex, table):
        try:
            u = ev.instant(when, self.resolver)
        except (ZoneError, OverflowError):
            return None
        local = ex.zone.from_utc(u) if u is not None and ex.zone else when.naive()
        return table.get(local.date())

    def zone_of_series(self, c, start, ex, s, rule):
        p = c.get("DTSTART")
        if not ex.occurrences or start.tzid.strip().lower() not in self.resolver.defs:
            return
        last = ex.occurrences[-1].local
        if not ex.complete:
            last = max(last, self.now + 2 * 366 * DAY)
            if rule and rule.count and start.dt.year < 9900:        # it has an end, so look at all of it
                last = max(last, start.dt + 60 * 366 * DAY)
        if self.disagreement(start.tzid, start.dt, last)[2]:
            try:
                every = ev.expand_component(c, self.resolver, last, s.overrides).occurrences
            except ev.Refused as e:
                every = ex.occurrences
                self.add("NOT_EXPANDED", p, "its zone definition was compared up to %s only: %s" % (every[-1].local.date(), e), c)
            self.compare_zone(every, start.tzid, p, c, start.dt, last)


def wrong_value(p):
    """What is wrong with a simple property, or None. Only properties whose values are easy to judge."""
    value = p.value.strip()
    if p.name in ("CREATED", "LAST-MODIFIED", "COMPLETED"):
        try:
            return None if prop_when(p).kind == "utc" and p.param("TZID") is None else "must be a UTC time ending in Z"
        except ValueError as e:
            return "cannot be read: %s" % e
    limit = {"PRIORITY": 9, "PERCENT-COMPLETE": 100}.get(p.name)
    if limit:
        return None if re.fullmatch(r"\+?[0-9]{1,3}", value) and int(value) <= limit else "must be a whole number from 0 to %d" % limit
    if p.name == "GEO":
        parts = re.fullmatch(r"([+-]?[0-9]+(?:\.[0-9]+)?);([+-]?[0-9]+(?:\.[0-9]+)?)", value)
        good = parts and abs(float(parts.group(1))) <= 90 and abs(float(parts.group(2))) <= 180
        return None if good else "must be latitude;longitude, such as 52.52;13.405"
    if p.name == "TRANSP":
        return None if value.upper() in ("OPAQUE", "TRANSPARENT") else "must be OPAQUE or TRANSPARENT"
    return None


def wrong_alarm(a):
    """What is wrong with a VALARM, or None. The rules are in RFC 5545 3.6.6 and 3.8.6.3."""
    action = (a.value("ACTION") or "").strip().upper()
    need = ["ACTION", "TRIGGER"] + {"DISPLAY": ["DESCRIPTION"], "EMAIL": ["DESCRIPTION", "SUMMARY", "ATTENDEE"]}.get(action, [])
    missing = [n for n in need if a.get(n) is None]
    if missing:
        return "the %sreminder has no %s" % (action + " " if action in ("DISPLAY", "EMAIL") else "", " and no ".join(missing))
    if (a.get("REPEAT") is None) != (a.get("DURATION") is None):
        return "REPEAT and DURATION only work together"
    trigger = a.get("TRIGGER")
    try:
        if (trigger.param("VALUE") or "DURATION").upper() != "DATE-TIME":
            parse_duration(trigger.value)
        elif prop_when(trigger).kind != "utc":
            return "TRIGGER must be a UTC time ending in Z, or a duration"
    except ValueError as e:
        return "TRIGGER: %s" % e
    return None


def horizon_for(rule, start, c, overrides):
    """How far to expand: 13 months, or as far as the dates the series itself names (at most 60 years)."""
    base = start.naive()
    far = base + 400 * DAY if base.year < 9990 else dt.datetime(9999, 12, 31)
    named = []
    for p in c.props("EXDATE") + c.props("RDATE") + [o.get("RECURRENCE-ID") for o in overrides]:
        try:
            named += [w.naive() for w, _ in prop_whens(p)]
        except ValueError:
            pass
    if rule and rule.until:
        try:
            named.append(parse_when(rule.until).naive())
        except ValueError:
            pass
    if named and base.year < 9900:
        far = max(far, min(max(named), base + 60 * 366 * DAY) + 2 * DAY)
    return far


def content(comp):
    """What an event says, without the revision stamps that change on each export."""
    skip = {"DTSTAMP", "CREATED", "LAST-MODIFIED", "SEQUENCE"}
    return sorted(line for line in comp.lines() if line.split(":")[0].split(";")[0].upper() not in skip)


def tidy_iso(value):
    """'2026-03-02T09:00' as '20260302T090000', or None if it is not that kind of value."""
    value = value.strip()
    if not ISO.match(value):
        return None
    zulu, body = value.endswith("Z"), value.rstrip("Z").replace(" ", "T").split(".")[0]
    day, _, time = body.partition("T")
    text = day.replace("-", "")
    if time:
        text += "T" + time.replace(":", "").ljust(6, "0") + ("Z" if zulu else "")
    try:
        parse_when(text)
    except ValueError:
        return None
    return text
