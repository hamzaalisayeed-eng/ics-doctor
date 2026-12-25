# Choices that affect results

Format facts are from RFC 5545 and its verified errata, read 2026-12-24.

## Which time zone rules apply

`--zones auto` (the default) uses this machine's database for names like `Europe/Berlin`, and the definition in the file
for every other name. Which of the two a calendar program uses is not documented for the big ones, so treat this as a choice, not a prediction.
`--zones file` follows RFC 5545 strictly: the definition in the file counts. `--zones system` prefers the database even for
Windows and vendor names.

If both exist and give different times for an event, `check` reports `ZONE_DISAGREES` and `expand` marks the event UNSURE. Governments change rules at short
notice: British Columbia, for example, stopped changing clocks in 2026, so files and machines from before then are wrong about its winters.
A disagreement only about dates over a year ago is a note.

With no database at all, as on Windows without the `tzdata` package, zones defined in the file still work and everything
else is reported as unknown. Nothing falls back to UTC or local time.

## Times that do not exist, or exist twice

A skipped time is read with the offset before the change, so 02:30 becomes 03:30. A repeated time means the first one.
Both are RFC 5545 section 3.3.5. An older sentence in 3.3.10 says to drop skipped times from a series; verified erratum
4271 corrects it.

## Length across a clock change

`DTEND` gives the first occurrence's elapsed time, which then applies to every occurrence. An overnight shift from 21:00
to 07:00 therefore ends at 08:00 on the night clocks go forward, and `expand` notes that some programs show 07:00.
Days in `DURATION` are calendar days; hours are elapsed time.

## UNSURE

An occurrence is marked UNSURE when the file is malformed in a way that programs read differently:

- `EXDATE` or `RECURRENCE-ID` in another form than `DTSTART`, such as a date against a date-time. Comparing them
  strictly finds no match, so the exception does nothing.
- `UNTIL` in the wrong form, for occurrences that one reading includes and another does not.
- `DTSTART` that the rule does not produce. It is shown and counted as the first occurrence.
- A changed copy that matches no date of the series, or different events with one UID.
- A zone definition in the file that gives another time than the zone database for the same name. Over a year ago it is a note.

## Rules that are refused

| Rule | Why |
|---|---|
| `HOURLY`, `MINUTELY`, `SECONDLY` | Behaviour around clock changes is not defined clearly enough |
| More than one `RRULE`, or `EXRULE` | Undefined in, or removed by, RFC 5545 |
| `BYDAY` mixing `1MO` and `TU` | Known programs either combine or intersect them |
| `BYWEEKNO` without `BYDAY`, with other filters, or for weeks 1, 52 and 53 (counted from either end) | Different readings, especially of days that fall in the next year |
| `BYSETPOS` with `WEEKLY` | Different readings of the first, partial week |
| `RSCALE`, `SKIP`, `RANGE=THISANDFUTURE`, `BYSECOND=60` | Rarely supported anywhere |

All other DAILY, WEEKLY, MONTHLY and YEARLY rules are expanded, including `BYSETPOS`, numbered weekdays, negative month
and year days, `BYHOUR`, `WKST`, `COUNT` and `UNTIL`.

## How far `check` and `diff` look

Repeating events are examined for 13 months from their start, and further if `UNTIL` or an exception names a later date
(up to 60 years). `diff --to` sets another limit.

`diff` compares the repeat rules as well as the dates. If the rules differ but the dates in that period do not, it looks up to
60 years further. If there is still no difference, the series is reported as `unknown`, not as the same. The day
up to which endless or longer series were compared is printed, and is `compared_until` in JSON.

`check` does not test every rule of RFC 5545, so no findings means that none of its checks failed.
Zone disagreements are looked for in every date of a series that ends (up to 60 years), and up to two years from today in an endless one.
A series with more than 50,000 dates is reported as `NOT_EXPANDED`, not as fine.

## What is hidden

Email addresses and everything after the host name of a link are left out of the output. So are broken lines, invalid
addresses and, in `diff`, the contents of `LOCATION`, `DESCRIPTION` and `URL`, because they often hold addresses, dial-in codes and
passwords. `--show-private` prints them. Titles are printed, apart from addresses and links in them. UIDs are
printed in full, as they are needed to find an event. Files written by `fix` keep everything.

## Seen in the wild

These are why some checks exist. The behaviour belongs to those versions and may have changed.

- Google Calendar's import help gives a limit of 1 MB per file.
- Microsoft's MS-OXCICAL notes say Exchange fails to import a file with a `VTIMEZONE` that has no `TZID`.
- Home Assistant users reported feeds refused for the zone name `W. Europe Standard Time` (home-assistant/core#179613).
- Nextcloud Calendar users reported `EXDATE` without a zone being ignored (nextcloud/calendar#1553).
- ical-generator users reported `UNTIL` and `RECURRENCE-ID` written as date-times for all-day events (sebbo2002/ical-generator#814).
