"""The refresh in one command: download every source again, rebuild the catalog, check it, and say
what changed.

    python harvest/refresh.py                          refresh this repository
    python harvest/refresh.py --dry-run                all of it in a temporary copy; nothing here changes
    python harvest/refresh.py --allow-stale openalex   go on when that source could not be downloaded

STEPS are the harvest in order, each run as its own process from the folder being refreshed, so a
dry run can point them at a copy. The run stops, and the working tree is put back exactly as it was
(files the run created removed, changed files restored), when any of these is true:

- a work or a trial that was in the catalog is not there after the run, under its id or a former id;
- a required source (REQUIRED) was not downloaded again: its query.json carries no fetched_at from
  this run. An exit code of 0 is not proof, since openalex.py exits 0 when its daily allowance runs
  out. --allow-stale names a source the run may go on without, and the report says so;
- a query of a required source downloaded more than 2 percent fewer records than it did last time, or
  than the index said match it this time, or a query downloaded last time was not downloaded at all:
  that is what a download that stopped part way looks like. Each query is compared by its label;
- a step other than extras.py fails, a step runs longer than its limit (TIME_LIMITS), a source allowed
  to stay stale changed its raw folder anyway, or site/build.py or site/publish.py --check fails.

Before anything is downloaded it checks that the working tree is the top of a git repository with
nothing uncommitted, untracked files included whatever git's settings say, and that the publishing
check can run against the staas.fund checkout. An interrupt, a termination or a hang-up ends the step
that is running and everything it started, then puts the tree back (or removes a dry run's copy), so a
half-made catalog is never left behind; a later signal does not cut that short, and a signal the
command was started to ignore (nohup) stays ignored.

The publishing check belongs to the private repository. The public record carries no site/publish.py,
and a copy of it has no staas.fund checkout to check against: there the run does every other step and
check, skips the publishing check alone, and says so in one line. It never reports that check as passed.

In a copy of the public record the run also takes the abstracts and email addresses out of the catalog
(harvest/public_record.py, the rules the export uses), keeps the text of papers.jsonl in
data/catalog_text/, which the copy's .gitignore keeps out of git, and stops if any abstract or address is
still in data/catalog/ after that. The private repository's catalog is left as the harvest wrote it.

The parts of extras.py are best effort: a part that fails keeps its previous file and is named in
the report. When the checks pass the run writes data/catalog/refresh_report.json, what changed, and
STATUS.md, the counts and dates of the collection.

Exit codes: 0 refreshed; 1 stopped, by a check or before it began; 2 refreshed, with a part of
extras.py left stale; 128 plus the signal's number when stopped by a signal or an interrupt.

A dry run copies the working tree, without its git folder or anything git ignores, into a private
temporary folder, refreshes the copy, prints the report and STATUS.md on standard output, and removes
the copy; if the copy cannot be removed it says where it is and exits 1. Progress and messages go to
standard error.
"""

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "site"))

import build  # noqa: E402  (site/build.py)
import extras  # noqa: E402
import identity  # noqa: E402
import openalex  # noqa: E402
import pages  # noqa: E402
import pages_more  # noqa: E402
import public_record  # noqa: E402
import reading  # noqa: E402
from common import last_harvest_date, now, read_jsonl, write_json  # noqa: E402

# site/publish.py is private: a copy that does not carry it skips the publishing check (has_publish_check).
if (HERE.parent / "site" / "publish.py").is_file():
    import publish  # noqa: E402
else:
    publish = None

STEPS = [("pubmed", []), ("europepmc", []), ("openalex", []), ("ctgov", []), ("extras", []),
         ("build_catalog", []), ("fulltext", ["all"]), ("derive", []),
         ("merge_reading", ["data/read"]), ("reading_list", [])]
REQUIRED = ("pubmed", "europepmc", "openalex", "ctgov")
EXIT_OK, EXIT_GUARD, EXIT_STALE = 0, 1, 2
# An index drops a few records between harvests. A query that downloads a larger share fewer than last
# time, or than the index says match it, stops the run.
DROP = 0.02
# The most a query can download, where a source has such a limit.
LIMIT = {"openalex": openalex.LIMIT}
REPORT = Path("data") / "catalog" / "refresh_report.json"
STATUS = Path("STATUS.md")
# The numbers the share image was drawn with, written by site/og_card.py when it draws it.
SHARE_IMAGE = Path("site") / "og_card.json"
PUBLISH_CHECK = Path("site") / "publish.py"
# What the report and STATUS.md say of the publishing check. A report is written only after every check passed.
PUBLISH_PASSED, PUBLISH_SKIPPED = "passed", "skipped (site/publish.py is not in this copy)"
SKIPPED_PUBLISH_CHECK = ("refresh: site/publish.py is not in this copy, so the publishing check is skipped. "
                         "Every other check runs.")


def say(*parts):
    print(*parts, file=sys.stderr, flush=True)


def _rows(path: Path) -> list[dict]:
    return read_jsonl(path) if path.exists() else []


def _json(path: Path, default):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else default


def _utc(stamp: str) -> datetime.datetime:
    """A time in any ISO 8601 form that names its zone. One without a zone is refused, not guessed."""
    moment = datetime.datetime.fromisoformat(stamp)
    if moment.tzinfo is None:
        raise ValueError("%s has no time zone" % stamp)
    return moment


