"""Reading and writing iCalendar text: lines, properties, components and date values.

Nothing here decides whether a calendar is right. It keeps line numbers and notes what was odd about the
bytes, so that the checker can report it and the fixer can put it right.
"""
import datetime as dt
import re

MAX_BYTES = 20 * 1024 * 1024
MAX_DEPTH = 12
FOLD = 75

# Properties from RFC 5545, 7986, 9073, 9074, 9253 and 6321-era drafts that are in real use.
KNOWN_PROPS = set("""
CALSCALE METHOD PRODID VERSION ATTACH CATEGORIES CLASS COMMENT DESCRIPTION GEO LOCATION PERCENT-COMPLETE
PRIORITY RESOURCES STATUS SUMMARY COMPLETED DTEND DUE DTSTART DURATION FREEBUSY TRANSP TZID TZNAME
TZOFFSETFROM TZOFFSETTO TZURL ATTENDEE CONTACT ORGANIZER RECURRENCE-ID RELATED-TO URL UID EXDATE EXRULE RDATE
RRULE ACTION REPEAT TRIGGER CREATED DTSTAMP LAST-MODIFIED SEQUENCE REQUEST-STATUS NAME REFRESH-INTERVAL SOURCE
COLOR IMAGE CONFERENCE LOCATION-TYPE PARTICIPANT-TYPE RESOURCE-TYPE CALENDAR-ADDRESS STRUCTURED-DATA
STYLED-DESCRIPTION ACKNOWLEDGED PROXIMITY CONCEPT LINK REFID TZUNTIL TZID-ALIAS-OF BUSYTYPE ESTIMATED-DURATION
""".split())
TEXT_PROPS = {"SUMMARY", "DESCRIPTION", "LOCATION", "COMMENT", "CONTACT"}

_NAME = re.compile(r"[A-Za-z0-9-]+")
_DATE = re.compile(r"(\d{4})(\d\d)(\d\d)\Z", re.ASCII)
_DATETIME = re.compile(r"(\d{4})(\d\d)(\d\d)T(\d\d)(\d\d)(\d\d)(Z?)\Z", re.ASCII)
_DURATION = re.compile(r"([+-]?)P(?:(\d{1,5})W)?(?:(\d{1,6})D)?(T(?:(\d{1,6})H)?(?:(\d{1,7})M)?(?:(\d{1,9})S)?)?\Z", re.ASCII)


class IcsError(Exception):
    """The file cannot be used at all, or the request makes no sense."""


class Prop:
    __slots__ = ("name", "params", "value", "line", "raw")

    def __init__(self, name, params, value, line=0, raw=None):
        self.name, self.params, self.value, self.line, self.raw = name, params, value, line, raw

    def param(self, name):
        for key, values in self.params:
            if key == name:
                return values[0] if values else ""
        return None

    def set(self, value=None, **params):
        """Change the value or parameters; a parameter set to None is removed."""
        if value is not None:
            self.value = value
        for name, new in params.items():
            self.params = [(k, v) for k, v in self.params if k != name]
            if new is not None:
                self.params.append((name, [new]))
        self.raw = None

    def text(self):
        """The unfolded content line. Untouched properties come back exactly as they were read."""
        if self.raw is not None:
            return self.raw
        out = self.name
        for key, values in self.params:
            quoted = ['"%s"' % v.replace('"', "'") if re.search(r"[:;,]", v) else v for v in values]
            out += ";%s=%s" % (key, ",".join(quoted))
        return out + ":" + self.value


class BadLine:
    """A line that is not `NAME:value`."""
    __slots__ = ("raw", "line")
    name = None

    def __init__(self, raw, line):
        self.raw, self.line = raw, line

    def text(self):
        return self.raw


def _stranger(item):
    return isinstance(item, Prop) and item.name not in KNOWN_PROPS and not item.name.startswith("X-")


def _prose(item):
    """'Parking: Lot C' has the shape of a property, but properties are not written like that."""
    return isinstance(item, Prop) and item.raw is not None and item.value[:1] == " " and not item.raw[:len(item.name)].isupper()


def broken_text(items):
    """Yield (text property, index, end) where items[index:end] are the rest of its text after a raw line break."""
    i = 0
    while i < len(items):
        base, i = items[i], i + 1
        if not isinstance(base, Prop) or base.name not in TEXT_PROPS or _prose(base):
            continue
        j = i
        while j < len(items) and (isinstance(items[j], BadLine) or _stranger(items[j]) or _prose(items[j])):
            j += 1
        if any(isinstance(r, BadLine) or (_stranger(r) and _prose(r)) for r in items[i:j]):
            yield base, i, j
        i = j


