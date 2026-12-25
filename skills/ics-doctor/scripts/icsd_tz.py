"""Time zones: from the system database, from VTIMEZONE blocks in the file, or from a Windows name.

A zone that cannot be established is an error the caller must report; it is never replaced by UTC or local time.
"""
import bisect
import copy
import datetime as dt
import functools

from icsd_core import Component, Prop, clean, mask, parse_offset, parse_when, prop_whens, stamp
from icsd_rrule import BadRule, Rule, Unsupported, expand
from icsd_winzones import WINDOWS_ZONES

try:
    import zoneinfo
except ImportError:  # Python 3.8 or a stripped build
    zoneinfo = None

NO_DATABASE = ("this Python has no time zone database; install one with 'python -m pip install tzdata' "
               "(use the Python that runs this script)")
UTC_NAMES = {"UTC", "GMT", "Z", "ETC/UTC", "ETC/GMT", "ZULU", "ETC/ZULU", "GMT0", "ETC/GMT0"}
# Names that look like a zone with summer time but are a fixed offset all year in the IANA database.
FIXED_NAMES = {"EST": "America/New_York", "MST": "America/Denver", "HST": "Pacific/Honolulu"}
_WINDOWS = {k.lower(): v for k, v in WINDOWS_ZONES.items()}
DAY = dt.timedelta(days=1)
MAX_CHANGES = 5000          # a zone changing twice a year since 1601 has about 1000
MAX_ZONE_PERIODS = 20000


class ZoneError(ValueError):
    pass


@functools.lru_cache(maxsize=1)
def iana_names():
    return frozenset(zoneinfo.available_timezones()) if zoneinfo else frozenset()


@functools.lru_cache(maxsize=1)
def _iana_lower():
    return {n.lower(): n for n in iana_names()}


def iana_like(tzid):
    """The IANA name this TZID stands for: exact, wrong case, or behind a vendor prefix. None if unknown."""
    if tzid in iana_names():
        return tzid
    parts = tzid.strip().split("/")
    for i in range(len(parts)):
        name = _iana_lower().get("/".join(parts[i:]).lower())
        if name and (i == 0 or "/" in name):
            return name
    return None


def windows_to_iana(tzid):
    return _WINDOWS.get(tzid.strip().lower())


class Zone:
    name = source = ""

    def offset(self, utc):
        raise NotImplementedError

    def from_utc(self, utc):
        return utc + self.offset(utc)


class UTCZone(Zone):
    name, source = "UTC", "utc"

    def offset(self, utc):
        return dt.timedelta(0)

    def to_utc(self, local):
        return local, "ok"


class SystemZone(Zone):
    source = "system"

    def __init__(self, name):
        self.name = name
        try:
            self.info = zoneinfo.ZoneInfo(name)
        except Exception as e:  # a damaged or missing entry; the names come from the database itself
            raise ZoneError("cannot load time zone %s: %s" % (name, e))

    def offset(self, utc):
        return utc.replace(tzinfo=dt.timezone.utc).astimezone(self.info).utcoffset()

    def abbreviation(self, utc):
        return utc.replace(tzinfo=dt.timezone.utc).astimezone(self.info).tzname()

    def to_utc(self, local):
        """RFC 5545 3.3.5: a repeated time means the first one; a skipped time uses the offset before the gap."""
        first = local.replace(tzinfo=self.info, fold=0).utcoffset()
        second = local.replace(tzinfo=self.info, fold=1).utcoffset()
        utc = local - first
        if first == second:
            return utc, "ok"
        return utc, "ambiguous" if self.from_utc(utc) == local else "gap"


