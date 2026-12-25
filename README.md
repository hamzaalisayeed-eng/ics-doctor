# ics-doctor

A Claude Code skill for calendar files that import wrong: events an hour off, on the wrong day, missing, duplicated, or
rejected by Google Calendar, Outlook or Apple Calendar.

These files usually fail without an error message. A deleted date stays because its `EXDATE` is a date while the event has a time. A
weekly call moves by an hour in March because it was saved in UTC. Two events share a UID and one disappears.
ics-doctor names the cause with a line number, shows the dates the file really schedules, and writes a repaired copy.

| Command | What it does |
|---|---|
| `check` | Lists problems by code, with the line, why it matters and what to do |
| `expand` | Lists the actual occurrences for a period, in any time zone, with clock changes marked |
| `fix` | Repairs into a new file, and shows every change and its effect on the schedule |
| `make` | Builds a correct calendar from a short JSON description |
| `diff` | Shows what changed in the schedule between two files, ignoring how they are written |

Python 3.9+, standard library only. No network access, accounts or telemetry. Email addresses, link paths and other private text are
hidden in the output unless you add `--show-private`.

## Example

A weekly meeting where 9 March was cancelled, but still shows:

```
$ python ics_doctor.py check standup.ics
standup.ics: 1 warning
WARNING EXDATE_FORM (1)
  line 36: 2026-03-09 should exclude 2026-03-09 09:00:00, but DTSTART is 2026-03-02 09:00:00 America/New_York  [Stand-up]
  Why: The excluded date is written in a different form from DTSTART, so programs may ignore it and the event still shows.
  Fix: fix rewrites it to match.

$ python ics_doctor.py expand standup.ics --from 2026-03-01 --to 2026-03-31 --zone Europe/Berlin
standup.ics, 2026-03-01 to 2026-03-31, times in Europe/Berlin
  Mon 2026-03-02 15:00-15:15  Europe/Berlin UTC+01:00  Stand-up
  -- clocks changed in America/New_York: UTC-05:00 -> UTC-04:00
  Mon 2026-03-09 14:00-14:15  Europe/Berlin UTC+01:00  Stand-up
      UNSURE: an EXDATE names this one but in the wrong form, so programs may still show it
  Mon 2026-03-16 14:00-14:15  Europe/Berlin UTC+01:00  Stand-up
  Mon 2026-03-23 14:00-14:15  Europe/Berlin UTC+01:00  Stand-up
  -- clocks changed in Europe/Berlin: UTC+01:00 -> UTC+02:00
  Mon 2026-03-30 15:00-15:15  Europe/Berlin UTC+02:00  Stand-up
```

The file is in [examples/standup.ics](examples/standup.ics).

## Install

```bash
npx skills add hamzaalisayeed-eng/ics-doctor
```

Or as a plugin, inside Claude Code:

```
/plugin marketplace add hamzaalisayeed-eng/ics-doctor
/plugin install ics-doctor@ics-doctor
```

Or copy `skills/ics-doctor` into `~/.claude/skills/` (all projects) or `.claude/skills/` (one project).

Then check it: `python <skill folder>/scripts/ics_doctor.py doctor`

**On Windows**, Python has no time zone database of its own. If `doctor` says it is missing, run
`python -m pip install tzdata`. Without it, only zones defined inside a file can be used, and the rest is reported as unknown.

## Quick start

Ask Claude something like:

- "I imported `rota.ics` into Google Calendar and everything after March is an hour late. Why?"
- "Our app writes this .ics and Outlook rejects it. Find out what is wrong and fix the code."
- "Which dates does this invitation really cover, in Tokyo time?"

Or use the script directly:

```bash
python ics_doctor.py check rota.ics
python ics_doctor.py expand rota.ics --from 2026-03-01 --zone Asia/Tokyo
python ics_doctor.py fix rota.ics                        # lists repairs, writes nothing
python ics_doctor.py fix rota.ics --out rota-fixed.ics
python ics_doctor.py diff rota.ics rota-fixed.ics
```

Exit codes: 0 fine, 1 problems or differences found, 2 bad input or refused, 3 something could not be established.
All commands take `--json`. To check generated files in CI, run `check` and fail on any code but 0.

## Best practices

**Use it when** an import went wrong, before publishing a feed, or when your code writes calendar files.
**Skip it when** you only want to read or change events in your own account; a calendar connector does that better.

### Prompts that work well

Say what you expected and where you saw something else:

- "The 9 April session still shows in Outlook although we cancelled it. Here is the file."
- "This export has no time zones. All events are in Chicago. Repair it, and show me what moves."
- "Compare last week's feed with today's and list the sessions that changed time."
- "Make an .ics for a course: Tuesdays and Thursdays 18:00-19:30 Madrid time, 6 October to 10 December, not on 8 December."

### Habits that pay off

1. **Try a repaired file in a new, empty calendar.** If something is still off, delete that calendar rather than 200 events.
2. **Answer the questions about zones and dates.** What a time without a zone means is not in the file, so a guess can be wrong by hours.
3. **Read "Effect on the schedule"** after a repair. A purely technical repair moves nothing.
4. **Keep UIDs stable.** Sending an event again with a new UID creates a second copy.
5. **Repair the source too.** If a program writes the file, the next export has the same fault.

### Common mistakes

- **Writing the last day as the end of an all-day event.** The end is the day after. The file is valid, so only you can notice; `expand` prints the days covered.
- **Importing a file again to update it.** Whether that updates or duplicates depends on the UIDs and the program. Use `diff` first.
- **Importing a feed that changes.** An import is a copy. Subscribe to its URL instead.
- **Reading exit code 3 as success.** It means that some event could not be judged.

## What it checks

