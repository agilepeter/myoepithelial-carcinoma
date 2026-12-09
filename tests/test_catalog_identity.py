"""The catalog only grows. A harvest that finds a work under a new identifier keeps its record, a
work no index returns any more stays, and a value an index stops supplying is kept.

The fixture, tests/dry_run_fixture.json, comes from a full re-harvest on 2026-11-16 compared with
the first harvest of 2026-11-11: the works that came back under a new identifier, some of the works
that no index returned any more, some of the works new to the catalog, and the works whose abstract
vanished, with a few more cases from the records of 2026-11-11 (its "what" field lists them). The
identifiers and titles are the real ones. Every abstract and every reading in these tests is invented.
"""

import collections
import contextlib
import copy
import datetime
import gzip
import io
import itertools
import json
import os
import random
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, build, build_site

sys.path.insert(0, str(ROOT / "harvest"))

import build_catalog  # noqa: E402
import common  # noqa: E402
import ctgov  # noqa: E402
import derive  # noqa: E402
import europepmc  # noqa: E402
import extras  # noqa: E402
import identity  # noqa: E402
import merge_reading  # noqa: E402
import prep_reading  # noqa: E402

FIXTURE = json.loads((Path(__file__).resolve().parent / "dry_run_fixture.json").read_text(encoding="utf-8"))
BEFORE, AFTER = FIXTURE["previous_harvest"], FIXTURE["harvest"]
# The fields this kind of record gained after the catalog of 2026-11-11 was written.
NEW_FIELDS = ("former_ids", "last_returned", "kept")
# What a harvest gives for a work before finish() works out the rest.
HARVESTED = (identity.ID_FIELDS + build_catalog.TEXT_FIELDS + build_catalog.LIST_FIELDS
             + ("year", "is_oa", "in_epmc", "cited_by", "sources"))


def quiet():
    return contextlib.redirect_stdout(io.StringIO())


def finished(rec):
    """A fixture record as the catalog of 2026-11-11 holds it: finished, without the fields added since."""
    out = build_catalog.finish(copy.deepcopy(rec))
    for field in NEW_FIELDS:
        out.pop(field)
    out["same_title_ids"] = []
    return out


def as_harvested(rec):
    """A catalog record as a harvest that returns the same values would give it again."""
    return {k: copy.deepcopy(v) for k, v in rec.items() if k in HARVESTED}


def reconcile(previous, fresh, last_harvest=BEFORE):
    return identity.reconcile(previous, fresh, build_catalog.finish, last_harvest)


