"""A quarterly reading pass offers a reader only what is new, and merges what the readers wrote safely.

harvest/prep_reading.py --new writes batches only for what no reader has been given; harvest/merge_reading.py
checks a pass against the manifest prep_reading.py wrote beside the batches, adds the readers' files to
data/read/ beside the earlier ones, records the offer and the pass, and rebuilds the catalog's reading files.
Given data/read itself, it only rebuilds. Every work, trial and date here is invented, except in the last test,
which reads this repository's committed readings without writing anything into the repository.
"""

import contextlib
import gzip
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, build

sys.path.insert(0, str(ROOT / "harvest"))
sys.path.insert(0, str(ROOT / "site"))

import common  # noqa: E402
import merge_reading  # noqa: E402
import pages  # noqa: E402
import prep_reading  # noqa: E402
import reading  # noqa: E402

DAY, LATER = "2031-02-11", "2031-05-12"
SEED = {"date": "2031-01-05", "read": {"cases": 1}}


def paper(ident, *, abstract="An abstract invented for a test.", case=True, skin=False, pmcid=None):
    return {"id": ident, "former_ids": [], "tier": "core", "is_animal": False, "has_abstract": True,
            "abstract": abstract, "focus": "primary" if skin else "other", "named_in_title": skin, "pmcid": pmcid,
            "year": 2030, "title": "A work invented for a test (%s)" % ident, "is_case_report": case, "cited_by": 0,
            "doi": None, "is_oa": False, "oa_url": None}


def trial(nct):
    return {"nct_id": nct, "former_ids": [], "status": "RECRUITING", "study_type": "INTERVENTIONAL",
            "names_myoepithelial": True, "title": "A trial invented for a test", "start": "2030-01", "summary": "",
            "interventions": ["an invented drug"], "phases": [], "conditions": [], "countries": [], "eligibility": ""}


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8")


def read_jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def world(root):
    """A catalog of two case reports (one naming a drug), a skin paper held in full text and an open trial."""
    catalog, read, fulltext = root / "catalog", root / "read", root / "fulltext"
    papers = [paper("pmid:900001", abstract="Treated with doxorubicin, invented for a test."), paper("pmid:900002"),
              paper("pmid:900003", skin=True, pmcid="PMC9000003", case=False)]
    write_jsonl(catalog / "papers.jsonl", papers)
    write_jsonl(catalog / "trials.jsonl", [trial("NCT90000021")])
    write_jsonl(catalog / "cases.jsonl", [{"id": p["id"], "year": 2030, "title": p["title"]} for p in papers[:2]])
    fulltext.mkdir()
    (fulltext / "PMC9000003.xml.gz").write_bytes(gzip.compress(b"<article><body><p>Invented.</p></body></article>"))
    read.mkdir()
    (read / reading.READING_LOG).write_text(json.dumps([SEED]), encoding="utf-8")
    return catalog, read, fulltext


@contextlib.contextmanager
def at(root):
    """Point both commands at the folders of world(root), and keep their output out of the test log."""
    catalog, read, fulltext = root / "catalog", root / "read", root / "fulltext"
    out = io.StringIO()
    with mock.patch.object(prep_reading, "CATALOG", catalog), mock.patch.object(prep_reading, "FULLTEXT", fulltext), \
            mock.patch.object(prep_reading, "READ", read), mock.patch.object(merge_reading, "CATALOG", catalog), \
            mock.patch.object(merge_reading, "READ", read), \
            mock.patch.object(merge_reading, "SUMMARY", root / "verification-summary.md"), \
            contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        yield out