class FileZone(Zone):
    source = "file"

    def __init__(self, comp):
        self.name = comp.value("TZID", "") or ""
        self.observances = []
        for c in comp.children():
            if c.name not in ("STANDARD", "DAYLIGHT"):
                continue
            try:
                self.observances.append(self._observance(c))
            except (BadRule, ValueError) as e:
                raise ZoneError("%s on line %d: %s" % (c.name, c.line, e))
        if not self.observances:
            raise ZoneError("it has no STANDARD or DAYLIGHT part")
        self.built = 0
        self.table, self.keys = [], []
        self._build(2040)       # finds definitions that cannot be used before anything relies on them

    @staticmethod
    def _observance(c):
        need = [c.get(n) for n in ("DTSTART", "TZOFFSETFROM", "TZOFFSETTO")]
        if None in need:
            raise ValueError("DTSTART, TZOFFSETFROM and TZOFFSETTO are all required")
        start = parse_when(need[0].value.strip())
        if start.kind == "date":
            raise ValueError("DTSTART must have a time")
        before, after = parse_offset(need[1].value), parse_offset(need[2].value)
        rules = [Rule(p.value) for p in c.props("RRULE")]
        if len(rules) > 1:
            raise ValueError("more than one RRULE")
        extra = []
        for p in c.props("RDATE"):
            for when, _ in prop_whens(p):
                extra.append(when.naive() + (before if when.kind == "utc" else dt.timedelta(0)))
        until = None
        if rules and rules[0].until:
            u = parse_when(rules[0].until)
            until = u.dt if u.kind == "utc" else (dt.datetime.combine(u.dt, dt.time(23, 59, 59)) if u.kind == "date" else u.dt) - before
        if rules and rules[0].refuse():
            raise ValueError(rules[0].refuse())
        return start.dt, before, after, rules[0] if rules else None, until, extra

    def _build(self, year):
        table = set()
        end = dt.datetime(min(year, 9998), 12, 31)
        for start, before, after, rule, until, extra in self.observances:
            onsets = {start}
            onsets.update(e for e in extra if e <= end)
            if rule:
                n = 1
                try:
                    for local in expand(rule, start, end, max_periods=MAX_ZONE_PERIODS):
                        if local == start:
                            continue
                        n += 1
                        if (rule.count and n > rule.count) or (until and local - before > until):
                            break
                        onsets.add(local)
                        if len(onsets) > MAX_CHANGES:
                            raise Unsupported("it changes too often to be a time zone")
                except Unsupported as e:
                    raise ZoneError(str(e))
            if len(table) + len(onsets) > MAX_CHANGES:
                raise ZoneError("it changes too often to be a time zone")
            for local in onsets:
                try:
                    table.add((local - before, before, after))
                except OverflowError:
                    pass
        self.table = sorted(table)
        self.keys = [t[0] for t in self.table]
        self.built = year

    def _need(self, when):
        if when.year + 1 > self.built:
            self._build(when.year + 10)

    def offset(self, utc):
        self._need(utc)
        i = bisect.bisect_right(self.keys, utc)
        return self.table[i - 1][2] if i else self.table[0][1]

    def to_utc(self, local):
        self._need(local)
        low = bisect.bisect_left(self.keys, local - 2 * DAY)
        near = [t for t in self.table[low:bisect.bisect_right(self.keys, local + 2 * DAY)]]
        offsets = {self.offset(local)}
        for _, before, after in near:
            offsets.update((before, after))
        found = sorted(local - o for o in offsets if self.offset(local - o) == o)
        if found:
            return found[0], "ambiguous" if len(found) > 1 else "ok"
        for at, before, after in near:
            if at + before <= local < at + after:
                return local - before, "gap"
        raise ZoneError("%s has overlapping definitions around %s" % (mask(clean(self.name)), local))


class Resolver:
    """Finds the zone for each TZID in one calendar.

    prefer='auto' does what mainstream calendar apps do for names like Europe/Berlin (use the maintained
    database) and what RFC 5545 says for everything else (use the definition in the file).
    """

    def __init__(self, cal=None, prefer="auto"):
        self.prefer = prefer
        self.defs, self.errors, self.cache = {}, {}, {}
        for c in cal.children("VTIMEZONE") if cal else []:
            tzid = (c.value("TZID") or "").strip()
            if tzid and tzid.lower() not in self.defs:
                self.defs[tzid.lower()] = c

    def file_zone(self, tzid):
        """The zone defined in the file, None if there is none. Raises ZoneError if the definition is broken."""
        key = tzid.strip().lower()
        if key not in self.defs:
            return None
        if ("file", key) not in self.cache:
            try:
                self.cache["file", key] = FileZone(self.defs[key])
            except ZoneError as e:
                self.cache["file", key] = e
        z = self.cache["file", key]
        if isinstance(z, ZoneError):
            raise z
        return z

    def system_zone(self, tzid):
        name = iana_like(tzid) or (windows_to_iana(tzid) if windows_to_iana(tzid) in iana_names() else None)
        return SystemZone(name) if name else None

    def resolve(self, tzid):
        if tzid not in self.cache:
            try:
                self.cache[tzid] = self._resolve(tzid)
            except ZoneError as e:
                self.cache[tzid] = e
        z = self.cache[tzid]
        if isinstance(z, ZoneError):
            raise z
        return z

    def _resolve(self, tzid):
        exact = tzid in iana_names() and "/" in tzid
        if self.prefer == "system" or (self.prefer == "auto" and exact):
            z = self.system_zone(tzid)
            if z:
                return z
        z = self.file_zone(tzid)
        if z:
            return z
        if tzid.strip().upper() in UTC_NAMES:
            return UTCZone()
        z = self.system_zone(tzid)
        if z:
            return z
        if not iana_names():
            raise ZoneError("time zone %r: %s" % (mask(clean(tzid)), NO_DATABASE))
        raise ZoneError("time zone %r is not defined in the file and is not a known name" % mask(clean(tzid)))


def named_zone(name):
    """A zone the user typed. Accepts IANA and Windows names."""
    z = Resolver()
    try:
        return z.resolve(name)
    except ZoneError as e:
        raise ZoneError(str(e).replace("is not defined in the file and ", ""))


# --- writing VTIMEZONE ------------------------------------------------------------------------------------

