"""The trials page says only what is still true, and each page built from a model reading says when it was read.

A trial is read once, when it is open. A later download of the registry can find it no longer open (completed,
withdrawn, of unknown status), or not return it at all, and the page must stop calling it open. A trial that
opens after the reading has no reading yet, and the page must not judge it. Every trial and every reading here
is invented: the real trials are replaced, so nothing depends on what the registry holds today.
"""

import json
import re
import tempfile
import unittest
from pathlib import Path

from tests.helpers import NO_READING_LOG, build, build_site

import pages_more
import reading as R

LISTED_HEADING = pages_more.ACCEPT_ORDER[1][0]
# A reading date long after any real one, so finding it on a page means the page read it from the log.
READ_ON = "2031-02-03"
READ_ON_LONG = "3 February 2031"
LOG = [{"date": READ_ON, "read": {"cases": 1, "trials": 1, "drugs": 1, "stains": 1, "lookalikes": 1}}]


def trial(nct, title, status="RECRUITING", names=False, **more):
    """A registry record invented for a test, with the fields the pages read."""
    rec = {"nct_id": nct, "title": title, "official_title": title, "status": status, "study_type": "INTERVENTIONAL",
           "phases": ["PHASE2"], "countries": ["Invented country"], "sponsor": "Invented sponsor",
           "names_myoepithelial": names, "names_skin_adnexal": False, "conditions": [], "interventions": [],
           "eligibility": "", "summary": "", "start": "", "primary_completion": "", "enrollment": None,
           "has_results": False, "url": "https://clinicaltrials.gov/study/%s" % nct, "former_ids": [],
           "last_returned": None}
    rec.update(more)
    return rec


def reading(nct):
    return {"nct_id": nct, "accepts": LISTED_HEADING, "basis": "A reason invented for a test.", "treatment": "Invented drug",
            "biomarker_required": None, "population": "adults", "disease_stage": "advanced", "confidence": "high"}


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def trials_catalog(trials, read):
    def mutate(catalog):
        write_jsonl(catalog / "trials.jsonl", trials)
        write_jsonl(catalog / "trials_read.jsonl", [n if isinstance(n, dict) else reading(n) for n in read])
    return mutate


def page(dist, path):
    return (dist / build.SLUG / path / "index.html").read_text(encoding="utf-8")


def section(html, sid):
    """The HTML of one numbered section, or None when the page has no such section."""
    m = re.search(r'<section class="section" id="%s">(.*?)</section>' % re.escape(sid), html, re.S)
    return m.group(1) if m else None


def tables(html):
    return "".join(re.findall(r"<table.*?</table>", html, re.S))