class Component:
    def __init__(self, name, line=0):
        self.name, self.line, self.items = name, line, []

    def props(self, name=None):
        return [i for i in self.items if isinstance(i, Prop) and (name is None or i.name == name)]

    def get(self, name):
        for i in self.items:
            if isinstance(i, Prop) and i.name == name:
                return i
        return None

    def value(self, name, default=None):
        p = self.get(name)
        return default if p is None else p.value

    def children(self, name=None):
        return [i for i in self.items if isinstance(i, Component) and (name is None or i.name == name)]

    def add(self, name, value, **params):
        p = Prop(name, [(k, [v]) for k, v in params.items() if v is not None], value, self.line)
        at = next((n for n, i in enumerate(self.items) if isinstance(i, Component)), len(self.items))
        self.items.insert(at, p)
        return p

    def lines(self):
        yield "BEGIN:" + self.name
        for i in self.items:
            if isinstance(i, Component):
                for line in i.lines():
                    yield line
            else:
                yield i.text()
        yield "END:" + self.name


class Document:
    def __init__(self):
        self.calendars = []
        self.size = 0
        self.odd = {}           # what was unusual about the bytes: kind -> [line numbers]
        self.problems = []      # structural: (code, line, message)
        self.stray = []         # properties and lines outside any VCALENDAR

    def note(self, kind, line):
        self.odd.setdefault(kind, []).append(line)


