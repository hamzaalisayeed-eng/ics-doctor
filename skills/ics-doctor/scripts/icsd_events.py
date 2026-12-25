"""Turns VEVENTs into actual occurrences: DTSTART, RRULE, RDATE, EXDATE and RECURRENCE-ID together."""
import datetime as dt

from icsd_core import Duration, When, clean, mask, parse_duration, parse_when, prop_when, prop_whens, title
from icsd_rrule import BadRule, Rule, Unsupported, expand
from icsd_tz import FIXED_NAMES, UTCZone, ZoneError

MAX_OCCURRENCES = 50000
MAX_PASSED = 1000000        # occurrences before the wanted period, which are only counted
DAY = dt.timedelta(days=1)
UTC = UTCZone()


class Refused(Exception):
    """This series cannot be expanded with certainty; the text says why."""


class Occurrence:
    __slots__ = ("kind", "local", "utc", "end_local", "end_utc", "zone", "end_zone", "notes", "sure", "comp", "changed", "cancelled", "original")

    def __init__(self, kind, local, utc, zone, comp):
        self.kind, self.local, self.utc, self.zone, self.comp = kind, local, utc, zone, comp
        self.end_local = self.end_utc = None
        self.end_zone = zone
        self.notes, self.sure, self.changed, self.cancelled = [], True, False, False
        self.original = None

    @property
    def key(self):
        return self.utc if self.utc is not None else self.local

    @property
    def offset(self):
        return None if self.utc is None else self.zone.offset(self.utc)

    def doubt(self, note):
        self.sure = False
        if note not in self.notes:
            self.notes.append(note)

    def note(self, note):
        if note not in self.notes:
            self.notes.append(note)


def zone_of(when, resolver):
    if when.kind == "utc":
        return UTC
    return resolver.resolve(when.tzid) if when.kind == "zoned" else None


def instant(when, resolver):
    """UTC time of a When, or None for floating times and dates."""
    z = zone_of(when, resolver)
    return z.to_utc(when.dt)[0] if z else None


class Series:
    """Everything in one calendar that shares a UID."""

    def __init__(self, uid):
        self.uid, self.master, self.overrides, self.superseded, self.twins = uid, None, [], [], []


def _rank(comp):
    seq = (comp.value("SEQUENCE") or "0").strip()
    return (int(seq) if seq.isascii() and seq.isdigit() and len(seq) < 10 else 0, (comp.value("DTSTAMP") or "").strip())


def group(cal, name="VEVENT"):
    """Series in file order. Of several copies of one event, the highest SEQUENCE then DTSTAMP is current.
    Copies that tie are kept as twins: a real clash that the reader has to know about."""
    table, order, copies = {}, [], {}
    for n, comp in enumerate(cal.children(name)):
        uid = (comp.value("UID") or "").strip()
        key = uid or ("missing", n)
        if key not in table:
            table[key] = Series(uid)
            order.append(table[key])
        s = table[key]
        rid = comp.get("RECURRENCE-ID")
        if rid is None:
            if s.master is None:
                s.master = comp
            elif _rank(comp)[0] > _rank(s.master)[0]:
                s.superseded += [s.master] + s.twins
                s.master, s.twins = comp, []
            elif _rank(comp)[0] < _rank(s.master)[0]:
                s.superseded.append(comp)
            else:
                s.twins.append(comp)
        else:
            named = (key, rid.value.strip(), rid.param("TZID"))
            if named not in copies:
                copies[named] = len(s.overrides)
                s.overrides.append(comp)
            elif _rank(comp) > _rank(s.overrides[copies[named]]):
                s.superseded.append(s.overrides[copies[named]])
                s.overrides[copies[named]] = comp
            else:
                s.superseded.append(comp)
    return order


def start_of(comp):
    p = comp.get("DTSTART")
    if p is None:
        raise Refused("it has no DTSTART")
    try:
        return prop_when(p)
    except ValueError as e:
        raise Refused("DTSTART: %s" % e)


def _place(kind, local, zone, comp):
    if zone is None:
        return Occurrence(kind, local, None, None, comp)
    utc, state = zone.to_utc(local)
    o = Occurrence(kind, local, utc, zone, comp)
    if state == "gap":
        o.local = zone.from_utc(utc)
        o.note("%s does not exist that day because clocks go forward; it becomes %s" % (local.strftime("%H:%M"), o.local.strftime("%H:%M")))
    elif state == "ambiguous":
        o.note("%s happens twice that day because clocks go back; this is the first one" % local.strftime("%H:%M"))
    return o


