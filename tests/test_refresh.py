"""A refresh downloads every source again, rebuilds the catalog, checks it and says what changed.

harvest/refresh.py runs the harvest steps in order. It stops, and puts the working tree back as it
was, when a work or a trial is no longer in the catalog under any id it has had, when a required
source was not downloaded again, or when a source returned noticeably fewer records than last time.
Otherwise it writes a report of what changed and STATUS.md.

The checks and the report run here on small catalogs cut from the real one: the records of
tests/dry_run_fixture.json (real identifiers and titles, invented abstracts) and one invented skin
case. The whole command runs on temporary git repositories whose steps are stand-ins that download
nothing. No test touches the network or this repository's files.
"""

import contextlib
import copy
import datetime
import gzip
import hashlib
import io
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

from tests.helpers import ROOT, build

sys.path.insert(0, str(ROOT / "harvest"))
sys.path.insert(0, str(ROOT / "site"))

import build_catalog  # noqa: E402
import common  # noqa: E402
import ctgov  # noqa: E402
import derive  # noqa: E402
import extras  # noqa: E402
import og_card  # noqa: E402
import pages_more  # noqa: E402
import prep_reading  # noqa: E402
import public_record  # noqa: E402
import reading  # noqa: E402
import refresh  # noqa: E402

# The private repository carries site/publish.py and the refresh runs its check; the public record carries
# neither. The stand-in repositories below are built like the folder the tests run in.
PUBLISH_CHECK = (ROOT / "site" / "publish.py").is_file()
if PUBLISH_CHECK:
    import publish  # noqa: E402

FIXTURE = json.loads((Path(__file__).resolve().parent / "dry_run_fixture.json").read_text(encoding="utf-8"))
BEFORE, AFTER = FIXTURE["previous_harvest"], FIXTURE["harvest"]
# The run under test starts on the day of the harvest, before anything is downloaded.
STARTED = AFTER + "T09:00:00Z"

PAIR = FIXTURE["reidentified"][2]          # a work whose PubMed ID changed
GONE = FIXTURE["not_returned"][1]          # a core work no index returns any more
VANISHED = FIXTURE["abstract_vanished"][0]
TRIALS = FIXTURE["trials"]["previous"]
NEW_TRIAL = FIXTURE["trials"]["new"]
# A work invented for these tests: a skin case report held in full text, which every reading rule but
# the drug rule picks up. Its identifiers are invented too.
SKIN_CASE = {"pmid": None, "doi": "10.5555/myo.skin.1", "pmcid": "PMC555001",
             "title": "Cutaneous myoepithelial carcinoma of the forearm: a case report invented for a test",
             "abstract": "Invented for a test. A case report of a cutaneous myoepithelial carcinoma of the skin.",
             "authors": ["Tester A"], "journal": "Invented journal", "year": 2025, "sources": ["pubmed"]}
# Each required source says it returned this many records last time. An invented number.
RETURNED = 1000


@contextlib.contextmanager
def quiet():
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        yield out