def read_all(batch, date):
    """What the readers of a quarterly batch folder write: one record for each item they were given."""
    manifest = json.loads((batch / "manifest.json").read_text(encoding="utf-8"))
    rows = {"cases": [{"id": i, "age": 40, "age_unit": "year", "sex": "F"} for i in manifest["cases"]],
            "trials": [{"nct_id": i, "accepts": "names myoepithelial carcinoma"} for i in manifest["trials"]],
            "drugs": [{"id": i, "regimen": "an invented regimen"} for i in manifest["drugs"]],
            "skin_fulltext": [{"id": i, "age": 50} for i in manifest["skin_fulltext"]]}
    for kind, kind_rows in rows.items():
        if manifest[kind]:
            write_jsonl(batch / ("%s_%s.jsonl" % (merge_reading.READINGS[kind][0], date)), kind_rows)
    return manifest


def snapshot(*folders):
    return {p: p.read_bytes() for folder in folders for p in sorted(folder.rglob("*")) if p.is_file()}


class QuarterlyPass(unittest.TestCase):

    def test_new_only_offers_nothing_twice(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, read, fulltext = world(root)
            with at(root):
                first = prep_reading.main(root / "first", new_only=True)
                read_all(root / "first", DAY)
                merge_reading.main(root / "first", DAY)
            self.assertEqual(first, {"cases": ["pmid:900001", "pmid:900002"], "trials": ["NCT90000021"],
                                     "drugs": ["pmid:900001", "NCT90000021"], "skin_fulltext": ["pmid:900003"]})
            # A later harvest adds one case report.
            papers = read_jsonl(catalog / "papers.jsonl") + [paper("pmid:900004")]
            write_jsonl(catalog / "papers.jsonl", papers)
            cases = read_jsonl(catalog / "cases.jsonl") + [{"id": "pmid:900004", "year": 2030, "title": "Invented"}]
            write_jsonl(catalog / "cases.jsonl", cases)
            with at(root):
                second = prep_reading.main(root / "second", new_only=True)
            self.assertEqual(second, {"cases": ["pmid:900004"], "trials": [], "drugs": [], "skin_fulltext": []})
            self.assertEqual(json.loads((root / "second" / "manifest.json").read_text(encoding="utf-8")), second)
            self.assertEqual([r["id"] for r in read_jsonl(root / "second" / "cases_batch_1.jsonl")], ["pmid:900004"])
            # Only the kinds with something new get a batch.
            self.assertEqual(sorted(p.name for p in (root / "second").iterdir()), ["cases_batch_1.jsonl", "manifest.json"])

    def test_a_work_whose_text_is_not_held_is_not_handed_out_and_does_not_wait(self):
        # In a copy of the public record a case report its harvest did not return is kept, abstract and all on the
        # record (has_abstract), but its text is not held in this copy: there is nothing to give a reader.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, read, fulltext = world(root)
            kept = paper("pmid:900005", abstract="Treated with doxorubicin and stained for S-100 and calponin in "
                                                 "4 of 5, a mimic, invented for a test.", case=True)
            del kept["abstract"]
            # Also kept without its abstract, but held in full text, as fulltext.py downloads it for any work: the
            # skin reader, who reads the full text, is given it. It is not a work with no text.
            kept_skin = paper("pmid:900006", skin=True, pmcid="PMC9000006", case=False)
            del kept_skin["abstract"]
            (fulltext / "PMC9000006.xml.gz").write_bytes(gzip.compress(b"<article><body><p>Invented.</p></body></article>"))
            # Held in full text too, but not a skin work: the skin reader does not take it, and every other reader
            # reads the abstract, which is not here. No reader is given it, so it is counted.
            kept_held = paper("pmid:900007", pmcid="PMC9000007", case=True)
            del kept_held["abstract"]
            (fulltext / "PMC9000007.xml.gz").write_bytes(gzip.compress(b"<article><body><p>Invented.</p></body></article>"))
            write_jsonl(catalog / "papers.jsonl", read_jsonl(catalog / "papers.jsonl") + [kept, kept_skin, kept_held])
            write_jsonl(catalog / "cases.jsonl", read_jsonl(catalog / "cases.jsonl")
                        + [{"id": "pmid:900005", "year": 2030, "title": kept["title"]}])
            with at(root) as said:
                new = prep_reading.main(root / "new", new_only=True)
            self.assertEqual(new["cases"], ["pmid:900001", "pmid:900002"])
            self.assertNotIn("pmid:900005", new["drugs"])
            self.assertEqual(new["skin_fulltext"], ["pmid:900003", "pmid:900006"])
            lines = [x for x in said.getvalue().splitlines() if x.startswith("not handed to a reader:")]
            self.assertEqual(len(lines), 1, said.getvalue())
            self.assertIn(": 2 core works (naming the disease, on human patients) whose abstract is on record but not "
                          "held here, and that the skin reader does not take in full text (2 of them case reports)", lines[0])
            self.assertEqual([p["id"] for p in reading.unreadable(read_jsonl(catalog / "papers.jsonl"),
                                                                  reading.held(fulltext))], ["pmid:900005", "pmid:900007"])
            self.assertNotIn("pmid:900007", reading.backlog(catalog, read, fulltext)["cases"])
            self.assertNotIn("pmid:900005", reading.backlog(catalog, read, fulltext)["cases"])
            # A cited source whose text is not held cannot be checked from its abstract either: it is left out of
            # the verification batch, where an empty abstract would read as a paper that has none.
            refs = {"invented_kept": "pmid:900005", "invented_held": "pmid:900001", "invented_full": "pmid:900007"}
            with at(root) as said, mock.patch.dict(build.C.REFS, refs, clear=True):
                full = prep_reading.main(root / "full")
            self.assertFalse([k for k, ids in full.items() if "pmid:900005" in ids])
            verify = json.loads((root / "full" / "verify_input.json").read_text(encoding="utf-8"))
            # A cited source held only in full text stays: its checker is given the full text.
            self.assertEqual(sorted(c["id"] for c in verify), ["pmid:900001", "pmid:900007"])
            held_in_full = next(c for c in verify if c["id"] == "pmid:900007")
            self.assertTrue(held_in_full["full_text_file"])
            # Its abstract is on record but not here: the entry says so, so it is never read as a paper without one.
            self.assertIs(held_in_full["abstract_not_held"], True)
            self.assertNotIn("abstract_not_held", next(c for c in verify if c["id"] == "pmid:900001"))
            lines = [x for x in said.getvalue().splitlines() if x.startswith("not handed to a reader:")]
            self.assertEqual(len(lines), 1, said.getvalue())
            self.assertIn("1 cited source with neither its abstract nor its full text here, left out of the "
                          "verification batch", lines[0])

    def test_nothing_new_writes_no_batches(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, read, fulltext = world(root)
            reading.record_offer(read, reading.candidates(catalog, fulltext), DAY)
            with at(root) as said:
                manifest = prep_reading.main(root / "batches", new_only=True)
            self.assertEqual(manifest, {kind: [] for kind in reading.KINDS})
            self.assertFalse((root / "batches").exists())
            self.assertIn("Nothing new to read", said.getvalue())

    def test_a_reading_outside_the_manifest_is_refused(self):
        def stray_id(batch):
            rows = read_jsonl(batch / ("cases_read_%s.jsonl" % DAY))
            write_jsonl(batch / ("cases_read_%s.jsonl" % DAY), rows + [{"id": "pmid:900099", "age": 1}])

        def unparseable(batch):
            with open(batch / ("trials_read_%s.jsonl" % DAY), "a", encoding="utf-8") as fh:
                fh.write("{not json\n")

        def missing(batch):
            (batch / ("drugs_read_%s.jsonl" % DAY)).unlink()

        def unknown_file(batch):
            write_jsonl(batch / ("skin_fulltext_read_%s.jsonl" % DAY), [{"id": "pmid:900003"}])

        def stains_in_a_quarterly_pass(batch):
            write_jsonl(batch / ("stains_read_%s.jsonl" % DAY), [{"id": "pmid:900001", "marker": "S100"}])

        def cut_short(batch):
            rows = read_jsonl(batch / ("cases_read_%s.jsonl" % DAY))
            write_jsonl(batch / ("cases_read_%s.jsonl" % DAY), rows[:1])

        def named_for_another_day(batch):
            (batch / ("trials_read_%s.jsonl" % DAY)).rename(batch / "trials_read_2031-02-10.jsonl")

        def no_manifest(batch):
            (batch / "manifest.json").unlink()

        def manifest_of_another_shape(batch):
            manifest = json.loads((batch / "manifest.json").read_text(encoding="utf-8"))
            (batch / "manifest.json").write_text(json.dumps(dict(manifest, essays=[])), encoding="utf-8")

        for name, spoil in (("an id not in the manifest", stray_id), ("a line that does not parse", unparseable),
                            ("a kind offered and not read", missing), ("a file no kind is named by", unknown_file),
                            ("a kind the manifest does not offer", stains_in_a_quarterly_pass),
                            ("a reading cut short", cut_short), ("a file named for another day", named_for_another_day),
                            ("no manifest", no_manifest), ("a manifest that is not ids by kind", manifest_of_another_shape)):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                catalog, read, fulltext = world(root)
                batch = root / "batch"
                with at(root):
                    prep_reading.main(batch, new_only=True)
                read_all(batch, DAY)
                spoil(batch)
                before = snapshot(catalog, read)
                with at(root), self.assertRaises(SystemExit):
                    merge_reading.main(batch, DAY)
                self.assertEqual(snapshot(catalog, read), before)
                self.assertFalse((root / "verification-summary.md").exists())

    def test_a_second_pass_adds_files_and_keeps_the_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, read, fulltext = world(root)
            # The first reading on record, in undated files: a numbered case batch, and two stain rows for one work.
            write_jsonl(read / "cases_read_3.jsonl", [{"id": "pmid:900001", "age": 50, "age_unit": "year"}])
            write_jsonl(read / "stains_read.jsonl", [{"id": "pmid:900001", "marker": "S100"},
                                                     {"id": "pmid:900002", "marker": "p63"},
                                                     {"id": "pmid:900001", "marker": "SOX10"}])
            first = snapshot(read)
            batch = root / "batch"
            with at(root):
                prep_reading.main(batch, new_only=True)
                # The rules offer pmid:900001 again, as nothing recorded it as offered.
                read_all(batch, DAY)
                write_jsonl(batch / ("cases_read_%s.jsonl" % DAY), [{"id": "pmid:900001", "age": 51, "age_unit": "year"},
                                                                    {"id": "pmid:900002", "age": 60, "age_unit": "year"}])
                merge_reading.main(batch, DAY)
            # The dated pass is later than the undated one, though its name sorts before cases_read_3.jsonl.
            ages = {c["id"]: c["age"] for c in read_jsonl(catalog / "cases.jsonl")}
            self.assertEqual(ages, {"pmid:900001": 51, "pmid:900002": 60})
            # A second pass the same day reads stains again for one work.
            stains = root / "stains"
            stains.mkdir()
            (stains / "manifest.json").write_text(json.dumps({"stains": ["pmid:900001"]}), encoding="utf-8")
            write_jsonl(stains / ("stains_read_%s.jsonl" % DAY), [{"id": "pmid:900001", "marker": "calponin"}])
            with at(root):
                merge_reading.main(stains, DAY)
            # Its one row replaces both earlier rows of that work, and leaves the other work's row.
            self.assertEqual([(r["id"], r["marker"]) for r in read_jsonl(catalog / "stains.jsonl")],
                             [("pmid:900002", "p63"), ("pmid:900001", "calponin")])
            self.assertTrue((read / ("stains_read_%s_2.jsonl" % DAY)).exists())
            self.assertEqual({p: b for p, b in snapshot(read).items() if p in first and p.name != reading.READING_LOG},
                             {p: b for p, b in first.items() if p.name != reading.READING_LOG})
            log = reading.reading_log(read)
            self.assertEqual([e["date"] for e in log], [SEED["date"], DAY, DAY])
            self.assertEqual(log[-1]["read"], {"stains": 1})
            # The changes page gives each pass of the day its own line.
            self.assertEqual([d for d, _ in pages.reading_entries(log, build)], [DAY, DAY])
            # Building again from data/read alone gives the same catalog, and writes nothing into data/read.
            built, kept = snapshot(catalog), snapshot(read)
            with at(root):
                merge_reading.main(read)
            self.assertEqual((snapshot(catalog), snapshot(read)), (built, kept))

    def test_merging_appends_to_the_reading_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, read, fulltext = world(root)
            batch = root / "batch"
            with at(root):
                prep_reading.main(batch, new_only=True)
                read_all(batch, LATER)
                merge_reading.main(batch, LATER)
            log = json.loads((read / reading.READING_LOG).read_text(encoding="utf-8"))
            self.assertEqual(log, [SEED, {"date": LATER, "read": {"cases": 2, "trials": 1, "drugs": 2, "skin_fulltext": 1}}])
            self.assertEqual(reading.log_fault(log[-1]), "")
            self.assertEqual(reading.backlog(catalog, read, fulltext), {kind: [] for kind in reading.KINDS})
            self.assertEqual(sorted(p.name for p in read.glob("*_read_*.jsonl")),
                             ["cases_read_%s.jsonl" % LATER, "drugs_read_%s.jsonl" % LATER,
                              "skin_read_%s.jsonl" % LATER, "trials_read_%s.jsonl" % LATER])
            # The readers' files are kept as they wrote them.
            self.assertEqual((read / ("cases_read_%s.jsonl" % LATER)).read_bytes(),
                             (batch / ("cases_read_%s.jsonl" % LATER)).read_bytes())
            self.assertEqual([r["nct_id"] for r in read_jsonl(catalog / "trials_read.jsonl")], ["NCT90000021"])
            # The same command run again adds nothing, and the same folder under another date is refused.
            before = snapshot(catalog, read)
            with at(root):
                merge_reading.main(batch, LATER)
            self.assertEqual(snapshot(catalog, read), before)
            for name in list(batch.glob("*_read_*.jsonl")):
                name.rename(batch / name.name.replace(LATER, "2031-06-01"))
            with at(root), self.assertRaises(SystemExit):
                merge_reading.main(batch, "2031-06-01")
            self.assertEqual(snapshot(catalog, read), before)

    def test_a_pass_dated_before_the_newest_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, read, fulltext = world(root)
            batch = root / "batch"
            with at(root):
                prep_reading.main(batch, new_only=True)
            # SEED, the newest pass on record, is of 2031-01-05.
            read_all(batch, "2031-01-04")
            before = snapshot(catalog, read)
            with at(root), self.assertRaises(SystemExit):
                merge_reading.main(batch, "2031-01-04")
            self.assertEqual(snapshot(catalog, read), before)

    def test_an_interrupted_merge_is_finished_by_running_it_again(self):
        real = common._write_whole

        def merged_world(tmp, stop_at=None):
            """What data/read and the catalog of world() hold after one pass, and the files the merge wrote,
            in order. With stop_at, the stop_at-th write of the merge fails, and the same command is run again."""
            root = Path(tmp)
            catalog, read, fulltext = world(root)
            batch = root / "batch"
            with at(root):
                prep_reading.main(batch, new_only=True)
            read_all(batch, DAY)
            written = []

            def counted(path, write):
                written.append(path.name)
                if len(written) == stop_at:
                    raise OSError("a write invented to fail")
                return real(path, write)
            with at(root), mock.patch.object(common, "_write_whole", counted):
                if stop_at:
                    with self.assertRaises(OSError):
                        merge_reading.main(batch, DAY)
                else:
                    merge_reading.main(batch, DAY)
            if stop_at:
                with at(root):
                    merge_reading.main(batch, DAY)
            return {p.relative_to(root): b for p, b in snapshot(catalog, read).items()}, written

        with tempfile.TemporaryDirectory() as tmp:
            whole, writes = merged_world(tmp)
        # Every kind of write is in the merge: the readers' files, the log, the offer and the catalog.
        self.assertLessEqual({"cases_read_%s.jsonl" % DAY, reading.READING_LOG, reading.OFFERED, "cases.jsonl"},
                             set(writes))
        for stop_at, name in enumerate(writes, 1):
            with self.subTest(stopped_at=name), tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(merged_world(tmp, stop_at)[0], whole)

    def test_a_merge_killed_part_way_is_left_out_until_it_is_run_again(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog, read, fulltext = world(root)
            batch = root / "batch"
            with at(root):
                prep_reading.main(batch, new_only=True)
            read_all(batch, DAY)
            before = snapshot(catalog)
            # A merge killed after it placed two of the readers' files, before the log entry.
            for name in ("cases_read_%s.jsonl" % DAY, "trials_read_%s.jsonl" % DAY):
                shutil.copyfile(batch / name, read / name)
            with at(root) as said:
                merge_reading.main(read)
            self.assertEqual(snapshot(catalog), before)
            self.assertIn("cases_read_%s.jsonl is left out" % DAY, said.getvalue())
            # Another folder cannot be merged over it.
            other = root / "other"
            other.mkdir()
            (other / "manifest.json").write_text(json.dumps({"stains": ["pmid:900001"]}), encoding="utf-8")
            write_jsonl(other / ("stains_read_%s.jsonl" % DAY), [{"id": "pmid:900001"}])
            kept = snapshot(catalog, read)
            with at(root) as said, self.assertRaises(SystemExit):
                merge_reading.main(other, DAY)
            self.assertEqual(snapshot(catalog, read), kept)
            self.assertIn("Run that merge again", said.getvalue())
            # The same command finishes it.
            with at(root):
                merge_reading.main(batch, DAY)
            self.assertEqual([e["date"] for e in reading.reading_log(read)], [SEED["date"], DAY])
            self.assertEqual(reading.backlog(catalog, read, fulltext), {kind: [] for kind in reading.KINDS})
            self.assertEqual(len(list(read.glob("*_read_%s*.jsonl" % DAY))), 4)

    def test_every_kind_the_log_records_has_words_on_the_changes_page(self):
        self.assertLessEqual(set(merge_reading.LOGGED), set(pages.READ_KINDS))
        self.assertLessEqual(set(reading.KINDS), set(merge_reading.LOGGED))


class CommittedReadings(unittest.TestCase):

    def test_the_committed_readings_rebuild_the_committed_catalog(self):
        read = ROOT / "data" / "read"
        kept = snapshot(read)
        with tempfile.TemporaryDirectory() as tmp:
            catalog, summary = Path(tmp) / "catalog", Path(tmp) / "verification-summary.md"
            shutil.copytree(ROOT / "data" / "catalog", catalog)
            shutil.copyfile(ROOT / "notes" / "verification-summary.md", summary)
            with mock.patch.object(merge_reading, "CATALOG", catalog), mock.patch.object(merge_reading, "READ", read), \
                    mock.patch.object(merge_reading, "SUMMARY", summary), contextlib.redirect_stdout(io.StringIO()), \
                    contextlib.redirect_stderr(io.StringIO()):
                merge_reading.main(read)
            for path in sorted((ROOT / "data" / "catalog").iterdir()):
                self.assertEqual((catalog / path.name).read_bytes(), path.read_bytes(), path.name)
            self.assertEqual(summary.read_bytes(), (ROOT / "notes" / "verification-summary.md").read_bytes())
        self.assertEqual(snapshot(read), kept)


if __name__ == "__main__":
    unittest.main()
