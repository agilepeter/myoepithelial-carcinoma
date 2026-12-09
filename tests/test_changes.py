"""The changes page records each update of the records by itself, and every page can say when updates stopped.

A harvest after the first one, and a reading pass after the first one, each give a dated entry on the
changes page, computed from data/catalog/harvest_log.jsonl and data/read/reading_log.json, so an update
of the records never needs an entry written by hand. Every page carries the date of the newest download
and a hidden line that the script shows once that date is old. Every date, count and identifier here is
invented, so nothing depends on what the live catalog holds.
"""

import contextlib
import io
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, build, build_site

sys.path.insert(0, str(ROOT / "harvest"))

import content as C  # noqa: E402
import content_pages as P  # noqa: E402
import derive  # noqa: E402
import identity  # noqa: E402
import pages  # noqa: E402

BASELINE = {"date": "2026-11-11", "total": 100, "core": 10, "baseline": True, "added": 0, "added_core": 10}
# Two harvests long after any real one, so finding them on a page means the page read them from the log.
FIRST = {"date": "2031-04-05", "total": 140, "core": 13, "baseline": False, "added": 40, "added_core": 3,
         "reidentified": 8, "not_returned": 2, "trials": 30, "trials_added": 2, "trials_no_longer_open": 1,
         "trials_not_returned": 1}
SECOND = {"date": "2031-08-09", "total": 141, "core": 14, "baseline": False, "added": 1, "added_core": 1}
FIRST_PASS = {"date": "2026-11-11", "read": {"cases": 5, "drugs": 4, "lookalikes": 3, "skin_fulltext": 2, "stains": 1,
                                             "trials": 2}}
LATER_PASS = {"date": "2031-05-06", "read": {"cases": 3, "trials": 1, "stains": 0}}


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def harvests(*entries):
    def mutate(catalog):
        write_jsonl(catalog / "harvest_log.jsonl", list(entries))
    return mutate


def page(dist, path=""):
    return (dist / build.SLUG / path / "index.html").read_text(encoding="utf-8")


def sections(html):
    """(id, html) of each dated section of the changes page, in page order."""
    return re.findall(r'<section class="section" id="(d[\d-]+)">(.*?)</section>', html, re.S)


def text(html):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html)).strip()


def entry_text(harvest=None, passes=None):
    """The sentences of the computed entries, one string per entry date."""
    out = {}
    for day, items in pages.update_entries([BASELINE] + ([harvest] if harvest else []), build) + \
            pages.reading_entries([FIRST_PASS] + ([passes] if passes else []), build):
        out[day] = out.get(day, "") + " ".join(items)
    return out