def _transitions(zone, first, last):
    """Every offset change between two UTC datetimes, as (utc, offset before, offset after)."""
    out, at, old = [], first, zone.offset(first)
    while at < last:
        nxt = at + DAY
        new = zone.offset(nxt)
        if new != old:
            low, high = at, nxt
            while high - low > dt.timedelta(seconds=1):
                mid = low + dt.timedelta(seconds=int((high - low).total_seconds()) // 2)
                if zone.offset(mid) == old:
                    low = mid
                else:
                    high = mid
            out.append((high, old, zone.offset(high)))
            new = zone.offset(nxt)
        at, old = nxt, new
    return out


def _yearly_rule(locals_):
    """An RRULE that gives exactly these yearly local times, or None."""
    first = locals_[0]
    if any((d.month, d.weekday(), d.time()) != (first.month, first.weekday(), first.time()) for d in locals_):
        return None
    day = "SU MO TU WE TH FR SA".split()[(first.weekday() + 1) % 7]
    base = "FREQ=YEARLY;BYMONTH=%d;" % first.month
    tries = ["BYDAY=%d%s" % (n, day) for n in (1, 2, 3, 4, -1)]
    low = min(d.day for d in locals_)
    if max(d.day for d in locals_) < low + 7 and low + 6 <= (28 if first.month == 2 else 30):
        tries.append("BYDAY=%s;BYMONTHDAY=%s" % (day, ",".join(str(low + n) for n in range(7))))
    tries.append("BYMONTHDAY=%d" % first.day)
    for t in tries:
        if list(expand(Rule(base + t), first, locals_[-1])) == locals_:
            return base + t
    return None


def make_vtimezone(tzid, first_year, last_year):
    """A VTIMEZONE for an IANA zone, checked against the database for every half day it has to cover."""
    return copy.deepcopy(_make_vtimezone(tzid, first_year, last_year))


@functools.lru_cache(maxsize=64)
def _make_vtimezone(tzid, first_year, last_year):
    zone = SystemZone(tzid)
    first_year = max(first_year, 1902)
    begin = dt.datetime(first_year - 1, 1, 1)
    # 28 far years hold every weekday and leap-year combination, so they show whether a lasting rule exists.
    far = _transitions(zone, dt.datetime(2060, 1, 1), dt.datetime(2088, 1, 1))
    changes = _transitions(zone, begin, dt.datetime(max(last_year + 2, first_year + 30), 1, 1))
    groups = {}
    for utc, before, after in far:
        local = utc + before
        groups.setdefault((local.month, before, after), []).append(local)
    lasting = {}
    for key, times in groups.items():
        rule = _yearly_rule(times) if len(times) == 28 else None
        if rule:
            lasting[key] = Rule(rule)
    comp = Component("VTIMEZONE")
    comp.items.append(Prop("TZID", [], tzid))
    # A lasting rule may only start once every later change really follows it.
    covered, starts = set(), {}
    for key, rule in lasting.items():
        times = [(c[0] + c[1]) for c in changes if (c[1], c[2]) == key[1:] and (c[0] + c[1]).month == key[0]]
        good = None
        for i in range(len(times) - 1, -1, -1):
            expected = list(expand(rule, times[i], times[-1]))
            if expected != times[i:]:
                break
            good = i
        if good is not None:
            starts[key] = times[good]
            covered.update((t - key[1], key[1], key[2]) for t in times[good:])
    singles = {}
    for c in changes:
        if c not in covered:
            singles.setdefault(c[1:], []).append(c[0] + c[1])
    if not changes or min(c[0] for c in changes) > begin:
        o = zone.offset(begin)
        _add_observance(comp, zone, begin, o, o, None, [], begin)
    for (before, after), times in singles.items():
        _add_observance(comp, zone, times[0], before, after, None, times[1:], times[0] - before)
    for key, start in sorted(starts.items(), key=lambda kv: kv[1]):
        _add_observance(comp, zone, start, key[1], key[2], lasting[key].text, [], start - key[1])
    check = FileZone(comp)
    at, stop = dt.datetime(first_year, 1, 1), dt.datetime(last_year + 1, 1, 1)
    while at < stop:
        if check.offset(at) != zone.offset(at):
            raise ZoneError("could not write an exact definition for %s (differs on %s)" % (tzid, at.date()))
        at += dt.timedelta(hours=12)
    return comp


def _add_observance(comp, zone, start, before, after, rule, extra, utc):
    info = utc.replace(tzinfo=dt.timezone.utc).astimezone(zone.info)
    summer = after > before if rule else (info.dst() or dt.timedelta(0)) > dt.timedelta(0)
    kind = "DAYLIGHT" if summer else "STANDARD"
    c = Component(kind)
    c.items = [Prop("DTSTART", [], stamp(start)), Prop("TZOFFSETFROM", [], _offset_text(before)),
               Prop("TZOFFSETTO", [], _offset_text(after)), Prop("TZNAME", [], info.tzname())]
    if rule:
        c.items.append(Prop("RRULE", [], rule))
    for d in extra:
        c.items.append(Prop("RDATE", [], stamp(d)))
    comp.items.append(c)


def _offset_text(o):
    total = int(o.total_seconds())
    sign, total = "-" if total < 0 else "+", abs(total)
    text = "%s%02d%02d" % (sign, total // 3600, total % 3600 // 60)
    return text + ("%02d" % (total % 60) if total % 60 else "")
