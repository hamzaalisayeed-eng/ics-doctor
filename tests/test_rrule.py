import datetime as dt
import json
import os
import random
import unittest

import helper
from icsd_rrule import BadRule, DAYS, Rule, expand

D, S = "-04:00", "-05:00"      # EDT, EST

# Every example in RFC 5545 section 3.8.5.3 whose frequency is DAILY or longer: title, DTSTART, rule variants,
# extra lines, and the printed result as (year, month, days, offset). Open-ended lists stop where the RFC's do.
RFC = [
    ("daily 10", "19970902", ["FREQ=DAILY;COUNT=10"], "", [(1997, 9, range(2, 12), D)]),
    ("daily until", "19970902", ["FREQ=DAILY;UNTIL=19971224T000000Z"], "",
     [(1997, 9, range(2, 31), D), (1997, 10, range(1, 26), D), (1997, 10, range(26, 32), S), (1997, 11, range(1, 31), S), (1997, 12, range(1, 24), S)]),
    ("every other day", "19970902", ["FREQ=DAILY;INTERVAL=2"], "",
     [(1997, 9, range(2, 31, 2), D), (1997, 10, range(2, 25, 2), D), (1997, 10, [26, 28, 30], S), (1997, 11, range(1, 30, 2), S), (1997, 12, [1, 3], S)]),
    ("every 10 days", "19970902", ["FREQ=DAILY;INTERVAL=10;COUNT=5"], "", [(1997, 9, [2, 12, 22], D), (1997, 10, [2, 12], D)]),
    ("every day in January", "19980101", ["FREQ=YEARLY;UNTIL=20000131T140000Z;BYMONTH=1;BYDAY=SU,MO,TU,WE,TH,FR,SA", "FREQ=DAILY;UNTIL=20000131T140000Z;BYMONTH=1"], "",
     [(y, 1, range(1, 32), S) for y in (1998, 1999, 2000)]),
    ("weekly 10", "19970902", ["FREQ=WEEKLY;COUNT=10"], "", [(1997, 9, [2, 9, 16, 23, 30], D), (1997, 10, [7, 14, 21], D), (1997, 10, [28], S), (1997, 11, [4], S)]),
    ("weekly until", "19970902", ["FREQ=WEEKLY;UNTIL=19971224T000000Z"], "",
     [(1997, 9, [2, 9, 16, 23, 30], D), (1997, 10, [7, 14, 21], D), (1997, 10, [28], S), (1997, 11, [4, 11, 18, 25], S), (1997, 12, [2, 9, 16, 23], S)]),
    ("every other week", "19970902", ["FREQ=WEEKLY;INTERVAL=2;WKST=SU"], "",
     [(1997, 9, [2, 16, 30], D), (1997, 10, [14], D), (1997, 10, [28], S), (1997, 11, [11, 25], S), (1997, 12, [9, 23], S), (1998, 1, [6, 20], S), (1998, 2, [3, 17], S)]),
    ("Tuesday and Thursday", "19970902", ["FREQ=WEEKLY;UNTIL=19971007T000000Z;WKST=SU;BYDAY=TU,TH", "FREQ=WEEKLY;COUNT=10;WKST=SU;BYDAY=TU,TH"], "",
     [(1997, 9, [2, 4, 9, 11, 16, 18, 23, 25, 30], D), (1997, 10, [2], D)]),
    ("every other week MWF", "19970901", ["FREQ=WEEKLY;INTERVAL=2;UNTIL=19971224T000000Z;WKST=SU;BYDAY=MO,WE,FR"], "",
     [(1997, 9, [1, 3, 5, 15, 17, 19, 29], D), (1997, 10, [1, 3, 13, 15, 17], D), (1997, 10, [27, 29, 31], S), (1997, 11, [10, 12, 14, 24, 26, 28], S), (1997, 12, [8, 10, 12, 22], S)]),
    ("every other week TT 8", "19970902", ["FREQ=WEEKLY;INTERVAL=2;COUNT=8;WKST=SU;BYDAY=TU,TH"], "", [(1997, 9, [2, 4, 16, 18, 30], D), (1997, 10, [2, 14, 16], D)]),
    ("first Friday 10", "19970905", ["FREQ=MONTHLY;COUNT=10;BYDAY=1FR"], "",
     [(1997, 9, [5], D), (1997, 10, [3], D), (1997, 11, [7], S), (1997, 12, [5], S), (1998, 1, [2], S), (1998, 2, [6], S), (1998, 3, [6], S), (1998, 4, [3], S), (1998, 5, [1], D), (1998, 6, [5], D)]),
    ("first Friday until", "19970905", ["FREQ=MONTHLY;UNTIL=19971224T000000Z;BYDAY=1FR"], "", [(1997, 9, [5], D), (1997, 10, [3], D), (1997, 11, [7], S), (1997, 12, [5], S)]),
    ("first and last Sunday", "19970907", ["FREQ=MONTHLY;INTERVAL=2;COUNT=10;BYDAY=1SU,-1SU"], "",
     [(1997, 9, [7, 28], D), (1997, 11, [2, 30], S), (1998, 1, [4, 25], S), (1998, 3, [1, 29], S), (1998, 5, [3, 31], D)]),
    ("second-to-last Monday", "19970922", ["FREQ=MONTHLY;COUNT=6;BYDAY=-2MO"], "",
     [(1997, 9, [22], D), (1997, 10, [20], D), (1997, 11, [17], S), (1997, 12, [22], S), (1998, 1, [19], S), (1998, 2, [16], S)]),
    ("third-to-last day", "19970928", ["FREQ=MONTHLY;BYMONTHDAY=-3"], "",
     [(1997, 9, [28], D), (1997, 10, [29], S), (1997, 11, [28], S), (1997, 12, [29], S), (1998, 1, [29], S), (1998, 2, [26], S)]),
    ("2nd and 15th", "19970902", ["FREQ=MONTHLY;COUNT=10;BYMONTHDAY=2,15"], "",
     [(1997, 9, [2, 15], D), (1997, 10, [2, 15], D), (1997, 11, [2, 15], S), (1997, 12, [2, 15], S), (1998, 1, [2, 15], S)]),
    ("first and last day", "19970930", ["FREQ=MONTHLY;COUNT=10;BYMONTHDAY=1,-1"], "",
     [(1997, 9, [30], D), (1997, 10, [1], D), (1997, 10, [31], S), (1997, 11, [1, 30], S), (1997, 12, [1, 31], S), (1998, 1, [1, 31], S), (1998, 2, [1], S)]),
    ("every 18 months", "19970910", ["FREQ=MONTHLY;INTERVAL=18;COUNT=10;BYMONTHDAY=10,11,12,13,14,15"], "", [(1997, 9, range(10, 16), D), (1999, 3, range(10, 14), S)]),
    ("Tuesdays every other month", "19970902", ["FREQ=MONTHLY;INTERVAL=2;BYDAY=TU"], "",
     [(1997, 9, [2, 9, 16, 23, 30], D), (1997, 11, [4, 11, 18, 25], S), (1998, 1, [6, 13, 20, 27], S), (1998, 3, [3, 10, 17, 24, 31], S)]),
    ("June and July", "19970610", ["FREQ=YEARLY;COUNT=10;BYMONTH=6,7"], "", [(y, m, [10], D) for y in range(1997, 2002) for m in (6, 7)]),
    ("every other year Jan-Mar", "19970310", ["FREQ=YEARLY;INTERVAL=2;COUNT=10;BYMONTH=1,2,3"], "",
     [(1997, 3, [10], S)] + [(y, m, [10], S) for y in (1999, 2001, 2003) for m in (1, 2, 3)]),
    ("1st, 100th, 200th day", "19970101", ["FREQ=YEARLY;INTERVAL=3;COUNT=10;BYYEARDAY=1,100,200"], "",
     [(1997, 1, [1], S), (1997, 4, [10], D), (1997, 7, [19], D), (2000, 1, [1], S), (2000, 4, [9], D), (2000, 7, [18], D), (2003, 1, [1], S), (2003, 4, [10], D), (2003, 7, [19], D), (2006, 1, [1], S)]),
    ("20th Monday", "19970519", ["FREQ=YEARLY;BYDAY=20MO"], "", [(1997, 5, [19], D), (1998, 5, [18], D), (1999, 5, [17], D)]),
    ("Monday of week 20", "19970512", ["FREQ=YEARLY;BYWEEKNO=20;BYDAY=MO"], "", [(1997, 5, [12], D), (1998, 5, [11], D), (1999, 5, [17], D)]),
    ("Thursdays in March", "19970313", ["FREQ=YEARLY;BYMONTH=3;BYDAY=TH"], "", [(1997, 3, [13, 20, 27], S), (1998, 3, [5, 12, 19, 26], S), (1999, 3, [4, 11, 18, 25], S)]),
    ("Thursdays in summer", "19970605", ["FREQ=YEARLY;BYDAY=TH;BYMONTH=6,7,8"], "",
     [(1997, 6, [5, 12, 19, 26], D), (1997, 7, [3, 10, 17, 24, 31], D), (1997, 8, [7, 14, 21, 28], D), (1998, 6, [4, 11, 18, 25], D), (1998, 7, [2, 9, 16, 23, 30], D),
      (1998, 8, [6, 13, 20, 27], D), (1999, 6, [3, 10, 17, 24], D), (1999, 7, [1, 8, 15, 22, 29], D), (1999, 8, [5, 12, 19, 26], D)]),
    ("Friday the 13th", "19970902", ["FREQ=MONTHLY;BYDAY=FR;BYMONTHDAY=13"], "EXDATE;TZID=America/New_York:19970902T090000\n",
     [(1998, 2, [13], S), (1998, 3, [13], S), (1998, 11, [13], S), (1999, 8, [13], D), (2000, 10, [13], D)]),
    ("Saturday after first Sunday", "19970913", ["FREQ=MONTHLY;BYDAY=SA;BYMONTHDAY=7,8,9,10,11,12,13"], "",
     [(1997, 9, [13], D), (1997, 10, [11], D), (1997, 11, [8], S), (1997, 12, [13], S), (1998, 1, [10], S), (1998, 2, [7], S), (1998, 3, [7], S), (1998, 4, [11], D), (1998, 5, [9], D), (1998, 6, [13], D)]),
    ("US election day", "19961105", ["FREQ=YEARLY;INTERVAL=4;BYMONTH=11;BYDAY=TU;BYMONTHDAY=2,3,4,5,6,7,8"], "", [(1996, 11, [5], S), (2000, 11, [7], S), (2004, 11, [2], S)]),
    ("third Tue/Wed/Thu", "19970904", ["FREQ=MONTHLY;COUNT=3;BYDAY=TU,WE,TH;BYSETPOS=3"], "", [(1997, 9, [4], D), (1997, 10, [7], D), (1997, 11, [6], S)]),
    ("second-to-last weekday", "19970929", ["FREQ=MONTHLY;BYDAY=MO,TU,WE,TH,FR;BYSETPOS=-2"], "",
     [(1997, 9, [29], D), (1997, 10, [30], S), (1997, 11, [27], S), (1997, 12, [30], S), (1998, 1, [29], S), (1998, 2, [26], S), (1998, 3, [30], S)]),
    ("WKST=MO", "19970805", ["FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST=MO"], "", [(1997, 8, [5, 10, 19, 24], D)]),
    ("WKST=SU", "19970805", ["FREQ=WEEKLY;INTERVAL=2;COUNT=4;BYDAY=TU,SU;WKST=SU"], "", [(1997, 8, [5, 17, 19, 31], D)]),
    ("invalid date ignored", "20070115", ["FREQ=MONTHLY;BYMONTHDAY=15,30;COUNT=5"], "", [(2007, 1, [15, 30], S), (2007, 2, [15], S), (2007, 3, [15, 30], D)]),
]


