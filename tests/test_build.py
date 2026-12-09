"""The build depends on the records and the text, never on the day it runs.

Each page says when it was last updated. That is the later of the newest download of the records
(data/catalog/harvest_log.jsonl) and the newest entry in CHANGES (site/content_pages.py). A rebuild
on a later day must write the same bytes, so a fresh build can be compared with the published copy.
"""

import ast
import contextlib
import datetime
import json
import re
import unittest
from unittest import mock

from tests.helpers import ROOT, build, build_site

import content_pages as P

# Two clocks a year apart, both long after any date in the records.
CLOCKS = (datetime.date(2090, 3, 14), datetime.date(2091, 3, 14))
# A line break can fall anywhere in the sentence, as in the citation line on the About page.
UPDATED = re.compile(r"[Uu]pdated\s+(\d{1,2}\s+[A-Z][a-z]+\s+\d{4})")
# Names that read the clock or a file's timestamps. Formatting a date already known (d.strftime("%B"),
# d.isoformat()) reads neither, and stays allowed.
CLOCK_NAMES = {"today", "now", "utcnow", "getmtime", "getctime", "getatime", "st_mtime", "st_ctime", "st_atime",
               "st_mtime_ns", "st_ctime_ns", "st_atime_ns"}


@contextlib.contextmanager
def frozen_clock(day):
    """Freeze the clock at `day` for code that reaches it through its module: datetime.date.today(),
    datetime.datetime.now(), .utcnow() and .today(), and time.time().

    It does not reach a name imported before the patch (`from datetime import datetime`, then
    `datetime.now()`), nor time.strftime(), time.localtime() or time.gmtime(), which read the real
    clock without going through time.time(). test_no_site_script_reads_the_clock covers those by
    parsing every site/*.py file (see clock_reads). It fails on any import of the time module, in any
    form; on a name from CLOCK_NAMES imported from any other module; on each use of a name that either
    kind of import binds; and on an attribute named in CLOCK_NAMES, inside an f-string too."""
    real_date, real_datetime = datetime.date, datetime.datetime

    class FrozenDate(real_date):
        @classmethod
        def today(cls):
            return cls(day.year, day.month, day.day)

    class FrozenDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(day.year, day.month, day.day, 12, tzinfo=tz)

        @classmethod
        def utcnow(cls):
            return cls(day.year, day.month, day.day, 12)

        @classmethod
        def today(cls):
            return cls(day.year, day.month, day.day, 12)

    stamp = real_datetime(day.year, day.month, day.day, 12, tzinfo=datetime.timezone.utc).timestamp()
    with mock.patch("datetime.date", FrozenDate), mock.patch("datetime.datetime", FrozenDateTime), \
            mock.patch("time.time", lambda: stamp):
        yield


def read_jsonl(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def files(folder):
    return {str(f.relative_to(folder)): f.read_bytes() for f in sorted(folder.rglob("*")) if f.is_file()}


def long_date(iso):
    d = datetime.date.fromisoformat(iso)
    return "%d %s %d" % (d.day, d.strftime("%B"), d.year)


def later(iso, days):
    return (datetime.date.fromisoformat(iso) + datetime.timedelta(days=days)).isoformat()


def newest_records_date():
    harvests = [h["date"] for h in read_jsonl(build.CATALOG / "harvest_log.jsonl")]
    return max(harvests + [d for d, _ in P.CHANGES])


def main_page(dist):
    return (dist / build.SLUG / "index.html").read_text(encoding="utf-8")


def shown(page):
    """The "Updated" dates a page prints, and the dates its structured data gives as dateModified."""
    return ({" ".join(d.split()) for d in UPDATED.findall(page)},
            set(re.findall(r'"dateModified": "([^"]+)"', page)))


def frozen_dates(days):
    """A pattern for each day as an ISO date or as a page prints it ("14 March 2090", across lines too)."""
    return re.compile("|".join(r"%s|\b%d\s+%s\s+%d\b" % (d.isoformat(), d.day, d.strftime("%B"), d.year)
                               for d in days).encode())


def clock_reads(source):
    """(line, what) for each clock read in Python source, sorted by line.

    The source is parsed, not searched as text: words in strings and comments do not count, an
    expression split across lines is still one expression, and the code inside an f-string is
    checked like any other code."""
    tree = ast.parse(source)
    hits, bound = [], set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] == "time":
                    hits.append((node.lineno, "import %s" % alias.name))
                    bound.add(alias.asname or alias.name)
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if node.module == "time" or alias.name in CLOCK_NAMES:
                    hits.append((node.lineno, "from %s import %s" % (node.module or ".", alias.name)))
                    bound.add(alias.asname or alias.name)
        elif isinstance(node, ast.Attribute) and node.attr in CLOCK_NAMES:
            hits.append((node.lineno, "." + node.attr))
    hits += [(node.lineno, node.id) for node in ast.walk(tree) if isinstance(node, ast.Name) and node.id in bound]
    return sorted(hits)