# ── What a run compares ──────────────────────────────────────────────────────

def source_queries(query: dict) -> dict[str, dict]:
    """Each query of a source's query.json, by label: {"matched": what the index said match it,
    "downloaded": the records the download holds, or None where the file does not say}. PubMed and
    Europe PMC have one query ("query"): "count" matched and "downloaded". OpenAlex records per query
    "matched" and "fetched"; ClinicalTrials.gov "searches" (matched) and "downloaded", per search."""
    if "queries" in query:
        return {label: {"matched": q.get("matched"), "downloaded": q.get("fetched")} for label, q in query["queries"].items()}
    if "searches" in query:
        got = query.get("downloaded") or {}
        return {label: {"matched": n, "downloaded": got.get(label)} for label, n in query["searches"].items()}
    if "count" in query:
        return {"query": {"matched": query["count"], "downloaded": query.get("downloaded")}}
    return {}


def _returned(part: dict) -> int | None:
    """What a query returned: the records downloaded, or what matched where the file does not record that."""
    return part["downloaded"] if part["downloaded"] is not None else part["matched"]


def _source(root: Path, source: str) -> dict:
    query = _json(root / "data" / "raw" / source / "query.json", {})
    queries = source_queries(query)
    returned = [_returned(q) for q in queries.values() if _returned(q) is not None]
    return {"count": sum(returned) if returned else None, "fetched_at": query.get("fetched_at") or "", "queries": queries}


def split_trials(trials: list[dict], readings: list[dict]) -> tuple[list[dict], list[str], list[dict], int]:
    """The trials page's split of the trials, by the page's own rule: pages_more.split_trials()."""
    by_id = identity.lookup(trials, "nct_id")
    return pages_more.split_trials(pages_more.trial_readings(by_id, readings), by_id, reading.LIVE)


def listed_trials(trials: list[dict], readings: list[dict]) -> list[dict]:
    """The trials the site's trials page lists as open. It makes the page's whole split to take this one
    part, which costs nothing at the catalog's size and keeps a single rule."""
    return split_trials(trials, readings)[0]


def counts(root: Path, papers: list[dict], trials: list[dict]) -> dict:
    """The figures STATUS.md shows, each counted as the site counts it, and under "share_image" the numbers
    the share image prints, from build.headline(). A catalog file that is missing counts as empty."""
    catalog = root / "data" / "catalog"
    have = reading.held(root / "data" / "fulltext", catalog)
    core = [p for p in papers if p["tier"] == "core"]
    cases = _rows(catalog / "cases.jsonl")
    numbers = build.headline(papers, cases)
    treatments = [r for r in _rows(catalog / "treatments.jsonl") if pages_more.reported_treatment(r)]
    judged = _rows(catalog / "trials_read.jsonl")
    centers = _json(catalog / "centers.json", {})
    grants = _rows(catalog / "grants.jsonl")
    datasets = _rows(catalog / "datasets.jsonl")
    models = _rows(catalog / "models.jsonl")
    return {
        "works": len(papers), "core": numbers["n_core"],
        "related": sum(p["tier"] == "related" for p in papers), "mention": sum(p["tier"] == "mention" for p in papers),
        "skin_primary": sum(p["focus"] == "primary" for p in papers),
        "fulltext": len(have), "fulltext_core": sum(p["pmcid"] in have for p in core),
        "trials": len(trials), "trials_named": sum(bool(t["names_myoepithelial"]) for t in trials),
        "cases": numbers["n_cases"], "cases_read": sum(bool(c.get("read")) for c in cases),
        "treatments": len(treatments), "treatment_sources": len({r["id"] for r in treatments}),
        "trials_judged": len(judged), "trials_listed": len(listed_trials(trials, judged)),
        "institutions": len(centers.get("institutions") or []), "countries": len(centers.get("countries") or []),
        "grant_projects": len({g["core_project_num"] for g in grants}),
        "grant_projects_titled": len({g["core_project_num"] for g in grants if g["names_in_title"]}),
        "datasets": len(datasets), "datasets_named": sum(bool(d["names_disease"]) for d in datasets),
        "vocabularies": len(_json(catalog / "terminology.json", {}).get("systems") or {}),
        "cell_lines": len(models), "cell_lines_malignant": sum(pages.malignant_line(m) for m in models),
        "organizations": sum(bool(o["ok"]) for o in _json(catalog / "organizations.json", [])),
        "claims_checked": len(_rows(catalog / "verification.jsonl")),
        "share_image": numbers,
    }


def snapshot(root: Path) -> dict:
    """What a run compares before and after: each work's id, tier and former ids; each trial's status and
    former ids; each required source's queries and download time, from its query.json; the changes files;
    and counts()."""
    catalog = root / "data" / "catalog"
    papers, trials = _rows(catalog / "papers.jsonl"), _rows(catalog / "trials.jsonl")
    return {
        # What the last build of the catalog and of the trials changed, as their changes files say.
        "changes": {"works": _json(catalog / "papers_changes.json", {}), "trials": _json(catalog / "trials_changes.json", {})},
        "works": {p["id"]: {"tier": p["tier"], "former_ids": p.get("former_ids") or []} for p in papers},
        "trials": {t["nct_id"]: {"status": t.get("status") or "", "former_ids": t.get("former_ids") or []} for t in trials},
        "sources": {source: _source(root, source) for source in REQUIRED},
        "counts": counts(root, papers, trials),
    }