class TrialsPage(unittest.TestCase):

    def test_a_closed_trial_is_not_listed_as_open(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000002", "An invented trial that has since completed", status="COMPLETED")],
            ["NCT99000001", "NCT99000002"]), reading_log=LOG)
        html = page(dist, "trials")
        # The open one is listed, so the page lists read trials at all.
        self.assertIn("An invented trial that is still recruiting", tables(html))
        self.assertNotIn("An invented trial that has since completed", html)
        self.assertNotIn("NCT99000002", tables(html))
        about = section(html, "about")
        self.assertIn('href="https://clinicaltrials.gov/study/NCT99000002"', about)
        self.assertIn("the registry no longer lists one of these trials as open or no longer returns it in its search, "
                      "and it is left out", " ".join(about.split()))
        self.assertIn("1 open trial whose records leave room", html)

    def test_a_trial_no_longer_returned_is_not_listed_as_open(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000003", "An invented trial the registry stopped returning", last_returned="2030-01-01")],
            ["NCT99000001", "NCT99000003"]), reading_log=LOG)
        html = page(dist, "trials")
        self.assertNotIn("An invented trial the registry stopped returning", html)
        self.assertNotIn("NCT99000003", tables(html))
        about = " ".join(section(html, "about").split())
        self.assertIn('href="https://clinicaltrials.gov/study/NCT99000003"', about)
        # Its status is still an open one: the page says only what the registry did, without calling it closed.
        self.assertNotIn("closed", about)
        self.assertIn("the registry no longer lists one of these trials as open or no longer returns it in its search", about)

    def test_a_trial_of_unknown_status_is_not_listed_and_not_called_closed(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000010", "An invented trial whose status the registry no longer knows", status="UNKNOWN")],
            ["NCT99000001", "NCT99000010"]), reading_log=LOG)
        html = page(dist, "trials")
        self.assertNotIn("An invented trial whose status the registry no longer knows", html)
        self.assertNotIn("NCT99000010", tables(html))
        about = " ".join(section(html, "about").split())
        # The registry has not closed it: its status is no longer an open one, and that is all the page says.
        self.assertNotIn("closed", about)
        self.assertIn("the registry no longer lists one of these trials as open or no longer returns it in its search", about)
        self.assertIn('href="https://clinicaltrials.gov/study/NCT99000010"', about)

    def test_trials_no_longer_open_and_not_returned_share_one_plural_sentence(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000002", "An invented trial that has since completed", status="COMPLETED"),
             trial("NCT99000003", "An invented trial the registry stopped returning", last_returned="2030-01-01")],
            ["NCT99000001", "NCT99000002", "NCT99000003"]), reading_log=LOG)
        about = " ".join(re.sub(r"<[^>]+>", "", section(page(dist, "trials"), "about")).split())
        self.assertIn("the registry no longer lists two of these trials as open or no longer returns them in its search, "
                      "and they are left out: NCT99000002 and NCT99000003", about)

    def test_a_new_trial_naming_the_disease_is_listed_as_not_yet_read(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000004", "An invented new trial of myoepithelial carcinoma", names=True)],
            ["NCT99000001"]), reading_log=LOG)
        html = page(dist, "trials")
        unread = section(html, "not-yet-read")
        self.assertIsNotNone(unread, "no section for the unread trial")
        self.assertIn("Added since the last reading, not yet read", html)
        self.assertIn('href="https://clinicaltrials.gov/study/NCT99000004"', unread)
        self.assertIn("An invented new trial of myoepithelial carcinoma", unread)
        # Registry facts only: nothing that reads as a judgement of who may take part.
        for word in ("eligib", "accept", "qualif", "Why it is listed", "room for", "Invented drug"):
            self.assertNotIn(word.lower(), unread.lower())
        # It is not among the read trials either.
        listed_part = html.split('id="not-yet-read"')[0]
        self.assertNotIn("NCT99000004", tables(listed_part))

    def test_the_not_yet_read_sentence_counts_its_trials(self):
        one = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000004", "An invented new trial of myoepithelial carcinoma", names=True)],
            ["NCT99000001"]), reading_log=LOG)
        text = " ".join(section(page(one, "trials"), "not-yet-read").split())
        self.assertIn("This open treatment trial names myoepithelial carcinoma and was not in the last reading", text)
        self.assertIn("Its record has not been read yet", text)
        two = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000004", "An invented new trial of myoepithelial carcinoma", names=True),
             trial("NCT99000009", "A second invented new trial of myoepithelial carcinoma", names=True)],
            ["NCT99000001"]), reading_log=LOG)
        text = " ".join(section(page(two, "trials"), "not-yet-read").split())
        self.assertIn("These open treatment trials name myoepithelial carcinoma and were not in the last reading", text)
        self.assertIn("Their records have not been read yet", text)

    def test_other_unread_trials_are_counted_not_listed(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000005", "An invented new trial of another tumor"),
             trial("NCT99000006", "A second invented new trial of another tumor"),
             trial("NCT99000007", "An invented observational study", study_type="OBSERVATIONAL"),
             trial("NCT99000008", "An invented trial that never opened", status="WITHDRAWN")],
            ["NCT99000001"]), reading_log=LOG)
        html = page(dist, "trials")
        for nct in ("NCT99000005", "NCT99000006", "NCT99000007", "NCT99000008"):
            self.assertNotIn(nct, html)
        self.assertIn("Two other open treatment trials", section(html, "about"))
        # Nothing names the disease, so there is no section for it, not even an empty heading.
        self.assertIsNone(section(html, "not-yet-read"))
        self.assertNotIn("not yet read", html)

    def test_a_left_out_trial_links_to_its_own_registry_address(self):
        url = "https://clinicaltrials.gov/study/NCT99000002?tab=history&a=1"
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000002", "An invented trial that has since completed", status="COMPLETED", url=url)],
            ["NCT99000001", "NCT99000002"]), reading_log=LOG)
        self.assertIn('href="https://clinicaltrials.gov/study/NCT99000002?tab=history&amp;a=1"', section(page(dist, "trials"), "about"))

    def test_an_unread_trial_no_longer_returned_is_neither_listed_nor_counted(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000011", "An invented unread trial the registry stopped returning", names=True,
                   last_returned="2030-01-01"),
             trial("NCT99000012", "Another invented unread trial the registry stopped returning", last_returned="2030-01-01")],
            ["NCT99000001"]), reading_log=LOG)
        html = page(dist, "trials")
        self.assertNotIn("NCT99000011", html)
        self.assertNotIn("NCT99000012", html)
        self.assertIsNone(section(html, "not-yet-read"))
        self.assertNotIn("other open treatment trial", html)

    def test_a_read_trial_without_a_heading_is_not_treated_as_unread(self):
        other = dict(reading("NCT99000013"), accepts="limited to other tumor types")
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000013", "An invented trial of myoepithelial carcinoma read as limited to other tumors", names=True)],
            ["NCT99000001", other]), reading_log=LOG)
        html = page(dist, "trials")
        self.assertNotIn("NCT99000013", html)
        self.assertIsNone(section(html, "not-yet-read"))
        self.assertNotIn("other open treatment trial", html)
        self.assertNotIn("Since that reading", html)

    def test_one_other_unread_trial_is_counted_in_the_singular(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000001", "An invented trial that is still recruiting"),
             trial("NCT99000005", "An invented new trial of another tumor")],
            ["NCT99000001"]), reading_log=LOG)
        about = " ".join(section(page(dist, "trials"), "about").split())
        self.assertIn("One other open treatment trial in the registry search has not been read yet and is not listed", about)