def read_jsonl(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_jsonl(path, rows):
    path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8")


def shares_id(a, b):
    return any(a.get(f) and str(a[f]).lower() == str(b.get(f) or "").lower() for f in identity.ID_FIELDS)


def ids_of(rec):
    """Every identifier a record holds, in the form of an id: "doi:10....", "openalex:W...", and so on."""
    return ["%s:%s" % (prefix, rec[field]) for field, prefix in identity.ID_ORDER if rec.get(field)]


def joined(source_records):
    """One work's records from several sources, joined as build_catalog.py joins them within a harvest."""
    base = {"sources": []}
    for source, rec in source_records:
        build_catalog.merge(base, copy.deepcopy(rec), source)
    return base


def next_harvest(folder):
    """(date of the last harvest logged in folder, a date a month later for the next one)."""
    last = max(e["date"] for e in read_jsonl(folder / "harvest_log.jsonl"))
    return last, (datetime.date.fromisoformat(last) + datetime.timedelta(days=30)).isoformat()


def harvest_into(folder, previous_works, fresh_works):
    """Build the catalog copy in folder from a harvest that returns every work as the catalog holds it,
    except that previous_works stand in the catalog for any record sharing an identifier with them, and
    the harvest returns fresh_works in their place. A later harvest of the real catalog may already hold
    these works, so they are taken out first. Returns the date of the new harvest."""
    works = previous_works + fresh_works
    others = [p for p in read_jsonl(folder / "papers.jsonl") if not any(shares_id(p, w) for w in works)]
    write_jsonl(folder / "papers.jsonl", others + [finished(w) for w in previous_works])
    last, today = next_harvest(folder)
    with quiet():
        build_catalog.write_catalog([as_harvested(p) for p in others] + list(fresh_works), folder, today, last)
    return today


def directory_kinds(page, title):
    """The filter kinds of a work's row in the directory of papers."""
    rows = re.findall(r'<div class="paper" data-sites="[^"]*" data-kind="([^"]*)" data-text="[^"]*">'
                      r'<div class="paper-title">(?:<a [^>]*>)?(.*?)(?:</a>)?</div>', page)
    return [kinds.split() for kinds, shown in rows if shown == build.esc(title).rstrip(".")]


def whole_fixture():
    """(previous catalog, fresh harvest) over every record in the fixture."""
    pmids = FIXTURE["same_title_two_pmids"]
    previous = ([finished(p["old"]) for p in FIXTURE["reidentified"]]
                + [finished(x["record"]) for x in FIXTURE["not_returned"]]
                + [finished(v["before"]) for v in FIXTURE["abstract_vanished"]]
                + [finished(pmids[0]["record"])])
    fresh = ([p["new"] for p in FIXTURE["reidentified"]] + [v["after"] for v in FIXTURE["abstract_vanished"]]
             + [x["record"] for x in FIXTURE["new"]] + [pmids[1]["record"]])
    return previous, fresh


def build_twice(write, folder, previous, fresh, name):
    """Build from one harvest, then again from the same downloads after derive.py has logged it.
    Returns the bytes of the catalog file and of the changes file after each build."""
    write_jsonl(folder / name, previous)
    out = []
    for last in (BEFORE, AFTER):
        with quiet():
            write(fresh, folder, AFTER, last)
        stem = name.split(".")[0]
        out.append(((folder / name).read_bytes(), (folder / (stem + "_changes.json")).read_bytes()))
    return out


class SameWork(unittest.TestCase):

    def test_a_shared_identifier_is_the_same_work(self):
        for pair in FIXTURE["reidentified"]:
            with self.subTest(old=pair["old_id"], new=pair["new_id"]):
                old = finished(pair["old"])
                self.assertEqual(old["id"], pair["old_id"])
                records, changes = reconcile([old], [pair["new"]])
                self.assertEqual([r["id"] for r in records], [pair["new_id"]])
                # The old id first. Any other former id is an identifier the old record held that the new one
                # gives a different value for.
                former = records[0]["former_ids"]
                self.assertEqual(former[:1], [pair["old_id"]])
                self.assertLessEqual(set(former), set(ids_of(old)))
                self.assertEqual(changes["reidentified"], [{"from": pair["old_id"], "to": pair["new_id"]}])
                self.assertEqual((changes["added"], changes["not_returned"]), ([], []))

    def test_two_different_pmids_are_two_works(self):
        # Two records of the catalog with the same title, year, journal and first author. Only the
        # PubMed IDs tell them apart, so the other identifiers are taken away.
        a, b = ({k: v for k, v in x["record"].items() if k != "s2_id"} for x in FIXTURE["same_title_two_pmids"])
        self.assertEqual((a["title"], a["year"], a["journal"], a["authors"]), (b["title"], b["year"], b["journal"], b["authors"]))
        self.assertFalse(identity.same_work(finished(a), b))
        records, changes = reconcile([finished(a)], [b])
        self.assertEqual(sorted(r["id"] for r in records), ["pmid:" + a["pmid"], "pmid:" + b["pmid"]])
        self.assertEqual((changes["added"], changes["not_returned"]), (["pmid:" + b["pmid"]], ["pmid:" + a["pmid"]]))

    def test_a_short_shared_title_is_not_a_match(self):
        for x in FIXTURE["not_returned"]:
            if x["record"]["title"] not in ("Editorial", "Soft Tissue"):
                continue
            with self.subTest(title=x["record"]["title"]):
                prev = finished(x["record"])
                # The same work as a harvest might give it, with no identifier the catalog knows.
                new = {k: v for k, v in x["record"].items() if k not in identity.ID_FIELDS}
                long = "A title long enough to be matched on its own"
                self.assertTrue(identity.same_work(dict(prev, title=long), dict(new, title=long)))
                self.assertFalse(identity.same_work(prev, new))
                records, _ = reconcile([prev], [new])
                self.assertEqual(len(records), 2)

    def test_an_identifier_an_index_stops_supplying_is_kept(self):
        x = next(x for x in FIXTURE["not_returned"] if x["id"].startswith("pmid:"))
        prev = finished(x["record"])
        records, changes = reconcile([prev], [{k: v for k, v in x["record"].items() if k != "pmid"}])
        self.assertEqual([r["id"] for r in records], [x["id"]])
        # The work also answers to the id the index returned it under this time.
        self.assertEqual((records[0]["pmid"], records[0]["former_ids"]), (prev["pmid"], ["doi:" + prev["doi"]]))
        self.assertEqual(changes["reidentified"], [])

    def test_a_title_match_needs_the_same_year(self):
        a, _ = (x["record"] for x in FIXTURE["same_title_two_pmids"])
        bare = {k: v for k, v in a.items() if k not in identity.ID_FIELDS}
        self.assertTrue(identity.same_work(finished(bare), dict(bare)))
        self.assertFalse(identity.same_work(finished(bare), dict(bare, year=bare["year"] + 1)))

    def test_a_title_match_needs_the_journal_or_the_first_author(self):
        a, _ = (x["record"] for x in FIXTURE["same_title_two_pmids"])
        bare = {k: v for k, v in a.items() if k not in identity.ID_FIELDS}
        other_author = ["An invented author"]
        cases = [("another journal and another first author", dict(bare, journal="An invented journal", authors=other_author), False),
                 ("the same first author in another journal", dict(bare, journal="An invented journal"), True),
                 ("the same journal and another first author", dict(bare, authors=other_author), True)]
        for name, new, same in cases:
            with self.subTest(case=name):
                self.assertEqual(identity.same_work(finished(bare), new), same)

    def test_building_again_from_one_harvest_gives_the_same_catalog(self):
        # Invented ids. The catalog knows a work by a DOI and an OpenAlex id. An index now returns it as two
        # records, and the second brings a PubMed ID the catalog has not seen with it.
        title = "An invented work with a title long enough to be matched on"
        known = {"doi": "10.5555/myo-test.10", "openalex_id": "W9910", "title": title, "year": 2020,
                 "abstract": "Invented.", "sources": ["openalex"]}
        fresh = [{"doi": "10.5555/myo-test.10", "epmc_id": "PPR9910", "title": title, "year": 2020,
                  "abstract": "Invented.", "sources": ["europepmc"]},
                 {"pmid": "99910", "openalex_id": "W9910", "title": title + " (English edition)", "year": 2020,
                  "abstract": "Invented.", "sources": ["openalex"]}]
        stale = dict(finished({"pmid": "99910", "title": title, "year": 2020, "sources": ["pubmed"]}), last_returned=BEFORE)
        for name, previous in (("the joined record brings a higher identifier", [finished(known)]),
                               ("a copy that is not returned holds that identifier", [finished(known), stale])):
            with self.subTest(case=name):
                first, changes = reconcile(previous, copy.deepcopy(fresh))
                again, changes_again = reconcile(first, copy.deepcopy(fresh), last_harvest=AFTER)
                dumps = lambda records: sorted(json.dumps(r, sort_keys=True) for r in records)  # noqa: E731
                self.assertEqual(dumps(again), dumps(first))
                changes["date"] = changes_again["date"] = AFTER
                self.assertEqual(identity.merge_changes(changes, changes_again), changes)
                self.assertFalse([j for j in changes["joined"] if j["into"] == j["id"]])
        with self.subTest(case="a record under a DOI two works hold"):
            # The two catalogued papers that share a DOI. The first now comes with another DOI, and a record
            # under the shared DOI alone comes too. It joins the first paper; a rebuild must send it there again,
            # though the second paper still holds the shared DOI in its field.
            a, b = (x["record"] for x in FIXTURE["same_doi_two_pmids"])
            alone = {"doi": a["doi"], "title": a["title"], "year": a["year"], "sources": ["openalex"]}
            shared_fresh = [dict(a, doi="10.5555/myo-test.1"), alone, b]
            first, _ = reconcile([finished(a), finished(b)], copy.deepcopy(shared_fresh))
            again, _ = reconcile(first, copy.deepcopy(shared_fresh), last_harvest=AFTER)
            self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in again),
                             sorted(json.dumps(r, sort_keys=True) for r in first))
        # The record whose own id ranks first (the PubMed one) gives its values; the other is the one joined.
        first, changes = reconcile([finished(known)], copy.deepcopy(fresh))
        self.assertEqual([r["title"] for r in first], [fresh[1]["title"]])
        self.assertEqual(changes["joined"], [{"into": "pmid:99910", "id": "doi:10.5555/myo-test.10"}])

    def test_two_pubmed_records_are_never_joined_into_one_work(self):
        # The catalog holds the first of two papers that share a DOI. The second comes in a later harvest,
        # beside the first: a PubMed record of its own is a work of its own, though it shares the DOI.
        a, b = (x["record"] for x in FIXTURE["same_doi_two_pmids"])
        records, changes = reconcile([finished(a)], [a, b])
        self.assertEqual(changes["added"], ["pmid:" + b["pmid"]])
        self.assertEqual(changes["joined"], [])
        self.assertFalse([r["id"] for r in records if "pmid:" + b["pmid"] in r["former_ids"]])

    def test_an_old_pubmed_id_still_listed_elsewhere_stays_with_its_work(self):
        # Invented ids. PubMed replaced the work's PMID; the catalog followed it. Another index still lists the
        # old PMID, without the DOI. The catalog has already said the two PMIDs are one work.
        def rec(**ids):
            return dict(ids, title="An invented work with a title long enough to be matched", year=2020,
                        abstract="Invented.", sources=["pubmed"])
        first, _ = reconcile([], [rec(pmid="99951", doi="10.5555/myo-test.51")], last_harvest="")
        second, changes = reconcile(first, [rec(pmid="99952", doi="10.5555/myo-test.51")])
        self.assertEqual(changes["reidentified"], [{"from": "pmid:99951", "to": "pmid:99952"}])
        harvest = [rec(pmid="99952", doi="10.5555/myo-test.51"), rec(pmid="99951")]
        third, changes = reconcile(second, copy.deepcopy(harvest), last_harvest=AFTER)
        self.assertEqual([(r["id"], r["former_ids"]) for r in third], [("pmid:99952", ["pmid:99951"])])
        self.assertEqual((changes["added"], changes["reidentified"]), ([], []))
        self.assertEqual(changes["joined"], [{"into": "pmid:99952", "id": "pmid:99951"}])
        again, _ = reconcile(third, copy.deepcopy(harvest), last_harvest=AFTER)
        self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in again), sorted(json.dumps(r, sort_keys=True) for r in third))

    def test_a_former_id_stays_with_its_work_when_a_new_record_holds_the_identifier(self):
        # Invented ids. OpenAlex's record of the work was joined to it, under its own OpenAlex id. Then the
        # OpenAlex id comes with a PubMed ID the catalog has never seen: a work of its own. The work was
        # found under that id, so what hangs on it (a reading, a citation, a first-seen date) stays with the
        # work, and the new record answers to its own id only.
        def rec(**ids):
            return dict(ids, title="An invented work with a title long enough to be matched", year=2020,
                        abstract="Invented.", sources=["pubmed"])
        work = dict(pmid="99962", doi="10.5555/myo-test.62")
        first, _ = reconcile([], [rec(**work, openalex_id="W99961")], last_harvest="")
        second, changes = reconcile(first, [rec(**work), rec(openalex_id="W99961")])
        self.assertEqual(changes["joined"], [{"into": "pmid:99962", "id": "openalex:W99961"}])
        harvest = [rec(**work), rec(pmid="99969", openalex_id="W99961")]
        third, changes = reconcile(second, copy.deepcopy(harvest), last_harvest=AFTER)
        self.assertEqual(changes["added"], ["pmid:99969"])
        found = identity.lookup(third)
        for x in [y for catalog in (first, second) for r in catalog for y in [r["id"]] + r["former_ids"]]:
            self.assertIn(x, found, x)
        self.assertEqual(found["openalex:W99961"]["id"], "pmid:99962")
        self.assertEqual(found["pmid:99969"]["former_ids"], [])
        again, _ = reconcile(third, copy.deepcopy(harvest), last_harvest=AFTER)
        self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in again),
                         sorted(json.dumps(r, sort_keys=True) for r in third))

    def test_an_identifier_another_record_of_the_harvest_brings_is_not_carried_over(self):
        # Invented ids. The work was known by its DOI. Now an index returns it by its S2 id alone, and PubMed
        # returns another paper that carries the same DOI. The DOI stays in the record that brought it; the work
        # does not carry it over, and still answers to its old id.
        def rec(**ids):
            return dict(ids, title="An invented work with a title long enough to be matched", year=2020,
                        abstract="Invented.", sources=["openalex"])
        first, _ = reconcile([], [rec(doi="10.5555/myo-test.77", s2_id="s2-99977"), rec(pmid="99978")], last_harvest="")
        harvest = [rec(s2_id="s2-99977"), rec(pmid="99978", doi="10.5555/myo-test.77")]
        second, changes = reconcile(first, copy.deepcopy(harvest), last_harvest=AFTER)
        found = identity.lookup(second)
        self.assertEqual(changes["reidentified"], [{"from": "doi:10.5555/myo-test.77", "to": "s2:s2-99977"}])
        self.assertEqual(found["s2:s2-99977"].get("doi"), None)
        self.assertEqual(found["pmid:99978"]["doi"], "10.5555/myo-test.77")
        self.assertEqual(found["doi:10.5555/myo-test.77"]["id"], "s2:s2-99977")
        again, _ = reconcile(second, copy.deepcopy(harvest), last_harvest=AFTER)
        self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in again),
                         sorted(json.dumps(r, sort_keys=True) for r in second))

    def test_an_identifier_a_kept_work_holds_is_not_carried_over(self):
        # Invented ids. Y is known by its OpenAlex id and stops being returned; it is kept. X, a work under a PMC
        # ID (or a DOI), comes to hold the same OpenAlex id in a field. Then PubMed brings X's PMC ID (or DOI) with
        # Z's PubMed ID, and X is returned by its S2 id alone. Carried over, the OpenAlex id would make X's id Y's
        # id, and the build would stop at this and every later harvest. Y holds it, so X does not carry it over.
        def rec(tag, **ids):
            return dict(ids, title="An invented work with a title long enough to be matched, %s" % tag, year=2020,
                        journal="Invented journal %s" % tag, authors=["Invented author %s" % tag],
                        abstract="Invented text %s." % tag, sources=["openalex"])
        for field, value, old_id in (("pmcid", "PMC99971", "pmcid:PMC99971"),
                                     ("doi", "10.5555/myo-test.71", "doi:10.5555/myo-test.71")):
            with self.subTest(moves=field):
                harvests = [[rec("Y", openalex_id="W99972"), rec("Z", pmid="99973")],
                            [rec("X", s2_id="s2-99974", **{field: value}), rec("Z", pmid="99973")],
                            [rec("X", openalex_id="W99972", **{field: value}), rec("Z", pmid="99973")],
                            [rec("Z", pmid="99973", **{field: value}), rec("X", s2_id="s2-99974")]]
                catalog, last, ever = [], "", set()
                for h, harvest in enumerate(harvests):
                    day = "2026-%02d-01" % (h + 2)
                    catalog, _ = reconcile(catalog, copy.deepcopy(harvest), last_harvest=last)
                    again, _ = reconcile(catalog, copy.deepcopy(harvest), last_harvest=day)
                    self.assertEqual([json.dumps(r, sort_keys=True) for r in again],
                                     [json.dumps(r, sort_keys=True) for r in catalog], "harvest %d" % h)
                    ever |= {x for r in catalog for x in [r["id"]] + r["former_ids"]}
                    last = day
                found = identity.lookup(catalog)
                self.assertEqual({r["id"]: r["former_ids"] for r in catalog},
                                 {"s2:s2-99974": [old_id], "pmid:99973": [], "openalex:W99972": []})
                self.assertEqual(found["s2:s2-99974"].get("openalex_id"), None)
                self.assertEqual(found["s2:s2-99974"].get(field), None)
                self.assertEqual(found["pmid:99973"][field], value)
                self.assertEqual(found["openalex:W99972"]["last_returned"], "2026-02-01")
                self.assertEqual(found[old_id]["id"], "s2:s2-99974")
                self.assertFalse(sorted(ever - set(found)))

    def test_two_fresh_records_with_one_own_id_are_not_a_join(self):
        # Invented ids. Two indexes return one PubMed ID with different other identifiers. They make one work,
        # and nothing is reported as joined into itself.
        def rec(**ids):
            return dict(ids, title="An invented work with a title long enough to be matched", year=2020,
                        abstract="Invented.", sources=["pubmed"])
        first, _ = reconcile([], [rec(pmid="99975")], last_harvest="")
        second, changes = reconcile(first, [rec(pmid="99975", doi="10.5555/myo-test.75"),
                                            rec(pmid="99975", openalex_id="W99975")])
        self.assertEqual([r["id"] for r in second], ["pmid:99975"])
        self.assertEqual(changes["joined"], [])

    def test_a_rebuild_finds_each_record_where_the_first_build_put_it(self):
        # Invented ids. A fresh record continues the work that answers to its own id; another record that
        # holds the same identifier in a field does not take that id from the work, or a second build from
        # the same records would follow the id there.
        def rec(tag, **ids):
            return dict(ids, title="An invented work with a title long enough to be matched, %s" % tag, year=2020,
                        journal="An invented journal", authors=["Invented author %s" % tag],
                        abstract="Invented text %s." % tag, sources=["semanticscholar"])
        cases = {
            # Two records come to hold one S2 id across harvests; no two records of one harvest share one.
            "an S2 id another work came to hold": [
                [rec("A", s2_id="s2-99981"), rec("B", pmid="99982")],
                [rec("A", pmid="99983", s2_id="s2-99981"), rec("B", pmid="99982")],
                [rec("B", pmid="99982", s2_id="s2-99981")],
                [rec("A", pmid="99983", s2_id="s2-99984"), rec("A", s2_id="s2-99981")]],
            # Two records of one harvest carry the OpenAlex id the work once held.
            "an OpenAlex id two fresh records carry": [
                [rec("A", pmid="99985", openalex_id="W99985")],
                [rec("A", pmid="99985", openalex_id="W99986")],
                [rec("A", pmid="99985", openalex_id="W99986"), rec("C", openalex_id="W99985"),
                 rec("D", pmid="99987", openalex_id="W99985")]],
        }
        for name, harvests in cases.items():
            with self.subTest(case=name):
                catalog, last = [], ""
                for h, harvest in enumerate(harvests):
                    day = "2026-%02d-01" % (h + 2)
                    catalog, changes = reconcile(catalog, copy.deepcopy(harvest), last_harvest=last)
                    again, changes_again = reconcile(catalog, copy.deepcopy(harvest), last_harvest=day)
                    self.assertEqual([json.dumps(r, sort_keys=True) for r in again],
                                     [json.dumps(r, sort_keys=True) for r in catalog], "harvest %d" % h)
                    changes["date"] = changes_again["date"] = day
                    self.assertEqual(identity.merge_changes(changes, changes_again), changes, "harvest %d" % h)
                    found = identity.lookup(catalog)
                    for j in changes["joined"]:
                        self.assertEqual(found[j["id"]]["id"], j["into"], "harvest %d: %s" % (h, j))
                    last = day

    def test_records_of_a_lesser_kind_give_their_values_in_the_same_order_in_a_rebuild(self):
        # Invented ids. The work is known by a DOI, and before that by another. A harvest brings a PubMed record
        # of it with no abstract, and a record under each DOI. The PubMed ID becomes the work's id; which DOI
        # record fills the abstract must not depend on which DOI the work was known by, or the rebuild, which
        # finds the work under its PubMed ID, would choose the other.
        def rec(abstract, **ids):
            return dict(ids, title="An invented work with a title long enough to be matched", year=2020,
                        journal="An invented journal", authors=["Invented author"], abstract=abstract, sources=["openalex"])
        harvests = [[rec("", doi="10.5555/myo-test.a", openalex_id="W99995")],
                    [rec("", doi="10.5555/myo-test.b", openalex_id="W99995")],
                    [rec("", pmid="99996", openalex_id="W99995"), rec("Invented text from b.", doi="10.5555/myo-test.b"),
                     rec("Invented text from a.", doi="10.5555/myo-test.a")]]
        catalog, last = [], ""
        for h, harvest in enumerate(harvests):
            day = "2026-%02d-01" % (h + 2)
            catalog, _ = reconcile(catalog, copy.deepcopy(harvest), last_harvest=last)
            again, _ = reconcile(catalog, copy.deepcopy(harvest), last_harvest=day)
            self.assertEqual([json.dumps(r, sort_keys=True) for r in again],
                             [json.dumps(r, sort_keys=True) for r in catalog], "harvest %d" % h)
            last = day
        self.assertEqual([r["id"] for r in catalog], ["pmid:99996"])

    def test_the_best_identifier_counts_before_how_many_are_shared(self):
        # Invented ids. One previous record shares the fresh record's DOI, another its OpenAlex and Semantic
        # Scholar ids. The DOI comes first in ID_ORDER, so the fresh record continues the first.
        def rec(**ids):
            return dict(ids, title="An invented work with a title long enough to be matched", year=2020, sources=["x"])
        by_doi, by_two = finished(rec(doi="10.5555/myo-test.7")), finished(rec(openalex_id="W99907", s2_id="s2-99907"))
        records, changes = reconcile([by_doi, by_two], [rec(pmid="99907", doi="10.5555/myo-test.7", openalex_id="W99907",
                                                            s2_id="s2-99907")])
        self.assertEqual(changes["reidentified"], [{"from": "doi:10.5555/myo-test.7", "to": "pmid:99907"}])
        self.assertEqual(changes["not_returned"], [by_two["id"]])

    def test_a_record_joined_to_a_work_gives_it_what_the_base_lacks(self):
        # Invented ids. One work returned as two records; only the second says it is open access.
        prev = finished({"pmid": "99903", "doi": "10.5555/myo-test.3", "title": "An invented work with a long title",
                         "sources": ["pubmed"]})
        records, changes = reconcile([prev], [{"pmid": "99903", "title": prev["title"], "sources": ["pubmed"]},
                                              {"doi": "10.5555/myo-test.3", "title": prev["title"], "is_oa": True,
                                               "oa_url": "https://example.org/myo-test.3", "sources": ["openalex"]}])
        self.assertEqual([(r["id"], r["is_oa"], r["oa_url"]) for r in records],
                         [("pmid:99903", True, "https://example.org/myo-test.3")])
        self.assertEqual(records[0]["sources"], ["pubmed", "openalex"])

    def test_title_matches_are_one_to_one(self):
        # Invented ids. Two fresh records with different DOIs and nothing the catalog knows share one title, year
        # and journal with a previous record. At most one of them continues it by title; they stay two works.
        known = {"s2_id": "s2-99909", "title": "An invented work with a title long enough to be matched", "year": 2020,
                 "journal": "An invented journal", "sources": ["semanticscholar"]}
        fresh = [dict({k: v for k, v in known.items() if k != "s2_id"}, doi=doi, sources=["openalex"])
                 for doi in ("10.5555/myo-test.91", "10.5555/myo-test.92")]
        records, changes = reconcile([finished(known)], fresh)
        self.assertEqual(len(records), 2)
        self.assertEqual(changes["joined"], [])
        self.assertEqual(len(changes["added"]), 1)

    def test_a_harvest_never_gives_one_id_to_two_records(self):
        # Invented ids. One work the catalog first held as two records, one by its PMC ID and one by its OpenAlex id.
        def rec(n, **ids):
            return dict(ids, title="An invented title long enough to be matched on, number %d" % n, year=2020,
                        abstract="Invented.", sources=["openalex"])
        first, _ = reconcile([], [rec(0, pmcid="PMC99100"), rec(0, openalex_id="W99100"),
                                  rec(1, pmid="99101", openalex_id="W99101")], last_harvest="")
        second, _ = reconcile(first, [rec(0, pmcid="PMC99100", openalex_id="W99100"),
                                      rec(1, pmid="99101", openalex_id="W99101")])
        harvest = [rec(0, openalex_id="W99100"), rec(1, pmid="99101", pmcid="PMC99100", openalex_id="W99101")]
        third, _ = reconcile(second, copy.deepcopy(harvest), last_harvest=AFTER)
        answers = collections.Counter(x for r in third for x in [r["id"]] + r["former_ids"])
        for rec_ in second:
            for x in [rec_["id"]] + rec_["former_ids"]:
                self.assertEqual(answers[x], 1, x)
        again, _ = reconcile(third, copy.deepcopy(harvest), last_harvest=AFTER)
        self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in again), sorted(json.dumps(r, sort_keys=True) for r in third))

    def test_two_previous_records_matching_one_fresh_record_both_stay(self):
        # The identifiers of one work (a book chapter Europe PMC and OpenAlex both list), split over two
        # previous records that each hold one of them, and joined again in one fresh record.
        pair = next(p for p in FIXTURE["reidentified"] if p["old_id"].startswith("pmcid:"))
        old, new = pair["old"], pair["new"]
        bare = {k: v for k, v in new.items() if k not in identity.ID_FIELDS}
        cases = {
            "pmcid and doi": ({"pmcid": old["pmcid"]}, {"doi": new["doi"]}),
            "epmc and openalex": ({"epmc_id": old["epmc_id"]}, {"openalex_id": new["openalex_id"]}),
        }
        for name, (a_ids, b_ids) in cases.items():
            with self.subTest(case=name):
                a, b = finished(dict(bare, **a_ids)), finished(dict(bare, **b_ids))
                fresh = dict(bare, **a_ids, **b_ids)
                fresh_id = finished(fresh)["id"]
                records, changes = reconcile([a, b], [fresh])
                self.assertEqual(sorted(r["id"] for r in records), sorted([a["id"], b["id"]]))
                # The fresh record is the previous record that already has its id; the other stays as it was.
                other = a if b["id"] == fresh_id else b
                self.assertEqual((changes["reidentified"], changes["not_returned"]), ([], [other["id"]]))
        with self.subTest(case="pmcid and doi, under a PubMed ID neither had (invented)"):
            # No previous record answers to the fresh record's own id, so the identifier that comes first in
            # ID_ORDER decides: the DOI before the PMC ID.
            a, b = finished(dict(bare, pmcid=old["pmcid"])), finished(dict(bare, doi=new["doi"]))
            records, changes = reconcile([a, b], [dict(bare, pmid="99941", pmcid=old["pmcid"], doi=new["doi"])])
            self.assertEqual(changes["reidentified"], [{"from": b["id"], "to": "pmid:99941"}])
            self.assertEqual(changes["not_returned"], [a["id"]])

    def test_a_record_split_in_two_is_one_work(self):
        records_of = FIXTURE["source_records"]["split"]
        previous = finished(joined(records_of))
        (_, pubmed), (_, europepmc), (_, english), (_, spanish) = records_of
        # Europe PMC, the one index that gives this PMID and this DOI together, does not answer. PubMed and
        # OpenAlex's record of the English edition join on the PMID. OpenAlex's record of the Spanish
        # edition comes back on its own, under the DOI the catalog holds for the work.
        fresh = [joined([("pubmed", pubmed), ("openalex", english)]), joined([("openalex", spanish)])]
        self.assertEqual(fresh[1]["doi"], previous["doi"])
        records, changes = reconcile([previous], fresh)
        self.assertEqual([r["id"] for r in records], [previous["id"]])
        self.assertEqual(changes["added"], [])
        self.assertEqual(changes["joined"], [{"into": previous["id"], "id": "doi:" + spanish["doi"]}])
        rec = records[0]
        self.assertEqual(rec["sources"], ["pubmed", "openalex"])
        self.assertEqual(rec["openalex_id"], english["openalex_id"])
        self.assertEqual(rec["cited_by"], max(english["cited_by"], spanish["cited_by"]))

    def test_a_joined_work_stays_one_record_over_two_harvests(self):
        records_of = FIXTURE["source_records"]["split"]
        (_, pubmed), _, (_, english), (_, spanish) = records_of
        # The same two harvests in a row, Europe PMC silent in both: the second sees the catalog the first wrote.
        fresh = [joined([("pubmed", pubmed), ("openalex", english)]), joined([("openalex", spanish)])]
        third = (datetime.date.fromisoformat(AFTER) + datetime.timedelta(days=30)).isoformat()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_jsonl(folder / "papers.jsonl", [finished(joined(records_of))])
            outputs = []
            for day, last in ((AFTER, BEFORE), (third, AFTER)):
                with quiet():
                    build_catalog.write_catalog(copy.deepcopy(fresh), folder, day, last)
                outputs.append((read_jsonl(folder / "papers.jsonl"),
                                json.loads((folder / "papers_changes.json").read_text(encoding="utf-8"))))
        (first, _), (second, changes) = outputs
        spanish_id = "doi:" + spanish["doi"]
        self.assertEqual(len(first), 1)
        self.assertIn(spanish_id, first[0]["former_ids"])
        # An identifier only the joined record brought is kept too.
        self.assertIn("openalex:" + spanish["openalex_id"], first[0]["former_ids"])
        self.assertEqual([r["id"] for r in second], ["pmid:" + pubmed["pmid"]])
        self.assertEqual(changes["added"], [])
        self.assertEqual(identity.lookup(second)[spanish_id]["id"], "pmid:" + pubmed["pmid"])

    def test_a_former_id_still_finds_the_work_when_the_own_id_is_new(self):
        records_of = FIXTURE["source_records"]["split"]
        (_, pubmed), _, (_, english), (_, spanish) = records_of
        first, _ = reconcile([finished(joined(records_of))],
                             [joined([("pubmed", pubmed), ("openalex", english)]), joined([("openalex", spanish)])])
        # OpenAlex's record of the Spanish edition comes back under a DOI never seen before (invented), with
        # the OpenAlex id the work now answers to as a former id.
        again = dict(spanish, doi="10.5555/myo-test.3")
        records, changes = reconcile(first, [joined([("pubmed", pubmed), ("openalex", english)]), joined([("openalex", again)])],
                                     last_harvest=AFTER)
        self.assertEqual((changes["added"], [r["id"] for r in records]), ([], ["pmid:" + pubmed["pmid"]]))

    def test_an_identifier_held_counts_before_a_former_id(self):
        # Invented ids. One work answers to a PMC ID as a former id; another holds a Europe PMC id in its field.
        # A record under a DOI never seen before carries both: it goes to the work that holds the identifier.
        def rec(n, **ids):
            return dict(ids, title="An invented title long enough to be matched on, number %d" % n, year=2020,
                        sources=["openalex"])
        x = dict(finished(rec(1, pmid="99931")), former_ids=["pmcid:PMC99931"])
        y = finished(rec(2, epmc_id="PPR99932"))
        records, changes = reconcile([x, y], [rec(3, doi="10.5555/myo-test.4", pmcid="PMC99931", epmc_id="PPR99932")])
        self.assertEqual(changes["added"], [])
        self.assertEqual([r["id"] for r in records if r["last_returned"] is None], ["doi:10.5555/myo-test.4"])
        self.assertEqual(changes["reidentified"], [{"from": y["id"], "to": "doi:10.5555/myo-test.4"}])

    def test_a_displaced_identifier_is_kept_as_a_former_id(self):
        records_of = FIXTURE["source_records"]["split"]
        (_, pubmed), _, (_, english), _ = records_of
        previous = finished(joined(records_of))
        # The same PubMed ID; the DOI that comes with it now is the English edition's.
        records, _ = reconcile([previous], [joined([("pubmed", pubmed), ("openalex", english)])])
        rec = records[0]
        self.assertEqual((rec["id"], rec["doi"]), (previous["id"], english["doi"]))
        self.assertIn("doi:" + previous["doi"], rec["former_ids"])

    def test_two_records_never_answer_to_one_id(self):
        a, b = (x["record"] for x in FIXTURE["same_doi_two_pmids"])
        doi_id = "doi:" + a["doi"]
        # The DOIs below are made up; 10.5555 is the prefix Crossref keeps for tests.
        with self.subTest(case="two records lose the DOI they shared"):
            fresh = [dict(a, doi="10.5555/myo-test.1"), dict(b, doi="10.5555/myo-test.2")]
            records, _ = reconcile([finished(a), finished(b)], fresh)
            holders = [r["id"] for r in records if doi_id in r["former_ids"]]
            # It stays with one of them, the one whose id sorts first.
            self.assertEqual(holders, [min(r["id"] for r in records)])
            self.assertEqual(identity.lookup(records)[doi_id]["id"], holders[0])
        with self.subTest(case="a record goes to the work that answers to its own id"):
            first, _ = reconcile([finished(a), finished(b)], [dict(a, doi="10.5555/myo-test.1"), dict(b, doi="10.5555/myo-test.2")])
            # A record under the DOI both papers had, with the second paper's Semantic Scholar id. The DOI's id
            # answers to the first paper, so the record is the first paper's. The second paper keeps its own
            # Semantic Scholar id in its field, and the first paper does not take it as an id.
            alone = {"doi": a["doi"], "s2_id": b["s2_id"], "title": b["title"], "sources": ["semanticscholar"]}
            fresh = [dict(a, doi="10.5555/myo-test.1"), dict(b, doi="10.5555/myo-test.2"), alone]
            records, changes = reconcile(first, copy.deepcopy(fresh), last_harvest=AFTER)
            self.assertEqual(changes["joined"], [{"into": "pmid:" + a["pmid"], "id": doi_id}])
            self.assertFalse([r["id"] for r in records if "s2:" + b["s2_id"] in r["former_ids"]])
            again, _ = reconcile(records, copy.deepcopy(fresh), last_harvest=AFTER)
            self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in again), sorted(json.dumps(r, sort_keys=True) for r in records))
        with self.subTest(case="a catalog where one id is a record's id and another's former id"):
            # Such a catalog cannot come out of reconcile(); it could come from an older version or a hand
            # edit. The id stays with the record that has it as its id, and the build completes.
            x = dict(finished(a), former_ids=["doi:10.5555/myo-test.5"])
            y = finished({"doi": "10.5555/myo-test.5", "title": "An invented work with a long enough title",
                          "sources": ["openalex"]})
            records, changes = reconcile([x, y], [a, {k: v for k, v in y.items() if k in HARVESTED}])
            self.assertEqual({r["id"]: r["former_ids"] for r in records}, {x["id"]: [], y["id"]: []})
            self.assertEqual((changes["not_returned"], changes["joined"]), ([], []))
        with self.subTest(case="another record has the DOI's id"):
            by_doi = {k: v for k, v in b.items() if k not in identity.ID_FIELDS or k == "doi"}
            fresh = [dict(a, doi="10.5555/myo-test.1"), by_doi]
            records, _ = reconcile([finished(a), finished(by_doi)], fresh)
            self.assertIn(doi_id, [r["id"] for r in records])
            self.assertFalse([r["id"] for r in records if doi_id in r["former_ids"]])

    def test_a_title_alone_never_joins_a_fresh_record_to_a_matched_work(self):
        records_of = FIXTURE["source_records"]["split"]
        previous = finished(joined(records_of))
        # The same title and year, with no identifier: a match by title is never taken for the same work
        # when the work has already been found by its identifiers.
        alone = {k: v for k, v in joined(records_of[:1]).items() if k not in identity.ID_FIELDS}
        records, changes = reconcile([previous], [joined(records_of), alone])
        self.assertEqual(len(records), 2)
        self.assertEqual(len(changes["added"]), 1)


