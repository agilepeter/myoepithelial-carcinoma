"""What the public record must not hold in its catalog is defined once, in harvest/public_record.py.

The export applies it to the copy it writes, and a refresh in a copy applies it again before it finishes,
so the copy never commits an abstract or an email address. The text of papers.jsonl is kept beside the
catalog for the scripts that read abstracts. Every record here is invented.
"""

import contextlib
import gzip
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "harvest"))

import public_record  # noqa: E402

# Invented addresses, joined here so that no line of this file holds one: the export stops on any address.
ADDRESS_A = "a" + "@example.org"
ADDRESS_B = "b" + "@example.org"

PAPERS = [
    {"id": "pmid:1", "title": "One", "abstract": "First invented abstract.", "affiliation": "Lab, " + ADDRESS_A},
    {"id": "pmid:2", "title": "Two", "abstract": "", "affiliation": "Lab without an address"},
    {"id": "pmid:3", "title": "Three"},
]


def write(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def read(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


class Strip(unittest.TestCase):

    def test_rows_lose_their_abstracts_and_addresses(self):
        rows, dropped, emails = public_record.strip_rows("papers.jsonl", PAPERS)
        self.assertEqual((dropped, emails), (1, 1))
        self.assertFalse([r for r in rows if "abstract" in r])
        self.assertEqual(rows[0]["affiliation"], "Lab, [address removed]")
        self.assertEqual(rows[1]["affiliation"], "Lab without an address")
        self.assertEqual(PAPERS[0]["abstract"], "First invented abstract.", "the rows given are not changed")

    def test_a_stripped_catalog_gives_its_text_back_even_when_stripped_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp) / "data" / "catalog"
            write(catalog / "papers.jsonl", PAPERS)
            write(catalog / "grants.jsonl", [{"core_project_num": "R01", "abstract": "A grant abstract."}])
            write(catalog / "datasets.jsonl", [{"accession": "GSE1", "summary": "Ask " + ADDRESS_B + "."}])
            counts = public_record.strip_catalog(catalog)
            self.assertEqual(counts, {"dropped": 2, "emails": 2})
            self.assertEqual(public_record.strip_catalog(catalog), {"dropped": 0, "emails": 0})
            for name in ("papers.jsonl", "grants.jsonl", "datasets.jsonl"):
                text = (catalog / name).read_text(encoding="utf-8")
                with self.subTest(file=name):
                    self.assertNotIn('"abstract"', text)
                    self.assertIsNone(public_record.EMAIL.search(text))
            back = public_record.read_papers(catalog)
            self.assertEqual(back[0]["abstract"], "First invented abstract.")
            self.assertEqual(back[0]["affiliation"], "Lab, " + ADDRESS_A)
            self.assertNotIn("abstract", back[2])

    def test_without_kept_text_the_rows_are_as_written(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp) / "catalog"
            write(catalog / "papers.jsonl", PAPERS)
            self.assertEqual(public_record.read_papers(catalog), PAPERS)

    def test_a_copy_is_told_apart_by_the_private_publishing_script(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertTrue(public_record.is_public_copy(Path(tmp)))
            (Path(tmp) / "site").mkdir()
            (Path(tmp) / "site" / "publish.py").write_text("", encoding="utf-8")
            self.assertFalse(public_record.is_public_copy(Path(tmp)))

    def test_the_check_finds_an_abstract_or_an_address_in_any_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp) / "catalog"
            write(catalog / "papers.jsonl", [{"id": "pmid:1", "title": "One"}])
            write(catalog / "trials.jsonl", [{"nct_id": "NCT1", "contacts": "Write to " + ADDRESS_A}])
            write(catalog / "grants.jsonl", [{"core_project_num": "R01", "abstract": "Text."}])
            found = public_record.check_catalog(catalog)
            self.assertEqual(found, ["an abstract in grants.jsonl line 1", "an email address in trials.jsonl"])
            public_record.strip_catalog(catalog)
            self.assertEqual(public_record.check_catalog(catalog), ["an email address in trials.jsonl"],
                             "an address in a field the strip does not name is still found")

    @unittest.skipUnless(public_record.is_public_copy(ROOT), "the private repository keeps its abstracts")
    def test_this_copys_catalog_holds_no_abstract_and_no_address(self):
        # In a copy of the public record: also catches text a reading pass brought into data/catalog/.
        self.assertEqual(public_record.check_catalog(ROOT / "data" / "catalog"), [])


class TheRefreshOfACopy(unittest.TestCase):
    """harvest/refresh.py, in a copy of the public record: what the strip leaves is a failure, and a failure puts
    the tree back before anything else runs."""

    def setUp(self):
        sys.path.insert(0, str(ROOT / "site"))
        import refresh
        self.refresh = refresh
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        write(self.root / "data" / "catalog" / "papers.jsonl", PAPERS)

    def test_an_address_the_strip_does_not_name_stops_a_copys_refresh(self):
        write(self.root / "data" / "catalog" / "trials.jsonl", [{"nct_id": "NCT1", "contacts": "Write to " + ADDRESS_A}])
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            failures = self.refresh._strip_copy(self.root)
        self.assertEqual(len(failures), 1)
        self.assertIn("an email address in trials.jsonl", failures[0])

    def test_a_clean_copy_passes_and_the_private_repository_is_left_as_it_is(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(self.refresh._strip_copy(self.root), [])
        self.assertNotIn('"abstract"', (self.root / "data" / "catalog" / "papers.jsonl").read_text(encoding="utf-8"))
        private = self.root / "private"
        write(private / "data" / "catalog" / "papers.jsonl", PAPERS)
        (private / "site").mkdir()
        (private / "site" / "publish.py").write_text("", encoding="utf-8")
        self.assertEqual(self.refresh._strip_copy(private), [])
        self.assertEqual(read(private / "data" / "catalog" / "papers.jsonl"), PAPERS)

    def test_a_failure_of_the_strip_puts_the_tree_back_and_skips_the_site(self):
        r = self.refresh
        with mock.patch.object(r, "_steps", return_value=([], [])), \
                mock.patch.object(r, "snapshot", return_value={}), \
                mock.patch.object(r, "refreshed", return_value=True), \
                mock.patch.object(r, "guards", return_value=[]), \
                mock.patch.object(r, "_strip_copy", return_value=["an email address in trials.jsonl"]), \
                mock.patch.object(r, "_site_checks") as site, \
                mock.patch.object(r, "_finish") as finish, \
                mock.patch.object(r, "restore") as restore, \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = r._refresh(self.root, self.root, frozenset(), True)
        self.assertEqual(code, r.EXIT_GUARD)
        restore.assert_called_once_with(self.root)
        site.assert_not_called()
        finish.assert_not_called()


class TheFirstStepsInACopy(unittest.TestCase):
    """A fresh copy of the public record has no raw downloads and no abstracts. A step that needs them stops and
    says why, instead of writing empty tables or crashing."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_derive_stops_without_the_openalex_download_and_writes_nothing(self):
        import derive
        catalog = self.root / "data" / "catalog"
        write(catalog / "papers.jsonl", PAPERS)
        (catalog / "centers.json").write_text('{"kept": true}', encoding="utf-8")
        (self.root / "data" / "raw" / "openalex").mkdir(parents=True)
        with mock.patch.object(derive, "RAW", self.root / "data" / "raw"), \
                mock.patch.object(derive, "CATALOG", catalog), self.assertRaises(SystemExit) as stop:
            derive.main()
        self.assertIn("OpenAlex", str(stop.exception))
        self.assertEqual((catalog / "centers.json").read_text(encoding="utf-8"), '{"kept": true}')

    def test_derive_needs_the_main_openalex_query_not_only_the_skin_query(self):
        # extras.py writes the small skin query's pages into the same folder. With only those, the centers table
        # would be built from a few hundred works and show a count far too small.
        import derive
        catalog = self.root / "data" / "catalog"
        write(catalog / "papers.jsonl", PAPERS)
        folder = self.root / "data" / "raw" / "openalex"
        folder.mkdir(parents=True)
        (folder / "page_skin_0000.json.gz").write_bytes(b"")
        quiet = {name: mock.DEFAULT for name in ("openalex_institutions", "case_rows", "centers", "cases", "whats_new")}
        with mock.patch.object(derive, "RAW", self.root / "data" / "raw"), mock.patch.object(derive, "CATALOG", catalog), \
                mock.patch.multiple(derive, **quiet) as stand_ins:
            with self.assertRaises(SystemExit) as stop:
                derive.main()
            self.assertEqual(str(stop.exception), derive.NO_OPENALEX)
            stand_ins["centers"].assert_not_called()
            (folder / "page_0000.json.gz").write_bytes(b"")
            derive.main()
            stand_ins["centers"].assert_called_once()

    def test_a_reading_pass_in_a_copy_waits_for_its_first_refresh(self):
        # A copy's catalog as exported: no abstracts, and no data/catalog_text/ before the first refresh.
        import prep_reading
        write(self.root / "data" / "catalog" / "papers.jsonl", public_record.strip_rows("papers.jsonl", PAPERS)[0])
        out = self.root / "batches"
        with mock.patch.object(prep_reading, "CATALOG", self.root / "data" / "catalog"), \
                self.assertRaises(SystemExit) as stop:
            prep_reading.main(out, new_only=False)
        self.assertIn("harvest/refresh.py", str(stop.exception))
        self.assertFalse(out.exists())


# A case report invented for the tests below, as its row of papers.jsonl reads in a copy of the public record: no
# abstract in the row. Its text is in data/catalog_text/ only when this copy's harvest returned the work.
def case_paper(ident, **changes):
    row = {"id": ident, "former_ids": [], "pmid": None, "doi": None, "year": 2030, "journal": "Invented journal",
           "language": "en", "title": "Myoepithelial carcinoma of the parotid gland: a case invented for a test (%s)" % ident,
           "tier": "core", "is_case_report": True, "is_animal": False, "named_in_title": True, "sites": ["salivary"],
           "has_abstract": True, "is_oa": False, "focus": "other", "openalex_id": None}
    row.update(changes)
    return row


# What derive.py found in the kept work's text at an earlier harvest, and what a reading pass put in beside it.
EARLIER_ROW = {"id": "pmid:910002", "pmid": "910002", "doi": None, "year": 2030, "journal": "Invented journal",
               "language": "en", "title": "An older title invented for a test", "country": "Japan",
               "age": 61, "age_unit": "year", "age_years": 61, "sex": "F", "site": "Parotid gland",
               "site_group": "salivary", "child": False, "treatments": ["surgery", "radiotherapy"],
               "events": ["recurrence"], "follow_up_months": 24, "genes": ["EWSR1"], "has_abstract": True,
               "is_oa": False, "focus": "other", "read": False, "status": None}


class CasesWithoutTheirText(unittest.TestCase):
    """A copy of the public record holds a work's abstract only when its own harvest returned the work. A work the
    harvest did not return is kept with its earlier row, and in a copy that has never held its text the abstract
    is nowhere. What was found in that text at an earlier harvest is kept: a case is never derived again from no
    text, which would say less about it than its paper does."""

    def setUp(self):
        import derive
        self.derive = derive
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.catalog = Path(tmp.name) / "data" / "catalog"
        write(self.catalog / "cases.jsonl", [EARLIER_ROW])
        self.papers = [
            # Returned by this harvest: its text is held.
            case_paper("pmid:910001", abstract="A 45-year-old woman had a recurrence after excision. "
                                               "Invented for a test."),
            # Kept, not returned, now under a DOI: found through the id its earlier row was written under.
            case_paper("doi:10.5555/kept", former_ids=["pmid:910002"], pmid="910002", doi="10.5555/kept",
                       openalex_id="W910002"),
        ]

    def cases(self, inst_by_work=None):
        with mock.patch.object(self.derive, "CATALOG", self.catalog), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.derive.cases(self.papers, inst_by_work or {})
        return {r["id"]: r for r in read(self.catalog / "cases.jsonl")}

    def test_a_case_without_its_text_keeps_what_its_text_gave(self):
        rows = self.cases()
        self.assertEqual(rows["pmid:910001"]["age"], 45)
        self.assertEqual(rows["pmid:910001"]["events"], ["recurrence"])
        kept = rows["doi:10.5555/kept"]
        for field in ("country", "age", "age_unit", "age_years", "sex", "child", "treatments", "events",
                      "follow_up_months", "genes"):
            self.assertEqual(kept[field], EARLIER_ROW[field], field)
        # What does not come from the text is this harvest's.
        self.assertEqual((kept["doi"], kept["title"]), ("10.5555/kept", self.papers[1]["title"]))
        # The fields a reading put in are left to merge_reading.py, which puts them back as for any row.
        self.assertNotIn("read", kept)
        self.assertEqual(set(kept), set(rows["pmid:910001"]))

    def test_a_case_whose_openalex_record_is_in_this_harvest_takes_its_country_from_it(self):
        kept = self.cases({"W910002": ({"An institute invented for a test": ("DE", "education")}, "DE")})["doi:10.5555/kept"]
        self.assertEqual(kept["country"], "Germany")
        self.assertEqual(kept["age"], EARLIER_ROW["age"])

    def test_a_case_without_its_text_or_an_earlier_row_stops_derive_and_writes_nothing(self):
        # Every case a copy holds is in the cases.jsonl it was exported with, and a work's filters do not change
        # while it is not returned, so a case with neither its text nor an earlier row means something is wrong.
        # Leaving it out would drop it from the registry for good: each later run reads the shorter file.
        self.papers.append(case_paper("pmid:910003"))
        before = (self.catalog / "cases.jsonl").read_bytes()
        with self.assertRaises(SystemExit) as stop:
            self.cases()
        self.assertIn("pmid:910003", str(stop.exception))
        self.assertIn("Nothing was written", str(stop.exception))
        self.assertEqual((self.catalog / "cases.jsonl").read_bytes(), before)
        # Run as the command, it stops before the centers table too.
        write(self.catalog / "papers.jsonl", self.papers)
        raw = self.catalog.parent / "raw"
        (raw / "openalex").mkdir(parents=True)
        (raw / "openalex" / "page_0000.json.gz").write_bytes(gzip.compress(b'{"results": []}'))
        with mock.patch.object(self.derive, "CATALOG", self.catalog), mock.patch.object(self.derive, "RAW", raw), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()), \
                self.assertRaises(SystemExit):
            self.derive.main()
        self.assertEqual(sorted(x.name for x in self.catalog.iterdir()), ["cases.jsonl", "papers.jsonl"])
        self.assertEqual((self.catalog / "cases.jsonl").read_bytes(), before)

    def test_a_kept_row_takes_its_reading_back(self):
        import merge_reading
        self.cases()
        reading = {"id": "doi:10.5555/kept", "age": 62, "age_unit": "year", "sex": "F",
                   "status_at_last_follow_up": "alive without disease"}
        with mock.patch.object(merge_reading, "CATALOG", self.catalog), contextlib.redirect_stderr(io.StringIO()):
            merged = {r["id"]: r for r in merge_reading.cases([reading])}
        self.assertTrue(merged["doi:10.5555/kept"]["read"])
        self.assertEqual(merged["doi:10.5555/kept"]["age"], 62)
        self.assertFalse(merged["pmid:910001"]["read"])


if __name__ == "__main__":
    unittest.main()