def refreshed(root: Path, source: str, started: str) -> bool:
    """True when source's query.json carries a fetched_at no earlier than started, the start of the run.
    Both are UTC to the second, like 2026-11-11T15:05:44Z. A download cannot end before the run began."""
    fetched = _source(root, source)["fetched_at"]
    return bool(fetched) and _utc(fetched) >= _utc(started)


def guards(before: dict, after: dict, stale: list[str], allow_stale: set[str]) -> list[str]:
    """What stops the run, one sentence each. [] means the run may finish. stale: the required sources
    this run did not download again; allow_stale: those it may go on without."""
    failures = []
    for kind in ("works", "trials"):
        answers = set(after[kind]) | {x for rec in after[kind].values() for x in rec["former_ids"]}
        lost = [ident for ident in before[kind] if ident not in answers]
        if lost:
            failures.append("%d %s are no longer in the catalog under any id they have had: %s"
                            % (len(lost), kind, ", ".join(lost[:20])))
    for source in stale:
        if source not in allow_stale:
            failures.append("%s was not downloaded again: its query.json is from %s. Run again later, or pass "
                            "--allow-stale %s to go on without it" % (source, after["sources"][source]["fetched_at"] or "no download", source))
    percent = round(DROP * 100)
    for source in REQUIRED:
        was, now_ = before["sources"][source]["queries"], after["sources"][source]["queries"]
        for label, part in was.items():
            if label not in now_:
                failures.append("%s: the query %s was downloaded last time and not this time" % (source, label))
                continue
            last, this = _returned(part), _returned(now_[label])
            if last and this is not None and this < last * (1 - DROP):
                failures.append("%s: the query %s returned %d records, %d last time: more than %d percent fewer, which "
                                "looks like a download that stopped part way" % (source, label, this, last, percent))
        # Within this run: a query that downloaded fewer than the index said match it stopped part way, even
        # when the index grew enough since last time to hide it.
        for label, part in now_.items():
            expected = part["matched"]
            if expected is not None and source in LIMIT:
                expected = min(expected, LIMIT[source])
            if part["downloaded"] is not None and expected and part["downloaded"] < expected * (1 - DROP):
                failures.append("%s: the query %s downloaded %d of the %d records the index said match it"
                                % (source, label, part["downloaded"], expected))
    return failures


# ── What a run reports ───────────────────────────────────────────────────────

def this_run(before: dict, after: dict) -> dict:
    """What a changes file says this run changed. A build that writes a new date replaces the file, so all
    of it is this run's. A build from downloads of the same date adds to the file (identity.merge_changes),
    so only what it added is. A file the run did not write is as it was: nothing in it is this run's."""
    if before.get("date") != after.get("date"):
        return after
    out = dict(after)
    for name, items in after.items():
        if isinstance(items, list):
            seen = {json.dumps(x, sort_keys=True) for x in before.get(name) or []}
            out[name] = [x for x in items if json.dumps(x, sort_keys=True) not in seen]
    return out


def report(before: dict, after: dict, root: Path, started: str, stale: list[str]) -> dict:
    """What the run changed, from the two snapshots and the files under root: the reading offers and the
    share image's numbers. stale names each source left as it was: a required source by its name, a part
    of extras.py as "extras:<part>". The trials were not downloaded again when ctgov is stale, and then no
    trial changed."""
    catalog = root / "data" / "catalog"
    papers_changes = this_run(before["changes"]["works"], after["changes"]["works"])
    trials_downloaded = "ctgov" not in stale
    trials_changes = this_run(before["changes"]["trials"], after["changes"]["trials"]) if trials_downloaded else {}
    added = {tier: [] for tier in ("core", "related", "mention")}
    for ident in papers_changes.get("added") or []:
        added.setdefault(after["works"].get(ident, {}).get("tier", "unknown"), []).append(ident)
    # The catalog's own records, with the fields the page's rule reads (status, last_returned, study type).
    rows = _rows(catalog / "trials.jsonl")
    trials = identity.lookup(rows, "nct_id")
    left = split_trials(rows, _rows(catalog / "trials_read.jsonl"))[1]
    numbers = after["counts"]["share_image"]
    drawn = _json(root / SHARE_IMAGE, None)
    labels = {source: list(dict.fromkeys(list(before["sources"][source]["queries"]) + list(after["sources"][source]["queries"])))
              for source in REQUIRED}
    return {
        "started": started,
        "last_harvest": last_harvest_date(catalog),
        "last_reading": reading.last_reading_date(root / "data" / "read"),
        "stale": list(stale),
        "sources": {source: {"before": before["sources"][source]["count"], "after": after["sources"][source]["count"],
                             "fetched_at_before": before["sources"][source]["fetched_at"],
                             "fetched_at_after": after["sources"][source]["fetched_at"],
                             "queries": {label: {"%s_%s" % (field, when): snap["sources"][source]["queries"].get(label, {}).get(field)
                                                 for field in ("matched", "downloaded")
                                                 for when, snap in (("before", before), ("after", after))}
                                         for label in labels[source]}} for source in REQUIRED},
        "counts": {"before": before["counts"], "after": after["counts"]},
        "works": {"changes_date": papers_changes.get("date"), "added": added,
                  "reidentified": papers_changes.get("reidentified") or [],
                  "not_returned": papers_changes.get("not_returned") or [],
                  "tier_changed": papers_changes.get("tier_changed") or []},
        "trials": {"downloaded": trials_downloaded, "changes_date": trials_changes.get("date"), "added": trials_changes.get("added") or [],
                   "status_changed": trials_changes.get("status_changed") or [],
                   # Read trials the page would list and no longer does: their status is no longer an open one, or
                   # the registry no longer returns them. A trial not returned keeps its last status, which may be
                   # open; its last_returned tells the two apart.
                   "no_longer_listed": [{"nct_id": nct, "status": trials[nct]["status"],
                                         "last_returned": trials[nct].get("last_returned")} for nct in left]},
        "backlog": reading.backlog(catalog, root / "data" / "read", root / "data" / "fulltext"),
        # Core works no reader can be given (reading.unreadable).
        "not_readable": len(reading.unreadable(public_record.read_papers(catalog),
                                               reading.held(root / "data" / "fulltext"))),
        "share_image": {"drawn": drawn, "catalog": numbers, "matches": drawn == numbers},
        "publishing_check": PUBLISH_PASSED if has_publish_check(root) else PUBLISH_SKIPPED,
    }


