"""RRULE parsing and expansion for DAILY, WEEKLY, MONTHLY and YEARLY rules.

Anything RFC 5545 leaves open, or that calendar programs are known to read differently, raises Unsupported
instead of producing a guess. Works on local (naive) times; time zones are the caller's business.
"""
import calendar
import datetime as dt
import re

from icsd_core import mask

DAYS = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
FREQS = ("SECONDLY", "MINUTELY", "HOURLY", "DAILY", "WEEKLY", "MONTHLY", "YEARLY")
RANGES = {"BYSECOND": (0, 60, False), "BYMINUTE": (0, 59, False), "BYHOUR": (0, 23, False),
          "BYMONTHDAY": (1, 31, True), "BYYEARDAY": (1, 366, True), "BYWEEKNO": (1, 53, True),
          "BYMONTH": (1, 12, False), "BYSETPOS": (1, 366, True)}
MAX_PERIODS = 200000


class BadRule(ValueError):
    """The rule breaks RFC 5545."""


class Unsupported(ValueError):
    """The rule may be fine, but this tool will not claim to know its dates."""


class Rule:
    def __init__(self, text):
        self.text, self.parts = text, {}
        self.freq = self.count = self.until = None
        self.interval, self.wkst, self.byday = 1, 0, []
        for piece in text.strip().split(";"):
            if not piece:
                raise BadRule("empty part (a stray semicolon)")
            key, eq, value = piece.partition("=")
            key, value = key.strip().upper(), value.strip().upper()
            if not eq or not value:
                raise BadRule("%r has no value" % mask(piece)[:40])
            if key in self.parts:
                raise BadRule("%s is given twice" % key)
            self.parts[key] = value
            if key == "FREQ":
                if value not in FREQS:
                    raise BadRule("FREQ=%s is not a known frequency" % mask(value)[:20])
                self.freq = value
            elif key in ("COUNT", "INTERVAL"):
                if not re.fullmatch(r"[0-9]{1,9}", value) or int(value) < 1:
                    raise BadRule("%s=%s must be a whole number of 1 or more" % (key, mask(value)[:20]))
                setattr(self, key.lower(), int(value))
            elif key == "UNTIL":
                self.until = value
            elif key == "WKST":
                if value not in DAYS:
                    raise BadRule("WKST=%s is not a weekday" % mask(value)[:20])
                self.wkst = DAYS.index(value)
            elif key == "BYDAY":
                for item in value.split(","):
                    m = re.fullmatch(r"([+-]?[0-9]{1,2})?(MO|TU|WE|TH|FR|SA|SU)", item)
                    n = int(m.group(1)) if m and m.group(1) else None
                    if not m or n == 0 or (n and abs(n) > 53):
                        raise BadRule("BYDAY=%s is not valid" % mask(item)[:20])
                    self.byday.append((n, DAYS.index(m.group(2))))
            elif key in RANGES:
                low, high, negative = RANGES[key]
                numbers = []
                for item in value.split(","):
                    if not re.fullmatch(r"[+-]?[0-9]{1,3}", item):
                        raise BadRule("%s=%s is not a number" % (key, mask(item)[:20]))
                    n = int(item)
                    if not low <= (abs(n) if negative else n) <= high or (item[0] == "-" and not negative):
                        raise BadRule("%s=%s is out of range" % (key, item))
                    numbers.append(n)
                self.parts[key] = sorted(set(numbers))
            elif key in ("RSCALE", "SKIP") or key.startswith("X-"):
                pass
            else:
                raise BadRule("%s is not a rule part" % mask(key)[:20])
        if not self.freq:
            raise BadRule("FREQ is missing")
        if self.count and self.until:
            raise BadRule("COUNT and UNTIL cannot be used together")
        has = self.parts.__contains__
        ordinal = any(n for n, _ in self.byday)
        if ordinal and self.freq not in ("MONTHLY", "YEARLY"):
            raise BadRule("numbered weekdays such as 1MO need FREQ=MONTHLY or YEARLY")
        if ordinal and has("BYWEEKNO"):
            raise BadRule("numbered weekdays cannot be combined with BYWEEKNO")
        if has("BYWEEKNO") and self.freq != "YEARLY":
            raise BadRule("BYWEEKNO needs FREQ=YEARLY")
        if has("BYMONTHDAY") and self.freq == "WEEKLY":
            raise BadRule("BYMONTHDAY cannot be used with FREQ=WEEKLY")
        if has("BYYEARDAY") and self.freq in ("DAILY", "WEEKLY", "MONTHLY"):
            raise BadRule("BYYEARDAY cannot be used with FREQ=%s" % self.freq)
        if has("BYSETPOS") and not any(k.startswith("BY") and k != "BYSETPOS" for k in self.parts):
            raise BadRule("BYSETPOS needs another BY... part")

    def nums(self, key):
        return self.parts.get(key) or []

    def refuse(self):
        """Why this rule is not expanded, or None."""
        if self.freq in ("SECONDLY", "MINUTELY", "HOURLY"):
            return "FREQ=%s is not supported" % self.freq
        for key in self.parts:
            if key in ("RSCALE", "SKIP") or key.startswith("X-"):
                return "%s is not supported" % key
        if 60 in self.nums("BYSECOND"):
            return "leap seconds (BYSECOND=60) are not supported"
        if len({n is None for n, _ in self.byday}) > 1:
            return "BYDAY mixing numbered and plain weekdays (such as 1MO,TU) is not supported, because programs disagree about it"
        if self.freq == "WEEKLY" and "BYSETPOS" in self.parts:
            return "BYSETPOS with FREQ=WEEKLY is not supported, because programs disagree about the first week"
        weeks = self.nums("BYWEEKNO")
        if weeks:
            if not self.byday:
                return "BYWEEKNO without BYDAY is not supported, because programs disagree about its meaning"
            if any(k in self.parts for k in ("BYMONTH", "BYMONTHDAY", "BYYEARDAY", "BYSETPOS")):
                return "BYWEEKNO combined with other day or month filters is not supported"
            if any(not 2 <= abs(w) <= 51 for w in weeks):
                return "BYWEEKNO for the first or last week of the year is not supported, because programs disagree about days in the next year"
        return None