class FrontPage(unittest.TestCase):

    def test_a_trial_no_longer_returned_does_not_read_as_open_on_the_front_page(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000020", "An invented trial the registry stopped returning", names=True, last_returned="2030-01-01"),
             trial("NCT99000021", "An invented trial that has completed", status="COMPLETED", names=True),
             trial("NCT99000022", "An invented trial that is recruiting", names=True)], []), reading_log=LOG)
        html = (dist / build.SLUG / "index.html").read_text(encoding="utf-8")
        rows = {nct: re.search(r"<tr><td class=\"num\"><a [^>]*>%s</a>.*?</tr>" % nct, html, re.S) for nct in
                ("NCT99000020", "NCT99000021", "NCT99000022")}
        self.assertTrue(all(rows.values()), rows)
        # The open trial comes first; the one not returned is ordered with the trials that are not open.
        self.assertLess(rows["NCT99000022"].start(), rows["NCT99000020"].start())
        self.assertLess(rows["NCT99000020"].start(), rows["NCT99000021"].start())
        self.assertIn('class="pill live"', rows["NCT99000022"].group(0))
        self.assertNotIn('class="pill', rows["NCT99000020"].group(0))
        self.assertIn("Recruiting when the registry last returned it, on 1 January 2030", rows["NCT99000020"].group(0))
        self.assertIn(">Completed<", rows["NCT99000021"].group(0))

    def front(self, trials):
        """The front page's trials section, as text with one space between words, for a catalog of these trials."""
        html = (build_site(trials_catalog(trials, []), reading_log=LOG) / build.SLUG / "index.html").read_text(encoding="utf-8")
        return " ".join(re.sub(r"<[^>]+>", "", section(html, "trials")).split())

    def test_the_paragraph_counts_only_records_the_registry_still_returns(self):
        none = self.front([trial("NCT99000022", "An invented trial that is recruiting", names=True),
                           trial("NCT99000021", "An invented trial that has completed", status="COMPLETED", names=True)])
        self.assertIn("ClinicalTrials.gov holds 2 records in which the word myoepithelial appears anywhere", none)
        self.assertNotIn("no longer returns", none)
        one = self.front([trial("NCT99000022", "An invented trial that is recruiting", names=True),
                          trial("NCT99000020", "An invented trial the registry stopped returning", names=True,
                                last_returned="2030-01-01")])
        self.assertIn("ClinicalTrials.gov holds 1 record in which the word myoepithelial appears anywhere", one)
        self.assertIn("The table also lists one record the registry no longer returns, with the date the registry last "
                      "returned it", one)
        several = self.front([trial("NCT99000022", "An invented trial that is recruiting", names=True)] +
                             [trial(n, "An invented trial the registry stopped returning", names=True, status=s,
                                    last_returned="2030-01-01") for n, s in (("NCT99000023", "COMPLETED"), ("NCT99000024", "UNKNOWN"))])
        self.assertIn("The table also lists two records the registry no longer returns, each with the date the registry "
                      "last returned it", several)

    def test_the_faq_counts_only_records_the_registry_still_returns(self):
        """The answer is on the page and, word for word, in the structured data that search engines read."""
        def faq(trials):
            return (build_site(trials_catalog(trials, []), reading_log=LOG) / build.SLUG / "index.html").read_text(encoding="utf-8")
        recruiting = trial("NCT99000022", "An invented trial that is recruiting", names=True)
        gone = trial("NCT99000020", "An invented trial the registry stopped returning", names=True, last_returned="2030-01-01")
        one = faq([recruiting, gone])
        self.assertEqual(one.count("ClinicalTrials.gov lists 1 record that mentions the disease"), 2)
        self.assertNotIn("ClinicalTrials.gov lists 2 records", one)
        two = faq([recruiting, trial("NCT99000021", "An invented trial that has completed", status="COMPLETED", names=True), gone])
        self.assertEqual(two.count("ClinicalTrials.gov lists 2 records that mention the disease"), 2)

    def test_the_note_under_the_table_gives_way_to_a_row_with_its_own_date(self):
        none = self.front([trial("NCT99000022", "An invented trial that is recruiting", names=True)])
        self.assertRegex(none, r"Status is as recorded on \d{1,2} [A-Z][a-z]+ \d{4}\. Check the registry")
        dated = self.front([trial("NCT99000022", "An invented trial that is recruiting", names=True),
                            trial("NCT99000020", "An invented trial the registry stopped returning", names=True,
                                  last_returned="2030-01-01")])
        self.assertRegex(dated, r"Status is as recorded on \d{1,2} [A-Z][a-z]+ \d{4}, unless a row gives its own date\. "
                                r"Check the registry")

    def test_search_does_not_show_a_trial_no_longer_returned_as_recruiting(self):
        dist = build_site(trials_catalog(
            [trial("NCT99000020", "An invented trial the registry stopped returning", names=True, last_returned="2030-01-01"),
             trial("NCT99000022", "An invented trial that is recruiting", names=True)], []), reading_log=LOG)
        entries = json.loads((dist / build.SLUG / "data" / "search.json").read_text(encoding="utf-8"))
        status = {e[3].rsplit("/", 1)[-1]: e[2] for e in entries if e[0] == "Trial"}
        self.assertEqual(status["NCT99000020"], "NCT99000020 · recruiting when the registry last returned it, on 1 January 2030")
        self.assertEqual(status["NCT99000022"], "NCT99000022 · recruiting")