def read_document(path, max_bytes=MAX_BYTES, encoding=None):
    try:
        with open(path, "rb") as f:
            data = f.read(max_bytes + 1)
    except OSError as e:
        raise IcsError("cannot read %s: %s" % (path, e.strerror or e))
    if len(data) > max_bytes:
        raise IcsError("%s is larger than the %d MB limit" % (path, max_bytes // (1024 * 1024)))
    doc = parse_document(data, encoding)
    if not doc.calendars:
        web = re.search(rb"<(!doctype|html)", data[:2000], re.I)
        raise IcsError("%s has no BEGIN:VCALENDAR, so it is not an iCalendar file%s"
                       % (path, "; it is a web page, probably a login or error page saved instead of the calendar" if web else ""))
    return doc


def check_encoding(name):
    """Accept only encodings that extend ASCII; others would misread the parts of the file that are fine."""
    plain = "".join(map(chr, range(32, 127))) + "\\n\\x41"         # the backslashes rule out unicode_escape
    try:
        good = plain.encode("ascii").decode(name) == plain
    except (LookupError, ValueError, TypeError):
        good = False
    if not good:
        raise IcsError("%r is not an encoding this can use; common ones are cp1252, latin-1, cp1250, cp1251 and shift_jis" % clean(name))


def parse_document(data, encoding=None):
    """Lines that are not valid UTF-8 are always reported. They are read with `encoding`, which must fit them
    exactly, or without one approximately, just so that the rest can be checked."""
    doc = Document()
    doc.size = len(data)
    if data[:4] == b"PK\x03\x04":
        raise IcsError("this is a zip archive; extract the .ics files first (Google exports one per calendar)")
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            data = data.decode("utf-16").encode("utf-8")
        except (UnicodeDecodeError, UnicodeEncodeError):
            raise IcsError("the file starts like UTF-16 text but cannot be decoded")
        doc.note("utf16", 1)
    elif data[:3] == b"\xef\xbb\xbf":
        data = data[3:]
        doc.note("bom", 1)
    _tree(doc, _logical_lines(doc, data, encoding))
    return doc


def _logical_lines(doc, data, encoding):
    if b"\n" not in data and b"\r" in data:
        parts, ends = data.split(b"\r"), b"\r"
    else:
        parts, ends = data.split(b"\n"), b"\n"
    if parts and parts[-1] == b"":
        parts.pop()
        closed = True
    else:
        closed = False
    logical = []
    for number, part in enumerate(parts, 1):
        last = number == len(parts)
        if ends == b"\n" and part.endswith(b"\r"):
            part = part[:-1]
        elif not (last and not closed):
            doc.note("eol", number)
        if last and not closed:
            doc.note("no-final-eol", number)
        if len(part) > FOLD:
            doc.note("long", number)
        if part[:1] in (b" ", b"\t") and logical:
            logical[-1][1].append(part[1:])
        elif not part.strip():
            doc.note("blank", number)
        else:
            logical.append((number, [part]))
    for number, segments in logical:
        whole = b"".join(segments)
        try:
            text = whole.decode("utf-8")
            if len(segments) > 1:
                try:
                    for s in segments:
                        s.decode("utf-8")
                except UnicodeDecodeError:
                    doc.note("split-char", number)
        except UnicodeDecodeError:
            doc.note("not-utf8", number)
            text = _legacy(whole, encoding, number)
        if re.search("[\x00-\x08\x0a-\x1f\x7f]", text):
            doc.note("control", number)
        yield number, text


def _legacy(raw, encoding, number):
    if encoding is None:
        return raw.decode("cp1252", "replace")
    try:
        text = raw.decode(encoding)
    except UnicodeError:
        raise IcsError("line %d cannot be read as %s, so that is not its original encoding" % (number, encoding))
    if re.search("[\x80-\x9f\ufffd]", text):
        raise IcsError("line %d gives control characters when read as %s, so that is not its original encoding; try cp1252" % (number, encoding))
    return text


def parse_line(text, number=0):
    m = _NAME.match(text)
    if not m:
        return None
    name, i, n, params = m.group(0).upper(), m.end(), len(text), []
    while i < n and text[i] == ";":
        eq = text.find("=", i)
        if eq < 0 or not _NAME.fullmatch(text[i + 1:eq]):
            return None
        key, values, i = text[i + 1:eq].upper(), [], eq + 1
        while True:
            if i < n and text[i] == '"':
                close = text.find('"', i + 1)
                if close < 0:
                    return None
                values.append(text[i + 1:close])
                i = close + 1
            else:
                j = i
                while j < n and text[j] not in ",;:":
                    j += 1
                values.append(text[i:j])
                i = j
            if i < n and text[i] == ",":
                i += 1
                continue
            break
        params.append((key, values))
    if i >= n or text[i] != ":":
        return None
    return Prop(name, params, text[i + 1:], number, text)


def _tree(doc, lines):
    stack = []
    for number, text in lines:
        p = parse_line(text, number)
        if p is None:
            bad = BadLine(text, number)
            (stack[-1].items if stack else doc.stray).append(bad)
        elif p.name == "BEGIN":
            c = Component(p.value.strip().upper(), number)
            if len(stack) >= MAX_DEPTH:
                raise IcsError("line %d: components are nested more than %d deep" % (number, MAX_DEPTH))
            if stack:
                if c.name in ("VEVENT", "VCALENDAR", "VTODO", "VJOURNAL", "VTIMEZONE") and stack[-1].name != "VCALENDAR":
                    doc.problems.append(("UNBALANCED", number, "BEGIN:%s appears inside %s, which started on line %d and was not closed"
                                         % (mask(c.name), mask(stack[-1].name), stack[-1].line)))
                stack[-1].items.append(c)
            elif c.name == "VCALENDAR":
                doc.calendars.append(c)
            else:
                doc.problems.append(("OUTSIDE_CALENDAR", number, "%s is outside BEGIN:VCALENDAR" % mask(c.name)))
            stack.append(c)
        elif p.name == "END":
            name = p.value.strip().upper()
            if stack and stack[-1].name == name:
                stack.pop()
            elif any(c.name == name for c in stack):
                doc.problems.append(("UNBALANCED", number, "END:%s, but %s from line %d is still open" % (mask(name), mask(stack[-1].name), stack[-1].line)))
                while stack.pop().name != name:
                    pass
            else:
                doc.problems.append(("UNBALANCED", number, "END:%s has no matching BEGIN" % mask(name)))
        elif stack:
            stack[-1].items.append(p)
        else:
            doc.stray.append(p)
    for c in stack:
        doc.problems.append(("UNBALANCED", c.line, "%s is never closed; the file may be cut off" % mask(c.name)))


def fold(line):
    """Split a content line into physical lines of at most 75 octets, never inside a character."""
    out, current, size = [], [], 0
    for ch in line:
        width = len(ch.encode("utf-8", "replace"))
        if size + width > FOLD:
            out.append("".join(current))
            current, size = [" "], 1
        current.append(ch)
        size += width
    out.append("".join(current))
    return out


def serialise(calendars):
    out = []
    for cal in calendars:
        for line in cal.lines():
            out.extend(fold(line))
    return ("\r\n".join(out) + "\r\n").encode("utf-8", "replace")


# --- values -----------------------------------------------------------------------------------------------

class When:
    """A DATE or DATE-TIME. kind is 'date', 'utc', 'zoned' or 'floating'; dt is a date or a naive datetime."""
    __slots__ = ("kind", "dt", "tzid")

    def __init__(self, kind, value, tzid=None):
        self.kind, self.dt, self.tzid = kind, value, tzid

    def naive(self):
        return self.dt if isinstance(self.dt, dt.datetime) else dt.datetime.combine(self.dt, dt.time())

    def raw(self):
        if self.kind == "date":
            return "%04d%02d%02d" % (self.dt.year, self.dt.month, self.dt.day)
        return stamp(self.dt) + ("Z" if self.kind == "utc" else "")

    def __str__(self):
        if self.kind == "date":
            return self.dt.isoformat()
        tail = {"utc": " UTC", "floating": " (floating)", "zoned": " " + (self.tzid or "")}[self.kind]
        return self.dt.isoformat(" ") + mask(clean(tail))


def stamp(d):
    return "%04d%02d%02dT%02d%02d%02d" % (d.year, d.month, d.day, d.hour, d.minute, d.second)


def parse_when(text, tzid=None):
    """Raises ValueError with a readable reason. Seconds of 60 count as 59, as RFC 5545 3.3.5 suggests."""
    m = _DATE.match(text)
    if m:
        try:
            return When("date", dt.date(*map(int, m.groups())), tzid)
        except ValueError:
            raise ValueError("%s is not a real date" % text)
    m = _DATETIME.match(text)
    if not m:
        raise ValueError("%s is not a date (YYYYMMDD) or date-time (YYYYMMDDTHHMMSS, with Z for UTC)" % mask(repr(clean(text)[:60])))
    parts = list(map(int, m.groups()[:6]))
    if parts[5] == 60:
        parts[5] = 59
    try:
        value = dt.datetime(*parts)
    except ValueError:
        raise ValueError("%s is not a real date and time" % text)
    return When("utc" if m.group(7) else "zoned" if tzid else "floating", value, tzid)


def prop_when(p):
    return parse_when(p.value.strip(), p.param("TZID"))


def prop_whens(p):
    """Every value of an EXDATE or RDATE, as (When, end) where end is None, a When, or a Duration."""
    out = []
    tzid = p.param("TZID")
    for piece in p.value.split(","):
        piece = piece.strip()
        if "/" in piece:
            a, b = piece.split("/", 1)
            out.append((parse_when(a, tzid), parse_duration(b) if b[:1] in "+-P" else parse_when(b, tzid)))
        else:
            out.append((parse_when(piece, tzid), None))
    return out


class Duration:
    """Days are calendar days and seconds are elapsed time, as RFC 5545 distinguishes them."""
    __slots__ = ("days", "seconds", "has_time", "mixed_weeks")

    def __init__(self, days, seconds, has_time=False, mixed_weeks=False):
        self.days, self.seconds, self.has_time, self.mixed_weeks = days, seconds, has_time, mixed_weeks


def parse_duration(text):
    m = _DURATION.match(text.strip())
    if not m or not any(m.group(i) for i in (2, 3, 5, 6, 7)) or m.group(4) == "T":
        raise ValueError("%r is not a duration such as PT1H30M or P1D" % mask(clean(text))[:60])
    sign = -1 if m.group(1) == "-" else 1
    w, d, h, mi, s = (int(m.group(i) or 0) for i in (2, 3, 5, 6, 7))
    return Duration(sign * (w * 7 + d), sign * (h * 3600 + mi * 60 + s), bool(m.group(4)),
                    bool(m.group(2)) and bool(m.group(3) or m.group(4)))


def parse_offset(text):
    m = re.match(r"([+-])(\d\d)(\d\d)(\d\d)?\Z", text.strip(), re.ASCII)
    if not m:
        raise ValueError("%r is not a UTC offset such as +0100" % mask(clean(text))[:40])
    secs = int(m.group(2)) * 3600 + int(m.group(3)) * 60 + int(m.group(4) or 0)
    if secs >= 86400 or int(m.group(3)) > 59:
        raise ValueError("%s is not a possible UTC offset" % text.strip())
    return dt.timedelta(seconds=-secs if m.group(1) == "-" else secs)


def escape(text):
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")


def unescape(text):
    return re.sub(r"\\(.)", lambda m: "\n" if m.group(1) in "nN" else m.group(1), text, flags=re.S)


def clean(text):
    """Make text from the file safe to print: no control, escape or direction-changing characters."""
    return "".join(ch if ch.isprintable() else " " for ch in text)


class Privacy:
    """Whether addresses, links and free text from the file may be printed in full."""
    show = False


def mask(text):
    """Hide email addresses and everything in a link after the host, where passwords and tokens sit."""
    if Privacy.show:
        return text
    text = re.sub(r"(?i)\b([a-z][a-z0-9+.-]*://)(?:[^\s/@]*@)?([^\s/?#]*)\S*", r"\1\2/...", text)
    text = re.sub(r"(?i)(?<![/\w.-])([a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,})/(?!\.\.\.)\S+", r"\1/...", text)
    return re.sub(r"[^\s@:;,<>()\"']+@[^\s@:;,<>()\"']+", "(email hidden)", text)


def private(text, width=60):
    """Free text from the file: in full only on request, otherwise just its length."""
    text = clean(text)
    if Privacy.show:
        return repr(text if len(text) <= width else text[:width - 1] + "\u2026")
    return "(%d characters, hidden)" % len(text)


def title(comp, width=60):
    text = mask(clean(unescape(comp.value("SUMMARY", "") or "")).strip()) or "(no title)"
    return text if len(text) <= width else text[:width - 1] + "…"