- **File**: line endings, 75-octet folding (counted in bytes, never cutting a character), encoding, byte order mark, blank
  lines, text broken by raw line breaks, unclosed components.
- **Identity**: missing or shared UIDs, identical copies, older revisions, look-alike events, `SEQUENCE`, `DTSTAMP`.
- **Times**: end before start, all-day ends, mixed types, times that do not exist on that day.
- **Zones**: undefined, Windows, vendor and unknown names, floating times, Z combined with a zone, broken definitions, and
  definitions that disagree with the current time zone database for the events in the file.
- **Recurrence**: invalid rules, `UNTIL` in the wrong form, starts that do not fit the rule, and exceptions
  (`EXDATE`, `RECURRENCE-ID`) that match nothing.
- **Scheduling**: `METHOD` in files that are not invitations, address forms, incomplete reminders.
- **Simple values**: priority, position, availability and time stamps. Not every rule of RFC 5545 is tested.

`python ics_doctor.py codes` prints all codes with explanations.

## Why trust the dates

- All 35 examples in RFC 5545 section 3.8.5.3 with daily or longer frequency are tests, including their EST and EDT labels.
- Random rules were compared with python-dateutil 4.0.0: of 6,000, 4,173 were expanded with results by both and all agreed. 1,416 were
  refused, 408 had no dates in the period, and dateutil crashed on 3. 160 of these cases are part of the test suite.
- 400 random series with zones, exceptions, extra dates and moved occurrences agreed with recurring-ical-events 3.10.3.
- The first comparisons did show differences, all where programs read a rule in different ways. Those kinds of rule are now
  [refused](skills/ics-doctor/references/behaviour.md#rules-that-are-refused).
- Every time zone definition it writes is compared with the database for each half day it has to cover before it is used.

## Compared with other skills

Few skills cover this. These were the closest in December 2026:

| | Focus | Difference |
|---|---|---|
| [sickn33/agentic-awesome-skills](https://github.com/sickn33/agentic-awesome-skills) `icalendar-recurrence-audit` | Read-only audit of recurrence with maintained Python libraries, and a pytest harness | The closest relative. It covers more rule types through those libraries, so use it for hourly rules. It needs Python 3.10+ and several packages. ics-doctor adds file, zone and identity checks, repair, diff and building, without packages |
| [johnlarkin1/claude-code-extensions](https://github.com/johnlarkin1/claude-code-extensions) `ics-generator` | Writes events from a description, with a good format reference | Claude writes the format itself there, and the default zone is New York. `make` has no default zone and builds the file with code |
| [crowdella/skills](https://github.com/crowdella/skills) `calendar-file` | One event file plus "add to calendar" links for a web page | Use theirs for the links. It adds their branding to the event |
| [scaledockhq/scaledock-skills](https://github.com/scaledockhq/scaledock-skills) `icalendar` | Quoted requirements from the RFCs, also jCal and JSCalendar | A reference to read, without scripts |
| [gitstua/stu-skills](https://github.com/gitstua/stu-skills) `ics-calendar-reader` | Lists upcoming events from files and feed URLs | Fetches URLs, which ics-doctor does not. It treats a repeating event as one item |

In your own Python program, use [icalendar](https://github.com/collective/icalendar) and
[recurring-ical-events](https://github.com/niccokunzmann/python-recurring-ical-events).

## Troubleshooting

| Problem | Fix |
|---|---|
| `this Python has no time zone database` | `python -m pip install tzdata`, with the same Python that runs the script |
| `ZONE_DISAGREES`, but the file looks right | Your database may be old: `python -m pip install -U tzdata` |
| `NOT EXPANDED` | The line gives the reason. An unknown zone can be solved with `fix --map-tz`; some rules are not supported |
| `it is a web page` | The download saved a login or error page. Get the calendar's own export link |
| `fix` refuses because of BEGIN and END lines | The file is damaged or cut off. Export or download it again |
| No findings, but the import is still wrong | Compare `expand --zone` with the calendar, and check the time zone in the calendar program's settings |
| Fixed and imported, now there are two of each | Delete the first import; events without a UID, or with a new one, cannot be matched |

## Limitations

- It judges files by RFC 5545 and known import problems. It does not talk to Google, Microsoft or Apple, whose behaviour can change without notice.
- Hourly and shorter rules, `RANGE=THISANDFUTURE` and some ambiguous rules are refused. See [behaviour.md](skills/ics-doctor/references/behaviour.md).
- `expand` and `diff` cover events. To-do and journal entries get the format checks only.
- Repeating events are checked for 13 months from their start, or longer when the file names later dates. `diff` also compares the rules, and says up to which day it compared.
- `diff` compares times, title, location, description, status, URL and availability; not attendees, reminders or attachments.
- Files up to 20 MB. On a Windows 11 PC, a file with 1,000 repeating events took 4 seconds to check, 5 to expand and 8 to fix; a busy machine needs longer.
- It cannot know the intended time of an event without a zone, or that an all-day event is a day short.
- Developed on Windows 11; see the tests workflow for other platforms.

## Development

```bash
python -m unittest discover -s tests
```

## Uninstall

Delete the `ics-doctor` skill folder, or run `/plugin uninstall ics-doctor@ics-doctor`. One empty marker file remembers that the
tips were shown: delete `%LOCALAPPDATA%\ics-doctor` on Windows, or `~/.local/state/ics-doctor` elsewhere.

## Credits

Ideas were informed by the skills listed above; the text and code here are original. Windows zone names come from the
[Unicode CLDR](https://cldr.unicode.org/) under the [Unicode License](https://www.unicode.org/license.txt). The comparison data in
`tests/data` was generated with [python-dateutil](https://github.com/dateutil/dateutil). MIT licence.