class _Ends:
    """Works out the end of each occurrence from DTEND or DURATION."""

    def __init__(self, comp, start, first, resolver):
        self.zone = first.zone
        self.elapsed, self.days, self.wall = dt.timedelta(0), 0, None
        end, dur = comp.get("DTEND"), comp.get("DURATION")
        try:
            if end is not None:
                w = prop_when(end)
                if (w.kind == "date") != (start.kind == "date"):
                    raise Refused("DTSTART and DTEND are of different types")
                if start.kind == "date":
                    self.elapsed = w.dt - start.dt
                    return
                zone = zone_of(w, resolver)
                if (zone is None) != (first.zone is None):
                    raise Refused("one of DTSTART and DTEND is floating and the other is not")
                self.elapsed = (zone.to_utc(w.dt)[0] - first.utc) if zone else w.dt - start.dt
                if zone and zone.name == first.zone.name:
                    self.wall = w.dt - start.dt
                self.zone = zone
            elif dur is not None:
                d = parse_duration(dur.value)
                self.days, self.elapsed = d.days, dt.timedelta(seconds=d.seconds)
            elif start.kind == "date":
                self.elapsed = DAY
        except ZoneError as e:
            raise Refused("DTEND: %s" % e)
        except ValueError as e:
            raise Refused("end time: %s" % e)

    def apply(self, o, period_end=None, resolver=None):
        o.end_zone = self.zone
        if isinstance(period_end, When):
            o.end_utc = instant(period_end, resolver)
            o.end_local = o.zone.from_utc(o.end_utc) if o.end_utc is not None and o.zone else period_end.naive()
            return
        days, elapsed, wall = self.days, self.elapsed, self.wall
        if isinstance(period_end, Duration):
            days, elapsed, wall = period_end.days, dt.timedelta(seconds=period_end.seconds), None
        if o.utc is None:
            o.end_local = o.local + dt.timedelta(days) + elapsed
            return
        begin = o.zone.to_utc(o.local + dt.timedelta(days))[0] if days else o.utc
        o.end_utc = begin + elapsed
        o.end_local = (o.end_zone or o.zone).from_utc(o.end_utc)
        if wall is not None and o.end_local != o.local + wall:
            o.note("a clock change falls inside this event; it ends %s after the same elapsed time, but some programs show %s"
                   % (o.end_local.strftime("%H:%M"), (o.local + wall).strftime("%H:%M")))


def until_bounds(rule, start, zone):
    """(low, high, conforming) on the scale of occurrence keys. Between low and high, programs disagree."""
    try:
        u = parse_when(rule.until)
    except ValueError as e:
        raise BadRule("UNTIL: %s" % e)
    midnight = dt.time()
    last = dt.time(23, 59, 59)
    if start.kind == "date":
        if u.kind == "date":
            return u.naive(), u.naive(), True
        low = dt.datetime.combine(u.dt.date(), midnight)
        high = low if u.dt.time() in (midnight, last) else dt.datetime.combine((u.dt + dt.timedelta(hours=14)).date(), midnight)
        return low, high, False
    if zone is None:
        if u.kind == "floating":
            return u.dt, u.dt, True
        if u.kind == "utc":
            return u.dt - dt.timedelta(hours=12), u.dt + dt.timedelta(hours=14), False
        return dt.datetime.combine(u.dt, midnight), dt.datetime.combine(u.dt, last), False
    if u.kind == "utc":
        return u.dt, u.dt, True
    if u.kind == "date":
        return zone.to_utc(dt.datetime.combine(u.dt, midnight))[0], zone.to_utc(dt.datetime.combine(u.dt, last))[0], False
    readings = sorted((u.dt, zone.to_utc(u.dt)[0]))
    return readings[0], readings[1], False


class _Index:
    """Looks up whether an occurrence is named by a list of EXDATE or RECURRENCE-ID values."""

    def __init__(self, start_kind, resolver):
        self.date_series, self.floating = start_kind == "date", start_kind == "floating"
        self.resolver = resolver
        self.exact, self.by_date, self.by_local = {}, {}, {}
        self.used = False

    def add(self, when, tag):
        if self.date_series:
            table = self.exact if when.kind == "date" else self.by_date
            key = when.naive().replace(hour=0, minute=0, second=0)
        elif when.kind == "date":
            table, key = self.by_date, when.naive()
        elif self.floating:
            table, key = self.exact if when.kind == "floating" else self.by_local, when.dt
        elif when.kind == "floating":
            table, key = self.by_local, when.dt
        else:
            table, key = self.exact, instant(when, self.resolver)
        table.setdefault(key, []).append(tag)
        self.used = True

    def find(self, o):
        """('exact' or 'loose', [tags]) or None."""
        if o.key in self.exact:
            return "exact", self.exact[o.key]
        for table, key in ((self.by_local, o.local), (self.by_date, dt.datetime.combine(o.local.date(), dt.time()))):
            if key in table:
                return "loose", table[key]
        return None