class BuildDoesNotReadTheClock(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.builds = []
        for day in CLOCKS:
            with frozen_clock(day):
                cls.builds.append(build_site())

    def test_two_builds_a_year_apart_are_identical(self):
        first, second = (files(d) for d in self.builds)
        self.assertEqual(sorted(first), sorted(second))
        differ = [name for name in first if first[name] != second[name]]
        if differ:
            self.fail("these files changed with the clock alone:\n  " + "\n  ".join(differ))

    def test_pages_show_the_newest_records_date(self):
        expected = newest_records_date()
        self.assertEqual(shown(main_page(self.builds[0])), ({long_date(expected)}, {expected}))
        for f in self.builds[0].rglob("*.html"):
            name = str(f.relative_to(self.builds[0]))
            printed, modified = shown(f.read_text(encoding="utf-8"))
            self.assertLessEqual(printed, {long_date(expected)}, name)
            self.assertLessEqual(modified, {expected}, name)

    def test_sitemap_and_feed_carry_no_clock_date(self):
        expected = newest_records_date()
        dist = self.builds[0]
        for name in ("sitemap.xml", build.SLUG + "/sitemap.xml"):
            lastmod = set(re.findall(r"<lastmod>([^<]*)</lastmod>", (dist / name).read_text(encoding="utf-8")))
            self.assertEqual(lastmod, {expected}, name)
        feed = (dist / build.SLUG / "feed.xml").read_text(encoding="utf-8")
        dates = set(re.findall(r"<updated>(\d{4}-\d\d-\d\d)T", feed))
        self.assertTrue(dates)
        self.assertLessEqual(max(dates), expected)

    def test_no_output_file_carries_a_clock_date(self):
        frozen = frozen_dates(CLOCKS)
        hits = ["%s: %s" % (name, m.group().decode()) for d in self.builds
                for name, data in files(d).items() for m in frozen.finditer(data)]
        if hits:
            self.fail("a frozen clock date in the output:\n  " + "\n  ".join(hits))


class SiteCode(unittest.TestCase):

    def test_no_site_script_reads_the_clock(self):
        found = ["%s:%d: %s" % (path.relative_to(ROOT), line, what)
                 for path in sorted((ROOT / "site").glob("*.py"))
                 for line, what in clock_reads(path.read_bytes())]
        if found:
            self.fail("clock reads in site/:\n  " + "\n  ".join(found))

    # The check above passes when it finds nothing, and site/ gives it nothing to find. These two
    # tests are what show that clock_reads would find something if it were there.

    def test_clock_reads_finds_each_way_of_reaching_the_clock(self):
        # Source, and the lines a read must be reported on.
        reads = [
            ("import datetime\nx = datetime.date.today()\n", [2]),
            ("import os\nx = os.path.getmtime('p')\n", [2]),
            ("import os\nx = os.stat('p').st_mtime_ns\n", [2]),
            ("from time import time\nx = time()\n", [1, 2]),
            ("from time import strftime\nx = strftime('%Y')\n", [1, 2]),
            ("import time as t\nx = t.time()\n", [1, 2]),
            ("from os.path import getmtime\nx = getmtime('p')\n", [1, 2]),
            ("import datetime\nx = f\"built {datetime.datetime.now()}\"\n", [2]),
            ("import datetime\nx = (datetime.datetime\n     .now())\n", [2]),
            ("import time\nx = (time\n     .time())\n", [1, 2]),
        ]
        for source, lines in reads:
            with self.subTest(source=source):
                self.assertEqual([line for line, _ in clock_reads(source)], lines)

    def test_clock_reads_leaves_formatting_and_prose_alone(self):
        allowed = [
            "import datetime\nd = datetime.date(2026, 11, 11)\nx = d.strftime('%B')\ny = d.isoformat()\n",
            "x = 'call datetime.now() or time.time() today'\n",
            'x = """updated today, now, with time.time()"""\n',
            "x = 1  # datetime.date.today() and time.time() read the clock\n",
        ]
        for source in allowed:
            with self.subTest(source=source):
                self.assertEqual(clock_reads(source), [])


class UpdatedDate(unittest.TestCase):

    def test_updated_is_the_later_of_harvest_and_changes(self):
        newest = newest_records_date()

        harvest_day = later(newest, days=30)

        def add_harvest(catalog):
            path = catalog / "harvest_log.jsonl"
            log = read_jsonl(path)
            log.append(dict(log[-1], date=harvest_day, baseline=False, added=0, added_core=0))
            path.write_text("".join(json.dumps(e, sort_keys=True) + "\n" for e in log), encoding="utf-8")
        page = main_page(build_site(add_harvest))
        self.assertEqual(shown(page), ({long_date(harvest_day)}, {harvest_day}))

        changes_day = later(newest, days=45)
        with mock.patch.object(P, "CHANGES", [(changes_day, ["A change made for this test."])] + P.CHANGES):
            page = main_page(build_site())
        self.assertEqual(shown(page), ({long_date(changes_day)}, {changes_day}))