class OpenRule(unittest.TestCase):

    def test_a_trial_the_registry_no_longer_returns_is_not_open_and_not_offered(self):
        returned = trial("NCT99000030", "Invented", status="RECRUITING")
        gone = trial("NCT99000031", "Invented", status="RECRUITING", last_returned="2030-01-01")
        self.assertTrue(R.is_open(returned))
        self.assertFalse(R.is_open(gone))
        self.assertFalse(R.is_open(trial("NCT99000032", "Invented", status="UNKNOWN")))
        self.assertEqual([t["nct_id"] for t in R.open_trials([returned, gone])], ["NCT99000030"])


class ReadingLog(unittest.TestCase):

    def stops(self, log):
        """The message reading.reading_log() stops with for a log file holding log (a value, or raw text)."""
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / R.READING_LOG).write_text(log if isinstance(log, str) else json.dumps(log), encoding="utf-8")
            with self.assertRaises(SystemExit) as caught:
                R.reading_log(Path(tmp))
        message = str(caught.exception)
        self.assertIn(R.READING_LOG, message)
        return message

    def test_a_bad_month_names_the_file_and_the_pass(self):
        message = self.stops([LOG[0], {"date": "2031-13-03", "read": {"trials": 1}}])
        self.assertIn("pass 2", message)
        self.assertIn("2031-13-03", message)

    def test_a_date_in_another_format_names_the_file_and_the_pass(self):
        message = self.stops([{"date": "02/03/2031", "read": {"trials": 1}}])
        self.assertIn("pass 1", message)
        self.assertIn("02/03/2031", message)

    def test_a_pass_with_no_date_names_the_file_and_the_pass(self):
        message = self.stops([LOG[0], {"read": {"trials": 1}}])
        self.assertIn("pass 2", message)
        self.assertIn("date", message)

    def test_a_count_that_is_not_a_whole_number_names_the_kind(self):
        message = self.stops([{"date": READ_ON, "read": {"trials": "89"}}])
        self.assertIn("trials", message)

    def test_an_object_where_the_list_should_be(self):
        self.assertIn("list", self.stops({"date": READ_ON, "read": {"trials": 1}}))

    def test_a_date_without_its_hyphens_names_the_pass(self):
        self.assertIn("20311103", self.stops([{"date": "20311103", "read": {"trials": 1}}]))

    def test_a_week_date_names_the_pass(self):
        self.assertIn("2031-W44-1", self.stops([{"date": "2031-W44-1", "read": {"trials": 1}}]))

    def test_a_count_of_true_names_the_kind(self):
        self.assertIn("trials", self.stops([{"date": READ_ON, "read": {"trials": True}}]))

    def test_a_negative_count_names_the_kind(self):
        self.assertIn("trials", self.stops([{"date": READ_ON, "read": {"trials": -1}}]))

    def test_read_as_a_list_names_the_pass(self):
        self.assertIn("pass 1", self.stops([{"date": READ_ON, "read": [1]}]))

    def test_text_that_is_not_json(self):
        self.stops("[{\"date\": ")

    def test_no_file_is_no_pass_for_a_caller_before_the_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(R.reading_log(Path(tmp)), [])
            self.assertEqual(R.last_reading_date(Path(tmp)), "")

    def test_a_build_with_no_log_file_says_the_file_is_not_there(self):
        saved = build.READ
        with self.assertRaises(SystemExit) as caught:
            build_site(reading_log=NO_READING_LOG)
        self.assertIn("reading_log.json is not there", str(caught.exception))
        self.assertEqual(build.READ, saved)