class Expansion:
    def __init__(self):
        self.occurrences = []
        self.start = None
        self.zone = None
        self.complete = False        # True if the series ends before the horizon
        self.in_rule = True          # DTSTART is one of the rule's own dates
        self.cut_by_until = []       # rule dates later than UNTIL but on the same calendar day
        self.until_doubt = []
        self.dropped = 0             # occurrences removed by EXDATE
        self.ex_used, self.ex_loose = set(), {}     # tags of EXDATE values: exact hits; loose tag -> [occurrences]
        self.rid_used, self.rid_loose = set(), {}
        self.multi = False
        self.skipped = 0             # real occurrences left out because of `earliest`


def _skip_limit(earliest, first, overrides):
    """Rule dates before this cannot matter to a reader who only wants dates from `earliest` on."""
    if earliest is None:
        return None
    limit = earliest - (first.end_local - first.local) - 3 * DAY
    named = [prop_when(c.get("RECURRENCE-ID")).naive() - 3 * DAY for c in overrides]
    return min([limit] + named)


def expand_component(comp, resolver, horizon, overrides=(), earliest=None):
    """All occurrences of one event that start up to `horizon` (naive, in the event's own zone).

    Overrides are applied by their RECURRENCE-ID. With `earliest`, dates well before it may be left out. Raises Refused rather than guess.
    """
    out = Expansion()
    start = out.start = start_of(comp)
    if overrides and start.naive().year < 9900:         # reach every original date that a changed copy names
        try:
            named = max(prop_when(c.get("RECURRENCE-ID")).naive() for c in overrides)
        except ValueError as e:
            raise Refused("RECURRENCE-ID: %s" % e)
        horizon = max(horizon, min(named, start.naive() + 60 * 366 * DAY) + 2 * DAY)
    try:
        zone = out.zone = zone_of(start, resolver)
        rules = comp.props("RRULE")
        if comp.get("EXRULE"):
            raise Refused("EXRULE is not supported (RFC 5545 removed it)")
        if len(rules) > 1:
            raise Refused("it has %d RRULEs, and RFC 5545 leaves their meaning undefined" % len(rules))
        rule = Rule(rules[0].value) if rules else None
        first = _place(start.kind, start.naive(), zone, comp)
        ends = _Ends(comp, start, first, resolver)
        found = {}
        low = high = None
        if rule:
            out.multi = True
            if rule.refuse():
                raise Refused(rule.refuse())
            if rule.until:
                low, high, _ = until_bounds(rule, start, zone)
        ends.apply(first)
        found[first.key] = first
        out.complete = True
        if rule:
            count = 1
            seen_first = False
            skip = _skip_limit(earliest, first, overrides)
            stop = low - 2 * DAY if low is not None and low.year > 1 else low
            for local in expand(rule, start.naive(), horizon, start.kind == "date"):
                if not seen_first:
                    seen_first = True
                    if local == start.naive():
                        continue
                    out.in_rule = False
                    first.doubt("DTSTART does not fit the RRULE; most programs still show it, RFC 5545 leaves it undefined")
                count += 1
                if rule.count and count > rule.count:
                    break
                if skip is not None and local < skip and (stop is None or local < stop):
                    out.skipped += 1
                    if out.skipped > MAX_PASSED:
                        raise Refused("it has more than %d occurrences before the period asked for" % MAX_PASSED)
                    continue
                o = _place(start.kind, local, zone, comp)
                if low is not None and o.key > low:
                    if o.key > high:
                        if o.local.date() == parse_when(rule.until).naive().date():
                            out.cut_by_until.append(o)
                        break
                    o.doubt("UNTIL is written in the wrong form, so programs disagree whether this one is included")
                    out.until_doubt.append(o)
                ends.apply(o)
                found.setdefault(o.key, o)
                if len(found) > MAX_OCCURRENCES:
                    raise Refused("it has more than %d occurrences before %s" % (MAX_OCCURRENCES, horizon.date()))
            else:
                if not rule.until or high > (zone.to_utc(horizon)[0] if zone else horizon):
                    out.complete = bool(rule.count and count >= rule.count)
                if not seen_first and start.naive() <= horizon:
                    out.in_rule = False
        for p in comp.props("RDATE"):
            out.multi = True
            for when, end in prop_whens(p):
                if (when.kind == "date") != (start.kind == "date") or (when.kind == "floating") != (start.kind == "floating"):
                    raise Refused("RDATE on line %d is of a different type from DTSTART" % p.line)
                z = zone_of(when, resolver)
                o = _place(start.kind, when.naive(), z, comp)
                if zone and z:
                    o.local, o.zone = zone.from_utc(o.utc), zone
                if o.local > horizon:
                    out.complete = False
                    continue
                ends.apply(o, end, resolver)
                found.setdefault(o.key, o)
        ex = _Index(start.kind, resolver)
        for p in comp.props("EXDATE"):
            for n, (when, _) in enumerate(prop_whens(p)):
                ex.add(when, (p, n))
        rid = _Index(start.kind, resolver)
        for c in overrides:
            rid.add(prop_when(c.get("RECURRENCE-ID")), c)
            if (c.get("RECURRENCE-ID").param("RANGE") or "").upper() == "THISANDFUTURE":
                raise Refused("it uses RANGE=THISANDFUTURE, which few programs support")
    except (ZoneError, BadRule, Unsupported, ValueError) as e:
        raise Refused(str(e))
    except OverflowError:
        raise Refused("its dates run outside the years 1 to 9999")
    result = []
    for key in sorted(found):
        o = found[key]
        hit = ex.find(o) if ex.used else None
        if hit:
            how, tags = hit
            if how == "exact":
                out.ex_used.update(tags)
                out.dropped += 1
                continue
            for tag in tags:
                out.ex_loose.setdefault(tag, []).append(o)
            o.doubt("an EXDATE names this one but in the wrong form, so programs may still show it")
        hit = rid.find(o) if rid.used else None
        if hit:
            how, copies = hit
            if how == "exact":
                out.rid_used.update(copies)
                continue
            for c in copies:
                out.rid_loose.setdefault(c, []).append(o)
            o.doubt("a changed copy names this one but in the wrong form, so it may show up as well as the copy")
        result.append(o)
    for c in overrides:
        sub = expand_single(c, resolver)
        sub.changed = True
        sub.original = prop_when(c.get("RECURRENCE-ID"))
        if c in out.rid_loose:
            sub.doubt("this changed copy names its original in the wrong form, so both may show")
        elif c not in out.rid_used and (out.complete or sub.original.naive() < horizon - DAY):
            sub.doubt("this changed copy does not match any date of the series")
        result.append(sub)
    off = {id(c) for c in [comp] + list(overrides) if (c.value("STATUS") or "").strip().upper() == "CANCELLED"}
    if off:
        for o in result:
            o.cancelled = id(o.comp) in off
    result.sort(key=lambda o: (o.key, o.local))
    out.occurrences = result
    return out


