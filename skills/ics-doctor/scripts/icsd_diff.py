"""Compares what two calendars actually schedule, not how they are written."""
import datetime as dt
import math

from icsd_check import horizon_for
from icsd_core import Privacy, clean, mask, prop_when, title, unescape
from icsd_events import Refused, Series, expand_series, group
from icsd_rrule import Rule, same_meaning
from icsd_tz import DAY, Resolver

TIMING = ("DTSTART", "DTEND", "DURATION", "RRULE", "EXRULE", "RDATE", "EXDATE", "RECURRENCE-ID", "STATUS")
FIELDS = ("SUMMARY", "LOCATION", "DESCRIPTION", "STATUS", "TRANSP", "URL")


class _Item:
    def __init__(self, series, resolver, zone_texts):
        self.series, self.resolver = series, resolver
        self.comp = series.master or series.overrides[0]
        self.title = title(self.comp)
        self.error, self.dates, self.complete, self.done = None, {}, True, None
        parts = [c for c in [series.master] + series.overrides if c]
        names = {(p.param("TZID") or "").strip().lower() for c in parts for p in c.props()}
        # Everything that decides the dates, in any order. If equal, the dates are the same even if they cannot be worked out.
        self.timing = [sorted(p.text() for p in c.props() if p.name in TIMING) for c in parts], sorted((n, zone_texts.get(n, "")) for n in names)
        # The event as written, with the zone definitions it relies on. If equal, there is nothing to compare.
        self.raw = tuple("\n".join(c.lines()) for c in parts), tuple(sorted((n, zone_texts.get(n, "")) for n in names))

    def rule(self):
        rules = self.comp.props("RRULE")
        return Rule(rules[0].value) if rules else None

    def rule_text(self):
        return mask(clean(self.comp.value("RRULE") or "no repeat"))[:80]

    def same_rule(self, other):
        try:
            return same_meaning(self.rule(), other.rule(), prop_when(self.comp.get("DTSTART")).dt)
        except (ValueError, AttributeError):
            return False

    def cycle(self):
        """(days, end part) if the dates of the rule repeat exactly after that many days, else None."""
        try:
            rule = self.rule()
        except ValueError:
            return None
        if rule is None or rule.freq not in ("DAILY", "WEEKLY") or {"BYMONTH", "BYMONTHDAY", "BYSETPOS"} & set(rule.parts):
            return None
        return rule.interval * (7 if rule.freq == "WEEKLY" or rule.byday else 1), (rule.count, rule.until)

    def horizon(self):
        c = self.comp
        try:
            return horizon_for(self.rule(), prop_when(c.get("DTSTART")), c, self.series.overrides)
        except (ValueError, AttributeError):
            return None

    def expand(self, horizon):
        if self.done == (horizon,):
            return
        self.done, self.error, self.dates, self.complete = (horizon,), None, {}, True
        try:
            found, ex = expand_series(self.series, self.resolver, horizon)
            self.dates = {_moment(o): o for o in found if not o.cancelled}
            self.complete = ex is None or ex.complete
        except (Refused, ValueError) as e:
            self.error = str(e)


def _moment(o):
    """Identity of an occurrence for comparison. Zoned and UTC times with the same instant are the same."""
    kind = "date" if o.kind == "date" else "floating" if o.utc is None else "instant"
    return kind, o.key, o.end_utc if o.utc is not None else o.end_local


def when_text(o):
    if o.kind == "date":
        return o.local.strftime("%Y-%m-%d") + " all day"
    if o.utc is None:
        return o.local.strftime("%Y-%m-%d %H:%M") + " floating"
    return o.local.strftime("%Y-%m-%d %H:%M ") + (mask(o.zone.name) if o.zone else "")


def load(doc, prefer="auto"):
    items = []
    for cal in doc.calendars:
        resolver = Resolver(cal, prefer)
        texts = {name: "\n".join(z.lines()) for name, z in resolver.defs.items()}
        for s in group(cal):
            alone = [Series(s.uid) for _ in s.twins]
            for a, twin in zip(alone, s.twins):     # different events sharing a UID are compared one by one
                a.master = twin
            s.twins = []
            items += [_Item(x, resolver, texts) for x in [s] + alone]
    return items


class Result(list):
    """The differences, and how far the comparison reaches."""
    limit = None            # endless or long series were compared up to this day only


def diff(old_doc, new_doc, prefer="auto", until=None):
    """A Result of dicts: change is added, removed, changed, new-uid or unknown."""
    old, new = load(old_doc, prefer), load(new_doc, prefer)
    out = Result()
    pairs, left, table = [], [], {}
    for i in new:
        table.setdefault(i.series.uid or None, []).append(i)
    for i in old:
        match = table.get(i.series.uid) if i.series.uid else None
        if match:
            best = next((n for n, j in enumerate(match) if j.title == i.title), 0)
            pairs.append((i, match.pop(best)))
        else:
            left.append(i)
    right = [i for v in table.values() for i in v]
    pairs += _match(left, right, lambda i: [i.raw])             # events without a UID, written identically
    for i in left + right:
        i.expand(until or i.horizon())
    pairs += _match(left, right, _starts)
    for a, b in pairs:
        horizons = [h for h in (a.horizon(), b.horizon()) if h]
        entry = _compare(a, b, until or (max(horizons) if horizons else None), until, out)
        if entry:
            out.append(entry)
    for change, items in (("removed", left), ("added", right)):
        for i in items:
            dates = sorted(i.dates.values(), key=lambda o: o.local)
            more = "" if i.complete else " up to %s" % (until or i.horizon()).date()
            out.append({"change": change, "uid": i.series.uid or None, "title": i.title,
                        "details": ["%d occurrence%s%s, first %s" % (len(dates), "" if len(dates) == 1 else "s", more, when_text(dates[0]))] if dates
                        else [i.error or "no occurrences"]})
    return out