class RfcExamples(unittest.TestCase):
    def expand(self, start, rule, extra="", last=1998):
        text = helper.calendar(helper.NEW_YORK, helper.event("DTSTART;TZID=America/New_York:%sT090000\nRRULE:%s\n%s" % (start, rule, extra)))
        return helper.run_json("expand", helper.save(text), "--zones", "file", "--limit", "3000",
                               "--from", "%s-%s-%s" % (start[:4], start[4:6], start[6:]), "--to", "%d-12-31" % last)

    def test_every_daily_or_longer_example(self):
        self.assertEqual(len(RFC), 35)
        for name, start, rules, extra, want in RFC:
            for rule in rules:
                with self.subTest(name, rule=rule):
                    _, got = self.expand(start, rule, extra, want[-1][0] + 1)
                    dates = [(o["start"], o["offset"]) for o in got["occurrences"]]
                    expected = [("%04d-%02d-%02dT09:00:00" % (y, m, d), offset) for y, m, days, offset in want for d in days]
                    if "COUNT" in rule or "UNTIL" in rule:
                        self.assertEqual(dates, expected)
                    else:
                        self.assertEqual(dates[:len(expected)], expected)

    def test_every_twenty_minutes_as_daily_rule(self):
        _, got = self.expand("19970902", "FREQ=DAILY;BYHOUR=9,10,11,12,13,14,15,16;BYMINUTE=0,20,40")
        times = [o["start"] for o in got["occurrences"][:48]]
        self.assertEqual(times, ["1997-09-%02dT%02d:%02d:00" % (d, h, m) for d in (2, 3) for h in range(9, 17) for m in (0, 20, 40)])

    def test_interval_two_years_with_hours(self):
        """The worked example at the end of section 3.3.10."""
        rule = Rule("FREQ=YEARLY;INTERVAL=2;BYMONTH=1;BYDAY=SU;BYHOUR=8,9;BYMINUTE=30")
        got = list(expand(rule, dt.datetime(1997, 1, 5, 8, 30), dt.datetime(1999, 12, 31)))
        days = [dt.date(1997, 1, d) for d in (5, 12, 19, 26)] + [dt.date(1999, 1, d) for d in (3, 10, 17, 24, 31)]
        self.assertEqual(got, [dt.datetime(d.year, d.month, d.day, h, 30) for d in days for h in (8, 9)])

    def test_sub_daily_examples_are_refused_not_guessed(self):
        for rule in ("FREQ=HOURLY;INTERVAL=3;UNTIL=19970902T210000Z", "FREQ=MINUTELY;INTERVAL=15;COUNT=6",
                     "FREQ=MINUTELY;INTERVAL=90;COUNT=4", "FREQ=MINUTELY;INTERVAL=20;BYHOUR=9,10,11,12,13,14,15,16"):
            code, got = self.expand("19970902", rule)
            self.assertEqual((code, got["occurrences"]), (3, []))
            self.assertIn("not supported", got["refused"][0]["reason"])