def same_meaning(a, b, start):
    """True if two rules give the same dates for the same start, whatever their spelling. UNTIL is compared as text."""
    return _meaning(a, start) == _meaning(b, start)


def _meaning(rule, start):
    if rule is None:
        return None
    parts = {k: tuple(v) if isinstance(v, list) else v for k, v in rule.parts.items() if k not in ("BYDAY", "WKST", "INTERVAL")}
    byday = sorted(set(rule.byday), key=lambda x: (x[0] or 0, x[1]))
    if rule.freq == "WEEKLY" and not byday:
        byday = [(None, start.weekday())]
    if not (byday or rule.nums("BYMONTHDAY") or rule.nums("BYYEARDAY") or rule.nums("BYWEEKNO")):
        if rule.freq in ("MONTHLY", "YEARLY"):
            parts["BYMONTHDAY"] = (start.day,)
        if rule.freq == "YEARLY":
            parts.setdefault("BYMONTH", (start.month,))
    parts["BYDAY"], parts["INTERVAL"] = tuple(byday), rule.interval
    if (rule.freq == "WEEKLY" and rule.interval > 1) or rule.nums("BYWEEKNO"):
        parts["WKST"] = rule.wkst
    return parts


def _match_day(d, monthdays, yeardays):
    if monthdays:
        length = calendar.monthrange(d.year, d.month)[1]
        if d.day not in monthdays and d.day - length - 1 not in monthdays:
            return False
    if yeardays:
        n = d.timetuple().tm_yday
        if n not in yeardays and n - (366 if calendar.isleap(d.year) else 365) - 1 not in yeardays:
            return False
    return True


def _match_weekday(d, byday, first, last):
    """first and last bound the month or year that numbered weekdays count within."""
    for n, wd in byday:
        if d.weekday() != wd:
            continue
        if n is None or n == (d - first).days // 7 + 1 or n == -((last - d).days // 7 + 1):
            return True
    return False


def _month(year, month, rule, default_day, scope_year=False):
    """Matching days of one month."""
    length = calendar.monthrange(year, month)[1]
    md, yd = rule.nums("BYMONTHDAY"), rule.nums("BYYEARDAY")
    if not (md or yd or rule.byday):
        return [dt.date(year, month, default_day)] if default_day <= length else []
    first, last = dt.date(year, month, 1), dt.date(year, month, length)
    bounds = (dt.date(year, 1, 1), dt.date(year, 12, 31)) if scope_year else (first, last)
    return [d for d in (first + dt.timedelta(n) for n in range(length))
            if _match_day(d, md, yd) and (not rule.byday or _match_weekday(d, rule.byday, *bounds))]