class ReadingDates(unittest.TestCase):

    def test_a_page_built_from_a_reading_with_no_pass_stops_the_build(self):
        saved = build.READ
        with self.assertRaises(SystemExit) as caught:
            build_site(reading_log=[])
        self.assertIn("no pass in", str(caught.exception))
        self.assertEqual(build.READ, saved)

    def test_stains_and_look_alikes_read_on_different_days_each_get_their_own_date(self):
        log = [{"date": READ_ON, "read": {"cases": 1, "trials": 1, "drugs": 1, "stains": 1}},
               {"date": "2032-05-06", "read": {"lookalikes": 1}}]
        html = " ".join(page(build_site(reading_log=log), "pathology").split())
        self.assertIn("the stains on %s and the look-alikes on 6 May 2032" % READ_ON_LONG, html)

    def test_each_read_page_states_its_reading_date(self):
        later = "2032-05-06"
        log = LOG + [{"date": later, "read": {"trials": 1}}]
        dist = build_site(reading_log=log)
        for path in ("cases", "treatments", "pathology"):
            # "Updated" is the newest entry on the changes page, a reading pass of any kind among them, so
            # only the page's own reading date is looked at here.
            html = re.sub(r"Updated \d{1,2} [A-Z][a-z]+ \d{4}", "", re.sub(r"\s+", " ", page(dist, path)))
            self.assertIn(READ_ON_LONG, html, path)
            self.assertNotIn("6 May 2032", html, path)
        # The trials were read again later: the trials page gives that pass, not the first.
        html = re.sub(r"\s+", " ", page(dist, "trials"))
        self.assertIn("6 May 2032", html)
        self.assertNotIn(READ_ON_LONG, html)


if __name__ == "__main__":
    unittest.main()