WAITING = (("cases", "Case reports"), ("trials", "Open trials"), ("drugs", "Works and trials that name a drug"),
           ("skin_fulltext", "Skin case reports held in full text"))


def write_status(root: Path, rep: dict) -> None:
    """Write STATUS.md from the report alone, so every figure in it is one the report holds."""
    c = rep["counts"]["after"]
    n = "{:,}".format
    rows = [
        ("Distinct works catalogued", n(c["works"]), "`data/catalog/papers.jsonl`"),
        ("Core works (name the disease in title or abstract)", n(c["core"]), '`tier == "core"`'),
        ("Related works (neighbouring tumours, including skin)", n(c["related"]), '`tier == "related"`'),
        ("Works that mention it only in the body", n(c["mention"]), '`tier == "mention"`'),
        ("Works closest to Peter's diagnosis", n(c["skin_primary"]), '`focus == "primary"`, `notes/reading-list-skin.md`'),
        ("Full-text papers downloaded", "%s (%s core)" % (n(c["fulltext"]), n(c["fulltext_core"])),
         "`data/fulltext/`, which the public record leaves out and the refresh downloads"),
        ("Clinical trials", "%s (%s name the disease)" % (n(c["trials"]), n(c["trials_named"])), "`data/catalog/trials.jsonl`"),
        ("Single-patient case reports", "%s (%s read by a model)" % (n(c["cases"]), n(c["cases_read"])),
         "`data/catalog/cases.jsonl`"),
        ("Drug treatment reports", "%s, from %s papers and trials" % (n(c["treatments"]), n(c["treatment_sources"])),
         "`data/catalog/treatments.jsonl`"),
        ("Open trials judged for eligibility", "%s (%s listed on the site)" % (n(c["trials_judged"]), n(c["trials_listed"])),
         "`data/catalog/trials_read.jsonl`"),
        ("Institutions behind the core papers", "%s in %s countries" % (n(c["institutions"]), n(c["countries"])),
         "`data/catalog/centers.json`"),
        ("NIH grants mentioning it", "%s projects, %s with it in the title" % (n(c["grant_projects"]), n(c["grant_projects_titled"])),
         "`data/catalog/grants.jsonl`"),
        ("Public datasets", "%s (%s name the disease)" % (n(c["datasets"]), n(c["datasets_named"])), "`data/catalog/datasets.jsonl`"),
        ("Standard codes", "%s vocabularies" % n(c["vocabularies"]), "`data/catalog/terminology.json`"),
        ("Cell lines", "%s (%s from a malignant myoepithelial tumor)" % (n(c["cell_lines"]), n(c["cell_lines_malignant"])),
         "`data/catalog/models.jsonl`"),
        ("Organizations with a checked link", n(c["organizations"]), "`data/catalog/organizations.json`"),
        ("Cited claims checked against their source", n(c["claims_checked"]), "`data/catalog/verification.jsonl`"),
    ]
    lines = [
        "# Status",
        "",
        "Generated by `harvest/refresh.py` from the catalog. Do not edit by hand: the next refresh writes it",
        "again.",
        "",
        "- Last harvest: %s" % (rep["last_harvest"] or "none yet"),
        "- Sources not downloaded again in it: %s" % (", ".join(rep["stale"]) or "none"),
        "- Publishing check: %s" % rep["publishing_check"],
        "- Last reading: %s, %s" % (rep["last_reading"] or "none yet", reading.LAST_READING_FROM),
        "",
        "## The collection",
        "",
        "| What | Count | Where |",
        "| --- | --- | --- |",
    ]
    lines += ["| %s | %s | %s |" % row for row in rows]
    lines += [
        "",
        "## Waiting to be read",
        "",
        "What the reading rules in `harvest/reading.py` would hand to a reader today and no reader has been",
        "given. `python harvest/prep_reading.py --new DIR` writes the batches for these alone.",
        "",
        "| Kind | Waiting |",
        "| --- | --- |",
    ]
    lines += ["| %s | %s |" % (label, n(len(rep["backlog"][kind]))) for kind, label in WAITING]
    # Only in a copy of the public record, which may keep a work from an earlier harvest without its text. The
    # private repository holds every abstract, and its STATUS.md never has this line.
    if rep.get("not_readable"):
        one = rep["not_readable"] == 1
        lines += ["", "Not counted above: %s core %s (naming the disease, on human patients) whose abstract is on "
                  "record but not held in this copy, and that the skin reader does not take in full text, so none of "
                  "the readers above can be given %s." % (n(rep["not_readable"]), "work" if one else "works",
                                                          "it" if one else "them")]
    for kind, label in WAITING:
        if rep["backlog"][kind]:
            lines += ["", "%s: %s." % (label, ", ".join("`%s`" % x for x in rep["backlog"][kind]))]
    (root / STATUS).write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


