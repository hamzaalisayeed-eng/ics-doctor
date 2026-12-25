"""Builds a calendar from a small JSON description, and refuses descriptions that would import wrong."""
import datetime as dt
import re
import uuid

import icsd_events as ev
from icsd_check import horizon_for
from icsd_core import Component, IcsError, MAX_BYTES, Prop, When, escape, parse_document, serialise, stamp
from icsd_fix import Options, _Fixer
from icsd_rrule import BadRule, DAYS, Rule, expand
from icsd_tz import DAY, Resolver, ZoneError, iana_like, named_zone

CALENDAR_KEYS = {"name", "zone", "events"}
EVENT_KEYS = {"title", "start", "end", "minutes", "last_day", "zone", "repeat", "skip", "changes", "location", "description",
              "url", "reminder_minutes", "uid", "sequence", "busy", "status"}
REPEAT_KEYS = {"every", "interval", "on", "days", "months", "until", "count"}
CHANGE_KEYS = {"occurrence", "start", "end", "minutes", "last_day", "title", "location", "description", "cancelled"}
FREQ = {"day": "DAILY", "weekday": "WEEKLY", "week": "WEEKLY", "month": "MONTHLY", "year": "YEARLY"}


def _keys(d, allowed, where):
    if not isinstance(d, dict):
        raise IcsError("%s must be an object" % where)
    extra = sorted(set(d) - allowed)
    if extra:
        raise IcsError("%s has unknown keys: %s. Known: %s" % (where, ", ".join(map(str, extra)), ", ".join(sorted(allowed))))


