"""Repairs a calendar. Only changes with one sensible reading are made without being asked for."""
import copy
import datetime as dt
import re
import uuid

import icsd_events as ev
from icsd_check import DATED, content, horizon_for, tidy_iso
from icsd_core import (BadLine, IcsError, Prop, TEXT_PROPS, When, broken_text, clean, escape, mask, parse_duration, parse_when,
                       prop_when, prop_whens, stamp, title)
from icsd_rrule import BadRule, Rule
from icsd_tz import DAY, FIXED_NAMES, FileZone, Resolver, UTC_NAMES, ZoneError, iana_like, iana_names, make_vtimezone, named_zone, windows_to_iana

CONTROL = re.compile("[\x00-\x08\x0a-\x1f\x7f]")
EVENTS = ("VEVENT", "VTODO", "VJOURNAL")
BYTES = {"utf16": ("UTF16", "rewrote the file as UTF-8"), "bom": ("BOM", "removed the byte order mark"),
         "eol": ("LINE_ENDINGS", "changed line endings to CR LF"), "long": ("LONG_LINE", "folded long lines at 75 octets"),
         "split-char": ("SPLIT_CHARACTER", "moved folds out of the middle of characters"), "blank": ("BLANK_LINE", "removed blank lines")}


class Options:
    encoding = None
    map_tz = {}
    floating_tz = None
    z_with_tzid = None          # 'utc' or 'local'
    until_day = None            # 'include' or 'exclude'
    new_uids = refresh_zones = drop_method = midnight_to_allday = match_by_day = False

    def __init__(self, **kw):
        for k, v in kw.items():
            if not hasattr(type(self), k):
                raise TypeError(k)
            setattr(self, k, v)


class Change:
    def __init__(self, code, line, message, event=None):
        self.code, self.line, self.message, self.event = code, line, mask(message), event

    def as_dict(self):
        return dict(self.__dict__)


def fix(doc, options=None, now=None):
    """Edits doc in place and returns the list of changes. Raises IcsError if repairing would be guessing."""
    o = options or Options()
    now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)
    if not doc.calendars:
        raise IcsError("there is no VCALENDAR to repair")
    if doc.problems:
        code, line, text = doc.problems[0]
        raise IcsError("line %d: %s. Repairing this would mean guessing which lines belong together" % (line, text))
    if doc.stray:
        raise IcsError("line %d is outside BEGIN:VCALENDAR; remove it or move it by hand first" % doc.stray[0].line)
    if doc.odd.get("not-utf8") and not o.encoding:
        raise IcsError("line %d is not UTF-8. Give its original encoding, for example --encoding cp1252 for older Windows files"
                       % doc.odd["not-utf8"][0])
    for z in list(o.map_tz.values()) + ([o.floating_tz] if o.floating_tz else []):
        if named_zone(z).source != "utc" and iana_like(z) != z:
            raise IcsError("%s is not an IANA time zone name such as Europe/Berlin" % z)
    changes = []
    if doc.odd.get("not-utf8"):
        changes.append(Change("NOT_UTF8", doc.odd["not-utf8"][0], "decoded %d line%s as %s" % (len(doc.odd["not-utf8"]), "" if len(doc.odd["not-utf8"]) == 1 else "s", o.encoding)))
    for kind, (code, text) in BYTES.items():
        if doc.odd.get(kind):
            changes.append(Change(code, doc.odd[kind][0], text))
    for cal in doc.calendars:
        _Fixer(cal, o, changes, now).run()
    return changes