# ── Running it ───────────────────────────────────────────────────────────────

# How long each step may run, in seconds, before it is stopped and the run fails. The 2026-11-16 rehearsal
# took 27 s for PubMed, 69 s for Europe PMC, 97 s for OpenAlex, 4 s for ClinicalTrials.gov, 208 s for
# extras.py, 17 s for build_catalog.py and a few seconds for each of the rest. Each limit is many times
# that, because a server that is slow but working must not stop a run. Full text is the exception: on a
# clone with none of it, fulltext.py downloads every paper, in batches of 25.
TIME_LIMITS = {"pubmed": 30 * 60, "europepmc": 30 * 60, "openalex": 45 * 60, "ctgov": 15 * 60, "extras": 60 * 60,
               "build_catalog": 20 * 60, "fulltext": 3 * 60 * 60, "derive": 15 * 60, "merge_reading": 10 * 60,
               "reading_list": 10 * 60, "site/build.py": 10 * 60, "site/publish.py": 15 * 60}
# How long a step that is being stopped has to end before it is killed.
GRACE = 5


class TimedOut(Exception):
    """A step ran longer than its limit and was stopped."""


class Stopped(BaseException):
    """The run was told to stop by a signal (termination or hang-up). Like an interrupt it is not an
    Exception, so it passes through to the code that puts the tree back or removes the copy."""

    def __init__(self, signum: int):
        super().__init__("stopped by signal %d" % signum)
        self.signum = signum


# What a stop signal does, once run_stoppable has installed _on_signal: in "act" it is raised; in "hold" (a
# section that must not be cut in two) it is noted and raised when the section ends; in "stopping" (the run
# is already stopping) it is only noted, so the clean-up that has started is never interrupted.
_signals = {"mode": "act", "noted": []}


def _stop_for(signum: int) -> BaseException:
    return KeyboardInterrupt() if signum == signal.SIGINT else Stopped(signum)


def _on_signal(signum, frame):
    """The handler for an interrupt, a termination and a hang-up. The first one stops the run; every
    later one is noted and changes nothing."""
    if _signals["mode"] == "act":
        _signals["mode"] = "stopping"
        raise _stop_for(signum)
    _signals["noted"].append(signum)


@contextlib.contextmanager
def _uninterrupted():
    """A section a stop signal must not cut in two: starting a step, ending one, putting the tree back,
    removing the copy. A signal that arrives inside is acted on when the section has ended, unless the
    run is already stopping, in which case it changes nothing."""
    if _signals["mode"] != "act":
        yield
        return
    _signals["mode"] = "hold"
    try:
        yield
    finally:
        if _signals["mode"] == "hold":
            _signals["mode"] = "act"
            if _signals["noted"]:
                _signals["mode"] = "stopping"
                raise _stop_for(_signals["noted"][0])


def extras_failed(output: str) -> list[str]:
    """The parts of extras.py that failed, from the last line it printed (extras.RESULT). Without that
    line it stopped before it could say, and every part counts as failed."""
    for line in reversed(output.splitlines()):
        if line.startswith(extras.RESULT):
            names = line[len(extras.RESULT):].split()
            return [] if names == ["none"] else names
    return list(extras.STEPS)