def _starts(i):
    first = min(i.dates, key=lambda m: m[1], default=None)
    return [(i.title, first)] if first else []


def _match(left, right, keys):
    """Pair events that share a key, each at most once, and take them out of both lists."""
    table = {}
    for j in reversed(right):
        for k in keys(j):
            table.setdefault(k, []).append(j)
    pairs = []
    for i in left:
        for k in keys(i):
            if table.get(k):
                pairs.append((i, table[k].pop()))
                break
    a, b = {id(i) for i, _ in pairs}, {id(j) for _, j in pairs}
    left[:] = [i for i in left if id(i) not in a]
    right[:] = [j for j in right if id(j) not in b]
    return pairs


def _dates(a, b, horizon):
    """Expand both; returns (only in a, only in b), or None if one cannot be expanded."""
    a.expand(horizon)
    b.expand(horizon)
    if a.error or b.error:
        return None
    return ([a.dates[k] for k in sorted(set(a.dates) - set(b.dates), key=lambda m: m[1])],
            [b.dates[k] for k in sorted(set(b.dates) - set(a.dates), key=lambda m: m[1])])


def _same_rule(a, b, horizon):
    """True if equal dates up to the horizon mean equal dates for good."""
    if a.same_rule(b):
        return True
    x, y = a.cycle(), b.cycle()
    if not x or not y or x[1] != y[1]:
        return False
    common = x[0] * y[0] // math.gcd(x[0], y[0])        # both patterns repeat together after this many days
    return horizon - prop_when(a.comp.get("DTSTART")).naive() > (common + 14) * DAY


def _compare(a, b, horizon, until, out):
    if a.raw == b.raw:
        return None
    details, change = [], "changed"
    uid_changed = a.series.uid != b.series.uid
    if uid_changed:
        details.append("the UID changed from %s to %s; importing the new file adds a second copy" % (a.series.uid or "(none)", b.series.uid or "(none)"))
    lists = _dates(a, b, horizon)
    if lists is None and a.timing == b.timing:
        pass
    elif lists is None:
        details.append("the dates could not be compared: %s" % (b.error or a.error))
        change = "unknown"
    else:
        open_ended = not (a.complete and b.complete)
        if open_ended and lists == ([], []) and not _same_rule(a, b, horizon) and not until:
            for years in (11, 60):              # the rules differ, so look for the first date that shows it
                far = _dates(a, b, min(horizon + years * 366 * DAY, dt.datetime(9999, 12, 31))) if horizon.year < 9900 else None
                if far is None:
                    _dates(a, b, horizon)
                    break
                lists, horizon = far, horizon + years * 366 * DAY
                if far != ([], []):
                    break
        open_ended = not (a.complete and b.complete)
        gone, come = lists
        if len(gone) == len(come) and gone:
            details.append("%d occurrence%s moved, for example %s -> %s" % (len(gone), "" if len(gone) == 1 else "s", _span(gone[0]), _span(come[0])))
        else:
            for word, dates in (("no longer happens", gone), ("is new", come)):
                if dates:
                    details.append("%s: %s%s" % (word, ", ".join(_span(o) for o in dates[:4]), " and %d more" % (len(dates) - 4) if len(dates) > 4 else ""))
        if open_ended:
            out.limit = min(out.limit or horizon.date(), horizon.date())
            if (gone or come) and not _same_rule(a, b, horizon):
                details.append("compared up to %s; later dates may differ too" % horizon.date())
            elif not _same_rule(a, b, horizon):
                details.append("the repeat rule changed from %s to %s; the dates are the same up to %s, and later ones were not compared"
                               % (a.rule_text(), b.rule_text(), horizon.date()))
                change = "unknown"
    for name in FIELDS:
        x, y = (unescape(i.comp.value(name) or "").strip() for i in (a, b))
        if x != y:
            details.append("%s changed" % name if name not in ("SUMMARY", "STATUS", "TRANSP") and not Privacy.show
                           else "%s: %r -> %r" % (name, mask(x)[:60], mask(y)[:60]))
            if change == "unknown":
                change = "changed"
    if not details:
        return None
    seq = [(i.comp.value("SEQUENCE") or "0").strip() for i in (a, b)]
    if not uid_changed and all(s.isdigit() for s in seq) and int(seq[1]) <= int(seq[0]):
        details.append("SEQUENCE was not raised, so a program that already has this event may ignore the update")
    return {"change": "new-uid" if uid_changed else change, "uid": b.series.uid or None, "title": b.title, "details": details}


def _span(o):
    text = when_text(o)
    if o.kind == "date":
        days = (o.end_local - o.local).days
        return text + (" (%d days)" % days if days != 1 else "")
    minutes = int((o.end_local - o.local).total_seconds() // 60) if o.utc is None else int((o.end_utc - o.utc).total_seconds() // 60)
    return "%s (%d min)" % (text, minutes)