class AnIndexListsARecordOnce(unittest.TestCase):
    """An index that lists one of its records twice in a harvest gives one record of it: two records with one
    own id would make two works answer to that id, and the build stops rather than allow it."""

    def harvest(self, source, parse, entries):
        # The pages as the index gives them, in a temporary folder; then the records joined as build_catalog
        # joins them, and a first build from them.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for n, entry in enumerate(entries, 1):
                with gzip.open(folder / ("page_%03d.json.gz" % n), "wt", encoding="utf-8") as fh:
                    json.dump(entry, fh)
            records = list(parse(folder))
        by_key, merged = {}, []
        for rec in records:
            build_catalog.add_source_record(by_key, merged, rec, source)
        return records, reconcile([], merged, last_harvest="")[0]

    def test_europe_pmc_listing_a_record_twice_gives_it_once(self):
        # Invented ids: one preprint, listed on two pages, the second time under a revised title.
        def page(title):
            return {"resultList": {"result": [{"source": "PPR", "id": "PPR99961", "title": title, "pubYear": "2020"}]}}
        def parse(folder):
            with mock.patch.object(europepmc, "OUT", folder):
                yield from europepmc.parse()
        records, catalog = self.harvest("europepmc", parse, [page("An invented preprint"), page("An invented preprint, revised")])
        self.assertEqual([r["epmc_id"] for r in records], ["PPR:PPR99961"])
        self.assertEqual([r["id"] for r in catalog], ["epmc:PPR:PPR99961"])

    def test_semantic_scholar_listing_a_record_twice_gives_it_once(self):
        # Invented ids: one paper, listed on two pages, the second time under a revised title.
        def page(title):
            return {"data": [{"paperId": "s2-99962", "title": title, "year": 2020, "externalIds": {}}]}
        def parse(folder):
            (folder / "semanticscholar").mkdir()
            for path in folder.glob("page_*.json.gz"):
                path.rename(folder / "semanticscholar" / path.name)
            with mock.patch.object(extras, "RAW", folder):
                yield from extras.s2_parse()
        records, catalog = self.harvest("semanticscholar", parse, [page("An invented paper"), page("An invented paper, revised")])
        self.assertEqual([r["s2_id"] for r in records], ["s2-99962"])
        self.assertEqual([r["id"] for r in catalog], ["s2:s2-99962"])