def _signal_group(proc: subprocess.Popen, sig: int) -> None:
    try:
        os.killpg(proc.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass


def _end(proc: subprocess.Popen) -> None:
    """End a step and everything it started. The step runs in a process group of its own, numbered as its
    own process. If the step is still running it is asked to stop and given GRACE seconds. Then whatever
    is left in the group, a process the step left behind included, is killed, and the step collected.

    The group can be signalled after the step's own process has been collected: a process number is not
    given out again while a process group of that number exists, and the group exists while anything the
    step started is alive. If nothing is, the signal finds no group; it could reach another only if the
    number had been handed out again, to a process that made itself a group leader, in the instant
    between, and macOS hands numbers out in rising order up to 99,999 before it reuses one."""
    if proc.poll() is None:
        _signal_group(proc, signal.SIGTERM)
        try:
            proc.wait(timeout=GRACE)
        except subprocess.TimeoutExpired:
            pass
    _signal_group(proc, signal.SIGKILL)
    proc.wait()


def _run(root: Path, script: Path, args: list[str], limit: float) -> tuple[int, str]:
    """Run a script of the folder being refreshed, from that folder, with no standard input, for at most
    limit seconds. What it prints is passed on as it comes, on standard error, and returned. The step
    runs in a session of its own, so an interrupt meant for the refresh does not reach it. However this
    returns or raises (the step's end, its limit, an interrupt, a signal, an error), the step and
    everything it started in its process group are ended first (_end), so nothing of the step's writes
    into the tree afterwards or holds the run past the limit. A process the step moved into a session of
    its own escapes that, and holds the run until it ends; no step starts one."""
    proc = reader = None
    lines = []

    def relay():
        for line in proc.stdout:
            lines.append(line)
            sys.stderr.write("  %s: %s" % (script.stem, line))
            sys.stderr.flush()

    try:
        # A signal while the step is being started is acted on once it has started, inside this try.
        with _uninterrupted():
            proc = subprocess.Popen([sys.executable, "-u", str(script)] + list(args), cwd=root,
                                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, encoding="utf-8", errors="replace", start_new_session=True)
            reader = threading.Thread(target=relay, daemon=True)
            reader.start()
        try:
            proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            raise TimedOut("%s ran longer than its limit of %s and was stopped" % (script.stem, _duration(limit))) from None
    finally:
        with _uninterrupted():
            if proc is not None:
                _end(proc)
            if reader is not None:
                reader.join(timeout=GRACE)
            if proc is not None:
                proc.stdout.close()
    return proc.returncode, "".join(lines)


def _duration(seconds: float) -> str:
    return "%d min" % round(seconds / 60) if seconds >= 60 else "%g s" % seconds


def _git(root: Path, *args: str) -> subprocess.CompletedProcess:
    """git in a session of its own, so a Ctrl-C from a terminal, which reaches the whole process group,
    cannot kill the git that is putting the tree back; the refresh's own handler decides what it does."""
    return subprocess.run(["git", "-C", str(root)] + list(args), capture_output=True, text=True,
                          start_new_session=True)


def _status(root: Path) -> subprocess.CompletedProcess:
    """git status with every untracked file and every submodule listed, whatever anyone's git settings
    say (status.showUntrackedFiles=no would otherwise hide new files)."""
    return _git(root, "status", "--porcelain", "--untracked-files=all", "--ignore-submodules=none")


def restore(root: Path) -> None:
    """Put the working tree back to the last commit: every tracked file as committed, and every file the
    run created removed. Only for a run that began on a clean tree, where every untracked file that git
    does not ignore was made by the run. Files git ignores (data/pdf/, site/dist/) are never touched.
    When a git command fails, the error says which, what git said, and what state the tree is in."""
    for what, args, state in (
            ("git restore", ["restore", "--source=HEAD", "--staged", "--worktree", "--", "."],
             "nothing has been put back yet"),
            ("git clean", ["clean", "-d", "--force", "--quiet", "--", "."],
             "the tracked files are back as committed, but files the run created may still be there")):
        done = _git(root, *args)
        if done.returncode != 0:
            raise RuntimeError("%s failed while putting the working tree back: %s\nThe working tree: %s. "
                               "Look at git status before running again."
                               % (what, (done.stderr or done.stdout).strip(), state))
    left = _status(root)
    if left.returncode != 0 or left.stdout.strip():
        raise RuntimeError("the working tree could not be put back as it was:\n" + (left.stdout or left.stderr))


def _folder(root: Path, source: str) -> dict[str, str]:
    """Each file of data/raw/<source>/ and a hash of its bytes, to tell whether a step changed it."""
    folder = root / "data" / "raw" / source
    return {f.relative_to(folder).as_posix(): hashlib.sha256(f.read_bytes()).hexdigest()
            for f in sorted(folder.rglob("*")) if f.is_file()}


def _steps(root: Path, started: str, allow_stale: frozenset[str]) -> tuple[list[str], list[str]]:
    """Run STEPS in order. Returns (failures, the parts of extras.py that failed). Stops at the first
    failure. A source allowed to stay stale must leave its raw folder exactly as it was: a download that
    died part way can have replaced files without writing its query.json."""
    kept = {source: _folder(root, source) for source in allow_stale}
    parts_failed = []
    for name, args in STEPS:
        say("refresh: %s %s" % (name, " ".join(args)))
        began = time.monotonic()
        try:
            code, output = _run(root, root / "harvest" / (name + ".py"), args, TIME_LIMITS[name])
        except TimedOut as err:
            return [str(err)], parts_failed
        say("refresh: %s took %.0f s (limit %s)" % (name, time.monotonic() - began, _duration(TIME_LIMITS[name])))
        if name in REQUIRED:
            fresh = refreshed(root, name, started)
            if not fresh and name not in allow_stale:
                # A harvester that runs out of its allowance exits 0, so its last line is the reason, not the code.
                return ["%s was not downloaded again (exit code %d: %s). Its query.json is from %s"
                        % (name, code, last_line(output), _source(root, name)["fetched_at"] or "no download")], parts_failed
            if fresh and code != 0:
                return ["%s stopped with exit code %d after its download: %s" % (name, code, last_line(output))], parts_failed
            if not fresh and _folder(root, name) != kept[name]:
                return ["%s was allowed to stay stale, but data/raw/%s/ changed while its query.json did not "
                        "(exit code %d): a download that stopped part way" % (name, name, code)], parts_failed
        elif name == "extras":
            parts_failed = extras_failed(output)
        elif code != 0:
            return ["%s stopped with exit code %d: %s" % (name, code, last_line(output))], parts_failed
    return [], parts_failed


def last_line(output: str) -> str:
    """The last line a step printed, which for a step that stops is its reason, so that the summary under
    "refresh stopped:" carries it and not only the exit code."""
    return (output.strip().splitlines() or ["(it printed nothing)"])[-1].strip()


def has_publish_check(root: Path) -> bool:
    """True when the folder being refreshed carries site/publish.py, as the private repository does. A folder
    without it is a copy of the public record (public_record.is_public_copy)."""
    return not public_record.is_public_copy(root)


def _strip_copy(root: Path) -> list[str]:
    """In a copy of the public record, take out of the catalog what the public record must not hold: the
    abstracts and the email addresses the downloads brought back. The private repository keeps them. Then
    look through the whole catalog folder: an abstract or an address left in any field stops the run (and the
    tree is put back), so a copy never commits one."""
    if not public_record.is_public_copy(root):
        return []
    counts = public_record.strip_catalog(root / "data" / "catalog")
    left = public_record.check_catalog(root / "data" / "catalog")
    if left:
        return ["the catalog of this copy still holds what the public record must not, after the strip "
                "(add the field to harvest/public_record.py): " + "; ".join(left[:10])]
    say("refresh: this copy's catalog keeps no abstract and no email address: %d records stripped, %d "
        "addresses removed. The text is kept in data/%s/, which git ignores."
        % (counts["dropped"], counts["emails"], public_record.TEXT_FOLDER))
    return []


def _site_checks(root: Path, target: Path) -> list[str]:
    checks = [("build.py", [])] + ([("publish.py", ["--check", str(target)])] if has_publish_check(root) else [])
    for script, args in checks:
        try:
            code, output = _run(root, root / "site" / script, args, TIME_LIMITS["site/" + script])
        except TimedOut as err:
            return [str(err)]
        if code != 0:
            return ["site/%s failed: %s" % (script, last_line(output))]
    return []


def _finish(root: Path, before: dict, after: dict, started: str, stale: list[str], parts_failed: list[str]) -> int:
    """Write the report and STATUS.md of a run that passed every check."""
    rep = report(before, after, root, started, stale + ["extras:" + part for part in parts_failed])
    write_json(root / REPORT, rep)
    write_status(root, rep)
    added = sum(len(ids) for ids in rep["works"]["added"].values())
    say("refreshed: %d works (%d new), %d trials (%d new). Stale: %s. Waiting to be read: %s. Share image %s."
        % (rep["counts"]["after"]["works"], added, rep["counts"]["after"]["trials"], len(rep["trials"]["added"]),
           ", ".join(rep["stale"]) or "none", ", ".join("%d %s" % (len(v), k) for k, v in rep["backlog"].items()),
           "matches the catalog" if rep["share_image"]["matches"] else "is out of date: redraw it with site/og_card.py"))
    return EXIT_STALE if parts_failed else EXIT_OK


def _refresh(root: Path, target: Path, allow_stale: frozenset[str], undo: bool) -> int:
    """One refresh of the folder root. target is the staas.fund checkout site/publish.py checks against.
    undo: put the tree back when a check fails (a dry run's copy is thrown away instead)."""
    started = now()
    before = snapshot(root)
    failures, parts_failed = _steps(root, started, allow_stale)
    if not failures:
        stale = [source for source in REQUIRED if not refreshed(root, source, started)]
        after = snapshot(root)
        failures = guards(before, after, stale, allow_stale)
        if not failures:
            failures = _strip_copy(root) or _site_checks(root, target)
        if not failures:
            return _finish(root, before, after, started, stale, parts_failed)
    say("refresh stopped:")
    for failure in failures:
        say("  " + failure)
    if undo:
        with _uninterrupted():
            restore(root)
        say("The working tree is back as it was before the run.")
    return EXIT_GUARD


def _leave_out(root: Path):
    """What a dry run does not copy: the git folder (a copy without one cannot be pushed anywhere) and
    everything git ignores, as git lists it, so .gitignore stays the one list: the built site, downloads
    kept out of the history, Python's caches, secrets. None when git cannot say what it ignores."""
    listed = _git(root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
    if listed.returncode != 0:
        return None
    skip = {root / ".git"} | {root / path.rstrip("/") for path in listed.stdout.split("\0") if path}

    def ignore(folder, names):
        return [name for name in names if Path(folder) / name in skip]
    return ignore


def _can_refresh(root: Path) -> str:
    """"" when root is the top of a git repository with nothing uncommitted, else why not."""
    top = _git(root, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        return "%s is not a git repository, so a run that fails a check could not be undone. (%s)" % (root, top.stderr.strip())
    if Path(top.stdout.strip()).resolve() != root:
        return ("%s is not the top of a git repository (it is inside %s), so a run that fails a check could not be "
                "undone." % (root, top.stdout.strip()))
    dirty = _status(root)
    if dirty.returncode != 0:
        return "git status failed in %s: %s" % (root, dirty.stderr.strip())
    if dirty.stdout.strip():
        return ("the working tree has uncommitted changes. Commit them first, so that a run that fails a check can "
                "be undone without touching them.\n" + dirty.stdout)
    return ""


def _publish_target(root: Path, target: Path) -> str:
    """"" when site/publish.py --check can run against target, by its own rule, else what is missing.
    Checked before anything is downloaded, so a clone that cannot pass it does not spend the downloads.
    A copy without site/publish.py has no publishing check to run: it says so, and nothing is missing."""
    if not has_publish_check(root):
        say(SKIPPED_PUBLISH_CHECK)
        return ""
    if publish is None:
        return "%s is here, but this refresh was started from a copy without it" % (root / PUBLISH_CHECK)
    try:
        publish.check_address()
    except SystemExit as err:
        return "%s\nThe refresh runs site/publish.py --check at its end, which builds for the live address only." % err
    try:
        publish.check_target(target)
    except SystemExit as err:
        return "%s\nThe refresh runs site/publish.py --check at its end, and that needs this repository inside the " \
               "staas.fund checkout (%s)." % (err, target)
    return ""


def run(root: Path, dry_run: bool = False, allow_stale: frozenset[str] = frozenset()) -> int:
    """Refresh root, or with dry_run a temporary copy of it. Returns EXIT_OK, EXIT_GUARD or EXIT_STALE."""
    root = Path(root).resolve()
    unknown = set(allow_stale) - set(REQUIRED)
    if unknown:
        raise ValueError("only a required source can be allowed to stay stale (%s), not %s"
                         % (", ".join(REQUIRED), ", ".join(sorted(unknown))))
    # site/publish.py --check looks for the staas.fund checkout this repository sits in. A copy sits in
    # a temporary folder, so it is given the real one. With --check, publish.py copies nothing.
    target = root.parent
    if not dry_run:
        why = _can_refresh(root)
        if why:
            say("refresh stopped before it began: " + why)
            return EXIT_GUARD
    why = _publish_target(root, target)
    if why:
        say("refresh stopped before it began: " + why)
        return EXIT_GUARD
    if not dry_run:
        try:
            return _refresh(root, target, frozenset(allow_stale), undo=True)
        except BaseException:
            # Stopped part way, by an error, an interrupt or a signal: the step has already been ended
            # (_run), and a half-made catalog is never left behind.
            with _uninterrupted():
                restore(root)
            say("The working tree is back as it was before the run.")
            raise
    leave_out = _leave_out(root)
    if leave_out is None:
        say("refresh stopped before it began: git could not list what it ignores in %s, so a copy could take a "
            "secret along." % root)
        return EXIT_GUARD
    work = Path(tempfile.mkdtemp(prefix="myo-refresh-"))
    code = EXIT_GUARD
    try:
        copy = work / root.name
        say("dry run: copying %s to %s" % (root, copy))
        shutil.copytree(root, copy, ignore=leave_out, symlinks=True)
        code = _refresh(copy, target, frozenset(allow_stale), undo=False)
        if code != EXIT_GUARD:
            print((copy / REPORT).read_text(encoding="utf-8"))
            print((copy / STATUS).read_text(encoding="utf-8"), end="")
    finally:
        with _uninterrupted():
            try:
                shutil.rmtree(work)
            except OSError as err:
                say("THE DRY RUN'S COPY COULD NOT BE REMOVED. It holds private material, health information "
                    "included. Remove it by hand: %s (%s)" % (work, err))
                code = EXIT_GUARD
    return code


def run_stoppable(root: Path, dry_run: bool = False, allow_stale: frozenset[str] = frozenset()) -> int:
    """run() as the command runs it. An interrupt, a termination or a hang-up stops it: the step is ended
    and the tree put back (or the copy removed) before it exits, and a later signal cannot cut that short.
    A signal the command was started to ignore stays ignored: started with nohup, closing the terminal
    does not stop it. Returns 128 plus the signal's number when stopped, as a shell does. The signal
    handlers are put back as they were when it returns."""
    _signals.update(mode="act", noted=[])
    saved = {}
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(sig) != signal.SIG_IGN:
            saved[sig] = signal.signal(sig, _on_signal)
    try:
        return run(root, dry_run=dry_run, allow_stale=allow_stale)
    except Stopped as stop:
        say("refresh stopped by signal %d" % stop.signum)
        return 128 + stop.signum
    except KeyboardInterrupt:
        say("refresh stopped by an interrupt")
        return 128 + signal.SIGINT
    finally:
        for sig, handler in saved.items():
            signal.signal(sig, signal.SIG_DFL if handler is None else handler)
        _signals.update(mode="act", noted=[])


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="python harvest/refresh.py",
                                     description="Download every source again, rebuild the catalog, check it and report.")
    parser.add_argument("--dry-run", action="store_true", help="do all of it in a temporary copy; change nothing here")
    parser.add_argument("--allow-stale", action="append", default=[], choices=REQUIRED, metavar="SOURCE",
                        help="go on when this required source could not be downloaded again; may be given more than once")
    args = parser.parse_args(argv)
    return run_stoppable(Path(__file__).resolve().parent.parent, dry_run=args.dry_run,
                         allow_stale=frozenset(args.allow_stale))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