class _Fixer:
    def __init__(self, cal, options, changes, now):
        self.cal, self.o, self.changes, self.now = cal, options, changes, now
        self.seen_text = {}
        self.uids = {(c.value("UID") or "").strip() for c in cal.children()}

    def did(self, code, item, message, comp=None):
        self.changes.append(Change(code, getattr(item, "line", None), message, title(comp) if comp else None))

    def events(self, name=None):
        return [c for c in self.cal.children() if c.name in EVENTS and (name is None or c.name == name)]

    def run(self):
        self.lines(self.cal)
        if self.cal.get("VERSION") is None:
            self.cal.items.insert(0, Prop("VERSION", [], "2.0"))
            self.did("VERSION", self.cal, "added VERSION:2.0")
        if self.cal.get("PRODID") is None:
            self.cal.items.insert(1, Prop("PRODID", [], "-//ics-doctor//EN"))
            self.did("PRODID_MISSING", self.cal, "added PRODID")
        for c in self.events():
            self.forms(c)
        self.zone_names()
        if self.o.floating_tz:
            self.anchor()
        self.duplicates()
        for c in self.events():
            self.identity(c)
        self.resolver = Resolver(self.cal)      # zones stay as they are until definitions()
        for c in self.events("VEVENT"):
            self.ends(c)
        for s in ev.group(self.cal):
            if s.master is not None:
                if self.o.midnight_to_allday:
                    self.all_day(s)
                self.recurrence(s)
        self.definitions()
        method = self.cal.get("METHOD")
        if self.o.drop_method and method is not None:
            self.cal.items.remove(method)
            self.did("METHOD_INCOMPLETE", method, "removed METHOD:%s" % clean(method.value))

    # --- text level

    def lines(self, comp):
        items = comp.items
        for base, i, j in reversed(list(broken_text(items))):
            run = items[i:j]
            base.set(base.value + "".join("\\n" + escape(CONTROL.sub("", r.text())) for r in run))
            del items[i:j]
            self.did("BAD_LINE", run[0], "joined %d broken line%s to %s" % (len(run), "" if len(run) == 1 else "s", base.name),
                     comp if comp.name in EVENTS else None)
        for item in list(items):
            if isinstance(item, Prop):
                if CONTROL.search(item.text()):
                    item.params = [(k, [CONTROL.sub("", v) for v in vs]) for k, vs in item.params]
                    item.set(CONTROL.sub("", item.value))
                    self.did("CONTROL_CHARACTER", item, "removed control characters from %s" % item.name)
                if item.name in TEXT_PROPS and re.search("[;,]", re.sub(r"\\.", "", item.value, flags=re.S)):
                    item.set(re.sub(r"\\.|[;,]", lambda m: m.group(0) if m.group(0)[0] == "\\" else "\\" + m.group(0), item.value, flags=re.S))
                    self.did("UNESCAPED_TEXT", item, "escaped commas and semicolons in %s" % item.name, comp if comp.name in EVENTS else None)
            elif not isinstance(item, BadLine):
                self.lines(item)

    def forms(self, c):
        for p in c.props():
            if p.name in DATED or p.name == "DTSTAMP":
                if p.name not in ("EXDATE", "RDATE"):
                    better = tidy_iso(p.value)
                    if better:
                        self.did("BAD_DATE", p, "%s: %s -> %s" % (p.name, clean(p.value), better), c)
                        p.set(better)
                try:
                    kinds = {w.kind for w, _ in prop_whens(p)}
                    periods = [e for _, e in prop_whens(p) if e]
                except ValueError:
                    continue
                value = p.param("VALUE")
                want = "DATE" if kinds == {"date"} else "PERIOD" if periods else None
                if ("date" in kinds and len(kinds) > 1) or p.name == "DTSTAMP":
                    want = value
                elif (value or "DATE-TIME").upper() != (want or "DATE-TIME"):
                    p.set(VALUE=want)
                    self.did("DATE_WITHOUT_VALUE" if value is None else "VALUE_MISMATCH", p, "%s: set VALUE=%s" % (p.name, want or "DATE-TIME"), c)
                tzid = p.param("TZID")
                if tzid is not None and kinds == {"date"}:
                    p.set(TZID=None)
                    self.did("TZID_ON_DATE", p, "%s: removed TZID=%s" % (p.name, clean(tzid)), c)
                if tzid is not None and kinds == {"utc"}:
                    if tzid.strip().upper() in UTC_NAMES or self.o.z_with_tzid == "utc":
                        p.set(TZID=None)
                        self.did("TZID_ON_UTC", p, "%s: kept the UTC time, removed TZID=%s" % (p.name, clean(tzid)), c)
                    elif self.o.z_with_tzid == "local":
                        p.set(p.value.replace("Z", ""))
                        self.did("TZID_ON_UTC", p, "%s: kept TZID=%s, removed the Z" % (p.name, clean(tzid)), c)
            elif p.name in ("ORGANIZER", "ATTENDEE") and re.fullmatch(r"[^\s@:;,]+@[^\s@:;,]+\.[^\s@:;,]+", p.value.strip()):
                p.set("mailto:" + p.value.strip())
                self.did("ADDRESS_FORM", p, "added mailto: to %s" % p.name, c)

    # --- zones

    def dated_props(self):
        for c in self.events():
            for p in c.props():
                if p.param("TZID") is not None:
                    yield c, p

    def zone_names(self):
        defs = Resolver(self.cal).defs
        renamed = {}
        for c, p in self.dated_props():
            tzid = p.param("TZID")
            new = self.o.map_tz.get(tzid) or self.o.map_tz.get(tzid.strip())
            code = "TZID_UNKNOWN"
            if not new and tzid.strip().lower() not in defs and tzid.strip().upper() not in UTC_NAMES and iana_names():
                if iana_like(tzid):
                    new, code = iana_like(tzid), "ZONE_NAME"
                elif windows_to_iana(tzid) in iana_names():
                    new, code = windows_to_iana(tzid), "WINDOWS_ZONE"
            if new and new != tzid:
                p.set(TZID=new)
                renamed.setdefault((tzid, new, code), []).append(p)
        for (old, new, code), props in renamed.items():
            self.did(code, props[0], "changed time zone %s to %s on %d propert%s" % (clean(old), new, len(props), "y" if len(props) == 1 else "ies"))
        used = {p.param("TZID").strip().lower() for _, p in self.dated_props()}
        for old, new, _ in renamed:
            z = defs.get(old.strip().lower())
            if z is not None and old.strip().lower() not in used and z in self.cal.items:
                self.cal.items.remove(z)

    def anchor(self):
        for c in self.events():
            done = []
            for p in c.props():
                if p.name in DATED:
                    try:
                        if {w.kind for w, _ in prop_whens(p)} == {"floating"}:
                            p.set(TZID=self.o.floating_tz)
                            done.append(p)
                    except ValueError:
                        pass
            if done:
                self.did("FLOATING_TIME", done[0], "gave %s the time zone %s" % (", ".join(sorted({p.name for p in done})), self.o.floating_tz), c)

    def definitions(self):
        """Add missing VTIMEZONEs; replace broken ones, and all of them with refresh_zones."""
        needed = {}
        for c, p in self.dated_props():
            years = needed.setdefault(p.param("TZID"), set())
            try:
                years.update(w.dt.year for w, _ in prop_whens(p))
            except ValueError:
                pass
            for r in c.props("RRULE"):
                m = re.search(r"UNTIL=(\d{4})", r.value)
                years.add(int(m.group(1)) if m else self.now.year + 5)
        defs = Resolver(self.cal).defs
        at = next((n for n, i in enumerate(self.cal.items) if not isinstance(i, (Prop, BadLine))), len(self.cal.items))
        for tzid, years in needed.items():
            old = defs.get(tzid.strip().lower())
            name = iana_like(tzid) or windows_to_iana(tzid)
            if name not in iana_names() or not years or tzid.strip().upper() in UTC_NAMES:
                continue
            broken = False
            if old is not None:
                try:
                    FileZone(old).offset(self.now)
                except (ZoneError, OverflowError):
                    broken = True
                if not broken and not (self.o.refresh_zones and tzid not in FIXED_NAMES):
                    continue
            try:
                new = make_vtimezone(name, min(years), min(max(years), max(self.now.year, min(years)) + 60))
            except (ZoneError, OverflowError) as e:
                raise IcsError(str(e))
            new.get("TZID").value = tzid
            if old is None:
                self.cal.items.insert(at, new)
                self.did("TZID_NOT_DEFINED", self.cal, "added a definition for %s" % clean(tzid))
            elif list(old.lines()) != list(new.lines()):
                self.cal.items[self.cal.items.index(old)] = new
                self.did("ZONE_BROKEN" if broken else "ZONE_DISAGREES", old, "replaced the definition of %s from the system database" % clean(tzid))

    # --- events

    def own_uid(self, c):
        """A UID made from the content. Identical events are numbered, so that none of them is taken for a copy."""
        text = "\n".join(content(c))
        n = self.seen_text.setdefault(text, 1)
        while True:
            uid = str(uuid.uuid5(uuid.NAMESPACE_URL, "ics-doctor:%s%s" % (text, "" if n == 1 else "#%d" % n)))
            if uid not in self.uids:
                self.uids.add(uid)
                return uid
            n = self.seen_text[text] = n + 1

    def duplicates(self):
        gone = set()
        for s in ev.group(self.cal, "VEVENT"):
            keep = [s.master] + s.overrides
            texts = {tuple(content(k)) for k in keep if k is not None} if s.twins or s.superseded else set()
            for n, c in enumerate(s.twins + s.superseded):
                if tuple(content(c)) in texts:
                    gone.add(id(c))
                    self.did("DUPLICATE_EVENT", c, "removed an identical copy", c)
                elif self.o.new_uids and c in s.twins:
                    if s.overrides:
                        raise IcsError("UID %s is shared by different events and also has changed occurrences; "
                                       "it is not clear which event those belong to" % clean(s.uid)[:60])
                    texts.add(tuple(content(c)))
                    c.get("UID").set(self.own_uid(c))
                    self.did("DUPLICATE_UID", c, "gave it its own UID", c)
        if gone:
            self.cal.items = [i for i in self.cal.items if id(i) not in gone]

    def identity(self, c):
        if not (c.value("UID") or "").strip():
            new = self.own_uid(c)
            if c.get("UID") is not None:
                c.get("UID").set(new)
            else:
                c.add("UID", new)
            self.did("UID_MISSING", c, "added a UID made from the event's content, so repairing the same file again gives the same UID", c)
        p = c.get("DTSTAMP")
        if p is None:
            c.add("DTSTAMP", stamp(self.now) + "Z")
            self.did("DTSTAMP_MISSING", c, "added DTSTAMP", c)
        else:
            try:
                w = prop_when(p)
            except ValueError:
                return
            if w.kind != "utc":
                p.set(stamp(w.naive()) + "Z", TZID=None, VALUE=None)
                self.did("DTSTAMP_NOT_UTC", p, "marked DTSTAMP as UTC", c)

    def ends(self, c):
        start, end, dur = c.get("DTSTART"), c.get("DTEND"), c.get("DURATION")
        if start is None or end is None:
            return
        try:
            a, b = prop_when(start), prop_when(end)
        except ValueError:
            return
        if a.kind == b.kind == "date" and a.dt == b.dt and b.dt < dt.date.max:
            end.set(When("date", b.dt + DAY).raw())
            self.did("ALLDAY_END_SAME", end, "DTEND: %s -> %s, the day after the last day" % (b, b.dt + DAY), c)
        if a.kind != "date" and (a.kind, a.dt, a.tzid) == (b.kind, b.dt, b.tzid) and dur is None:
            c.items.remove(end)
            self.did("END_SAME", end, "removed DTEND, which was the same as DTSTART; the event still has no length", c)
            return
        if dur is not None:
            try:
                d = parse_duration(dur.value)
                resolver = self.resolver
                x, y = ev.instant(a, resolver) or a.naive(), ev.instant(b, resolver) or b.naive()
                if (a.kind == "date") == (b.kind == "date") and y - x == dt.timedelta(d.days, d.seconds):
                    c.items.remove(dur)
                    self.did("END_AND_DURATION", dur, "removed DURATION, which says the same as DTEND", c)
            except (ValueError, OverflowError):
                pass

    def all_day(self, s):
        """Turn a midnight-to-midnight series into an all-day one."""
        comps = [s.master] + s.overrides
        resolver = self.resolver
        try:
            a, b = prop_when(s.master.get("DTSTART")), prop_when(s.master.get("DTEND"))
            if a.kind == "date" or b.kind != a.kind or a.tzid != b.tzid or a.dt.time() != dt.time() or b.dt.time() != dt.time() or b.dt <= a.dt:
                return
            zone = ev.zone_of(a, resolver)
            plan = []
            for c in comps:
                for p in c.props():
                    if p.name in DATED:
                        days = []
                        for w, extra in prop_whens(p):
                            u = ev.instant(w, resolver)
                            local = zone.from_utc(u) if zone and u is not None else w.naive()
                            if extra or local.time() != dt.time():
                                return
                            days.append(When("date", local.date()).raw())
                        plan.append((p, ",".join(days)))
                for p in c.props("RRULE"):
                    r = Rule(p.value)
                    if any(k in r.parts for k in ("BYHOUR", "BYMINUTE", "BYSECOND")):
                        return
                    if r.until:
                        u = parse_when(r.until)
                        local = zone.from_utc(u.dt) if zone and u.kind == "utc" else u.naive()
                        plan.append((p, re.sub(r"(?i)UNTIL=[^;]*", "UNTIL=" + When("date", local.date()).raw(), p.value)))
        except (AttributeError, ValueError, OverflowError):
            return
        for p, value in plan:
            if p.name == "RRULE":
                p.set(value)
            else:
                p.set(value, TZID=None, VALUE="DATE")
        self.did("UTC_MIDNIGHT", s.master.get("DTSTART"), "made it an all-day event on %s" % a.dt.date(), s.master)

    def recurrence(self, s):
        c = s.master
        rules = c.props("RRULE")
        try:
            start = prop_when(c.get("DTSTART"))
            resolver = self.resolver
            zone = ev.zone_of(start, resolver)
            rule = Rule(rules[0].value) if rules else None
            forms = {"date": {"date"}, "floating": {"floating"}}.get(start.kind, {"utc", "zoned"})
            named = [w for p in c.props("EXDATE") + [x.get("RECURRENCE-ID") for x in s.overrides] for w, _ in prop_whens(p)]
            if not self.o.match_by_day and all(w.kind in forms for w in named) and not (rule and rule.until and not ev.until_bounds(rule, start, zone)[2]):
                return
            horizon = horizon_for(rule, start, c, s.overrides)
            ex = ev.expand_component(c, resolver, horizon, s.overrides)
        except (AttributeError, ValueError, OverflowError, BadRule, ev.Refused):
            return
        if rule and rule.until:
            low, high, conforming = ev.until_bounds(rule, start, zone)
            if not conforming and (not ex.until_doubt or self.o.until_day):
                u = parse_when(rule.until)
                value = low if self.o.until_day == "exclude" else high
                if not ex.until_doubt and u.kind != "date":
                    value = zone.to_utc(u.dt)[0] if zone else u.dt if start.kind == "floating" else low
                text = When("date", value.date()).raw() if start.kind == "date" else stamp(value) + ("Z" if zone else "")
                rules[0].set(re.sub(r"(?i)UNTIL=[^;]*", "UNTIL=" + text, rules[0].value))
                self.did("UNTIL_FORM", rules[0], "UNTIL: %s -> %s" % (rule.until, text), c)

        def written(whens, prop):
            """Rewrite values in DTSTART's form."""
            if start.kind == "date":
                prop.set(",".join(When("date", w.date()).raw() for w in whens), TZID=None, VALUE="DATE")
            else:
                prop.set(",".join(When(start.kind, w).raw() for w in whens), TZID=start.tzid if start.kind == "zoned" else None, VALUE=None)

        days = {}

        def by_day(when):
            """Occurrences on the day a mistimed exception names, if the user said the day is what counts."""
            if not self.o.match_by_day or when.kind == "date":
                return None
            u = ev.instant(when, resolver)
            local = zone.from_utc(u) if zone and u is not None else when.naive()
            if not days:
                for o in ex.occurrences:
                    if not o.changed:
                        days.setdefault(o.local.date(), []).append(o)
            return days.get(local.date())

        for p in c.props("EXDATE"):
            values = prop_whens(p)
            loose = [ex.ex_loose.get((p, n)) or (None if (p, n) in ex.ex_used else by_day(w)) for n, (w, _) in enumerate(values)]
            if not any(loose) or any(x and len(x) > 1 for x in loose):
                continue
            new = []
            for (w, _), hit in zip(values, loose):
                if hit:
                    new.append(hit[0].local)
                elif start.kind == "date" and w.kind == "date" or start.kind == "floating" and w.kind == "floating":
                    new.append(w.naive())
                elif zone and w.kind in ("utc", "zoned"):
                    new.append(zone.from_utc(ev.instant(w, resolver)))
                else:
                    break
            if len(new) == len(values):
                old = mask(clean(p.text()))[:80]
                written(new, p)
                self.did("EXDATE_FORM" if any((p, n) in ex.ex_loose for n in range(len(values))) else "EXDATE_WRONG_TIME", p, "%s -> %s" % (old, mask(clean(p.text()))[:80]), c)
        for comp in s.overrides:
            hits = ex.rid_loose.get(comp) or (None if comp in ex.rid_used else by_day(prop_when(comp.get("RECURRENCE-ID"))))
            if hits and len(hits) == 1:
                p = comp.get("RECURRENCE-ID")
                old = clean(p.text())
                written([hits[0].local], p)
                self.did("RECURRENCE_ID_FORM" if comp in ex.rid_loose else "RECURRENCE_ID_UNMATCHED", p, "%s -> %s" % (old, clean(p.text())), comp)


def fixed_copy(doc, options=None, now=None):
    """(repaired document, changes) leaving the original untouched."""
    new = copy.deepcopy(doc)
    return new, fix(new, options, now)