def expand_single(comp, resolver):
    """One occurrence, ignoring any recurrence properties."""
    start = start_of(comp)
    try:
        o = _place(start.kind, start.naive(), zone_of(start, resolver), comp)
        _Ends(comp, start, o, resolver).apply(o)
    except ZoneError as e:
        raise Refused(str(e))
    except OverflowError:
        raise Refused("its dates run outside the years 1 to 9999")
    return o


def expand_series(series, resolver, horizon, earliest=None):
    """A list of (Occurrence) for a whole series, and the Expansion of its master if it has one."""
    if series.master is not None:
        ex = expand_component(series.master, resolver, horizon, series.overrides, earliest)
        out = list(ex.occurrences)
    else:
        ex, out = None, []
        for c in series.overrides:
            o = expand_single(c, resolver)
            o.changed = True
            o.original = prop_when(c.get("RECURRENCE-ID"))
            o.cancelled = (c.value("STATUS") or "").strip().upper() == "CANCELLED"
            out.append(o)
    for twin in series.twins:
        for o in expand_component(twin, resolver, horizon, earliest=earliest).occurrences:
            o.doubt("another event in this file has the same UID, so programs may keep only one of them")
            out.append(o)
    return out, ex


def zone_doubts(o, resolver, now):
    """Say so if the file defines the zone of an occurrence differently from the system's zone database."""
    if o.kind != "zoned":
        return
    tzid = start_of(o.comp).tzid
    try:
        mine = resolver.file_zone(tzid)
        theirs = resolver.system_zone(tzid) if mine and tzid not in FIXED_NAMES else None
        if theirs is None:
            return
        a, b = mine.to_utc(o.local)[0], theirs.to_utc(o.local)[0]
    except (ZoneError, OverflowError):
        return
    if a != b:
        text = "the file's own definition of %s makes this %s UTC, the zone database %s UTC; programs use one or the other" % (
            mask(clean(tzid)), a.strftime("%Y-%m-%d %H:%M"), b.strftime("%Y-%m-%d %H:%M"))
        (o.doubt if o.local > now - 366 * DAY else o.note)(text)


def series_title(series):
    comp = series.master or (series.overrides[0] if series.overrides else None)
    return title(comp) if comp else "(empty)"