class Interrupted(Exception):
    """Stands for a build killed between two writes."""


def two_carry_rec(tag, **ids):
    return dict(ids, title="An invented work with a title long enough to be matched, %s" % tag, year=2020,
                journal="Invented journal %s" % tag, authors=["Invented author %s" % tag],
                abstract="Invented text %s." % tag, sources=["openalex"])


def two_carry_catalog(folder):
    """The catalog of the recorded stop, built in folder from its first two harvests (invented ids). Q is known
    by its PMC ID. While Q is not returned, OpenAlex lists P with Q's PMC ID. Returns the date of the last one."""
    rec = two_carry_rec
    with quiet():
        build_catalog.write_catalog([rec("Q", pmcid="PMC99981", s2_id="s2-99981"),
                                     rec("P", doi="10.5555/myo-test.81", openalex_id="W99981"), rec("R", pmid="99989")],
                                    folder, "2026-02-01", "")
        build_catalog.write_catalog([rec("P", doi="10.5555/myo-test.81", pmcid="PMC99981", openalex_id="W99981"),
                                     rec("R", pmid="99989")], folder, "2026-03-01", "2026-02-01")
    return "2026-03-01"


def two_carry_harvest():
    """The harvest that stops the build: Q comes back by its S2 id alone, P by its OpenAlex id alone, and P's DOI
    goes to a PubMed record R. Both carry the PMC ID over and both take the id it makes (a recorded limit)."""
    rec = two_carry_rec
    return [rec("P", openalex_id="W99981"), rec("Q", s2_id="s2-99981"), rec("R", pmid="99989", doi="10.5555/myo-test.81")]


class TheCatalogOnDisk(unittest.TestCase):
    """What a build leaves on disk when it stops, fails or is interrupted."""

    def test_a_build_that_stops_names_the_id_and_the_records_and_writes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            last_harvest = two_carry_catalog(folder)
            names = ("papers.jsonl", "papers_changes.json", "stats.json")
            before = {name: (folder / name).read_bytes() for name in names}
            with quiet(), self.assertRaises(identity.CatalogConflict) as caught:
                build_catalog.write_catalog(two_carry_harvest(), folder, "2026-04-01", last_harvest)
            self.assertEqual({name: (folder / name).read_bytes() for name in names}, before)
        message = str(caught.exception)
        self.assertIn("pmcid:PMC99981", message)
        for tag in "PQ":
            self.assertIn("An invented work with a title long enough to be matched, %s" % tag, message)
        self.assertIn("s2_id s2-99981", message)
        self.assertIn("openalex_id W99981", message)
        self.assertIn("is as it was", message)
        self.assertIn("carry-over in identity.reconcile()", message)
        self.assertNotIn(" or ", message.splitlines()[0])

    def test_an_interrupted_build_run_again_leaves_what_a_whole_build_leaves(self):
        previous, fresh = whole_fixture()
        kept, returned = FIXTURE["trials"]["previous"]
        cases = {"works": (build_catalog, build_catalog.write_catalog, "papers", previous, fresh),
                 "trials": (ctgov, ctgov.write_trials, "trials", [kept, returned], [returned, FIXTURE["trials"]["new"]])}
        for name, (module, write, stem, before, harvest) in cases.items():
            with self.subTest(catalog=name):
                files = {}
                for interrupt in (False, True):
                    with tempfile.TemporaryDirectory() as tmp:
                        folder = Path(tmp)
                        write_jsonl(folder / (stem + ".jsonl"), before)
                        if interrupt:
                            self.interrupt_second_write(module, stem, lambda: write(copy.deepcopy(harvest), folder, AFTER, BEFORE))
                        with quiet():
                            write(copy.deepcopy(harvest), folder, AFTER, BEFORE)
                        files[interrupt] = {p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.name != "stats.json"}
                self.assertEqual(files[True], files[False])

    def interrupt_second_write(self, module, stem, build):
        # Let the first of the catalog and its changes file be written, then stop the build at the second.
        written = []
        real = {name: getattr(module, name) for name in ("write_json", "write_jsonl")}

        def writer(name):
            def write(path, obj):
                if path.name in (stem + ".jsonl", stem + "_changes.json"):
                    if written:
                        raise Interrupted(path.name)
                    written.append(path.name)
                return real[name](path, obj)
            return write
        with mock.patch.object(module, "write_json", writer("write_json")), \
                mock.patch.object(module, "write_jsonl", writer("write_jsonl")), quiet(), self.assertRaises(Interrupted):
            build()

    def test_a_write_that_fails_halfway_leaves_the_file_as_it_was(self):
        def rows():
            yield {"id": "pmid:99991"}
            raise Interrupted("halfway")
        cases = {"write_jsonl": (common.write_jsonl, rows()), "write_json": (common.write_json, {"a": 1, "b": object()})}
        for name, (write, obj) in cases.items():
            with self.subTest(writer=name), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "catalog.json"
                path.write_text("the file as it was\n", encoding="utf-8")
                with self.assertRaises((Interrupted, TypeError)):
                    write(path, obj)
                self.assertEqual(path.read_text(encoding="utf-8"), "the file as it was\n")
                self.assertEqual(sorted(p.name for p in Path(tmp).iterdir()), ["catalog.json"])

    def test_the_script_that_stops_prints_the_message_and_no_traceback(self):
        # What a person sees when build_catalog.py stops: the message on standard error, a non-zero exit status,
        # and no traceback. The script's stop is common.main(), run here in a process of its own.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            last_harvest = two_carry_catalog(folder)
            (folder / "harvest.json").write_text(json.dumps(two_carry_harvest()), encoding="utf-8")
            code = ("import json, sys; sys.path.insert(0, %r); import build_catalog, common, identity; "
                    "common.main('build_catalog.py', lambda: build_catalog.write_catalog(json.load(open(%r)), "
                    "build_catalog.Path(%r), '2026-04-01', %r), (identity.CatalogConflict,))"
                    % (str(ROOT / "harvest"), str(folder / "harvest.json"), str(folder), last_harvest))
            run = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(run.returncode, 1)
        self.assertTrue(run.stderr.startswith("build_catalog.py stopped.\n\nThe catalog cannot be built"), run.stderr[:300])
        self.assertIn("pmcid:PMC99981", run.stderr)
        self.assertNotIn("Traceback", run.stderr)

    def test_a_first_harvest_built_twice_with_no_harvest_logged_builds_the_same(self):
        # The second build of a first harvest, before derive.py has logged it, is the rerun that heals an
        # interrupted first build. It dates nothing, so the missing date does not stop it.
        _, fresh = whole_fixture()
        cases = {"works": (build_catalog.write_catalog, fresh),
                 "trials": (ctgov.write_trials, FIXTURE["trials"]["previous"] + [FIXTURE["trials"]["new"]])}
        for name, (write, harvest) in cases.items():
            with self.subTest(catalog=name):
                files = []
                for builds in (1, 2):
                    with tempfile.TemporaryDirectory() as tmp:
                        folder = Path(tmp)
                        for _ in range(builds):
                            with quiet():
                                write(copy.deepcopy(harvest), folder, AFTER, "")
                        files.append({p.name: p.read_bytes() for p in sorted(folder.iterdir()) if p.name != "stats.json"})
                self.assertEqual(files[1], files[0])

    def test_a_build_that_would_date_what_it_no_longer_finds_with_no_harvest_logged_stops(self):
        # Without the date of the harvest the catalog on disk came from, a work or a trial not returned would be
        # given an empty last_returned, which reads as returned. The build stops before writing anything.
        previous, fresh = whole_fixture()
        kept, returned = FIXTURE["trials"]["previous"]
        cases = {"works": (build_catalog.write_catalog, "papers", previous, fresh),
                 "trials": (ctgov.write_trials, "trials", [kept, returned], [returned])}
        for name, (write, stem, before, harvest) in cases.items():
            with self.subTest(catalog=name), tempfile.TemporaryDirectory() as tmp:
                folder = Path(tmp)
                write_jsonl(folder / (stem + ".jsonl"), before)
                written = (folder / (stem + ".jsonl")).read_bytes()
                with quiet(), self.assertRaises(common.NoHarvestDate) as caught:
                    write(copy.deepcopy(harvest), folder, AFTER, "")
                message = str(caught.exception)
                self.assertIn("no earlier harvest is on record", message)
                self.assertIn("Nothing was written", message)
                self.assertIn("harvest_log.jsonl", message)
                self.assertNotIn("pass the date", message)
                # The one way out that deletes says which two files, and what it costs.
                self.assertIn(stem + "_changes.json", message)
                self.assertIn("are dropped from it for good", message)
                self.assertNotIn("derive.py", message)
                self.assertEqual(sorted(p.name for p in folder.iterdir()), [stem + ".jsonl"])
                self.assertEqual((folder / (stem + ".jsonl")).read_bytes(), written)

    def test_two_writers_of_one_file_at_once_leave_one_whole_file(self):
        # Two builds at once: writer A, in a process of its own, writes half its file and waits; writer B writes
        # the same file whole; then A finishes. The file is one writer's, whole, and nothing else is left.
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            path, half, go = folder / "papers.jsonl", folder / "half.flag", folder / "go.flag"
            path.write_text("the file as it was\n", encoding="utf-8")
            code = ("import sys, time; from pathlib import Path; sys.path.insert(0, %r); import common\n"
                    "def write(fh):\n"
                    "    fh.write('A' * 50 + '\\n'); fh.flush(); Path(%r).touch()\n"
                    "    while not Path(%r).exists(): time.sleep(0.01)\n"
                    "    fh.write('A-tail\\n')\n"
                    "common._write_whole(Path(%r), write)\n" % (str(ROOT / "harvest"), str(half), str(go), str(path)))
            writer_a = subprocess.Popen([sys.executable, "-c", code], stderr=subprocess.PIPE, text=True)
            for _ in range(2000):
                if half.exists() or writer_a.poll() is not None:
                    break
                time.sleep(0.01)
            common._write_whole(path, lambda fh: fh.write("B whole\n"))
            go.touch()
            _, err = writer_a.communicate(timeout=60)
            self.assertEqual(writer_a.returncode, 0, err)
            self.assertEqual(path.read_text(encoding="utf-8"), "A" * 50 + "\nA-tail\n")
            self.assertEqual(sorted(p.name for p in folder.iterdir()), ["go.flag", "half.flag", "papers.jsonl"])