class ChangesPage(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.dist = build_site(harvests(BASELINE, FIRST, SECOND), reading_log=[FIRST_PASS, LATER_PASS])
        cls.html = page(cls.dist, "changes")
        cls.by_id = dict(sections(cls.html))

    def test_each_harvest_after_the_first_has_an_entry(self):
        for day in (FIRST["date"], SECOND["date"]):
            self.assertIn("d" + day, self.by_id, day)
            self.assertIn("The records were downloaded again", self.by_id["d" + day])
        # The baseline harvest shares its date with a hand-written entry, and adds nothing to it.
        self.assertNotIn("downloaded again", self.by_id["d" + BASELINE["date"]])

    def test_entries_and_hand_written_changes_are_in_date_order(self):
        between = ("2031-06-01", ["A change invented for a test."])
        with mock.patch.object(P, "CHANGES", [between] + P.CHANGES):
            html = page(build_site(harvests(BASELINE, FIRST, SECOND), reading_log=[FIRST_PASS, LATER_PASS]), "changes")
        ids = [sid for sid, _ in sections(html)]
        expected = sorted({"d" + d for d in (FIRST["date"], SECOND["date"], LATER_PASS["date"], between[0])}
                          | {"d" + d for d, _ in P.CHANGES}, reverse=True)
        self.assertEqual(ids, expected)

    def test_a_reading_pass_after_the_first_has_an_entry(self):
        entry = text(self.by_id["d" + LATER_PASS["date"]])
        self.assertIn("A model read three case reports and one trial record for its eligibility", entry)
        self.assertNotIn("stain", entry)
        self.assertNotIn("A model read", self.by_id["d" + FIRST_PASS["date"]])

    def test_updated_is_not_older_than_a_reading_pass(self):
        later = dict(LATER_PASS, date="2032-01-02")
        html = page(build_site(harvests(BASELINE, FIRST), reading_log=[FIRST_PASS, later]))
        self.assertIn("Updated 2 January 2032", html)

    def test_entries_on_the_same_date_share_one_section(self):
        day = P.CHANGES[0][0]
        html = page(build_site(harvests(BASELINE, dict(SECOND, date=day)), reading_log=[FIRST_PASS, dict(LATER_PASS, date=day)]),
                    "changes")
        ids = [sid for sid, _ in sections(html)]
        self.assertEqual(ids.count("d" + day), 1, ids)
        body = text(dict(sections(html))["d" + day])
        harvest, read, hand = (body.find("The records were downloaded again"), body.find("A model read"),
                               body.find(text(P.CHANGES[0][1][0])[:20]))
        self.assertTrue(0 <= harvest < read < hand, (harvest, read, hand))

    def test_the_committed_records_give_one_entry_for_each_update(self):
        """The changes page of the committed records has a section for each harvest after the baseline, each
        reading pass after the first, and each entry written by hand, newest first. Until the first quarterly
        update it held the hand-written entries only; this holds before and after any update."""
        harvested = [json.loads(line) for line in (ROOT / "data" / "catalog" / "harvest_log.jsonl").read_text(
            encoding="utf-8").splitlines() if line.strip()]
        updates = {h["date"] for h in harvested if not h.get("baseline")}
        log = ROOT / "data" / "read" / "reading_log.json"
        passes = sorted(e["date"] for e in json.loads(log.read_text(encoding="utf-8")))[1:] if log.exists() else []
        days = sorted(updates | set(passes) | {d for d, _ in P.CHANGES}, reverse=True)
        html = page(build_site(), "changes")
        self.assertEqual([sid for sid, _ in sections(html)], ["d" + d for d in days])
        self.assertEqual("downloaded again" in html, bool(updates))
        self.assertEqual("A model read" in html, bool(passes))


class Sentences(unittest.TestCase):
    """What a computed entry says when a count is none, one or several."""

    def test_a_count_of_zero_leaves_its_clause_out(self):
        zero = dict(FIRST, added=0, added_core=0, reidentified=0, not_returned=0, trials_added=0,
                    trials_no_longer_open=0, trials_not_returned=0)
        said = entry_text(zero)[zero["date"]]
        self.assertIn("No work was added to the catalog.", said)
        self.assertIn("ClinicalTrials.gov was searched again, and no trial was added or stopped being listed as open.", said)
        self.assertNotIn(" 0 ", said)
        self.assertNotIn("identifier", said)
        self.assertNotIn("no longer returned", said)

    def test_one_of_each(self):
        one = dict(FIRST, added=1, added_core=1, reidentified=1, not_returned=1, trials_added=1,
                   trials_no_longer_open=1, trials_not_returned=1)
        said = entry_text(one)[one["date"]]
        for sentence in ("The catalog gained one work, which names the disease.",
                         "The indexes returned one work already in the catalog under a new identifier.",
                         "The indexes no longer returned one work in the catalog, which is kept.",
                         "ClinicalTrials.gov was searched again: one trial was added, one trial was no longer listed "
                         "as open, and the search no longer returned one trial, which is kept."):
            self.assertIn(sentence, said)

    def test_several_of_each(self):
        said = entry_text(FIRST)[FIRST["date"]]
        for sentence in ("The records were downloaded again from the open sources. The catalog holds 140 works, 13 of "
                         "them naming the disease, and 30 trials.",
                         "The catalog gained 40 works, three of them naming the disease.",
                         "The indexes returned eight works already in the catalog under new identifiers.",
                         "The indexes no longer returned two works in the catalog, which are kept.",
                         "ClinicalTrials.gov was searched again: two trials were added, one trial was no longer listed "
                         "as open, and the search no longer returned one trial, which is kept."):
            self.assertIn(sentence, said)
        several = dict(FIRST, added=2, added_core=2, trials_no_longer_open=3, trials_not_returned=4)
        said = entry_text(several)[several["date"]]
        self.assertIn("The catalog gained two works, both naming the disease.", said)
        self.assertIn("three trials were no longer listed as open, and the search no longer returned four trials, "
                      "which are kept.", said)
        self.assertIn("The catalog gained 40 works.", entry_text(dict(FIRST, added_core=0))[FIRST["date"]])

    def test_what_the_harvest_did_not_record_is_not_stated(self):
        # A harvest that did not download the registry, from a log written before these counts were kept.
        said = entry_text(SECOND)[SECOND["date"]]
        self.assertEqual(said, "The records were downloaded again from the open sources. The catalog holds 141 works, "
                               "14 of them naming the disease. The catalog gained one work, which names the disease.")

    def test_no_entry_says_closed_or_removed(self):
        said = " ".join(entry_text(FIRST, LATER_PASS).values()).lower()
        for word in ("closed", "removed", "deleted"):
            self.assertNotIn(word, said)

    def test_a_reading_pass_that_read_nothing(self):
        said = entry_text(passes={"date": "2031-05-06", "read": {"cases": 0}})["2031-05-06"]
        self.assertEqual(said, "A reading pass was recorded, but it read no item.")

    def test_a_reading_pass_of_one_kind_and_of_several(self):
        said = entry_text(passes={"date": "2031-05-06", "read": {"skin_fulltext": 1}})["2031-05-06"]
        self.assertEqual(said, "A model read one skin paper in full text, and what it recorded was merged into the catalog.")
        said = entry_text(passes={"date": "2031-05-06", "read": {"drugs": 2, "stains": 3, "lookalikes": 4}})["2031-05-06"]
        self.assertEqual(said, "A model read two papers and trials for the drugs given, three papers for stain results "
                               "and four papers for the tumors it is confused with, and what it recorded was merged "
                               "into the catalog.")

    def test_a_kind_of_reading_with_no_wording_stops_the_build(self):
        with self.assertRaises(SystemExit) as stop:
            entry_text(passes={"date": "2031-05-06", "read": {"an_invented_kind": 2}})
        self.assertIn("an_invented_kind", str(stop.exception))


class StaleNote(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.dist = build_site(harvests(BASELINE, FIRST, SECOND))

    def test_every_page_carries_the_records_date_and_a_hidden_note(self):
        files = sorted((self.dist / build.SLUG).rglob("*.html"))
        self.assertGreater(len(files), 20)
        for path in files:
            html = path.read_text(encoding="utf-8")
            with self.subTest(page=str(path.relative_to(self.dist))):
                self.assertIn('<body data-records="%s" data-stale-after="%d">' % (SECOND["date"], C.STALE_AFTER_DAYS), html)
                note = re.search(r'<p class="stale-note"[^>]*\bhidden\b[^>]*>(.*?)</p>', html, re.S)
                self.assertIsNotNone(note)
                self.assertIn('<a href="%s">%s</a>' % (C.REPO_URL, C.REPO_LABEL), note.group(1))

    def test_each_language_writes_the_date_its_own_way(self):
        notes = {code: re.search(r'<p class="stale-note"[^>]*>(.*?)</p>', page(self.dist, code), re.S).group(1)
                 for code in ("", "es", "zh", "ja")}
        self.assertIn("last downloaded on 9 August 2031.", notes[""])
        self.assertIn("9 de agosto de 2031", notes["es"])
        self.assertIn("2031年8月9日", notes["zh"])
        self.assertIn("2031年8月9日", notes["ja"])
        for code in ("es", "zh", "ja"):
            self.assertIn('lang="%s' % code, re.search(r'<p class="stale-note"[^>]*>', page(self.dist, code)).group(0))

    def test_the_threshold_and_the_english_are_written_once(self):
        script = (ROOT / "site" / "static" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn(str(C.STALE_AFTER_DAYS), script)
        self.assertIn("staleAfter", script)
        english = json.loads((ROOT / "site" / "translations" / "en.json").read_text(encoding="utf-8"))
        self.assertEqual(english["stale_note"], C.STALE_NOTE)

    def test_each_translation_keeps_the_link_placeholders(self):
        for code in ("es", "zh", "ja"):
            t = json.loads((ROOT / "site" / "translations" / ("%s.json" % code)).read_text(encoding="utf-8"))
            with self.subTest(language=code):
                self.assertIn('<a href="{repo_url}">{repo_label}</a>', t["stale_note"])
                for field in ("{year}", "{month}", "{day}"):
                    self.assertIn(field, t["stale_note"])


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


def work(ident, tier="core", former=()):
    return {"id": ident, "tier": tier, "former_ids": list(former)}


class HarvestLog(unittest.TestCase):
    """derive.whats_new writes what the harvest changed into the log, from the changes files of that harvest."""

    TODAY = "2031-04-05"

    def run_derive(self, papers_changes=None, trials_changes=None, trials=None, twice=False, log=(BASELINE,)):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "first_seen.json").write_text(json.dumps({"pmid:900001": "2026-11-11", "pmid:900002": "2026-11-11"}),
                                                    encoding="utf-8")
            write_jsonl(folder / "harvest_log.jsonl", list(log))
            if papers_changes is not None:
                (folder / "papers_changes.json").write_text(json.dumps(papers_changes), encoding="utf-8")
            if trials_changes is not None:
                (folder / "trials_changes.json").write_text(json.dumps(trials_changes), encoding="utf-8")
            if trials is not None:
                write_jsonl(folder / "trials.jsonl", trials)
            papers = [work("pmid:900001"), work("pmid:900003", former=["pmid:900002"]), work("pmid:900004", "other")]
            with mock.patch.object(derive, "CATALOG", folder), quiet():
                entry = derive.whats_new(papers, today=self.TODAY)
                if twice:
                    again = derive.whats_new(papers, today=self.TODAY)
                    self.assertEqual(again, entry)
            log = [json.loads(line) for line in (folder / "harvest_log.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual(log[-1], entry)
        return entry

    def changes(self):
        papers_changes = {"date": self.TODAY, "added": ["pmid:900004"], "reidentified": [{"from": "pmid:900002", "to": "pmid:900003"}],
                          "joined": [], "not_returned": ["pmid:900005", "pmid:900006"], "returned_again": [], "kept": [],
                          "tier_changed": []}
        trials_changes = {"date": self.TODAY, "added": ["NCT90000001"], "reidentified": [], "not_returned": ["NCT90000002"],
                          "returned_again": [], "status_changed": [
                              {"nct_id": "NCT90000003", "from": "RECRUITING", "to": "COMPLETED"},
                              {"nct_id": "NCT90000004", "from": "RECRUITING", "to": "UNKNOWN"},
                              {"nct_id": "NCT90000005", "from": "RECRUITING", "to": "ACTIVE_NOT_RECRUITING"},
                              {"nct_id": "NCT90000006", "from": "COMPLETED", "to": "RECRUITING"}]}
        trials = [{"nct_id": "NCT9000000%d" % n, "status": "RECRUITING"} for n in range(1, 8)]
        return papers_changes, trials_changes, trials

    def test_the_entry_counts_what_the_harvest_changed(self):
        entry = self.run_derive(*self.changes())
        self.assertEqual({k: entry[k] for k in ("added", "added_core", "reidentified", "not_returned", "trials",
                                                "trials_added", "trials_no_longer_open", "trials_not_returned")},
                         {"added": 1, "added_core": 0, "reidentified": 1, "not_returned": 2, "trials": 7,
                          "trials_added": 1, "trials_no_longer_open": 2, "trials_not_returned": 1})
        self.assertNotIn("trials_closed", entry)

    def test_a_changes_file_of_an_earlier_harvest_is_not_counted(self):
        papers_changes, trials_changes, trials = self.changes()
        trials_changes["date"] = BASELINE["date"]
        entry = self.run_derive(papers_changes, trials_changes, trials)
        self.assertEqual(entry["reidentified"], 1)
        self.assertEqual(entry["trials"], 7)
        for key in ("trials_added", "trials_no_longer_open", "trials_not_returned"):
            self.assertNotIn(key, entry)

    def test_a_trials_file_dated_the_day_after_the_entry_is_counted(self):
        # The registry is downloaded after the paper indexes, so a harvest that runs past midnight UTC
        # dates its trials file a day after its entry.
        papers_changes, trials_changes, trials = self.changes()
        trials_changes["date"] = "2031-04-06"
        entry = self.run_derive(papers_changes, trials_changes, trials, twice=True)
        self.assertEqual((entry["trials_added"], entry["trials_no_longer_open"], entry["trials_not_returned"]), (1, 2, 1))
        self.assertEqual(entry["trials_changes_date"], "2031-04-06")

    def test_a_trials_file_an_earlier_entry_counted_is_not_counted_again(self):
        # The harvest of the day before ran past midnight and counted this file. This harvest did not
        # download the registry, so the file is still that one.
        papers_changes, trials_changes, trials = self.changes()
        before = dict(BASELINE, date="2031-04-04", baseline=False, trials_added=1, trials_no_longer_open=2,
                      trials_not_returned=1, trials_changes_date=self.TODAY)
        entry = self.run_derive(papers_changes, trials_changes, trials, twice=True, log=(BASELINE, before))
        for key in ("trials_added", "trials_no_longer_open", "trials_not_returned", "trials_changes_date"):
            self.assertNotIn(key, entry)

    def test_a_trial_returned_again_was_not_open_before_so_its_status_change_is_not_counted(self):
        # The search had stopped returning NCT90000003, so the site already did not list it as open,
        # whatever status it kept. Returned again as COMPLETED, it did not stop being open in this harvest.
        papers_changes, trials_changes, trials = self.changes()
        trials_changes["returned_again"] = ["NCT90000003"]
        entry = self.run_derive(papers_changes, trials_changes, trials, twice=True)
        self.assertEqual(entry["trials_no_longer_open"], 1)

    def test_a_trial_open_after_one_download_and_closed_by_a_second_of_the_same_date_is_counted(self):
        # The first download returns NCT90000011 again, still recruiting, so the site lists it as open. The
        # second download of the same date finds it completed. The merged file holds the trial in both lists.
        before = [{"nct_id": "NCT90000011", "status": "RECRUITING", "last_returned": "2031-03-01"}]
        first, changes1 = identity.retain(before, [{"nct_id": "NCT90000011", "status": "RECRUITING"}], "nct_id", "2031-03-01")
        changes1["date"] = self.TODAY
        second, changes2 = identity.retain(first, [{"nct_id": "NCT90000011", "status": "COMPLETED"}], "nct_id", "2031-03-01")
        changes2["date"] = self.TODAY
        merged = identity.merge_changes(changes1, changes2)
        self.assertEqual(merged["returned_again"], ["NCT90000011"])
        self.assertEqual([c["nct_id"] for c in merged["status_changed"]], ["NCT90000011"])
        entry = self.run_derive(self.changes()[0], merged, second, twice=True)
        self.assertEqual(entry["trials_no_longer_open"], 1)

    def test_a_status_change_says_whether_its_trial_was_returned_again(self):
        before = [{"nct_id": "NCT90000012", "status": "RECRUITING", "last_returned": "2031-03-01"},
                  {"nct_id": "NCT90000013", "status": "RECRUITING", "last_returned": None}]
        fresh = [{"nct_id": "NCT90000012", "status": "COMPLETED"}, {"nct_id": "NCT90000013", "status": "COMPLETED"}]
        _, changes = identity.retain(before, fresh, "nct_id", "2031-03-01")
        self.assertEqual(changes["status_changed"],
                         [{"nct_id": "NCT90000012", "from": "RECRUITING", "to": "COMPLETED", "returned_again": True},
                          {"nct_id": "NCT90000013", "from": "RECRUITING", "to": "COMPLETED", "returned_again": False}])
        self.assertEqual(changes["returned_again"], ["NCT90000012"])

    def test_a_trials_file_from_a_later_registry_only_refresh_is_not_put_under_this_entry(self):
        # Every paper source was allowed stale, so the entry keeps this harvest's date while the registry
        # alone was downloaded again days later. Its changes did not happen on this date.
        papers_changes, trials_changes, trials = self.changes()
        trials_changes["date"] = "2031-04-12"
        entry = self.run_derive(papers_changes, trials_changes, trials, twice=True)
        for key in ("trials_added", "trials_no_longer_open", "trials_not_returned", "trials_changes_date"):
            self.assertNotIn(key, entry)

    def test_without_changes_files_the_entry_holds_only_what_it_can_count(self):
        entry = self.run_derive()
        for key in ("reidentified", "not_returned", "trials", "trials_added", "trials_no_longer_open", "trials_not_returned"):
            self.assertNotIn(key, entry)
        self.assertEqual(entry["added"], 1)

    def test_a_second_run_on_the_same_day_writes_the_same_entry(self):
        self.run_derive(*self.changes(), twice=True)


if __name__ == "__main__":
    unittest.main()
