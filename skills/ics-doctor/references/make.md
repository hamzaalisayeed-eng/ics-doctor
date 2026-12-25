# The `make` description

```json
{
  "name": "Team calendar",
  "zone": "Europe/Berlin",
  "events": [
    {
      "title": "Planning",
      "start": "2026-03-02T09:00",
      "minutes": 45,
      "location": "Room 4",
      "reminder_minutes": 10,
      "repeat": {"every": "week", "on": ["MO"], "until": "2026-06-29"},
      "skip": ["2026-04-06"],
      "changes": [{"occurrence": "2026-05-25", "start": "2026-05-26T09:00"}]
    },
    {"title": "Company trip", "start": "2026-07-01", "last_day": "2026-07-03"}
  ]
}
```

`python ics_doctor.py make team.json --out team.ics` writes the file and prints the first dates of each event.
Without `--out` the calendar goes to standard output. `--force` replaces an existing output file.

## Calendar

| Field | Meaning |
|---|---|
| `events` | Required list |
| `zone` | Default zone for events with a time: an IANA name, `UTC`, or `floating` (same clock time everywhere) |
| `name` | Shown as the calendar's name by many programs |

## Event

| Field | Meaning |
|---|---|
| `title`, `start` | Required. `2026-03-02T09:00` is a timed event, `2026-03-02` an all-day one. No offsets: give `zone` |
| `end` or `minutes` | For timed events. Neither means no length |
| `last_day` | For all-day events: the last day it covers, not the day after |
| `zone` | Overrides the calendar's zone |
| `repeat` | See below |
| `skip` | Dates of the series that do not take place |
| `changes` | List of `{"occurrence": DATE, ...}` with any of `start`, `end`, `minutes`, `last_day`, `title`, `location`, `description`, or `"cancelled": true`. One entry per date; the reminder and status of the series are kept |
| `location`, `description`, `url`, `reminder_minutes`, `status` | `status` is `confirmed`, `tentative` or `cancelled` |
| `busy` | `false` shows the time as free. All-day events are free unless this is `true` |
| `uid`, `sequence` | Identity and version. See below |

## Repeat

| Field | Meaning |
|---|---|
| `every` | `day`, `weekday`, `week`, `month` or `year` |
| `interval` | 2 with `week` means every other week |
| `on` | Weekdays such as `["MO", "TH"]`; with `month` also `["2TU"]` (second Tuesday) or `["-1FR"]` (last Friday) |
| `days`, `months` | Days of the month (`-1` is the last day) and months as numbers |
| `until` or `count` | Last day, inclusive, or number of times. Neither means no end |

The start must itself be one of the repeating dates; if not, the error names the first one that is.

## Sending a change later

Without `uid`, one is made from the calendar name, title and start, so the same description gives the same UID.
If the title or first start changes, the UID would change too and people would get a second event. Copy the UID printed
the first time into the description, and raise `sequence` by one with every version sent.

There are no fields for attendees: an invitation needs a mail program or calendar account to send it and collect replies.