class NothingIsLost(unittest.TestCase):

    def test_a_work_no_longer_returned_is_kept_with_its_date(self):
        gone = [finished(x["record"]) for x in FIXTURE["not_returned"]]
        stays = [finished(v["before"]) for v in FIXTURE["abstract_vanished"]]
        records, changes = reconcile(gone + stays, [v["before"] for v in FIXTURE["abstract_vanished"]])
        by_id = {r["id"]: r for r in records}
        for prev in gone:
            with self.subTest(id=prev["id"]):
                rec = by_id[prev["id"]]
                self.assertEqual(rec["last_returned"], BEFORE)
                self.assertEqual({k: v for k, v in rec.items() if k not in NEW_FIELDS}, prev)
        self.assertEqual(changes["not_returned"], [p["id"] for p in gone])
        self.assertEqual(changes["added"], [])
        self.assertTrue(all(by_id[p["id"]]["last_returned"] is None for p in stays))

    def test_a_kept_work_that_returns_loses_the_flag(self):
        previous = [dict(finished(x["record"]), last_returned=BEFORE) for x in FIXTURE["not_returned"]]
        records, changes = reconcile(previous, [x["record"] for x in FIXTURE["not_returned"]], last_harvest=AFTER)
        self.assertEqual([r["last_returned"] for r in records], [None] * len(previous))
        self.assertEqual(changes["returned_again"], [p["id"] for p in previous])
        self.assertEqual((changes["added"], changes["not_returned"]), ([], []))

    def test_a_vanished_abstract_is_kept_and_the_tier_does_not_fall(self):
        for v in FIXTURE["abstract_vanished"]:
            with self.subTest(id=v["id"]):
                prev = finished(v["before"])
                # Built from this harvest alone, the work would fall to the lowest tier.
                self.assertEqual(build_catalog.finish(copy.deepcopy(v["after"]))["tier"], "mention")
                records, changes = reconcile([prev], [v["after"]])
                rec = records[0]
                self.assertEqual((rec["id"], rec["tier"], rec["abstract"]), (prev["id"], prev["tier"], prev["abstract"]))
                self.assertEqual(rec["kept"]["abstract"], BEFORE)
                self.assertIn({"id": rec["id"], "field": "abstract"}, changes["kept"])
                self.assertEqual(changes["tier_changed"], [])

    def test_tier_is_kept_on_trust_when_no_abstract_text_is_held(self):
        for v in FIXTURE["abstract_vanished"]:
            with self.subTest(id=v["id"]):
                # The public copy of papers.jsonl has no abstract field.
                prev = {k: val for k, val in finished(v["before"]).items() if k != "abstract"}
                self.assertTrue(prev["has_abstract"])
                records, changes = reconcile([prev], [v["after"]])
                rec = records[0]
                self.assertEqual({f: rec[f] for f in identity.STICKY}, {f: prev[f] for f in identity.STICKY})
                self.assertEqual(rec["kept"].get("classification"), BEFORE)
                self.assertNotIn("abstract", rec["kept"])
                self.assertEqual(changes["tier_changed"], [])

    def test_open_access_is_kept_when_its_source_stops_answering(self):
        records_of = FIXTURE["source_records"]["open_access"]
        before = joined(records_of)
        # OpenAlex, the only index that reports this work as open access and gives its link, does not answer.
        after = joined([(source, rec) for source, rec in records_of if source != "openalex"])
        self.assertEqual((before["is_oa"], after.get("is_oa", False), after.get("oa_url", "")), (True, False, ""))
        records, _ = reconcile([finished(before)], [after])
        rec = records[0]
        self.assertEqual((rec["is_oa"], rec["oa_url"]), (True, before["oa_url"]))
        self.assertEqual((rec["kept"].get("is_oa"), rec["kept"].get("oa_url")), (BEFORE, BEFORE))
        # A later harvest that says it is open access again takes the note away.
        again, _ = reconcile(records, [before], last_harvest=AFTER)
        self.assertNotIn("is_oa", again[0]["kept"])

        dist = build_site(lambda folder: harvest_into(folder, [before], [after]))
        page = (dist / build.SLUG / "papers" / "index.html").read_text(encoding="utf-8")
        self.assertEqual([("open" in kinds) for kinds in directory_kinds(page, before["title"])], [True])

    def test_a_trial_merged_into_another_keeps_one_record(self):
        merged, alias = FIXTURE["merged_trial"]["trial"], FIXTURE["merged_trial"]["alias"]
        # The registry's record of the trial, as much of it as this needs, with the old id it merged in.
        study = {"protocolSection": {"identificationModule": {"nctId": merged["nct_id"], "nctIdAliases": [alias],
                                                              "briefTitle": merged["title"]},
                                     "statusModule": {"overallStatus": merged["status"]}}}
        old = dict(merged, nct_id=alias, url="https://clinicaltrials.gov/study/%s" % alias)
        for name, previous in (("the catalog held the old id", [old]), ("the catalog held both ids", [old, merged])):
            with self.subTest(case=name), tempfile.TemporaryDirectory() as tmp:
                raw, folder = Path(tmp) / "raw", Path(tmp) / "catalog"
                raw.mkdir()
                folder.mkdir()
                (raw / "page_0000.json.gz").write_bytes(gzip.compress(json.dumps({"studies": [study]}).encode()))
                with mock.patch.object(ctgov, "OUT", raw):
                    fresh = list(ctgov.parse())
                self.assertEqual([t["former_ids"] for t in fresh], [[alias]])
                write_jsonl(folder / "trials.jsonl", previous)
                with quiet():
                    ctgov.write_trials(fresh, folder, AFTER, BEFORE)
                trials = read_jsonl(folder / "trials.jsonl")
                changes = json.loads((folder / "trials_changes.json").read_text(encoding="utf-8"))
                self.assertEqual([(t["nct_id"], t["former_ids"]) for t in trials], [(merged["nct_id"], [alias])])
                self.assertEqual(changes["reidentified"], [{"from": alias, "to": merged["nct_id"]}])
                self.assertEqual((changes["added"], changes["not_returned"]), ([], []))

    def test_tier_changed_lists_a_work_whose_tier_moved(self):
        v = FIXTURE["abstract_vanished"][0]
        prev = finished(v["before"])
        # The index supplies an abstract again, one that no longer names the disease.
        records, changes = reconcile([prev], [dict(v["after"], abstract="Invented for a test, not the real abstract.")])
        self.assertEqual(changes["tier_changed"], [{"id": prev["id"], "from": prev["tier"], "to": records[0]["tier"]}])
        self.assertNotEqual(records[0]["tier"], prev["tier"])

    def test_not_returned_lists_only_works_newly_not_returned(self):
        already, newly = (finished(x["record"]) for x in FIXTURE["not_returned"][:2])
        records, changes = reconcile([dict(already, last_returned=BEFORE), newly], [], last_harvest=AFTER)
        self.assertEqual(changes["not_returned"], [newly["id"]])
        self.assertEqual({r["id"]: r["last_returned"] for r in records}, {already["id"]: BEFORE, newly["id"]: AFTER})

    def test_a_record_that_shares_an_identifier_is_never_matched_by_title(self):
        # Invented ids. The second fresh record shares the first work's OpenAlex id and has the title, year,
        # journal and first author of another work: it is part of the first work, never the other by title.
        first_work = {"pmid": "99920", "openalex_id": "W99920", "title": "An invented first work with a long title",
                      "year": 2020, "sources": ["pubmed"]}
        other_work = {"s2_id": "s2-99921", "title": "An invented second work with a long title", "year": 2021,
                      "journal": "An invented journal", "authors": ["An invented author"], "sources": ["semanticscholar"]}
        sharing = dict({k: v for k, v in other_work.items() if k != "s2_id"}, openalex_id="W99920", sources=["openalex"])
        self.assertTrue(identity.same_work(finished(other_work), sharing))
        first_fresh = {"pmid": "99920", "title": first_work["title"], "year": 2020, "sources": ["pubmed"]}
        with self.subTest(case="it joins the work it shares the identifier with"):
            records, changes = reconcile([finished(first_work), finished(other_work)], [first_fresh, sharing])
            self.assertEqual(changes["not_returned"], [finished(other_work)["id"]])
            self.assertEqual(changes["added"], [])
            self.assertEqual([j["into"] for j in changes["joined"]], ["pmid:99920"])
        with self.subTest(case="it carries another PubMed ID, so it cannot join that work"):
            other_pmid = dict(sharing, pmid="99930", sources=["pubmed"])
            records, changes = reconcile([finished(first_work), finished(other_work)], [first_fresh, other_pmid])
            self.assertEqual(changes["not_returned"], [finished(other_work)["id"]])
            self.assertEqual(changes["added"], ["pmid:99930"])

    def test_every_previous_id_survives(self):
        previous, fresh = whole_fixture()
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_jsonl(folder / "papers.jsonl", previous)
            with quiet():
                build_catalog.write_catalog(fresh, folder, AFTER, BEFORE)
            records = read_jsonl(folder / "papers.jsonl")
        ids = [r["id"] for r in records]
        known = set(ids) | {x for r in records for x in r["former_ids"]}
        self.assertEqual([p["id"] for p in previous if p["id"] not in known], [])
        self.assertEqual(len(ids), len(set(ids)))
        # Every work of both harvests is there once: a work found under a new id is one record, not two.
        self.assertEqual(len(records), len(previous) + len(FIXTURE["new"]) + 1)

    def test_a_trial_no_longer_returned_is_kept(self):
        kept, returned = FIXTURE["trials"]["previous"]
        new = FIXTURE["trials"]["new"]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            write_jsonl(folder / "trials.jsonl", [kept, returned])
            with quiet():
                ctgov.write_trials([returned, new], folder, AFTER, BEFORE)
            trials = {t["nct_id"]: t for t in read_jsonl(folder / "trials.jsonl")}
            changes = json.loads((folder / "trials_changes.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(trials), sorted([kept["nct_id"], returned["nct_id"], new["nct_id"]]))
        self.assertEqual(trials[kept["nct_id"]], dict(kept, last_returned=BEFORE, former_ids=[]))
        self.assertEqual((trials[returned["nct_id"]]["last_returned"], trials[new["nct_id"]]["last_returned"]), (None, None))
        self.assertEqual((changes["date"], changes["added"], changes["not_returned"]), (AFTER, [new["nct_id"]], [kept["nct_id"]]))

    def test_rebuilding_from_the_same_harvest_changes_nothing(self):
        previous, fresh = whole_fixture()
        trials = FIXTURE["trials"]
        cases = [("papers.jsonl", build_catalog.write_catalog, previous, fresh),
                 ("trials.jsonl", ctgov.write_trials, trials["previous"], [trials["previous"][1], trials["new"]])]
        for name, write, before, harvest in cases:
            with self.subTest(file=name), tempfile.TemporaryDirectory() as tmp:
                first, second = build_twice(write, Path(tmp), before, harvest, name)
                self.assertEqual(second[0], first[0])
                self.assertEqual(second[1], first[1])
                # What the first build found is still there to lose: the harvest added and dropped works.
                changes = json.loads(first[1])
                self.assertTrue(changes["added"] and changes["not_returned"])


class ReadersOfTheCatalog(unittest.TestCase):

    def test_first_seen_follows_a_new_id(self):
        pairs = FIXTURE["reidentified"]
        records, _ = reconcile([finished(p["old"]) for p in pairs],
                               [p["new"] for p in pairs] + [x["record"] for x in FIXTURE["new"]])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / "first_seen.json").write_text(json.dumps({p["old_id"]: BEFORE for p in pairs}), encoding="utf-8")
            write_jsonl(folder / "harvest_log.jsonl", [{"date": BEFORE, "total": len(pairs), "core": 1, "baseline": True,
                                                        "added": len(pairs), "added_core": 1}])
            with mock.patch.object(derive, "CATALOG", folder), quiet():
                entry = derive.whats_new(records, today=AFTER)
            first_seen = json.loads((folder / "first_seen.json").read_text(encoding="utf-8"))
        for p in pairs:
            self.assertEqual(first_seen[p["new_id"]], BEFORE, p["new_id"])
        self.assertEqual(entry["added"], len(FIXTURE["new"]))

    def test_a_new_work_holding_an_identifier_the_catalog_knew_is_new_on_the_new_page(self):
        # Invented ids. The work was first known by its OpenAlex id, then under its PubMed ID. Then OpenAlex's
        # id comes with a PubMed ID the catalog has never seen: a work of its own, new to the catalog.
        def rec(tag, **ids):
            return dict(ids, title="An invented work with a title long enough to be matched, %s" % tag, year=2020,
                        abstract="Invented text %s." % tag, sources=["openalex"])
        harvests = [[rec("A", openalex_id="W99991")],
                    [rec("A", pmid="99992", doi="10.5555/myo-test.92", openalex_id="W99991")],
                    [rec("A", pmid="99992", doi="10.5555/myo-test.92"), rec("B", pmid="99999", openalex_id="W99991")]]
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            records, last = [], ""
            for h, harvest in enumerate(harvests):
                day = "2026-%02d-01" % (h + 2)
                records, changes = reconcile(records, copy.deepcopy(harvest), last_harvest=last)
                with mock.patch.object(derive, "CATALOG", folder), quiet():
                    entry = derive.whats_new(records, today=day)
                self.assertEqual(entry["added"], len(changes["added"]), "harvest %d" % h)
                last = day
        found = identity.lookup(records)
        self.assertEqual(changes["added"], ["pmid:99999"])
        self.assertEqual(found["pmid:99999"]["former_ids"], [])
        self.assertEqual(found["openalex:W99991"]["id"], "pmid:99992")

    def test_a_reading_under_an_old_id_still_joins(self):
        pair = FIXTURE["reidentified"][0]
        with self.subTest(reader="merge_reading"), tempfile.TemporaryDirectory() as tmp:
            # Readings saved in data/read under the old id, rebuilt into the catalog as the refresh does.
            catalog, read = Path(tmp) / "catalog", Path(tmp) / "read"
            src = read
            for folder in (catalog, read):
                folder.mkdir()
            records, _ = reconcile([finished(pair["old"])], [pair["new"]])
            write_jsonl(catalog / "papers.jsonl", records)
            write_jsonl(catalog / "cases.jsonl", [{"id": pair["new_id"]}])
            write_jsonl(src / "cases_read_1.jsonl", [{"id": pair["old_id"], "age": 9, "age_unit": "year", "sex": "F"}])
            write_jsonl(src / "drugs_read.jsonl", [{"id": pair["old_id"], "regimen": "a regimen invented for a test"}])
            (src / "skin_reviews.json").write_text(json.dumps(
                [{"id": pair["old_id"], "n_cases_reviewed": None, "findings": ["A finding invented for a test."]}]),
                encoding="utf-8")
            with mock.patch.object(merge_reading, "CATALOG", catalog), mock.patch.object(merge_reading, "READ", read), quiet():
                merge_reading.main(src)
            case = read_jsonl(catalog / "cases.jsonl")[0]
            self.assertEqual((case["read"], case.get("age"), case.get("sex")), (True, 9, "F"))
            self.assertEqual([r["id"] for r in read_jsonl(catalog / "treatments.jsonl")], [pair["new_id"]])
            reviews = json.loads((catalog / "skin_reviews.json").read_text(encoding="utf-8"))
            self.assertEqual([r["id"] for r in reviews], [pair["new_id"]])
            # The rebuild leaves what the reader wrote as it was.
            self.assertEqual(read_jsonl(read / "drugs_read.jsonl")[0]["id"], pair["old_id"])
            self.assertEqual(json.loads((read / "skin_reviews.json").read_text(encoding="utf-8"))[0]["id"], pair["old_id"])

        with self.subTest(reader="site citations"):
            # A source cited at the top of the main page. Its work had an OpenAlex id before it had
            # the id it has now, and REFS names it by that old id.
            by_id = {p["id"]: p for p in read_jsonl(build.CATALOG / "papers.jsonl")}
            key, work = next((k, by_id[v]) for k, v in build.C.REFS.items()
                             if isinstance(v, str) and "[[%s]]" % k in build.C.HERO_SUB
                             and v in by_id and by_id[v]["openalex_id"] and not v.startswith("openalex:"))
            old = "openalex:" + work["openalex_id"]

            def reidentify(folder):
                papers = read_jsonl(folder / "papers.jsonl")
                next(p for p in papers if p["id"] == work["id"])["former_ids"] = [old]
                write_jsonl(folder / "papers.jsonl", papers)

            with mock.patch.dict(build.C.REFS, {key: old}):
                page = (build_site(reidentify) / build.SLUG / "index.html").read_text(encoding="utf-8")
            entries = re.findall(r'<li id="ref-\d+">(.*?)</li>', page)
            self.assertTrue(any(build.esc(work["title"]).rstrip(".") in e for e in entries))

    def test_prep_reading_finds_a_source_under_an_old_id(self):
        pair = FIXTURE["reidentified"][0]
        records, _ = reconcile([finished(pair["old"])], [pair["new"]])
        with tempfile.TemporaryDirectory() as tmp:
            catalog, fulltext, out = Path(tmp) / "catalog", Path(tmp) / "fulltext", Path(tmp) / "out"
            for folder in (catalog, fulltext):
                folder.mkdir()
            write_jsonl(catalog / "papers.jsonl", records)
            write_jsonl(catalog / "cases.jsonl", [])
            write_jsonl(catalog / "trials.jsonl", [])
            # One source, named in REFS by the id its work had before.
            with mock.patch.object(prep_reading, "CATALOG", catalog), mock.patch.object(prep_reading, "FULLTEXT", fulltext), \
                    mock.patch.dict(build.C.REFS, {"source_under_an_old_id": pair["old_id"]}, clear=True), quiet():
                prep_reading.main(out)
            checks = json.loads((out / "verify_input.json").read_text(encoding="utf-8"))
        self.assertEqual([(c["key"], c["id"]) for c in checks], [("source_under_an_old_id", pair["new_id"])])

    def test_a_trial_reading_under_an_old_nct_id_still_shows(self):
        merged, alias = FIXTURE["merged_trial"]["trial"], FIXTURE["merged_trial"]["alias"]
        # A reading saved under the id the trial had before the registry merged the old record into it.
        reading = {"nct_id": alias, "accepts": "any advanced solid tumor or rare tumor", "confidence": "low",
                   "treatment": "A treatment invented for a test.", "basis": "A reason invented for a test."}
        with self.subTest(reader="merge_reading"), tempfile.TemporaryDirectory() as tmp:
            catalog, read = Path(tmp) / "catalog", Path(tmp) / "read"
            src = read
            for folder in (catalog, read):
                folder.mkdir()
            write_jsonl(catalog / "papers.jsonl", [])
            write_jsonl(catalog / "trials.jsonl", [dict(merged, former_ids=[alias])])
            write_jsonl(src / "trials_read.jsonl", [reading])
            with mock.patch.object(merge_reading, "CATALOG", catalog), mock.patch.object(merge_reading, "READ", read), quiet():
                merge_reading.main(src)
            self.assertEqual([r["nct_id"] for r in read_jsonl(catalog / "trials_read.jsonl")], [merged["nct_id"]])

        # A treatment reported in the trial's record, saved under the old id too.
        treatment = {"id": alias, "regimen": "A regimen invented for a test", "is_myoepithelial_carcinoma": True,
                     "drug_class": "chemotherapy", "response": "not stated", "year": 2015}

        def merge(folder):
            trials = read_jsonl(folder / "trials.jsonl")
            survivor = next(t for t in trials if t["nct_id"] == merged["nct_id"])
            # Open, because the trials page lists only trials still open in the registry.
            survivor["former_ids"], survivor["status"] = [alias], "RECRUITING"
            write_jsonl(folder / "trials.jsonl", trials)
            for name, row in (("trials_read.jsonl", reading), ("treatments.jsonl", treatment)):
                rows = read_jsonl(folder / name)
                # Otherwise the trial could be on the page for another reason.
                self.assertFalse([r for r in rows if {r.get("nct_id"), r.get("id")} & {merged["nct_id"], alias}])
                write_jsonl(folder / name, rows + [row])

        dist = build_site(merge) / build.SLUG
        with self.subTest(reader="trials page"):
            page = (dist / "trials" / "index.html").read_text(encoding="utf-8")
            self.assertIn('>%s</a></td><td>%s</td>' % (merged["nct_id"], build.esc(merged["title"])), page)
        with self.subTest(reader="treatments page"):
            page = (dist / "treatments" / "index.html").read_text(encoding="utf-8")
            self.assertIn('href="%s" rel="noopener">%s</a>' % (merged["url"], merged["nct_id"]), page)

    def test_the_new_page_never_calls_a_later_harvest_the_first(self):
        dates = {}

        def quiet_quarter(folder):
            # A later harvest that found no new paper naming the disease.
            _, dates["later"] = next_harvest(folder)
            log = read_jsonl(folder / "harvest_log.jsonl")
            write_jsonl(folder / "harvest_log.jsonl", log + [dict(log[-1], date=dates["later"], baseline=False,
                                                                  added=0, added_core=0)])

        page = (build_site(quiet_quarter) / build.SLUG / "new" / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("The first harvest was on %s" % dates["later"], page)
        self.assertIn("The harvest of %s added no paper that names the disease." % dates["later"], page)

    def test_the_new_page_lists_only_works_new_to_the_catalog(self):
        pair = FIXTURE["reidentified"][0]
        gone = next(x for x in FIXTURE["not_returned"] if x["record"]["title"] == "Myoepithelial Carcinoma of the Breast")
        new = FIXTURE["new"][0]
        fixture_works = [pair["old"], pair["new"], gone["record"], new["record"]]
        # Each of these works is core, so each would be listed if it were taken for a new one.
        self.assertEqual({finished(r)["tier"] for r in fixture_works}, {"core"})

        def harvest(folder):
            first_harvest = min(e["date"] for e in read_jsonl(folder / "harvest_log.jsonl"))
            today = harvest_into(folder, [pair["old"], gone["record"]], [pair["new"], new["record"]])
            first_seen = json.loads((folder / "first_seen.json").read_text(encoding="utf-8"))
            first_seen.update({pair["old_id"]: first_harvest, gone["id"]: first_harvest})
            for gained in (pair["new_id"], new["id"]):
                first_seen.pop(gained, None)
            (folder / "first_seen.json").write_text(json.dumps(first_seen), encoding="utf-8")
            with mock.patch.object(derive, "CATALOG", folder), quiet():
                derive.whats_new(read_jsonl(folder / "papers.jsonl"), today=today)

        page = (build_site(harvest) / build.SLUG / "new" / "index.html").read_text(encoding="utf-8")
        added = re.search(r'<section class="section" id="added">(.*?)</section>', page, re.S).group(1)
        listed = re.findall(r'<div class="paper-title">(?:<a [^>]*>)?(.*?)(?:</a>)?</div>', added)
        self.assertEqual(listed, [build.esc(new["record"]["title"]).rstrip(".")])


# ── Random harvests ──────────────────────────────────────────────────────────
# Small invented catalogs and sequences of harvests, the same every run (fixed seeds), checked after every
# harvest against what a refresh must keep true. Every identifier is invented; DOIs are under 10.5555.
#
# The limits the generator keeps, each because the identifiers alone cannot tell the case apart, so no
# rule could keep every check below true for it:
# - Each work has its own identifiers. The one value two works share is the DOI of the shared pair below.
#   (PoolHarvests, further down, drops this limit and asserts only the checks that hold without it.)
# - A work's PubMed ID changes at most once, from an old to a new one. PubMed gives the current one.
#   After the change, the other indexes may list the old one for a few harvests, with or without the DOI,
#   and then stop; but not in the first harvest that brings the new one, and only for a work the catalog
#   already knew under the old one. Otherwise the old and the new PubMed ID come together to a catalog
#   that knows one of them, and are taken for two papers that share a DOI: the new one is listed as added.
# - The two works that share a DOI first come in the same harvest; each always comes with its PubMed
#   record, which never carries the shared DOI; every other record that carries it also carries the work's
#   PMID; and neither changes its PubMed ID. build_catalog.merged() joins a record to the work that holds
#   its DOI when its PMID is not yet known in that harvest, since a shared DOI otherwise means one work.
#   Only in that order do the two stay two works; a record with the shared DOI alone belongs to neither.
# - Titles are distinct per work, so a match by title is always the same work.

SEQUENCES, HARVESTS = 150, 6
SOURCE_ORDER = ("pubmed", "europepmc", "openalex", "semanticscholar")
SHAPES = ("a work returned as two records", "a work returned again after a harvest without it",
          "identifiers that appear or disappear", "two values for one identifier", "two works sharing a DOI",
          "a not-returned copy beside a live record", "a PubMed ID that changed",
          "an old PubMed ID still listed after the change")


def invented_works(rng, seq):
    works = []
    for w in range(rng.randrange(4, 10)):
        tag = "%d.%d" % (seq, w)
        ids = {"openalex_id": ["W%d%02d" % (seq, w)] + (["W%d%02d9" % (seq, w)] if rng.random() < .25 else [])}
        change = None
        if rng.random() < .75:
            ids["pmid"] = ["9%04d%02d" % (seq, w)]
            if rng.random() < .3:
                # PubMed replaces the PMID at harvest "at"; other indexes may list the old one for "lag" harvests.
                change = {"old": ids["pmid"][0], "new": "8%04d%02d" % (seq, w), "at": rng.randrange(1, HARVESTS),
                          "lag": rng.randrange(1, 4), "old_known": False, "first_new": None}
        if rng.random() < .8:
            ids["doi"] = ["10.5555/myo-%s" % tag] + (["10.5555/myo-%s.es" % tag] if rng.random() < .3 else [])
        if rng.random() < .3:
            ids["pmcid"] = ["PMC9%04d%02d" % (seq, w)]
        if rng.random() < .4:
            ids["epmc_id"] = ["PPR9%04d%02d" % (seq, w)]
        if rng.random() < .5:
            ids["s2_id"] = ["s2-%s" % tag]
        works.append({"tag": tag, "ids": ids, "shared": None, "change": change,
                      "title": "An invented work with a long enough title, %s" % tag,
                      "year": 2000 + w % 9, "journal": "Invented journal %d" % (w % 3), "authors": ["Invented author %s" % tag]})
    if rng.random() < .4:
        # Two works that share a DOI and have different PMIDs. build_catalog.merged() joins a record to the work
        # that holds its DOI when its PMID is not yet known in that harvest: a shared DOI otherwise means one work.
        # So these two works stay apart only while each comes with its PubMed record first, and while no record
        # carries the shared DOI without the PMID. The generator keeps to that; any other order makes them one
        # work by the rules, which no later harvest can undo.
        shared = "10.5555/myo-%d.shared" % seq
        for w in (0, 1):
            works[w]["ids"]["pmid"] = ["9%04d%02d" % (seq, w)]
            works[w]["ids"]["doi"] = [shared] + [d for d in works[w]["ids"].get("doi", []) if d != shared]
            works[w]["shared"] = shared
            works[w]["change"] = None
    return works


def source_records(rng, work, h):
    """What each index returns for one work in harvest h: a random part of its identifiers per index."""
    ids, out, change = dict(work["ids"]), [], work["change"]
    old_listed = False
    if change:
        ids["pmid"] = [change["old"] if h < change["at"] else change["new"]]
        old_listed = (h >= change["at"] and change["old_known"] and change["first_new"] is not None
                      and change["first_new"] < h <= change["first_new"] + change["lag"])
    pick = lambda field: rng.choice(ids[field]) if field in ids else None  # noqa: E731
    chance = {"pubmed": .75, "europepmc": .6, "openalex": .7, "semanticscholar": .5}
    carries = {"pubmed": {"doi": .5, "pmcid": .5}, "europepmc": {"epmc_id": 1, "pmid": .6, "doi": .5, "pmcid": .5},
               "openalex": {"openalex_id": 1, "doi": .6, "pmid": .4, "pmcid": .3},
               "semanticscholar": {"s2_id": 1, "doi": .5, "pmid": .4}}
    for source in SOURCE_ORDER:
        forced = source == "pubmed" and work["shared"]
        if source == "pubmed" and "pmid" not in ids or not forced and rng.random() > chance[source]:
            continue
        rec = {"pmid": pick("pmid")} if source == "pubmed" else {}
        for field, p in carries[source].items():
            if rng.random() < p and pick(field):
                rec[field] = pick(field)
        if work["shared"] and rec.get("doi") == work["shared"]:
            if source == "pubmed":
                del rec["doi"]
            else:
                rec["pmid"] = ids["pmid"][0]
        if old_listed and source != "pubmed" and rng.random() < .6:
            # An index that has not caught up lists the replaced PubMed ID, sometimes without the DOI.
            rec["pmid"] = change["old"]
            if rng.random() < .5:
                rec.pop("doi", None)
        if not any(rec.get(f) for f in identity.ID_FIELDS):
            continue
        rec.update(title=work["title"], year=work["year"], journal=work["journal"], authors=list(work["authors"]),
                   abstract="Invented text of work %s." % work["tag"] if rng.random() < .8 else "")
        if rng.random() < .3:
            rec.update(is_oa=True, oa_url="https://example.org/%s" % work["tag"])
        out.append((source, rec, work["tag"]))
    if change and out:
        pmids = {rec.get("pmid") for _, rec, _ in out}
        if h < change["at"] and change["old"] in pmids:
            change["old_known"] = True
        if h >= change["at"] and change["first_new"] is None and change["new"] in pmids:
            change["first_new"] = h
    return out


def random_harvest(rng, works, h):
    """One harvest, the h-th: the records of the works the indexes return, joined as build_catalog.py joins
    them, each marked with the work it truly belongs to ("_w")."""
    returned = [w for w in works if rng.random() < .8]
    if works[0]["shared"] and not works[0].get("pair_seen"):
        # The two works that share a DOI first come in the same harvest. One that came alone after the
        # other is catalogued would be a new work holding a DOI the catalog already has under another
        # PMID: reconcile() rightly lists it as added, which the check on added records cannot allow.
        if (works[0] in returned) != (works[1] in returned):
            returned = [w for w in returned if w not in works[:2]]
        works[0]["pair_seen"] = works[0] in returned
    by_source = {source: [] for source in SOURCE_ORDER}
    for work in returned:
        for source, rec, tag in source_records(rng, work, h):
            by_source[source].append((rec, tag))
    by_key, records, truth = {}, [], {}
    for source in SOURCE_ORDER:
        for rec, tag in by_source[source]:
            base = build_catalog.add_source_record(by_key, records, rec, source)
            truth.setdefault(id(base), set()).add(tag)
    for rec in records:
        (rec["_w"],) = truth[id(rec)]
    return records, {w["tag"] for w in returned}


def answers(records):
    return collections.Counter(x for r in records for x in [r["id"]] + r["former_ids"])


def keys(rec):
    """Every identifier a record holds or answers to, as (field, value)."""
    return {(f, str(rec[f]).lower()) for f in identity.ID_FIELDS if rec.get(f)} | identity._former_keys(rec)


def filled(field, value):
    return bool(value) if field in identity.FLAGS else value not in (None, "", [], {})


def myo_seed(case):
    """MYO_SEED, which runs one seed of a search alone: "17" for RandomHarvests, "split 17" for PoolHarvests.
    Unset or empty, it chooses no seed (None). Any other value fails the test, with the two forms."""
    value = (os.environ.get("MYO_SEED") or "").strip()
    if not value:
        return None
    mode, _, seq = value.partition(" ")
    if value.isdigit():
        return int(value)
    if mode in ("joined", "distinct", "split") and seq.strip().isdigit():
        return mode, int(seq)
    case.fail("MYO_SEED=%r is in neither form: MYO_SEED=17 runs RandomHarvests seed 17 alone, and "
              "MYO_SEED='split 17' runs PoolHarvests mode split (or joined, or distinct), seed 17, alone" % value)


class RandomHarvests(unittest.TestCase):

    def test_random_harvests_keep_what_a_refresh_must_keep(self):
        # MYO_SEED=17 runs seed 17 alone (each failure names its command).
        alone = myo_seed(self)
        if isinstance(alone, tuple):
            self.skipTest("MYO_SEED names a seed of PoolHarvests")
        shapes = collections.Counter()
        for seq in range(SEQUENCES) if alone is None else [alone]:
            with self.subTest(seed=seq):
                self.run_sequence(seq, shapes)
        # A generator that never makes a shape proves nothing about it. One seed alone need not make them all.
        for shape in SHAPES if alone is None else ():
            self.assertGreaterEqual(shapes[shape], 20, "%s: %d times" % (shape, shapes[shape]))

    def run_sequence(self, seq, shapes):
        rng = random.Random(seq)
        works = invented_works(rng, seq)
        shapes["two works sharing a DOI"] += bool(works[0]["shared"])
        catalog, ever, seen_ids, absent_after_seen = [], {}, collections.defaultdict(set), set()
        for h in range(HARVESTS):
            where = ("seed %d, harvest %d (alone: MYO_SEED=%d python -m unittest tests.test_catalog_identity.RandomHarvests)"
                     % (seq, h, seq))
            day, last = "2026-%02d-01" % (h + 2), ("2026-%02d-01" % (h + 1) if h else "")
            fresh, returned = random_harvest(rng, works, h)
            for w in works:
                if w["change"] and h >= w["change"]["at"]:
                    pmids = {r.get("pmid") for r in fresh if r["_w"] == w["tag"]}
                    shapes["a PubMed ID that changed"] += w["change"]["new"] in pmids
                    shapes["an old PubMed ID still listed after the change"] += w["change"]["old"] in pmids
            per_work = collections.Counter(r["_w"] for r in fresh)
            shapes["a work returned as two records"] += sum(1 for n in per_work.values() if n > 1)
            shapes["a work returned again after a harvest without it"] += len(returned & absent_after_seen)
            for w in works:
                now = {(f, str(r[f])) for r in fresh if r["_w"] == w["tag"] for f in identity.ID_FIELDS if r.get(f)}
                if w["tag"] in returned and seen_ids[w["tag"]] and now != seen_ids[w["tag"]]:
                    shapes["identifiers that appear or disappear"] += 1
                if any(len({v for f2, v in now | seen_ids[w["tag"]] if f2 == f}) > 1 for f in ("doi", "openalex_id")):
                    shapes["two values for one identifier"] += 1
                if w["tag"] in returned:
                    seen_ids[w["tag"]] = now
                elif seen_ids[w["tag"]]:
                    absent_after_seen.add(w["tag"])
            absent_after_seen -= returned

            try:
                records, changes = identity.reconcile(catalog, copy.deepcopy(fresh), build_catalog.finish, last)
            except ValueError as err:
                self.fail("%s: the build stopped: %s" % (where, err))
            changes["date"] = day
            counted = answers(records)
            self.assertFalse([x for x, n in counted.items() if n > 1], "%s: ids that answer to two records" % where)
            found = identity.lookup(records)
            for x, w in ever.items():
                self.assertIn(x, found, "%s: %s no longer answers" % (where, x))
                self.assertEqual(found[x]["_w"], w, "%s: %s answers to another work" % (where, x))
            self.assertGreaterEqual(len(records), len(catalog), "%s: the catalog shrank" % where)
            again, changes_again = identity.reconcile(records, copy.deepcopy(fresh), build_catalog.finish, day)
            changes_again["date"] = day
            self.assertEqual(sorted(json.dumps(r, sort_keys=True) for r in again),
                             sorted(json.dumps(r, sort_keys=True) for r in records), "%s: a rebuild differs" % where)
            self.assertEqual(identity.merge_changes(changes, changes_again), changes, "%s: a rebuild adds changes" % where)
            known = set().union(*(keys(p) for p in catalog)) if catalog else set()
            by_id = {r["id"]: r for r in records}
            for added in changes["added"]:
                self.assertFalse(keys(by_id[added]) & known, "%s: %s added though the catalog knew it" % (where, added))
            # The record that continues each previous record (the one with its id, or the one it was re-identified
            # as) is the record the previous id finds, and it keeps every value the previous record held.
            moved = {c["from"]: c["to"] for c in changes["reidentified"]}
            for p in catalog:
                now = found[p["id"]]
                self.assertIs(now, by_id[moved.get(p["id"], p["id"])], "%s: %s finds another record" % (where, p["id"]))
                for field in identity.KEEP_FIELDS:
                    if filled(field, p.get(field)):
                        self.assertTrue(filled(field, now.get(field)), "%s: %s lost its %s" % (where, p["id"], field))
            self.assertFalse([j for j in changes["joined"] if j["into"] == j["id"]], "%s: a join into itself" % where)

            live = {r["_w"] for r in records if not r["last_returned"]}
            shapes["a not-returned copy beside a live record"] += len({r["_w"] for r in records if r["last_returned"]} & live)
            for r in records:
                for x in [r["id"]] + r["former_ids"]:
                    ever.setdefault(x, r["_w"])
            catalog = records


# A second search, beside the one above. Here no record belongs to a true work: identifiers are drawn from
# small pools, so one identifier passes from record to record between harvests, a record is found by an
# identifier another record held before, and a title is shared by records with nothing else in common. No
# rule could say which work such a record is, so this search asserts only what must hold on every input it
# draws: the build completes (the comment at the carry-over in reconcile() records an input on which it
# does not); a second build from the same records is the same, byte for byte, and adds nothing to any list
# of changes; no id answers to two records; no id the catalog answered to stops answering; the record
# count never falls; the record that continues each previous record keeps every value in KEEP_FIELDS; a joined
# record's id answers to the record it was joined into.
#
# Its limits:
# - Mode "joined": the indexes' records may repeat an identifier, and are joined as build_catalog.merged()
#   joins them, by PubMed ID, DOI or PMC ID. Two joined records may still share a DOI or a PMC ID, as two
#   PubMed records under one DOI do; about one harvest in three is given such a pair on purpose. A harvest
#   in which two of them share an OpenAlex, Europe PMC or Semantic Scholar id is drawn again: each of those
#   ids comes only from its own index, whose parser keeps a record once, so no real harvest brings such a
#   pair.
# - Mode "distinct": no identifier appears twice among the indexes' records of one harvest, so nothing
#   is joined before reconcile().
# - Mode "split": as "distinct", and each harvest is also given, most of the time, the records of
#   split_records(): a work returned once per id it answers to, beside a record that brings it a PubMed ID.
#   Random pools alone almost never make that shape, in which a rebuild depends on the order of the
#   records of a lesser kind of id.
# - Every record has the same year, journal and first author, so a shared title is enough to match.
POOLS = {"pmid": ("99101", "99102", "99103"), "doi": ("10.5555/myo-pool.1", "10.5555/myo-pool.2"),
         "pmcid": ("PMC99101",), "openalex_id": ("W99101", "W99102", "W99103"), "epmc_id": ("PPR99101",),
         "s2_id": ("s2-pool-1", "s2-pool-2")}
POOL_CHANCE = {"pmid": .4, "doi": .1, "pmcid": .05, "openalex_id": .45, "epmc_id": .05, "s2_id": .5}
POOL_TITLES = tuple("An invented work with a title long enough to be matched, %s" % t for t in "AB")
POOL_SEQUENCES, POOL_HARVESTS = 200, 12
OWN_ONLY = ("openalex_id", "epmc_id", "s2_id")


def pool_record(rng, ids):
    rec = dict(ids, title=rng.choice(POOL_TITLES), year=2020, journal="Invented journal", authors=["Invented author"],
               abstract="Invented text %d." % rng.randrange(9) if rng.random() < .6 else "")
    if rng.random() < .3:
        rec.update(is_oa=True, oa_url="https://example.org/pool")
    return rec


def split_records(rng, catalog):
    """For mode "split", in two steps. A work without a PubMed ID that answers to two ids of one kind is
    returned as one record per id it answers to, each carrying that identifier alone, and a record with a
    PubMed ID from the pool and one other identifier the work holds: so the work gains a better kind of id in
    the same harvest in which several records of one lesser kind continue it. Failing such a work, one
    without a PubMed ID is returned under another value of its id's kind beside another identifier it holds,
    so that it comes to answer to two ids of one kind."""
    def kinds(r):
        return collections.Counter(x.partition(":")[0] for x in [r["id"]] + r["former_ids"])
    twice = [r for r in catalog if not r.get("pmid") and max(kinds(r).values()) > 1]
    if rng.random() < .3:
        return []
    if not twice:
        for work in rng.sample(catalog, len(catalog)):
            prefix, _, value = work["id"].partition(":")
            field = identity.FIELD_OF.get(prefix)
            others = sorted(f for f in identity.ID_FIELDS if work.get(f) and f not in (field, "pmid"))
            if field != "pmid" and field in POOLS and others and len(POOLS[field]) > 1:
                new = rng.choice([v for v in POOLS[field] if v.lower() != value.lower()])
                other = rng.choice(others)
                return [pool_record(rng, {field: new, other: work[other]})]
        return []
    work = rng.choice(twice)
    out = []
    for x in [work["id"]] + work["former_ids"]:
        prefix, _, value = x.partition(":")
        out.append(pool_record(rng, {identity.FIELD_OF[prefix]: value}))
    answered = identity._former_keys({"former_ids": [work["id"]] + work["former_ids"]})
    held = sorted(f for f in identity.ID_FIELDS
                  if work.get(f) and f != "pmid" and identity._key(f, work[f]) not in answered)
    if held:
        field = rng.choice(held)
        out.append(pool_record(rng, {"pmid": rng.choice(POOLS["pmid"]), field: work[field]}))
    return out


def pool_harvest(rng, mode, catalog):
    """One harvest of the search over small pools: the indexes' records, joined as build_catalog.py joins them."""
    for attempt in itertools.count():
        source_records = [(rng.choice(SOURCE_ORDER), rec) for rec in
                          (split_records(rng, catalog) if mode == "split" and attempt < 20 else [])]
        for _ in range(rng.randrange(1, 5)):
            ids = {f: rng.choice(v) for f, v in POOLS.items() if rng.random() < POOL_CHANCE[f]}
            if ids:
                source_records.append((rng.choice(SOURCE_ORDER), pool_record(rng, ids)))
        if mode == "joined" and rng.random() < .3:
            # Two PubMed records under one DOI: each index joins the DOI to one of them.
            a, b = rng.sample(POOLS["pmid"], 2)
            doi = rng.choice(POOLS["doi"])
            source_records += [("pubmed", pool_record(rng, {"pmid": a})), ("pubmed", pool_record(rng, {"pmid": b})),
                               ("europepmc", pool_record(rng, {"pmid": b, "doi": doi})),
                               ("openalex", pool_record(rng, {"pmid": a, "doi": doi}))]
        if mode != "joined" and max(collections.Counter(k for _, r in source_records for k in identity._ids(r)).values(),
                                      default=1) > 1:
            continue
        by_key, records = {}, []
        for source in SOURCE_ORDER:
            for s, rec in source_records:
                if s == source:
                    build_catalog.add_source_record(by_key, records, rec, source)
        # Joined records may still share a DOI or PMC ID (two PubMed IDs under one DOI), as real harvests do;
        # never an id that only its own index supplies.
        shared = collections.Counter(k for r in records for k in identity._ids(r) if k[0] in OWN_ONLY)
        if records and max(shared.values(), default=1) == 1:
            return records


class PoolHarvests(unittest.TestCase):

    def test_harvests_whose_identifiers_pass_between_records_build_the_same_twice(self):
        # MYO_SEED='split 17' runs that mode and seed alone (each failure names its command).
        alone = myo_seed(self)
        if isinstance(alone, int):
            self.skipTest("MYO_SEED names a seed of RandomHarvests")
        runs = ([alone] if alone else
                [(mode, seq) for mode in ("joined", "distinct", "split") for seq in range(POOL_SEQUENCES)])
        for mode, seq in runs:
            with self.subTest(mode=mode, seed=seq):
                self.run_sequence(random.Random("%s %d" % (mode, seq)), "%s seed %d" % (mode, seq))

    def run_sequence(self, rng, name):
        catalog, ever = [], set()
        dump = lambda recs: [json.dumps(r, sort_keys=True) for r in recs]  # noqa: E731
        for h in range(POOL_HARVESTS):
            where = ("%s, harvest %d (alone: MYO_SEED='%s' python -m unittest tests.test_catalog_identity.PoolHarvests)"
                     % (name, h, name.replace(" seed", "")))
            day, last = "2026-%02d-01" % (h + 2), ("2026-%02d-01" % (h + 1) if h else "")
            fresh = pool_harvest(rng, name.split()[0], catalog)
            try:
                records, changes = identity.reconcile(catalog, copy.deepcopy(fresh), build_catalog.finish, last)
                again, changes_again = identity.reconcile(records, copy.deepcopy(fresh), build_catalog.finish, day)
            except ValueError as err:
                self.fail("%s: the build stopped: %s" % (where, err))
            self.assertEqual(dump(again), dump(records), "%s: a rebuild differs" % where)
            changes["date"] = changes_again["date"] = day
            self.assertEqual(identity.merge_changes(changes, changes_again), changes, "%s: a rebuild adds changes" % where)
            counted = answers(records)
            self.assertFalse([x for x, n in counted.items() if n > 1], "%s: ids that answer to two records" % where)
            found = identity.lookup(records)
            self.assertFalse(sorted(ever - set(found)), "%s: ids that no longer answer" % where)
            self.assertGreaterEqual(len(records), len(catalog), "%s: the catalog shrank" % where)
            by_id = {r["id"]: r for r in records}
            moved = {c["from"]: c["to"] for c in changes["reidentified"]}
            for p in catalog:
                now = by_id[moved.get(p["id"], p["id"])]
                for field in identity.KEEP_FIELDS:
                    if filled(field, p.get(field)):
                        self.assertTrue(filled(field, now.get(field)), "%s: %s lost its %s" % (where, p["id"], field))
            for j in changes["joined"]:
                self.assertEqual(found[j["id"]]["id"], j["into"], "%s: joined %s answers elsewhere" % (where, j))
            ever |= set(counted)
            catalog = records


if __name__ == "__main__":
    unittest.main()