def _time(text, where):
    """'2026-03-02' or '2026-03-02T09:00'."""
    if not isinstance(text, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d([T ]\d\d:\d\d(:\d\d)?)?", text, re.ASCII):
        raise IcsError("%s: %r must look like 2026-03-02 or 2026-03-02T09:00 (no offset; use \"zone\")" % (where, text))
    try:
        if len(text) == 10:
            return dt.date(*map(int, text.split("-")))
        return dt.datetime.strptime(text.replace(" ", "T")[:19].ljust(19, "0") if len(text) > 16 else text.replace(" ", "T") + ":00", "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        raise IcsError("%s: %s is not a real date" % (where, text))


def _whole(value, low, where):
    if not isinstance(value, int) or isinstance(value, bool) or value < low:
        raise IcsError("%s must be a whole number of %d or more" % (where, low))
    return value


class _Event:
    def __init__(self, spec, default_zone, where):
        _keys(spec, EVENT_KEYS, where)
        self.where = where
        if not isinstance(spec.get("title"), str) or not spec["title"].strip():
            raise IcsError("%s needs a title" % where)
        self.where = where = "%s (%s)" % (where, spec["title"][:40])
        if "start" not in spec:
            raise IcsError("%s needs a start" % where)
        self.start = _time(spec["start"], where + " start")
        self.is_date = not isinstance(self.start, dt.datetime)
        self.zone = self.tzid = None
        if self.is_date:
            self.kind = "date"
            if "minutes" in spec:
                raise IcsError("%s: an all-day event takes last_day, not minutes" % where)
        else:
            name = spec.get("zone", default_zone)
            if name is not None and not isinstance(name, str):
                raise IcsError("%s: zone must be text, such as \"Europe/Berlin\"" % where)
            if not name:
                raise IcsError("%s has a time but no zone. Give \"zone\" (for example \"Europe/Berlin\"), \"UTC\", or \"floating\" "
                               "for a time that is the same on every clock" % where)
            if name == "floating":
                self.kind = "floating"
            else:
                try:
                    self.zone = named_zone(name)
                except ZoneError as e:
                    raise IcsError("%s: %s" % (where, e))
                if self.zone.source == "utc":
                    self.kind = "utc"
                elif iana_like(name) != name:
                    raise IcsError("%s: write the zone as %s" % (where, self.zone.name))
                else:
                    self.kind, self.tzid = "zoned", name
        self.spec = spec

    def prop(self, name, value):
        w = When(self.kind, value, self.tzid)
        params = [("VALUE", ["DATE"])] if self.is_date else [("TZID", [self.tzid])] if self.tzid else []
        return Prop(name, params, w.raw())

    def real(self, value, where):
        if self.zone is not None and self.zone.to_utc(value)[1] == "gap":
            raise IcsError("%s: %s does not exist in %s, because clocks go forward over it" % (where, value, self.tzid))
        return value

    def end(self, spec, start, where):
        given = [k for k in ("end", "minutes", "last_day") if k in spec]
        if len(given) > 1:
            raise IcsError("%s: give only one of end, minutes and last_day" % where)
        if self.is_date:
            if "end" in spec:
                raise IcsError("%s: for an all-day event give last_day (the last day it covers), not end" % where)
            last = _time(spec["last_day"], where + " last_day") if "last_day" in spec else start
            if isinstance(last, dt.datetime) or last < start:
                raise IcsError("%s: last_day must be a date on or after the start" % where)
            return last + DAY
        if "last_day" in spec:
            raise IcsError("%s: last_day is only for all-day events" % where)
        if "minutes" in spec:
            delta = dt.timedelta(minutes=_whole(spec["minutes"], 1, where + " minutes"))
            return self.zone.from_utc(self.zone.to_utc(start)[0] + delta) if self.zone else start + delta
        if "end" not in spec:
            return None
        end = _time(spec["end"], where + " end")
        if not isinstance(end, dt.datetime) or (self.zone.to_utc(end)[0] <= self.zone.to_utc(start)[0] if self.zone else end <= start):
            raise IcsError("%s: the end must be a time after the start" % where)
        return self.real(end, where + " end")

    def rule(self):
        r, where = self.spec["repeat"], self.where + " repeat"
        _keys(r, REPEAT_KEYS, where)
        if not isinstance(r.get("every"), str) or r["every"] not in FREQ:
            raise IcsError("%s: every must be one of %s" % (where, ", ".join(FREQ)))
        parts = ["FREQ=" + FREQ[r["every"]]]
        if "interval" in r:
            parts.append("INTERVAL=%d" % _whole(r["interval"], 1, where + " interval"))
        on = r.get("on", DAYS[:5] if r["every"] == "weekday" else None)
        for key, name, value in (("months", "BYMONTH", r.get("months")), ("days", "BYMONTHDAY", r.get("days")), ("on", "BYDAY", on)):
            if value is not None:
                if not isinstance(value, list) or not value:
                    raise IcsError("%s: %s must be a list" % (where, key))
                parts.append("%s=%s" % (name, ",".join(str(v).upper() for v in value)))
        if "until" in r and "count" in r:
            raise IcsError("%s: give until or count, not both" % where)
        if "count" in r:
            parts.append("COUNT=%d" % _whole(r["count"], 1, where + " count"))
        if "until" in r:
            last = _time(r["until"], where + " until")
            if isinstance(last, dt.datetime):
                raise IcsError("%s: until is the last day, as a date" % where)
            if self.is_date:
                parts.append("UNTIL=" + When("date", last).raw())
            else:
                moment = dt.datetime.combine(last, dt.time(23, 59, 59))
                parts.append("UNTIL=" + (stamp(self.zone.to_utc(moment)[0]) + "Z" if self.zone else stamp(moment)))
        text = ";".join(parts)
        try:
            rule = Rule(text)
        except BadRule as e:
            raise IcsError("%s: %s" % (where, e))
        if rule.refuse():
            raise IcsError("%s: %s" % (where, rule.refuse()))
        if r["every"] == "month" and self.start.day > 28 and not rule.byday and "days" not in r:
            raise IcsError("%s: months without day %d would be skipped. Write \"days\": [-1] for the last day of the month, or \"days\": [%d] if skipping is right"
                           % (where, self.start.day, self.start.day))
        begin = self.start if not self.is_date else dt.datetime.combine(self.start, dt.time())
        first = next(expand(rule, begin, dt.datetime(min(begin.year + 12, 9999), 12, 31), self.is_date), None)
        if first != begin:
            raise IcsError("%s: the start is not one of the repeating dates%s" % (where, "; the first one is %s (%s)"
                           % (first.date() if self.is_date else first.isoformat(), first.strftime("%A")) if first else ""))
        return text

    def occurrence(self, value, dates, where):
        """Match '2026-03-09' or a full time to a real occurrence of the series."""
        w = _time(value, where)
        day = w.date() if isinstance(w, dt.datetime) else w
        hits = [d for d in dates if d.date() == day and (not isinstance(w, dt.datetime) or d == w)]
        if len(hits) != 1:
            raise IcsError("%s: %s is not an occurrence of the series" % (where, value))
        return hits[0].date() if self.is_date else hits[0]

    def once(self, value, dates, where):
        """The occurrence, refusing a second instruction for the same one."""
        found = self.occurrence(value, dates, where)
        if found in self.used:
            raise IcsError("%s: %s already has a skip or change" % (where, value))
        self.used.add(found)
        return found

    def build(self, calendar_name, now):
        s, where, out = self.spec, self.where, []
        c = Component("VEVENT")
        self.real(self.start, where + " start")
        uid = s.get("uid") or str(uuid.uuid5(uuid.NAMESPACE_URL, "ics-doctor-make:%s:%s:%s" % (calendar_name, s["title"], s["start"])))
        if not isinstance(uid, str) or not uid.isprintable():
            raise IcsError("%s: uid must be plain text" % where)
        status = s.get("status", "confirmed")
        if not isinstance(status, str) or status.upper() not in ("CONFIRMED", "TENTATIVE", "CANCELLED"):
            raise IcsError("%s: status must be confirmed, tentative or cancelled" % where)
        seq = _whole(s.get("sequence", 0), 0, where + " sequence")
        c.items = [Prop("UID", [], uid), Prop("DTSTAMP", [], stamp(now) + "Z"), Prop("SEQUENCE", [], str(seq)), self.prop("DTSTART", self.start)]
        end = self.end(s, self.start, where)
        if end is not None:
            c.items.append(self.prop("DTEND", end))
        self.texts(c, s, where)
        if status.upper() != "CONFIRMED":
            c.items.append(Prop("STATUS", [], status.upper()))
        if s.get("busy") is False or (self.is_date and s.get("busy") is not True):
            c.items.append(Prop("TRANSP", [], "TRANSPARENT"))
        if not isinstance(s.get("skip", []), list) or not isinstance(s.get("changes", []), list):
            raise IcsError("%s: skip and changes must be lists" % where)
        dates = []
        if "repeat" in s:
            c.items.append(Prop("RRULE", [], self.rule()))
            start = When(self.kind, self.start, self.tzid)
            far = horizon_for(Rule(c.value("RRULE")), start, c, [])
            named = [v for v in list(s.get("skip") or []) + [x.get("occurrence") for x in s.get("changes") or [] if isinstance(x, dict)] if isinstance(v, str)]
            latest = max([_time(v, where + " skip/changes") for v in named], key=lambda d: d.timetuple()[:6], default=None)
            if latest:
                latest = latest if isinstance(latest, dt.datetime) else dt.datetime.combine(latest, dt.time())
                far = max(far, min(latest, far + 60 * 366 * DAY) + 2 * DAY)
            try:
                found = ev.expand_component(c, Resolver(), far)
            except ev.Refused as e:
                raise IcsError("%s: %s" % (where, e))
            dates = [o.local for o in found.occurrences]
        elif s.get("skip") or s.get("changes"):
            raise IcsError("%s: skip and changes need repeat" % where)
        self.used = set()
        for value in s.get("skip", []):
            c.items.append(self.prop("EXDATE", self.once(value, dates, where + " skip")))
        if "reminder_minutes" in s:
            a = Component("VALARM")
            a.items = [Prop("ACTION", [], "DISPLAY"), Prop("DESCRIPTION", [], escape(s["title"])),
                       Prop("TRIGGER", [], "-PT%dM" % _whole(s["reminder_minutes"], 0, where + " reminder_minutes"))]
            c.items.append(a)
        out.append(c)
        for n, ch in enumerate(s.get("changes", []), 1):
            out.append(self.change(ch, c, dates, "%s change %d" % (where, n)))
        return out

    def texts(self, c, s, where):
        for key, name in (("title", "SUMMARY"), ("location", "LOCATION"), ("description", "DESCRIPTION")):
            if key in s:
                if not isinstance(s[key], str):
                    raise IcsError("%s: %s must be text" % (where, key))
                c.items = [i for i in c.items if i.name != name]
                c.items.append(Prop(name, [], escape(re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", s[key]))))
        if "url" in s:
            if not isinstance(s["url"], str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9+.-]*:[!-~]+", s["url"]):
                raise IcsError("%s: url must be a full address such as https://example.com" % where)
            c.items.append(Prop("URL", [], s["url"]))

    def change(self, ch, master, dates, where):
        _keys(ch, CHANGE_KEYS, where)
        original = self.once(ch.get("occurrence"), dates, where + " occurrence")
        c = Component("VEVENT")
        keep = ("UID", "DTSTAMP", "SEQUENCE", "SUMMARY", "LOCATION", "DESCRIPTION", "TRANSP", "URL", "STATUS")
        c.items = [Prop(p.name, p.params, p.value) for p in master.props() if p.name in keep]
        c.items.insert(3, self.prop("RECURRENCE-ID", original))
        start = _time(ch["start"], where + " start") if "start" in ch else original
        if isinstance(start, dt.datetime) == self.is_date:
            raise IcsError("%s: start must be a %s like the series" % (where, "date" if self.is_date else "time"))
        self.real(start, where + " start") if not self.is_date else None
        c.items.insert(4, self.prop("DTSTART", start))
        if any(k in ch for k in ("end", "minutes", "last_day")):
            end = self.end(ch, start, where)
        else:
            end = self.end({k: self.spec[k] for k in ("end", "minutes", "last_day") if k in self.spec}, self.start, where)
            if end is not None:
                end = start + (end - self.start)
        if end is not None:
            c.items.insert(5, self.prop("DTEND", end))
        self.texts(c, ch, where)
        if not isinstance(ch.get("cancelled", False), bool):
            raise IcsError("%s: cancelled must be true or false" % where)
        if ch.get("cancelled"):
            c.items = [i for i in c.items if i.name != "STATUS"] + [Prop("STATUS", [], "CANCELLED")]
        else:
            for a in master.children("VALARM"):         # a changed copy stands alone, so it needs its own reminder
                own = Component("VALARM")
                own.items = [Prop(p.name, p.params, c.value("SUMMARY") if p.name == "DESCRIPTION" else p.value) for p in a.props()]
                c.items.append(own)
        return c


def make(spec, now=None):
    """Returns the finished file as bytes, already re-read and checked by the caller's usual route."""
    now = now or dt.datetime.now(dt.timezone.utc).replace(tzinfo=None, microsecond=0)
    _keys(spec, CALENDAR_KEYS, "the calendar")
    events = spec.get("events")
    if not isinstance(events, list) or not events:
        raise IcsError("the calendar needs a list of events")
    name = spec.get("name", "")
    if not isinstance(name, str):
        raise IcsError("name must be text")
    cal = Component("VCALENDAR")
    cal.items = [Prop("VERSION", [], "2.0"), Prop("PRODID", [], "-//ics-doctor//make//EN"), Prop("CALSCALE", [], "GREGORIAN")]
    if name:
        cal.items.append(Prop("X-WR-CALNAME", [], escape(name)))
    seen = {}
    for n, e in enumerate(events, 1):
        built = _Event(e, spec.get("zone"), "event %d" % n).build(name, now)
        uid = built[0].value("UID")
        if uid in seen:
            raise IcsError("events %d and %d are the same or share a uid" % (seen[uid], n))
        seen[uid] = n
        cal.items += built
    _Fixer(cal, Options(), [], now).definitions()
    data = serialise([cal])
    if len(data) > MAX_BYTES:
        raise IcsError("the calendar would be larger than this tool reads back")
    return data, parse_document(data)