def write_jsonl(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8")


def read_jsonl(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def write_json(path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, sort_keys=True), encoding="utf-8")


def finished(rec):
    return build_catalog.finish(copy.deepcopy(rec))


def case_row(rec):
    """A row of the case registry, as derive.py writes one, for a finished work."""
    return {"id": rec["id"], "year": rec["year"], "title": rec["title"]}


def with_drug(rec):
    """A fixture work whose invented abstract also names a drug."""
    return dict(rec, abstract=rec["abstract"] + " Treatment with doxorubicin is described.")


NEW = [with_drug(FIXTURE["new"][0]["record"])] + [x["record"] for x in FIXTURE["new"][1:]]


def trial(rec, **changes):
    """A fixture trial with the fields the reading rules and the reading batches read."""
    full = {"study_type": "INTERVENTIONAL", "former_ids": [], "start": "", "summary": "", "interventions": [],
            "phases": [], "conditions": [], "countries": [], "eligibility": "", "sponsor": ""}
    return {**full, **rec, **changes}


def query_of(source, n, fetched_at, got=None):
    """query.json in the shape each harvester writes it: the index said n records matched, and got were
    downloaded. With got None the download count is left out, as in every query.json written before the
    harvesters recorded it (OpenAlex always did, as "fetched")."""
    if source in ("pubmed", "europepmc"):
        query = {"query": "an invented query", "count": n, "fetched_at": fetched_at}
        if got is not None:
            query["downloaded"] = got
        return query
    got_ = n if got is None else got
    if source == "openalex":
        return {"complete": True, "fetched_at": fetched_at,
                "queries": {"first": {"query": "invented", "matched": n - n // 3, "fetched": got_ - got_ // 3},
                            "second": {"query": "invented", "matched": n // 3, "fetched": got_ // 3}}}
    query = {"fetched_at": fetched_at, "searches": {"first": n - n // 2, "second": n // 2}}
    if got is not None:
        query["downloaded"] = {"first": got - got // 2, "second": got // 2}
    return query


def set_source(root, source, n=RETURNED, fetched_at=BEFORE + "T15:00:00Z", got=None):
    write_json(root / "data" / "raw" / source / "query.json", query_of(source, n, fetched_at, got))


def set_queries(root, source, parts, fetched_at=AFTER + "T09:05:00Z"):
    """query.json for a source with several queries: parts is label -> (matched, downloaded)."""
    if source == "openalex":
        query = {"complete": True, "queries": {label: {"query": "invented", "matched": m, "fetched": d}
                                               for label, (m, d) in parts.items()}}
    else:
        query = {"searches": {label: m for label, (m, _) in parts.items()},
                 "downloaded": {label: d for label, (_, d) in parts.items()}}
    write_json(root / "data" / "raw" / source / "query.json", dict(query, fetched_at=fetched_at))


def previous_catalog(root):
    """The catalog the harvest of BEFORE left: works cut from the real catalog (one that will come back
    under a new id, one no index will return, one whose abstract will vanish), the invented skin case,
    two trials, a reading of one of them, and the offers made to the readers from that catalog."""
    catalog, read, fulltext = root / "data" / "catalog", root / "data" / "read", root / "data" / "fulltext"
    skin = finished(SKIN_CASE)
    write_jsonl(catalog / "papers.jsonl", [finished(PAIR["old"]), finished(GONE["record"]),
                                           finished(VANISHED["before"]), skin])
    # The first trial was recruiting when the readers judged it.
    write_jsonl(catalog / "trials.jsonl", [trial(TRIALS[0], status="RECRUITING"), trial(TRIALS[1])])
    write_jsonl(catalog / "cases.jsonl", [case_row(finished(PAIR["old"])), case_row(skin)])
    write_jsonl(catalog / "trials_read.jsonl", [{"nct_id": TRIALS[0]["nct_id"], "accepts": pages_more.ACCEPT_ORDER[2][0],
                                                 "basis": "A reason invented for a test."}])
    write_jsonl(catalog / "harvest_log.jsonl", [{"date": BEFORE, "total": 4, "core": 3, "baseline": True,
                                                 "added": 4, "added_core": 3}])
    fulltext.mkdir(parents=True, exist_ok=True)
    (fulltext / ("%s.xml.gz" % SKIN_CASE["pmcid"])).write_bytes(gzip.compress(
        b'<?xml version="1.0" encoding="UTF-8"?>\n<article><body><p>Text invented for a test.</p></body></article>\n'))
    for source in refresh.REQUIRED:
        set_source(root, source)
    reading.record_offer(read, reading.candidates(catalog, fulltext), BEFORE)
    # The readers read what they were given that day: one pass, in the reading log.
    write_json(read / reading.READING_LOG, [{"date": BEFORE, "read": {"trials": 1}}])
    return skin


def harvest(root, trials=None):
    """The harvest of AFTER: the work under its new PubMed ID, the vanished abstract, four new works, and
    unless other trials are given, the first trial completed and one new trial. The case registry is
    rebuilt under the new id."""
    catalog = root / "data" / "catalog"
    skin = finished(SKIN_CASE)
    with quiet():
        build_catalog.write_catalog([PAIR["new"], VANISHED["after"], copy.deepcopy(SKIN_CASE)] + copy.deepcopy(NEW),
                                    catalog, AFTER, BEFORE)
        ctgov.write_trials(trials or [trial(t) for t in TRIALS] + [trial(NEW_TRIAL)], catalog, AFTER, BEFORE)
    write_jsonl(catalog / "cases.jsonl", [case_row(finished(PAIR["new"])), case_row(skin)])
    log = read_jsonl(catalog / "harvest_log.jsonl")
    write_jsonl(catalog / "harvest_log.jsonl", log + [dict(log[-1], date=AFTER, baseline=False)])
    for source in refresh.REQUIRED:
        set_source(root, source, fetched_at=AFTER + "T09:05:00Z")


def refreshed_root(tmp):
    """(root, before, after, report) for a catalog taken through the harvest above."""
    root = Path(tmp)
    previous_catalog(root)
    before = refresh.snapshot(root)
    harvest(root)
    after = refresh.snapshot(root)
    return root, before, after, refresh.report(before, after, root, STARTED, [])


def files(root):
    """Every file under root but the git folder, with its bytes."""
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file() and ".git" not in p.relative_to(root).parts}


# git with an identity of its own, so a test repository never depends on the machine's settings. The
# address has no dot after the @, so it is not an email address to the public record's checks.
GIT = ["git", "-c", "user.name=tests", "-c", "user.email=tests@localhost", "-c", "commit.gpgsign=false",
       "-c", "init.defaultBranch=main"]


def git(root, *args):
    return subprocess.run(GIT + ["-C", str(root)] + list(args), check=True, capture_output=True, text=True).stdout


def commit_all(root):
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "the state a run starts from")


# A stand-in for a harvester: it downloads nothing, only stamps its query.json with the time, as a
# download does. SOURCE is replaced with the source's name.
STAMP = """import datetime, json, pathlib
path = pathlib.Path(__file__).resolve().parent.parent / "data" / "raw" / "SOURCE" / "query.json"
query = json.loads(path.read_text(encoding="utf-8"))
query["fetched_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
path.write_text(json.dumps(query), encoding="utf-8")
"""
# What openalex.py prints when the daily allowance runs out at its first page: it leaves its data, exits 0, and
# its last line gives the reason (test_a_refused_openalex_run_ends_on_its_reason holds that line).
REFUSED = ("print('OpenAlex: stopped on HTTP 429 at page 1 of core_anywhere')\n"
           "print('OpenAlex: core_anywhere -> 0 of None')\n"
           "print('OpenAlex: run incomplete (stopped on HTTP 429 at page 1 of core_anywhere), existing data left "
           "untouched. Set OPENALEX_API_KEY and retry.')\n")
# A rebuild from nothing: it drops a work and writes a file the catalog did not have.
DROPS_A_WORK = """import pathlib
catalog = pathlib.Path(__file__).resolve().parent.parent / "data" / "catalog"
lines = (catalog / "papers.jsonl").read_text(encoding="utf-8").splitlines(keepends=True)
(catalog / "papers.jsonl").write_text("".join(lines[1:]), encoding="utf-8")
(catalog / "papers_changes.json").write_text("{}", encoding="utf-8")
"""


def stand_in_repo(tmp, publish_check=PUBLISH_CHECK, **steps):
    """A temporary git repository holding the previous catalog, whose steps are stand-ins: each
    required source stamps its query.json, extras.py says every part finished, and the rest do nothing.
    steps replaces the script of a named step. With publish_check it carries a stand-in site/publish.py
    (replaced by steps["publish"] when given) and sits in a folder that looks like the staas.fund checkout
    the publishing check needs; without, it is a copy of the public record."""
    publish_script = steps.pop("publish", "")
    root = Path(tmp) / "repo"
    previous_catalog(root)
    scripts = {name: STAMP.replace("SOURCE", name) if name in refresh.REQUIRED else "" for name, _ in refresh.STEPS}
    scripts["extras"] = "print(%r)\n" % (extras.RESULT + " none")
    scripts.update(steps)
    for name, script in scripts.items():
        (root / "harvest").mkdir(exist_ok=True)
        (root / "harvest" / (name + ".py")).write_text(script, encoding="utf-8")
    (root / "site").mkdir()
    (root / "site" / "build.py").write_text("", encoding="utf-8")
    if publish_check:
        (root / "site" / "publish.py").write_text(publish_script, encoding="utf-8")
    (root / ".gitignore").write_text("data/pdf/\n__pycache__/\nsite/dist/\n.env\n.env.*\n*.pem\n"
                                     ".claude/settings.local.json\n" + ("" if publish_check else "data/catalog_text/\n"),
                                     encoding="utf-8")
    commit_all(root)
    if publish_check:
        # The folder it sits in looks like the staas.fund checkout the publishing check needs.
        (Path(tmp) / ".git").mkdir()
        for name in publish.TARGET_MARKERS:
            (Path(tmp) / name).write_text("", encoding="utf-8")
    return root


# Invented addresses, joined here so that no line of this file holds one: the export stops on any address.
AUTHOR = "author" + "@example.org"
CONTACT = "contact" + "@example.org"

# A stand-in build_catalog.py that brings back what the sources hold: an abstract and an author's email address
# in papers.jsonl, a grant with its abstract, and an address in a trial's summary. All of it invented.
BRINGS_BACK_TEXT = """import json, pathlib
catalog = pathlib.Path(__file__).resolve().parent.parent / "data" / "catalog"
def rows(name):
    return [json.loads(l) for l in (catalog / name).read_text(encoding="utf-8").splitlines() if l.strip()]
def write(name, items):
    (catalog / name).write_text("".join(json.dumps(r) + "\\n" for r in items), encoding="utf-8")
papers = rows("papers.jsonl")
papers[0]["abstract"] = "An abstract invented for a test."
papers[0]["affiliation"] = "Department invented for a test, author" + "@example.org"
write("papers.jsonl", papers)
write("grants.jsonl", [{"core_project_num": "R01XX000001", "names_in_title": False,
                        "abstract": "A grant abstract invented for a test."}])
trials = rows("trials.jsonl")
trials[0]["summary"] = "Write to contact" + "@example.org about this invented trial."
write("trials.jsonl", trials)
"""


# A stand-in step that writes a file, notes its process number, says it is ready, waits, then writes a
# late file and stamps PubMed's query.json as a finished download would. Its process number goes to the
# file named by STEP_PID, so a test can end it whatever happens.
STEP = """import datetime, json, os, pathlib, signal, time
root = pathlib.Path(__file__).resolve().parent.parent
if os.environ.get("STEP_IGNORES_TERM"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
(root / "data" / "raw" / "pubmed" / "partial.json.gz").write_bytes(b"part")
pathlib.Path(os.environ["STEP_PID"]).write_text(str(os.getpid()))
same = os.path.samestat(os.fstat(0), os.stat(os.devnull))
print("ready", os.getpid(), "stdin is the null device:", same, flush=True)
time.sleep(float(os.environ.get("STEP_SLEEP", "1")))
(root / "late.txt").write_text("late")
path = root / "data" / "raw" / "pubmed" / "query.json"
query = json.loads(path.read_text(encoding="utf-8"))
query["fetched_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
path.write_text(json.dumps(query), encoding="utf-8")
(root / "data" / "raw" / "pubmed" / "partial.json.gz").unlink()
"""
# The command as main() runs it, with knobs a test sets through the environment: a shorter grace period,
# signals ignored from the start (as nohup does), and a reader thread that is slow to start.
DRIVER = """import os, signal, sys, threading, time
from pathlib import Path
sys.path.insert(0, %r)
import refresh
refresh.GRACE = float(os.environ.get("GRACE", refresh.GRACE))
for name in filter(None, os.environ.get("IGNORE", "").split(",")):
    signal.signal(getattr(signal, name), signal.SIG_IGN)
if os.environ.get("SLOW_READER"):
    real_start = threading.Thread.start
    def slow_start(self):
        sys.stderr.write("starting the reader\\n")
        sys.stderr.flush()
        time.sleep(float(os.environ["SLOW_READER"]))
        real_start(self)
    threading.Thread.start = slow_start
if os.environ.get("SLOW_REMOVAL"):
    import shutil
    real_rmtree = shutil.rmtree
    def slow_rmtree(path, *args, **kwargs):
        sys.stderr.write("removing the copy\\n")
        sys.stderr.flush()
        time.sleep(float(os.environ["SLOW_REMOVAL"]))
        real_rmtree(path, *args, **kwargs)
    shutil.rmtree = slow_rmtree
if os.environ.get("FAIL_AFTER"):
    real_run = refresh._run
    def failing_run(root, script, args, limit):
        result = real_run(root, script, args, limit)
        if script.stem == os.environ["FAIL_AFTER"]:
            raise RuntimeError("a fault invented for a test")
        return result
    refresh._run = failing_run
sys.exit(refresh.run_stoppable(Path(sys.argv[1]), dry_run=sys.argv[2] == "dry"))
""" % str(ROOT / "harvest")


# A stand-in for git, put first on the PATH of the command: "git restore" writes a mark, takes the
# index lock and holds it for two seconds, as a slow restore of a large tree does, then runs the real git.
# A lock left by a git that was killed while it held it is left alone, and the real git refuses it.
SLOW_GIT = """#!/bin/sh
for arg in "$@"; do
  if [ "$arg" = restore ]; then
    : > "$RESTORE_MARK"
    if [ ! -e "$GIT_LOCK" ]; then
      : > "$GIT_LOCK"
      sleep 2
      rm -f "$GIT_LOCK"
    fi
  fi
done
exec %s "$@"
""" % shutil.which("git")


def slow_git(tmp, root):
    """The environment that puts SLOW_GIT first on the PATH. The mark it writes is tmp/restoring."""
    folder = Path(tmp) / "bin"
    folder.mkdir()
    (folder / "git").write_text(SLOW_GIT, encoding="utf-8")
    (folder / "git").chmod(0o755)
    return {"PATH": "%s:%s" % (folder, os.environ["PATH"]), "RESTORE_MARK": str(Path(tmp) / "restoring"),
            "GIT_LOCK": str(root / ".git" / "index.lock")}


def wait_for_file(path, timeout=20):
    deadline = time.monotonic() + timeout
    while not path.exists():
        if time.monotonic() > deadline:
            raise AssertionError("%s never appeared" % path)
        time.sleep(0.05)


def scratch(test):
    """A temporary folder removed when the test ends, after the clean-ups registered later (those run
    first), so a command still running is killed before its folder goes."""
    tmp = tempfile.mkdtemp()
    test.addCleanup(shutil.rmtree, tmp, True)
    return tmp


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def end_process(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


class Driven:
    """The refresh command run on a stand-in repository in a process of its own. Whatever the test does,
    the command and the step it started are killed when the test ends (addCleanup)."""

    def __init__(self, test, tmp, root, mode="real", stdin=subprocess.DEVNULL, own_group=False, **env):
        self.pid_file = Path(tmp) / "step.pid"
        self.temp = Path(tmp) / "temp"
        self.temp.mkdir()
        environment = dict(os.environ, TMPDIR=str(self.temp), STEP_PID=str(self.pid_file), **env)
        # own_group: the command leads a process group of its own, so a test can signal the whole group
        # as a terminal's Ctrl-C does without reaching the test itself.
        self.proc = subprocess.Popen([sys.executable, "-c", DRIVER, str(root), mode], stdin=stdin,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, env=environment,
                                     start_new_session=own_group)
        test.addCleanup(self.cleanup)
        self.lines, self.seen = queue.Queue(), []
        threading.Thread(target=lambda: [self.lines.put(x) for x in self.proc.stderr], daemon=True).start()

    def cleanup(self):
        self.proc.kill()
        self.proc.wait(timeout=10)
        self.proc.stderr.close()
        if self.proc.stdin:
            self.proc.stdin.close()
        if self.pid_file.exists():
            end_process(int(self.pid_file.read_text()))

    def wait_for(self, pattern, timeout=20):
        """The first line matching pattern that the command prints, waiting at most timeout seconds."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                line = self.lines.get(timeout=0.2)
            except queue.Empty:
                continue
            self.seen.append(line)
            found = re.search(pattern, line)
            if found:
                return found
        raise AssertionError("never printed %r; printed:\n%s" % (pattern, "".join(self.seen)))

    def step(self):
        return int(self.wait_for(r"pubmed: ready (\d+)").group(1))

    def finish(self, timeout=30):
        code = self.proc.wait(timeout=timeout)
        while not self.lines.empty():
            self.seen.append(self.lines.get())
        return code, "".join(self.seen)


def run(root, **options):
    """refresh.run on a stand-in repository: (exit code, what it printed)."""
    with quiet() as out:
        code = refresh.run(root, **options)
    return code, out.getvalue()


class Guards(unittest.TestCase):

    def test_a_lost_id_fails_the_guard(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous_catalog(root)
            before = refresh.snapshot(root)
            # What a rebuild from nothing would write: the work no index returned is gone, and so is a
            # trial the registry stopped returning.
            catalog = root / "data" / "catalog"
            write_jsonl(catalog / "papers.jsonl", [p for p in read_jsonl(catalog / "papers.jsonl") if p["id"] != GONE["id"]])
            write_jsonl(catalog / "trials.jsonl", read_jsonl(catalog / "trials.jsonl")[:1])
            after = refresh.snapshot(root)
        failures = refresh.guards(before, after, [], frozenset())
        self.assertEqual(len(failures), 2, failures)
        self.assertIn(GONE["id"], failures[0])
        self.assertIn(TRIALS[1]["nct_id"], failures[1])

    def test_a_former_id_satisfies_it(self):
        merged, alias = FIXTURE["merged_trial"]["trial"], FIXTURE["merged_trial"]["alias"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous_catalog(root)
            catalog = root / "data" / "catalog"
            # Before: a trial under the id the registry has since merged into another.
            write_jsonl(catalog / "trials.jsonl", [trial(TRIALS[0]), trial(merged, nct_id=alias)])
            before = refresh.snapshot(root)
            # The registry now returns the survivor, which names the merged record's id as an alias.
            harvest(root, trials=[trial(TRIALS[0]), trial(merged, former_ids=[alias])])
            after = refresh.snapshot(root)
        self.assertNotIn(PAIR["old_id"], after["works"])
        self.assertNotIn(alias, after["trials"])
        self.assertEqual(refresh.guards(before, after, [], frozenset()), [])

    def test_a_source_that_did_not_refresh_is_stale_even_with_exit_0(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            set_source(root, "openalex", fetched_at=BEFORE + "T14:47:13Z")
            self.assertFalse(refresh.refreshed(root, "openalex", STARTED))
            set_source(root, "openalex", fetched_at=AFTER + "T09:00:00Z")
            self.assertTrue(refresh.refreshed(root, "openalex", STARTED))
            self.assertFalse(refresh.refreshed(root, "pubmed", STARTED))   # no query.json at all

        # The whole command, with the stand-in for openalex.py that exits 0 and downloads nothing.
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, openalex=REFUSED)
            committed = files(root)
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_GUARD, out)
            self.assertIn("openalex", out)
            # The stop gives the harvester's own last line beside its exit code of 0, so the two never seem to disagree.
            stop = next(line for line in out.splitlines() if "was not downloaded again" in line)
            self.assertIn("(exit code 0: OpenAlex: run incomplete (stopped on HTTP 429 at page 1", stop)
            self.assertEqual(files(root), committed)
            self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_allow_stale_lets_it_pass_and_says_so_in_the_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, before, after, _ = refreshed_root(tmp)
            set_source(root, "openalex")
            after = refresh.snapshot(root)
            self.assertTrue(refresh.guards(before, after, ["openalex"], frozenset()))
            self.assertEqual(refresh.guards(before, after, ["openalex"], frozenset({"openalex"})), [])
            rep = refresh.report(before, after, root, STARTED, ["openalex"])
            self.assertEqual(rep["stale"], ["openalex"])

        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, openalex=REFUSED)
            code, out = run(root, allow_stale=frozenset({"openalex"}))
            self.assertEqual(code, refresh.EXIT_OK, out)
            rep = json.loads((root / "data" / "catalog" / "refresh_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["stale"], ["openalex"])
            self.assertIn("openalex", (root / "STATUS.md").read_text(encoding="utf-8"))

    def test_a_truncated_download_fails(self):
        now = AFTER + "T09:05:00Z"
        cases = [
            # (what last time's query.json recorded, matched now, downloaded now, fails)
            ("no download count", RETURNED, RETURNED * 97 // 100, True),     # 3 percent short of what matched last time
            ("no download count", RETURNED * 985 // 1000, RETURNED * 985 // 1000, False),   # an index drops a few
            # The index grew, which hides the shortfall from last time; this run fell short of its own match count.
            ("no download count", RETURNED * 103 // 100, RETURNED, True),
            ("a download count", RETURNED * 97 // 100, RETURNED * 97 // 100, True),   # 3 percent fewer downloaded
        ]
        for source in refresh.REQUIRED:
            for previous, matched, got, fails in cases:
                with self.subTest(source=source, previous=previous, matched=matched, got=got), \
                        tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    set_source(root, source, got=None if previous == "no download count" else RETURNED)
                    before = refresh.snapshot(root)
                    self.assertEqual(before["sources"][source]["count"], RETURNED)
                    set_source(root, source, n=matched, fetched_at=now, got=got)
                    failures = refresh.guards(before, refresh.snapshot(root), [], frozenset())
                    if fails:
                        self.assertTrue(failures)
                        self.assertTrue(all(source in f for f in failures), failures)
                    else:
                        self.assertEqual(failures, [])

    def test_a_refused_openalex_run_ends_on_its_reason(self):
        """openalex.py run as a script and refused at its first page (no network: fetch is replaced) writes
        nothing, and its last line gives the HTTP code. The refresh quotes a step's last line beside its exit
        code, which is 0 here, so that line has to say why nothing was downloaded."""
        import runpy
        import common

        def refused(url, **kwargs):
            raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)

        out = io.StringIO()
        with mock.patch.object(common, "fetch", refused), \
                mock.patch.object(common, "replace_batches") as replace_batches, \
                mock.patch.object(common, "write_json") as write_json, \
                contextlib.redirect_stdout(out):
            runpy.run_path(str(ROOT / "harvest" / "openalex.py"), run_name="__main__")
        lines = out.getvalue().strip().splitlines()
        self.assertIn("run incomplete", lines[-1])
        self.assertIn("stopped on HTTP 429 at page 1", lines[-1])
        replace_batches.assert_not_called()
        write_json.assert_not_called()

    def test_the_openalex_limit_is_not_a_shortfall(self):
        import openalex
        # A query that matches more works than OpenAlex lets a download reach. Invented figures.
        matched = openalex.LIMIT * 6 // 5
        for got, fails in ((openalex.LIMIT, False), (openalex.LIMIT * 97 // 100, True)):
            with self.subTest(got=got), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                before = refresh.snapshot(root)
                set_queries(root, "openalex", {"first": (matched, got)})
                failures = refresh.guards(before, refresh.snapshot(root), [], frozenset())
                if fails:
                    self.assertEqual(len(failures), 1, failures)
                    self.assertIn("first", failures[0])
                else:
                    self.assertEqual(failures, [])

    def test_a_harvester_that_stops_part_way_fails_the_guard(self):
        """Each harvester's own download code, given an index that stops answering part way (no network:
        fetch is replaced), writes a query.json on which the check fails."""
        import europepmc
        import openalex
        import pubmed

        def europepmc_fetch(url, **kwargs):
            # One full page, then an empty one: the harvester's loop stops early.
            first = "cursorMark=%2A" in url
            results = [{"id": str(n), "source": "MED"} for n in range(1000)] if first else []
            return json.dumps({"hitCount": 1500, "nextCursorMark": "next", "resultList": {"result": results}}).encode()

        def pubmed_fetch(url, data=None, **kwargs):
            if data is not None:   # the search: 400 records match
                return json.dumps({"esearchresult": {"count": "400", "querykey": "1", "webenv": "w"}}).encode()
            # The second batch comes back with 150 of its 200 records.
            n = 200 if "retstart=0" in url else 150
            return ("<PubmedArticleSet>%s</PubmedArticleSet>" % ("<PubmedArticle/>" * n)).encode()

        def ctgov_fetch(url, **kwargs):
            first = "pageToken" not in url
            studies = [{"protocolSection": {}} for _ in range(100)] if first else []
            return json.dumps({"totalCount": 150, "studies": studies, "nextPageToken": "next" if first else None}).encode()

        def openalex_fetch(url, **kwargs):
            first = "page=1&" in url
            results = [{"id": "W%d" % n} for n in range(200)] if first else []
            return json.dumps({"meta": {"count": 300}, "results": results}).encode()

        harvesters = {"europepmc": (europepmc, europepmc_fetch), "pubmed": (pubmed, pubmed_fetch),
                      "ctgov": (ctgov, ctgov_fetch), "openalex": (openalex, openalex_fetch)}
        for source, (module, fake) in harvesters.items():
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                before = refresh.snapshot(root)
                with mock.patch.object(module, "OUT", root / "data" / "raw" / source), \
                        mock.patch.object(module, "fetch", fake), quiet():
                    module.download()
                after = refresh.snapshot(root)
                failures = refresh.guards(before, after, [], frozenset())
                self.assertTrue(failures)
                self.assertTrue(all(source in f for f in failures), failures)

    def test_each_query_is_compared_by_its_label(self):
        for source in ("openalex", "ctgov"):
            with self.subTest(source=source), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                previous_catalog(root)
                set_queries(root, source, {"first": (600, 600), "second": (400, 400)}, fetched_at=BEFORE + "T15:00:00Z")
                before = refresh.snapshot(root)
                # A query added since last time hides one that fell 26 percent short, if they are summed.
                set_queries(root, source, {"first": (444, 444), "second": (400, 400), "third": (160, 160)})
                failures = refresh.guards(before, refresh.snapshot(root), [], frozenset())
                self.assertEqual(len(failures), 1, failures)
                self.assertIn("first", failures[0])
                # A query downloaded last time and absent now is a download that did not happen.
                set_queries(root, source, {"second": (400, 400), "third": (600, 600)})
                failures = refresh.guards(before, refresh.snapshot(root), [], frozenset())
                self.assertEqual(len(failures), 1, failures)
                self.assertIn("first", failures[0])
                # A new query has nothing to compare with; within the run it downloaded all that matched.
                set_queries(root, source, {"first": (600, 600), "second": (400, 400), "third": (160, 160)})
                self.assertEqual(refresh.guards(before, refresh.snapshot(root), [], frozenset()), [])
                rep = refresh.report(before, refresh.snapshot(root), root, STARTED, [])
                self.assertEqual(rep["sources"][source]["queries"]["third"],
                                 {"matched_before": None, "downloaded_before": None, "matched_after": 160, "downloaded_after": 160})


class TheTree(unittest.TestCase):

    def test_restore_puts_the_tree_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_jsonl(root / "data" / "catalog" / "papers.jsonl", [finished(PAIR["old"])])
            (root / "STATUS.md").write_text("Generated.\n", encoding="utf-8")
            (root / ".gitignore").write_text("data/pdf/\n__pycache__/\n", encoding="utf-8")
            commit_all(root)
            committed = files(root)
            # What a run does: change a file, delete one, add files and a folder.
            write_jsonl(root / "data" / "catalog" / "papers.jsonl", [finished(PAIR["new"])])
            (root / "STATUS.md").unlink()
            (root / "data" / "catalog" / "papers_changes.json").write_text("{}", encoding="utf-8")
            write_json(root / "data" / "raw" / "pubmed" / "query.json", {"count": 1})
            # A file git ignores was not made by the run: a download kept outside the history.
            (root / "data" / "pdf").mkdir()
            (root / "data" / "pdf" / "a-paper.pdf").write_bytes(b"%PDF-1.4 invented")
            refresh.restore(root)
            after = files(root)
            self.assertEqual(after.pop("data/pdf/a-paper.pdf"), b"%PDF-1.4 invented")
            self.assertEqual(after, committed)
            self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_a_failed_guard_puts_the_tree_back_and_exits_1(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, build_catalog=DROPS_A_WORK)
            committed = files(root)
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_GUARD, out)
            self.assertEqual(files(root), committed)
            self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_it_refuses_to_start_on_a_dirty_tree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp)
            # Work someone has not committed. The refresh must neither run nor undo it.
            (root / "notes.md").write_text("Not committed yet.\n", encoding="utf-8")
            before = files(root)
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_GUARD)
            self.assertEqual(files(root), before)

    def test_a_dry_run_changes_nothing(self):
        made = []
        real_mkdtemp = tempfile.mkdtemp

        def record(*args, **kwargs):
            made.append(real_mkdtemp(*args, **kwargs))
            return made[-1]

        seen = {}
        real_refresh = refresh._refresh

        def look(copy_root, *args, **kwargs):
            seen["copied"] = {p.relative_to(copy_root).as_posix() for p in copy_root.rglob("*") if p.is_file()}
            return real_refresh(copy_root, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp)
            # Files git ignores that the copy must not take: secrets, downloads, the built site.
            for rel in (".env", ".env.local", "data/pdf/a-paper.pdf", "site/dist/index.html", "keys/a.pem",
                        ".claude/settings.local.json"):
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text("not for the copy", encoding="utf-8")
            committed = files(root)
            with mock.patch("tempfile.mkdtemp", record), mock.patch.object(refresh, "_refresh", look):
                code, out = run(root, dry_run=True)
            self.assertEqual(code, refresh.EXIT_OK, out)
            self.assertEqual(files(root), committed)
        self.assertTrue(seen["copied"] and "data/catalog/papers.jsonl" in seen["copied"])
        self.assertEqual({x for x in seen["copied"] if x.split("/")[0] in (".git", ".env", ".env.local", "keys", ".claude")
                          or x.startswith(("data/pdf", "site/dist"))}, set())
        self.assertIn('"backlog"', out)
        self.assertIn("# Status", out)
        # The copy held the private catalog. It is gone.
        self.assertTrue(made)
        self.assertFalse(any(Path(p).exists() for p in made))

    def test_a_failed_best_effort_step_exits_2_and_is_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, extras="import sys\nprint(%r)\nsys.exit(1)\n" % (extras.RESULT + " geo links"))
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_STALE, out)
            rep = json.loads((root / "data" / "catalog" / "refresh_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["stale"], ["extras:geo", "extras:links"])


    def test_a_failed_step_says_its_own_reason_under_refresh_stopped(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, derive="import sys\nprint('derive: working')\n"
                                             "sys.exit('derive.py stopped: a reason invented for a test.')\n")
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_GUARD, out)
            summary = out[out.index("refresh stopped:"):]
            self.assertIn("derive stopped with exit code 1: derive.py stopped: a reason invented for a test.", summary)

    def test_a_git_setting_cannot_hide_uncommitted_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, build_catalog=DROPS_A_WORK)
            # With this setting a plain git status does not list untracked files.
            git(root, "config", "status.showUntrackedFiles", "no")
            (root / "mine.txt").write_text("Not committed yet.\n", encoding="utf-8")
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_GUARD, out)
            self.assertIn("mine.txt", out)
            self.assertEqual((root / "mine.txt").read_text(encoding="utf-8"), "Not committed yet.\n")

    def test_a_folder_that_is_not_its_own_repository_is_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            outside = Path(tmp) / "not-a-repo"
            outside.mkdir()
            code, out = run(outside)
            self.assertEqual(code, refresh.EXIT_GUARD)
            self.assertIn("not a git repository", out)
            # A folder inside another repository is not a repository of its own.
            root = stand_in_repo(tmp)
            (root / "data" / "inner").mkdir()
            code, out = run(root / "data" / "inner")
            self.assertEqual(code, refresh.EXIT_GUARD)
            self.assertIn("not the top of a git repository", out)

    def test_a_refresh_in_a_copy_leaves_no_abstract_and_no_email_in_the_catalog(self):
        """A copy of the public record commits data/catalog. The downloads bring back abstracts and email
        addresses, so the refresh takes them out before it finishes, and keeps the text of papers.jsonl
        beside the catalog, where git ignores it and the scripts that read abstracts find it."""
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, publish_check=False, build_catalog=BRINGS_BACK_TEXT)
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_OK, out)
            catalog = root / "data" / "catalog"
            for path in sorted(catalog.iterdir()):
                text = path.read_text(encoding="utf-8")
                with self.subTest(file=path.name):
                    self.assertIsNone(public_record.EMAIL.search(text))
                    if path.suffix == ".jsonl":
                        self.assertFalse([r for r in read_jsonl(path) if "abstract" in r])
            self.assertIn("[address removed]", (catalog / "trials.jsonl").read_text(encoding="utf-8"))
            # The text is kept where git ignores it, and given back to the scripts that read it.
            papers = public_record.read_papers(catalog)
            self.assertEqual(papers[0]["abstract"], "An abstract invented for a test.")
            self.assertIn(AUTHOR, papers[0]["affiliation"])
            self.assertEqual(git(root, "status", "--porcelain", "--untracked-files=all", "--", "data/catalog_text"), "")
            self.assertTrue((root / "data" / "catalog_text" / "papers.jsonl").is_file())

    def test_a_copy_without_the_publishing_check_runs_everything_else_and_says_so(self):
        """The public record has no site/publish.py and no staas.fund checkout around it. Its refresh runs
        every other step and check, and says in one line that the publishing check was skipped."""
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, publish_check=False)
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_OK, out)
            self.assertEqual(out.count(refresh.SKIPPED_PUBLISH_CHECK), 1, out)
            self.assertIn("refresh: pubmed", out)
            self.assertFalse(refresh.has_publish_check(root))
            # The report and STATUS.md say it was skipped, never that it passed.
            rep = json.loads((root / "data" / "catalog" / "refresh_report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["publishing_check"], "skipped (site/publish.py is not in this copy)")
            self.assertIn("- Publishing check: skipped (site/publish.py is not in this copy)\n",
                          (root / "STATUS.md").read_text(encoding="utf-8"))
            # Its other checks still stop it.
            root = stand_in_repo(Path(tmp) / "second", publish_check=False, build_catalog=DROPS_A_WORK)
            committed = files(root)
            code, out = run(root)
            self.assertEqual(code, refresh.EXIT_GUARD, out)
            self.assertEqual(files(root), committed)

    def test_an_allowed_stale_source_must_leave_its_folder_as_it_was(self):
        changes_a_file = ("import pathlib, sys\n"
                          "raw = pathlib.Path(__file__).resolve().parent.parent / 'data' / 'raw' / 'openalex'\n"
                          "(raw / 'page_0000.json.gz').write_bytes(b'half a page')\n"
                          "sys.exit(1)\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, openalex=changes_a_file)
            committed = files(root)
            code, out = run(root, allow_stale=frozenset({"openalex"}))
            self.assertEqual(code, refresh.EXIT_GUARD, out)
            self.assertIn("openalex", out)
            self.assertEqual(files(root), committed)
            self.assertEqual(git(root, "status", "--porcelain", "--untracked-files=all"), "")
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, openalex=REFUSED)
            code, out = run(root, allow_stale=frozenset({"openalex"}))
            self.assertEqual(code, refresh.EXIT_OK, out)

    def test_a_step_over_its_time_limit_is_stopped(self):
        sleeps = ("import os, time\n"
                  "print('pid', os.getpid(), flush=True)\n"
                  "time.sleep(60)\n")
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, pubmed=sleeps)
            committed = files(root)
            started = time.monotonic()
            with mock.patch.dict(refresh.TIME_LIMITS, {"pubmed": 0.5}):
                code, out = run(root)
            found = re.search(r"pid (\d+)", out)
            if found:
                self.addCleanup(end_process, int(found.group(1)))
            self.assertLess(time.monotonic() - started, 20)
            self.assertEqual(code, refresh.EXIT_GUARD, out)
            self.assertIn("pubmed ran longer than", out)
            self.assertFalse(alive(int(found.group(1))))
            self.assertEqual(files(root), committed)

    def test_a_step_reads_nothing_from_standard_input(self):
        # The command's own standard input is a pipe here, as it is in a terminal. A step that read it
        # would wait for ever in a run nobody watches.
        tmp = scratch(self)
        root = stand_in_repo(tmp, pubmed=STEP)
        driven = Driven(self, tmp, root, stdin=subprocess.PIPE, STEP_SLEEP="0")
        self.assertIn("stdin is the null device: True", driven.wait_for(r"pubmed: ready").string)
        code, out = driven.finish()
        self.assertEqual(code, refresh.EXIT_OK, out)

    def test_a_stop_by_signal_ends_the_step_and_puts_the_tree_back(self):
        for sig, mode in ((signal.SIGTERM, "real"), (signal.SIGINT, "real"), (signal.SIGTERM, "dry")):
            with self.subTest(signal=sig.name, mode=mode):
                tmp = scratch(self)
                root = stand_in_repo(tmp, pubmed=STEP)
                committed = files(root)
                driven = Driven(self, tmp, root, mode)
                child = driven.step()
                # The signal goes to the refresh alone, as a supervisor sends it.
                driven.proc.send_signal(sig)
                code, out = driven.finish(timeout=20)
                self.assertEqual(code, 128 + sig, out)
                time.sleep(1.5)
                self.assertFalse(alive(child))
                self.assertFalse((root / "late.txt").exists())
                self.assertEqual(files(root), committed)
                self.assertEqual(list(driven.temp.iterdir()), [])

    def test_a_signal_while_a_step_is_starting_still_ends_it(self):
        # The reader of the step's output is slow to start, and the signal arrives meanwhile. The step,
        # already running, would write its late file three seconds after it began.
        tmp = scratch(self)
        root = stand_in_repo(tmp, pubmed=STEP)
        committed = files(root)
        driven = Driven(self, tmp, root, SLOW_READER="1.5", STEP_SLEEP="3")
        driven.wait_for(r"starting the reader")
        driven.proc.send_signal(signal.SIGTERM)
        code, out = driven.finish(timeout=20)
        self.assertEqual(code, 128 + signal.SIGTERM, out)
        child = int(driven.pid_file.read_text())
        time.sleep(3)
        self.assertFalse(alive(child))
        self.assertFalse((root / "late.txt").exists())
        self.assertEqual(files(root), committed)

    def test_a_second_signal_does_not_cut_the_clean_up_short(self):
        # The step ignores the request to stop, so ending it takes the grace period; a second signal
        # arrives while the run waits. The step must still be ended and the tree put back.
        tmp = scratch(self)
        root = stand_in_repo(tmp, pubmed=STEP)
        committed = files(root)
        driven = Driven(self, tmp, root, GRACE="1", STEP_IGNORES_TERM="1", STEP_SLEEP="5")
        child = driven.step()
        driven.proc.send_signal(signal.SIGINT)
        time.sleep(0.3)
        driven.proc.send_signal(signal.SIGTERM)
        code, out = driven.finish(timeout=20)
        # The first signal decides how the run ends; the second changes nothing.
        self.assertEqual(code, 128 + signal.SIGINT, out)
        self.assertFalse(alive(child))
        self.assertEqual(files(root), committed)

    def test_an_ignored_signal_stays_ignored(self):
        # nohup starts a command with the hang-up signal ignored, so that closing the terminal does not
        # stop it. The refresh keeps it that way, for termination too.
        for name in ("SIGHUP", "SIGTERM"):
            with self.subTest(signal=name):
                tmp = scratch(self)
                root = stand_in_repo(tmp, pubmed=STEP)
                driven = Driven(self, tmp, root, IGNORE=name)
                driven.step()
                driven.proc.send_signal(getattr(signal, name))
                code, out = driven.finish()
                self.assertEqual(code, refresh.EXIT_OK, out)
                self.assertTrue((root / "STATUS.md").exists())

    def test_a_second_ctrl_c_does_not_reach_the_restore(self):
        # A terminal sends Ctrl-C to the whole process group. The first stops the run during a step; the
        # second arrives while git puts the tree back, and must not reach git.
        tmp = scratch(self)
        root = stand_in_repo(tmp, pubmed=STEP)
        committed = files(root)
        driven = Driven(self, tmp, root, own_group=True, STEP_SLEEP="5", **slow_git(tmp, root))
        driven.step()
        os.killpg(driven.proc.pid, signal.SIGINT)
        wait_for_file(Path(tmp) / "restoring")
        os.killpg(driven.proc.pid, signal.SIGINT)
        code, out = driven.finish(timeout=30)
        self.assertEqual(code, 128 + signal.SIGINT, out)
        self.assertFalse((root / ".git" / "index.lock").exists())
        self.assertEqual(files(root), committed)
        self.assertEqual(git(root, "status", "--porcelain", "--untracked-files=all"), "")

    def test_a_signal_during_the_restore_after_a_failed_check(self):
        # A check fails and the tree is being put back when the run is told to stop.
        tmp = scratch(self)
        root = stand_in_repo(tmp, build_catalog=DROPS_A_WORK)
        committed = files(root)
        driven = Driven(self, tmp, root, **slow_git(tmp, root))
        wait_for_file(Path(tmp) / "restoring")
        driven.proc.send_signal(signal.SIGTERM)
        code, out = driven.finish(timeout=30)
        self.assertEqual(code, 128 + signal.SIGTERM, out)
        self.assertFalse((root / ".git" / "index.lock").exists())
        self.assertEqual(files(root), committed)
        self.assertEqual(git(root, "status", "--porcelain", "--untracked-files=all"), "")

    def test_a_signal_during_the_restore_after_an_error(self):
        # A step's run ends in an ordinary error, and the run is told to stop while the tree is put back.
        tmp = scratch(self)
        root = stand_in_repo(tmp)
        committed = files(root)
        driven = Driven(self, tmp, root, FAIL_AFTER="pubmed", **slow_git(tmp, root))
        wait_for_file(Path(tmp) / "restoring")
        driven.proc.send_signal(signal.SIGTERM)
        code, out = driven.finish(timeout=30)
        self.assertEqual(code, 128 + signal.SIGTERM, out)
        self.assertFalse((root / ".git" / "index.lock").exists())
        self.assertEqual(files(root), committed)

    def test_a_signal_during_the_removal_of_the_copy(self):
        tmp = scratch(self)
        root = stand_in_repo(tmp)
        driven = Driven(self, tmp, root, "dry", SLOW_REMOVAL="1")
        driven.wait_for(r"removing the copy")
        driven.proc.send_signal(signal.SIGTERM)
        code, out = driven.finish(timeout=30)
        # The removal finishes before the signal is acted on: no copy of the private catalog is left.
        self.assertEqual(code, 128 + signal.SIGTERM, out)
        self.assertEqual(list(driven.temp.iterdir()), [])

    def test_the_signal_handlers_are_put_back(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp)
            sigs = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
            before = [signal.getsignal(sig) for sig in sigs]
            # Should the check below fail, the handlers are still put back for the tests after this one.
            for sig, handler in zip(sigs, before):
                self.addCleanup(signal.signal, sig, handler)
            with quiet():
                self.assertEqual(refresh.run_stoppable(root), refresh.EXIT_OK)
            self.assertEqual([signal.getsignal(sig) for sig in sigs], before)

    def test_what_a_step_leaves_running_is_ended(self):
        # The step exits at once, leaving a process of its own that holds its output open for 30 s.
        with tempfile.TemporaryDirectory() as tmp:
            script, pid_file = Path(tmp) / "leaves.py", Path(tmp) / "left.pid"
            script.write_text("import pathlib, subprocess, sys\n"
                              "left = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                              "pathlib.Path(%r).write_text(str(left.pid))\n" % str(pid_file), encoding="utf-8")
            started = time.monotonic()
            with quiet():
                code, _ = refresh._run(Path(tmp), script, [], 60)
            left = int(pid_file.read_text())
            self.addCleanup(end_process, left)
            self.assertEqual(code, 0)
            self.assertLess(time.monotonic() - started, 5)
            time.sleep(0.2)
            self.assertFalse(alive(left))

    def test_an_error_part_way_puts_the_tree_back(self):
        real_run = refresh._run

        def fails_after_pubmed(root, script, args, limit):
            result = real_run(root, script, args, limit)
            if script.stem == "pubmed":
                raise RuntimeError("a fault invented for a test")
            return result

        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp)
            committed = files(root)
            with mock.patch.object(refresh, "_run", fails_after_pubmed), quiet():
                with self.assertRaises(RuntimeError):
                    refresh.run(root)
            self.assertEqual(files(root), committed)
            self.assertEqual(git(root, "status", "--porcelain", "--untracked-files=all"), "")

    def test_the_dry_run_copy_goes_when_the_run_raises(self):
        made = []
        real_mkdtemp = tempfile.mkdtemp

        def record(*args, **kwargs):
            made.append(real_mkdtemp(*args, **kwargs))
            return made[-1]

        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp)
            with mock.patch("tempfile.mkdtemp", record), \
                    mock.patch.object(refresh, "_refresh", side_effect=RuntimeError("invented")), quiet():
                with self.assertRaises(RuntimeError):
                    refresh.run(root, dry_run=True)
        self.assertTrue(made)
        self.assertFalse(any(Path(p).exists() for p in made))

    def test_a_copy_that_cannot_be_removed_is_reported(self):
        made = []
        real_mkdtemp = tempfile.mkdtemp

        def record(*args, **kwargs):
            made.append(real_mkdtemp(*args, **kwargs))
            return made[-1]

        # The last step leaves a folder in the copy that cannot be emptied.
        locks = ("import pathlib\n"
                 "locked = pathlib.Path(__file__).resolve().parent.parent / 'locked'\n"
                 "locked.mkdir()\n"
                 "(locked / 'file').write_text('x')\n"
                 "locked.chmod(0o500)\n")

        def unlock():
            for path in made:
                if (Path(path) / "repo" / "locked").exists():
                    (Path(path) / "repo" / "locked").chmod(0o700)
                shutil.rmtree(path, ignore_errors=True)

        self.addCleanup(unlock)
        with tempfile.TemporaryDirectory() as tmp:
            root = stand_in_repo(tmp, reading_list=locks)
            with mock.patch("tempfile.mkdtemp", record):
                code, out = run(root, dry_run=True)
        self.assertEqual(code, refresh.EXIT_GUARD, out)
        self.assertIn(made[0], out)
        self.assertIn("private", out)
        self.assertTrue(Path(made[0]).exists())

    def test_a_failed_restore_says_what_failed_and_where_the_tree_is(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "kept.txt").write_text("committed\n", encoding="utf-8")
            commit_all(root)
            (root / "kept.txt").write_text("changed by the run\n", encoding="utf-8")
            locked = root / "made-by-the-run"
            locked.mkdir()
            (locked / "file").write_text("x", encoding="utf-8")
            locked.chmod(0o500)
            try:
                with self.assertRaises(RuntimeError) as caught:
                    refresh.restore(root)
            finally:
                locked.chmod(0o700)
            message = str(caught.exception)
            self.assertIn("git clean", message)
            self.assertIn("Permission denied", message)
            self.assertIn("tracked files are back as committed", message)
            self.assertEqual((root / "kept.txt").read_text(encoding="utf-8"), "committed\n")


class Report(unittest.TestCase):

    def test_report_lists_added_reidentified_not_returned_and_backlog(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, before, after, rep = refreshed_root(tmp)
        added = {}
        for rec in NEW:
            added.setdefault(finished(rec)["tier"], []).append(finished(rec)["id"])
        self.assertEqual({tier: sorted(ids) for tier, ids in rep["works"]["added"].items() if ids},
                         {tier: sorted(ids) for tier, ids in added.items()})
        self.assertEqual(rep["works"]["reidentified"], [{"from": PAIR["old_id"], "to": PAIR["new_id"]}])
        self.assertEqual(rep["works"]["not_returned"], [GONE["id"]])
        # The abstract that vanished does not move its work out of its tier.
        self.assertEqual(rep["works"]["tier_changed"], [])
        self.assertEqual(rep["trials"]["added"], [NEW_TRIAL["nct_id"]])
        self.assertEqual(rep["trials"]["status_changed"],
                         [{"nct_id": TRIALS[0]["nct_id"], "from": "RECRUITING", "to": TRIALS[0]["status"],
                           "returned_again": False}])
        self.assertEqual(rep["trials"]["no_longer_listed"], [{"nct_id": TRIALS[0]["nct_id"], "status": TRIALS[0]["status"],
                                                              "last_returned": None}])
        # The case report offered under its old PubMed ID is not waiting again under the new one. The new trial
        # and the new work that names a drug are.
        self.assertEqual({kind: sorted(ids) for kind, ids in rep["backlog"].items()},
                         {"cases": [], "trials": [NEW_TRIAL["nct_id"]], "skin_fulltext": [],
                          "drugs": sorted([finished(NEW[0])["id"], NEW_TRIAL["nct_id"]])})
        counts = rep["counts"]
        self.assertEqual(counts["after"]["works"], counts["before"]["works"] + sum(len(v) for v in rep["works"]["added"].values()))
        self.assertEqual(counts["after"]["trials"], counts["before"]["trials"] + 1)
        self.assertEqual({k: v for k, v in rep["sources"]["pubmed"].items() if k != "queries"},
                         {"before": RETURNED, "after": RETURNED, "fetched_at_before": BEFORE + "T15:00:00Z",
                          "fetched_at_after": AFTER + "T09:05:00Z"})
        self.assertEqual((rep["last_harvest"], rep["last_reading"], rep["stale"]), (AFTER, BEFORE, []))

    def test_a_listed_trial_no_longer_returned_is_told_apart_from_one_no_longer_open(self):
        # The registry stops returning the trial that was read while it recruited: its status stays an open one.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous_catalog(root)
            before = refresh.snapshot(root)
            harvest(root, trials=[trial(TRIALS[1]), trial(NEW_TRIAL)])
            rep = refresh.report(before, refresh.snapshot(root), root, STARTED, [])
        [entry] = rep["trials"]["no_longer_listed"]
        self.assertEqual((entry["nct_id"], entry["status"]), (TRIALS[0]["nct_id"], "RECRUITING"))
        self.assertTrue(entry["last_returned"])

    def test_status_md_has_no_hand_typed_number(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, _, _, rep = refreshed_root(tmp)
            refresh.write_status(root, rep)
            text = (root / "STATUS.md").read_text(encoding="utf-8")
            self.assertIn("Generated by `harvest/refresh.py`", text)
            # Where the last reading date comes from is said where it is read.
            self.assertIn(reading.LAST_READING_FROM, text)

            # Ids and dates are taken out first: their digits are not figures.
            def strings(value):
                if isinstance(value, dict):
                    return [s for k, v in value.items() for s in strings(k) + strings(v)]
                if isinstance(value, list):
                    return [s for v in value for s in strings(v)]
                return [value] if isinstance(value, str) else []

            def numbers(value):
                if isinstance(value, dict):
                    return {n for v in value.values() for n in numbers(v)}
                if isinstance(value, list):
                    return {len(value)} | {n for v in value for n in numbers(v)}
                return {value} if isinstance(value, int) and not isinstance(value, bool) else set()

            rest = text
            for s in sorted(set(strings(rep)), key=len, reverse=True):
                if re.search(r"\d", s):
                    rest = rest.replace(s, "")
            figures = re.findall(r"\d[\d,]*", rest)
            self.assertGreater(len(figures), 20)
            # The figures it is meant to show: the counts of the catalog and how many of each kind wait.
            known = {v for v in rep["counts"]["after"].values() if isinstance(v, int)} | {len(v) for v in rep["backlog"].values()} | {rep["not_readable"]}
            self.assertEqual([f for f in figures if int(f.replace(",", "")) not in known], [])

            # And they are the report's: change one and STATUS.md follows.
            changed = copy.deepcopy(rep)
            changed["counts"]["after"]["works"] = 987654
            refresh.write_status(root, changed)
            self.assertIn("987,654", (root / "STATUS.md").read_text(encoding="utf-8"))

    def test_status_md_counts_the_works_that_cannot_be_read_only_when_there_are_some(self):
        # The digest of STATUS.md as written for this catalog before that line existed, with the publishing check's
        # line fixed (it differs between the private repository and the public record): with no such work, as in
        # the private repository, STATUS.md is byte for byte what it was.
        before = "4ee238555d8d150135731f2db1716d71d586594ea31f43a423a2c4b3deff32cb"
        with tempfile.TemporaryDirectory() as tmp:
            root, _, _, rep = refreshed_root(tmp)
            rep["publishing_check"] = "a check invented for a test"
            self.assertEqual(rep["not_readable"], 0)
            refresh.write_status(root, rep)
            none = (root / "STATUS.md").read_text(encoding="utf-8")
            self.assertEqual(hashlib.sha256(none.encode("utf-8")).hexdigest(), before)
            refresh.write_status(root, dict(rep, not_readable=3))
            some = (root / "STATUS.md").read_text(encoding="utf-8")
        added = [x for x in some.splitlines() if x not in none.splitlines()]
        self.assertEqual(len(added), 1, some)
        self.assertIn("3 core works", added[0])
        self.assertEqual(some.replace("\n\n" + added[0], "", 1), none)

    def test_the_report_counts_a_work_without_its_abstract_unless_the_skin_reader_takes_its_full_text(self):
        # In a copy, a work kept from an earlier harvest can be on record with an abstract that is not here. The report
        # counts it as one no reader can be given, until its full text is on disk and it is a work the skin reader takes.
        with tempfile.TemporaryDirectory() as tmp:
            root, before, after, _ = refreshed_root(tmp)
            catalog = root / "data" / "catalog"
            rows = read_jsonl(catalog / "papers.jsonl")
            work = next(r for r in rows if r["tier"] == "core" and not r["is_animal"] and r["has_abstract"])
            work.pop("abstract", None)
            work.update(pmcid="PMC9876543", focus="primary", named_in_title=True)
            write_jsonl(catalog / "papers.jsonl", rows)
            self.assertEqual(refresh.report(before, after, root, STARTED, [])["not_readable"], 1)
            (root / "data" / "fulltext").mkdir(parents=True, exist_ok=True)
            (root / "data" / "fulltext" / "PMC9876543.xml.gz").write_bytes(
                gzip.compress(b"<article><body><p>Invented.</p></body></article>"))
            self.assertEqual(refresh.report(before, after, root, STARTED, [])["not_readable"], 0)

    def test_status_md_names_the_command_for_only_what_waits(self):
        # Without --new, prep_reading.py hands out every candidate again, which is a full reading.
        with tempfile.TemporaryDirectory() as tmp:
            root, _, _, rep = refreshed_root(tmp)
            refresh.write_status(root, rep)
            text = (root / "STATUS.md").read_text(encoding="utf-8")
        waiting = text[text.index("## Waiting to be read"):]
        self.assertIn("`python harvest/prep_reading.py --new DIR`", waiting)

    def test_share_image_drift_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, before, after, _ = refreshed_root(tmp)
            catalog = root / "data" / "catalog"
            # The numbers the image would print are counted where the site counts them.
            drawn = build.headline(read_jsonl(catalog / "papers.jsonl"), read_jsonl(catalog / "cases.jsonl"))
            self.assertEqual(set(drawn), set(og_card.DRAWN))
            write_json(root / "site" / "og_card.json", drawn)
            rep = refresh.report(before, after, root, STARTED, [])
            self.assertEqual(rep["share_image"], {"drawn": drawn, "catalog": drawn, "matches": True})
            # The image was drawn when the catalog had one core work fewer.
            write_json(root / "site" / "og_card.json", dict(drawn, n_core=drawn["n_core"] - 1))
            rep = refresh.report(before, after, root, STARTED, [])
            self.assertFalse(rep["share_image"]["matches"])
            self.assertEqual(rep["share_image"]["catalog"], drawn)

    def test_the_share_card_keeps_the_numbers_it_prints(self):
        # The card prints the build's numbers, formatted; its record keeps the numbers they came from.
        works = [finished(x["record"]) for x in FIXTURE["new"]] + [finished(SKIN_CASE)]
        numbers = build.headline(works, [case_row(finished(SKIN_CASE))])
        core = [w for w in works if w["tier"] == "core"]
        self.assertEqual(numbers, {"n_core": len(core), "n_cases": 1, "year_min": min(w["year"] for w in core),
                                   "year_max": max(w["year"] for w in core)})
        ctx = {"n_core": "formatted", "headline": numbers}
        self.assertEqual(og_card.drawn(ctx), numbers)

    def test_only_this_runs_changes_are_reported(self):
        for downloaded in (False, True):
            with self.subTest(trials_downloaded=downloaded), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                previous_catalog(root)
                catalog = root / "data" / "catalog"
                # The changes file the previous harvest left: it added the second trial.
                write_json(catalog / "trials_changes.json", {"date": BEFORE, "added": [TRIALS[1]["nct_id"]],
                                                             "status_changed": [], "not_returned": [],
                                                             "returned_again": [], "reidentified": []})
                before = refresh.snapshot(root)
                if downloaded:
                    harvest(root)
                    stale = []
                else:
                    # ctgov.py failed before it built anything: trials.jsonl and its changes file are last time's.
                    trials_before = (catalog / "trials.jsonl").read_bytes()
                    harvest(root)
                    (catalog / "trials.jsonl").write_bytes(trials_before)
                    write_json(catalog / "trials_changes.json", {"date": BEFORE, "added": [TRIALS[1]["nct_id"]],
                                                                 "status_changed": [], "not_returned": [],
                                                                 "returned_again": [], "reidentified": []})
                    set_source(root, "ctgov")
                    stale = ["ctgov"]
                rep = refresh.report(before, refresh.snapshot(root), root, STARTED, stale)
                self.assertEqual(rep["trials"]["downloaded"], downloaded)
                self.assertEqual(rep["trials"]["added"], [NEW_TRIAL["nct_id"]] if downloaded else [])
                self.assertEqual(len(rep["trials"]["status_changed"]), 1 if downloaded else 0)
                # The works were downloaded either way, and only this run's changes are listed.
                self.assertEqual(rep["works"]["not_returned"], [GONE["id"]])
                # A second build from the same downloads on the same day lists nothing new.
                again = refresh.snapshot(root)
                self.assertEqual(refresh.report(again, again, root, STARTED, stale)["works"]["not_returned"], [])


class Reading(unittest.TestCase):

    def test_candidates_are_what_prep_reading_hands_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous_catalog(root)
            harvest(root)
            catalog, fulltext, out = root / "data" / "catalog", root / "data" / "fulltext", root / "out"
            with mock.patch.object(prep_reading, "CATALOG", catalog), mock.patch.object(prep_reading, "FULLTEXT", fulltext), \
                    mock.patch.dict(build.C.REFS, {}, clear=True), quiet():
                prep_reading.main(out)
            handed = {
                "cases": [r["id"] for n in range(1, 5) for r in read_jsonl(out / ("cases_batch_%d.jsonl" % n))],
                "trials": [r["nct_id"] for r in read_jsonl(out / "trials_input.jsonl")],
                "drugs": [r["id"] for r in read_jsonl(out / "drugs_input.jsonl")],
                "skin_fulltext": [r["id"] for r in read_jsonl(out / "skin_input.jsonl")],
            }
            found = reading.candidates(catalog, fulltext)
        self.assertEqual(found, handed)
        # Every kind has something in it, so the comparison means something.
        self.assertTrue(all(found[kind] for kind in reading.KINDS), found)

    def test_an_offer_is_recorded_once_a_day(self):
        with tempfile.TemporaryDirectory() as tmp:
            read = Path(tmp)
            self.assertEqual(reading.offered(read), {kind: set() for kind in reading.KINDS})
            reading.record_offer(read, {"cases": ["pmid:1"], "trials": ["NCT00000001"]}, BEFORE)
            reading.record_offer(read, {"cases": ["pmid:2", "pmid:1"]}, BEFORE)
            reading.record_offer(read, {"drugs": ["pmid:3"]}, AFTER)
            entries = json.loads((read / "offered.json").read_text(encoding="utf-8"))
            self.assertEqual([e["date"] for e in entries], [BEFORE, AFTER])
            self.assertEqual(reading.offered(read)["cases"], {"pmid:1", "pmid:2"})
            # Handing ids to a reader is not a reading pass: only the reading log dates one.
            self.assertEqual(reading.last_reading_date(read), "")
            # Ids and dates, nothing else: the file is copied into the public record.
            self.assertEqual({k for e in entries for k in e}, {"date"} | set(reading.KINDS))
            with self.assertRaises(ValueError):
                reading.record_offer(read, {"stains": ["pmid:4"]}, AFTER)


class Harvesters(unittest.TestCase):

    def test_the_harvest_log_is_dated_by_the_downloads(self):
        class LaterDate(datetime.date):
            @classmethod
            def today(cls):
                return cls(2090, 3, 14)

        with tempfile.TemporaryDirectory() as tmp:
            catalog, raw = Path(tmp) / "catalog", Path(tmp) / "raw"
            write_jsonl(catalog / "papers.jsonl", [finished(x["record"]) for x in FIXTURE["new"]])
            write_jsonl(catalog / "harvest_log.jsonl", [{"date": BEFORE, "total": 0, "core": 0, "baseline": True,
                                                         "added": 0, "added_core": 0}])
            for source in build_catalog.SOURCES:
                write_json(raw / source / "query.json", {"fetched_at": AFTER + "T15:00:00Z"})
            # derive.py reads the centers and case countries from the OpenAlex pages, and stops without any.
            with gzip.open(raw / "openalex" / "page_0001.json.gz", "wt", encoding="utf-8") as page:
                page.write('{"results": []}')
            with mock.patch.object(derive, "CATALOG", catalog), mock.patch.object(derive, "RAW", raw), \
                    mock.patch.object(common, "RAW", raw), mock.patch("datetime.date", LaterDate), quiet():
                derive.main()
                # Built again from the same downloads on a later day: still the same harvest.
                derive.main()
            self.assertEqual([e["date"] for e in read_jsonl(catalog / "harvest_log.jsonl")], [BEFORE, AFTER])

    def test_download_times_are_read_in_any_iso_form(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for stamp in (AFTER + "T09:00:00Z", AFTER + "T09:00:00.250+00:00", AFTER + "T10:00:00+01:00"):
                set_source(root, "pubmed", fetched_at=stamp)
                self.assertTrue(refresh.refreshed(root, "pubmed", STARTED), stamp)
            # A time with no zone could be anyone's local time: it is refused, not guessed.
            set_source(root, "pubmed", fetched_at=AFTER + "T09:00:00")
            with self.assertRaises(ValueError):
                refresh.refreshed(root, "pubmed", STARTED)

    def test_full_text_is_counted_as_the_site_counts_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            previous_catalog(root)
            catalog, fulltext = root / "data" / "catalog", root / "data" / "fulltext"
            self.assertEqual(refresh.snapshot(root)["counts"]["fulltext"], 1)
            # The public copy holds no full text, only the list of what is held.
            for f in fulltext.glob("*.xml.gz"):
                f.unlink()
            write_jsonl(catalog / "fulltext_held.jsonl", [{"pmcid": "PMC555001"}, {"pmcid": "PMC555002"}])
            self.assertEqual(reading.held(fulltext, catalog), {"PMC555001", "PMC555002"})
            self.assertEqual(refresh.snapshot(root)["counts"]["fulltext"], 2)

    def test_a_bad_pubmed_batch_leaves_the_last_download_in_place(self):
        import pubmed

        def fetch(url, data=None, **kwargs):
            if data is not None:
                return json.dumps({"esearchresult": {"count": "400", "querykey": "1", "webenv": "w"}}).encode()
            return b"<PubmedArticleSet>" + b"<PubmedArticle/>" * 200 + (b"</PubmedArticleSet>" if "retstart=0" in url else b"")

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "pubmed"
            out.mkdir()
            (out / "batch_0000.xml.gz").write_bytes(b"last time's batch")
            (out / "query.json").write_text('{"count": 1}', encoding="utf-8")
            before = {f.name: f.read_bytes() for f in out.iterdir()}
            with mock.patch.object(pubmed, "OUT", out), mock.patch.object(pubmed, "fetch", fetch), quiet():
                with self.assertRaises(Exception):
                    pubmed.download()
            self.assertEqual({f.name: f.read_bytes() for f in out.iterdir()}, before)

    def test_the_last_harvest_date_of_any_catalog(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = Path(tmp)
            self.assertEqual(common.last_harvest_date(catalog), "")
            write_jsonl(catalog / "harvest_log.jsonl", [{"date": AFTER}, {"date": BEFORE}])
            self.assertEqual(common.last_harvest_date(catalog), AFTER)
            # Without an argument it reads this repository's catalog, as before.
            with mock.patch.object(common, "CATALOG", catalog):
                self.assertEqual(common.last_harvest_date(), AFTER)

    def test_an_organization_that_does_not_answer_is_named(self):
        # No network: each address answers with a page naming what it should, except one that does not answer,
        # one that answers with a page that does not, and one whose server answers with an error.
        orgs = json.loads((ROOT / "harvest" / "organizations.json").read_text(encoding="utf-8"))
        silent, wrong, refusing = orgs[0], orgs[1], orgs[2]

        class Page(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def urlopen(req, timeout=None):
            if req.full_url == silent["url"]:
                raise urllib.error.URLError("an outage invented for a test")
            if req.full_url == refusing["url"]:
                raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
            org = next(o for o in orgs if o["url"] == req.full_url)
            text = "a page invented for a test" if org is wrong else org["expect"]
            return Page(("<title>Invented</title>%s" % text).encode())

        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(extras, "CATALOG", Path(tmp)), \
                mock.patch("urllib.request.urlopen", urlopen), mock.patch("time.sleep"), quiet() as out:
            extras.links()
        line = next(x for x in out.getvalue().splitlines() if x.startswith("links:"))
        self.assertIn("%d of %d" % (len(orgs) - 3, len(orgs)), line)
        self.assertIn("%s (not reached: " % silent["name"], line)
        self.assertIn("an outage invented for a test", line)
        self.assertIn("%s (answered without %r)" % (wrong["name"], wrong["expect"]), line)
        self.assertIn("%s (answered with HTTP 403)" % refusing["name"], line)

    def test_a_failed_extras_step_keeps_its_file_and_is_named_last(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog, raw = Path(tmp) / "catalog", Path(tmp) / "raw"
            kept = {catalog / "terminology.json": b'{"systems": {"kept": []}}',
                    catalog / "organizations.json": b'[{"kept": true}]',
                    raw / "openalex" / "page_skin_0000.json.gz": b"kept"}
            for path, data in kept.items():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)

            def fetch(url, **kwargs):
                if "openalex" in url:
                    raise urllib.error.HTTPError(url, 429, "Too Many Requests", {}, None)
                if "ebi.ac.uk/ols4" in url:
                    raise TimeoutError("the ontology lookup did not answer")
                return b"[]" if "oncotree" in url or "mesh" in url else b'{"concepts": [], "search": []}'

            def unreachable(*args, **kwargs):
                raise urllib.error.URLError("no network")

            with mock.patch.object(extras, "CATALOG", catalog), mock.patch.object(extras, "RAW", raw), \
                    mock.patch.object(extras, "fetch", fetch), mock.patch("urllib.request.urlopen", unreachable), \
                    mock.patch("time.sleep"), quiet() as out:
                failed = extras.main(["openalex", "codes", "links"])
            self.assertEqual(failed, ["openalex", "codes", "links"])
            self.assertEqual(refresh.extras_failed(out.getvalue()), failed)
            for path, data in kept.items():
                self.assertEqual(path.read_bytes(), data, path.name)
        self.assertEqual(refresh.extras_failed("extras.py stopped before it began"), list(extras.STEPS))
        self.assertEqual(refresh.extras_failed("codes: done\n%s none\n" % extras.RESULT), [])


if __name__ == "__main__":
    unittest.main()