def parse(text):
    return dt.datetime.strptime(text, "%Y%m%dT%H%M")


class SecondMethods(unittest.TestCase):
    def test_against_dateutil(self):
        with open(os.path.join(helper.HERE, "data", "dateutil_cases.json"), encoding="utf-8") as f:
            cases = json.load(f)["cases"]
        self.assertGreater(len(cases), 150)
        for text, start, want in cases:
            want = [parse(w) for w in want.split()]
            got = list(expand(Rule(text), parse(start), want[-1]))
            self.assertEqual(got, want, (text, start))

    def test_against_day_by_day_filter(self):
        """Tests each day on its own against the wording of the rule, including rules that never match."""
        rnd = random.Random(7)
        empty = 0
        for _ in range(250):
            freq = rnd.choice(["DAILY", "WEEKLY", "MONTHLY", "YEARLY"])
            step = rnd.randint(1, 3)
            start = dt.date(rnd.randint(2000, 2030), rnd.randint(1, 12), rnd.randint(1, 28))
            months = sorted(rnd.sample(range(1, 13), rnd.randint(1, 3))) if rnd.random() < .4 else None
            mdays = rnd.sample([1, 5, 29, 30, 31, -1, -3], rnd.randint(1, 3)) if freq != "WEEKLY" and rnd.random() < .5 else None
            wdays = rnd.sample(DAYS, rnd.randint(1, 3)) if rnd.random() < .5 or (freq == "YEARLY" and not mdays) else None
            text = "FREQ=%s;INTERVAL=%d" % (freq, step)
            text += ";BYMONTH=" + ",".join(map(str, months)) if months else ""
            text += ";BYMONTHDAY=" + ",".join(map(str, mdays)) if mdays else ""
            text += ";BYDAY=" + ",".join(wdays) if wdays else ""
            want = []
            monday = start - dt.timedelta(start.weekday())
            for n in range(1500):
                d = start + dt.timedelta(n)
                periods = {"DAILY": n, "WEEKLY": (d - monday).days // 7, "MONTHLY": (d.year - start.year) * 12 + d.month - start.month, "YEARLY": d.year - start.year}[freq]
                length = ((d.replace(day=28) + dt.timedelta(4)).replace(day=1) - dt.timedelta(1)).day
                ok = periods % step == 0 and (not months or d.month in months)
                ok = ok and (not mdays or d.day in mdays or d.day - length - 1 in mdays)
                ok = ok and (not wdays or DAYS[d.weekday()] in wdays)
                if not wdays and not mdays:
                    ok = ok and (freq == "DAILY" or (freq == "WEEKLY" and d.weekday() == start.weekday()) or (freq == "MONTHLY" and d.day == start.day))
                if ok:
                    want.append(d)
            begin = dt.datetime.combine(start, dt.time())
            got = [d.date() for d in expand(Rule(text), begin, begin + dt.timedelta(1499))]
            self.assertEqual(got, want, (text, start))
            empty += not want
        self.assertGreater(empty, 0)


class Grammar(unittest.TestCase):
    def test_bad_rules(self):
        for text in ("", "COUNT=3", "FREQ=FORTNIGHTLY", "FREQ=DAILY;COUNT=2;UNTIL=20260101", "FREQ=DAILY;INTERVAL=0", "FREQ=DAILY;COUNT=0", "FREQ=DAILY;",
                     "FREQ=DAILY;FREQ=DAILY", "FREQ=WEEKLY;BYDAY=1MO", "FREQ=WEEKLY;BYMONTHDAY=1", "FREQ=MONTHLY;BYYEARDAY=1", "FREQ=MONTHLY;BYWEEKNO=1",
                     "FREQ=MONTHLY;BYDAY=XX", "FREQ=MONTHLY;BYDAY=0MO", "FREQ=YEARLY;BYMONTH=13", "FREQ=YEARLY;BYMONTH=-1", "FREQ=MONTHLY;BYMONTHDAY=0",
                     "FREQ=MONTHLY;BYSETPOS=1", "FREQ=DAILY;COUNT=\u0663", "FREQ=DAILY;NONSENSE=1"):
            with self.subTest(text), self.assertRaises(BadRule):
                Rule(text)

    def test_ambiguous_rules_are_refused(self):
        for text in ("FREQ=YEARLY;BYWEEKNO=20", "FREQ=YEARLY;BYWEEKNO=1;BYDAY=MO", "FREQ=WEEKLY;BYDAY=MO,WE;BYSETPOS=1", "FREQ=MONTHLY;BYDAY=1MO,TU",
                     "FREQ=SECONDLY", "RSCALE=CHINESE;FREQ=YEARLY", "FREQ=YEARLY;BYWEEKNO=20;BYMONTH=5;BYDAY=MO", "FREQ=DAILY;BYSECOND=60"):
            self.assertTrue(Rule(text).refuse(), text)

    def test_end_of_time_stops(self):
        got = list(expand(Rule("FREQ=YEARLY"), dt.datetime(9990, 1, 1), dt.datetime(9999, 12, 31)))
        self.assertEqual(len(got), 10)


if __name__ == "__main__":
    unittest.main()