def week_one(year, wkst):
    """First day of week 1: the first week, starting on wkst, with at least four days in the year."""
    jan4 = dt.date(year, 1, 4)
    return jan4 - dt.timedelta((jan4.weekday() - wkst) % 7)


def _periods(rule, start):
    """Yield (first day of period, matching days) for each period of the rule, in order."""
    step = rule.interval
    months = rule.nums("BYMONTH")
    if rule.freq == "DAILY":
        day, md = start, rule.nums("BYMONTHDAY")
        while True:
            ok = (not months or day.month in months) and _match_day(day, md, None) and \
                 (not rule.byday or any(wd == day.weekday() for _, wd in rule.byday))
            yield day, [day] if ok else []
            day += dt.timedelta(step)
    elif rule.freq == "WEEKLY":
        week = start - dt.timedelta((start.weekday() - rule.wkst) % 7)
        wanted = {wd for _, wd in rule.byday} or {start.weekday()}
        steps = [dt.timedelta(n) for n in range(7) if (rule.wkst + n) % 7 in wanted]
        while True:
            days = [week + s for s in steps]
            yield week, [d for d in days if d.month in months] if months else days
            week += dt.timedelta(7 * step)
    elif rule.freq == "MONTHLY":
        index = start.year * 12 + start.month - 1
        while True:
            y, m = divmod(index, 12)
            first = dt.date(y, m + 1, 1)
            yield first, _month(y, m + 1, rule, start.day) if not months or m + 1 in months else []
            index += step
    elif rule.nums("BYWEEKNO"):
        year = start.year
        if start < week_one(year, rule.wkst):
            year -= 1
        elif start >= week_one(year + 1, rule.wkst):
            year += 1
        while True:
            one = week_one(year, rule.wkst)
            total = (week_one(year + 1, rule.wkst) - one).days // 7
            weeks = sorted({w if w > 0 else total + 1 + w for w in rule.nums("BYWEEKNO")})
            wanted = {wd for _, wd in rule.byday}
            days = [one + dt.timedelta(7 * (w - 1) + n) for w in weeks if 1 <= w <= total for n in range(7)]
            yield one, [d for d in days if d.weekday() in wanted]
            year += step
    else:
        year = start.year
        anywhere = rule.nums("BYMONTHDAY") or rule.nums("BYYEARDAY") or rule.byday
        use = months or (range(1, 13) if anywhere else [start.month])
        while True:
            days = []
            for m in use:
                days += _month(year, m, rule, start.day, scope_year=not months)
            yield dt.date(year, 1, 1), days
            year += step


def expand(rule, start, end, is_date=False, max_periods=MAX_PERIODS):
    """Yield the rule's local times from start to end (naive datetimes, both inclusive), in order.

    COUNT and UNTIL are left to the caller, who knows the time zone and how DTSTART is to be counted.
    """
    why = rule.refuse()
    if why:
        raise Unsupported(why)
    if is_date:
        times = [dt.time()]
    else:
        times = [dt.time(h, m, s) for h in rule.nums("BYHOUR") or [start.hour]
                 for m in rule.nums("BYMINUTE") or [start.minute] for s in rule.nums("BYSECOND") or [start.second]]
    setpos = rule.nums("BYSETPOS")
    periods = 0
    try:
        for first, days in _periods(rule, start.date()):
            if first > end.date():
                return
            periods += 1
            if periods > max_periods:
                raise Unsupported("the rule covers more than %d intervals" % max_periods)
            found = [dt.datetime.combine(d, t) for d in days for t in times]
            if setpos:
                n = len(found)
                picks = sorted({p - 1 if p > 0 else n + p for p in setpos})
                found = [found[p] for p in picks if 0 <= p < n]
            for d in found:
                if d > end:
                    return
                if d >= start:
                    yield d
    except (OverflowError, ValueError) as e:
        if isinstance(e, Unsupported):
            raise
        return  # past the year 9999
