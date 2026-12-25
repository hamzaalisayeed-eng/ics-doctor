# Changelog

## 1.0.0 - 2026-12-24

First release.

- `check`: 74 finding codes for the file format, identity, times, time zones, recurrence and scheduling, each with a line, a reason and a fix.
- `expand`: the actual occurrences for a period in any zone, with clock changes marked. Refuses rules it cannot expand with certainty.
- `fix`: repairs into a new file, lists every change and its effect on the schedule. Anything that needs a decision is an option.
- `make`: builds a calendar from a short JSON description.
- `diff`: compares what two calendars schedule, ignoring how they are written.
- `codes`, `doctor` and `tips`.
