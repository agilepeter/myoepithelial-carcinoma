"""What the readers have been given, and what waits for them.

Some parts of the catalog are read from the texts by a model, not matched by rule: the case registry,
the skin cases read in full text, the drug treatments and the trial eligibility. The rules below choose
what a reader is given; prep_reading.py writes the batches with them. data/read/offered.json records
which ids were handed to a reader, and on what day. What the rules would hand out today and no reader
has been given yet is the backlog, which harvest/refresh.py reports after every harvest.

What was offered is the record of what was read. Every reader of these kinds writes a record for each
item it is given, also one it found nothing in, and merge_reading.py refuses a reading that leaves one out.

data/read/reading_log.json records each reading pass: its date and how many items of each kind it
read. The site dates every page built from a reading by it, so a page says when it was read, not
when it was built. merge_reading.py appends one entry for each pass it merges, and nothing else writes it.
"""

import datetime
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import identity  # noqa: E402
import public_record  # noqa: E402
from common import read_jsonl, write_json  # noqa: E402

# The kinds of reading, as named in offered.json.
KINDS = ("cases", "trials", "drugs", "skin_fulltext")
OFFERED = "offered.json"
# Each reading pass: {"date": "YYYY-MM-DD", "read": {kind: how many}}. Its kinds are those of KINDS and
# the readings nothing is offered for by these rules, such as "stains" and "lookalikes". For the kinds of
# KINDS the count is the ids offered to the reader. Nothing records what was handed over for "stains" and
# "lookalikes", so theirs is the works the reading returned a row for.
READING_LOG = "reading_log.json"

DRUG = re.compile(r"chemother|doxorubicin|adriamycin|cisplatin|carboplatin|ifosfamide|paclitaxel|docetaxel|etoposide|vincristine"
                  r"|cyclophosphamide|gemcitabine|methotrexate|5-fluorouracil|capecitabine|pembrolizumab|nivolumab|ipilimumab"
                  r"|immunother|checkpoint|targeted therap|tyrosine kinase|pazopanib|imatinib|sunitinib|apatinib|anlotinib|lenvatinib"
                  r"|axitinib|sorafenib|larotrectinib|entrectinib|tazemetostat|trastuzumab|bevacizumab|everolimus|olaparib|\binhibitor", re.I)
# The registry statuses in which a trial is open: a patient could still ask about it. Whether a trial is
# open is decided by is_open() below, from these and from whether the registry still returns the trial.
LIVE = {"RECRUITING", "NOT_YET_RECRUITING", "ACTIVE_NOT_RECRUITING", "ENROLLING_BY_INVITATION"}


def held(fulltext: Path, catalog: Path | None = None) -> set[str]:
    """The PMC IDs whose full text is on disk. Given the catalog folder, a copy that holds no full text
    (the public record carries only the list of which papers are held) reads catalog/fulltext_held.jsonl."""
    have = {f.name[:-7] for f in fulltext.glob("PMC*.xml.gz")}
    listed = catalog / "fulltext_held.jsonl" if catalog else None
    if not have and listed and listed.exists():
        have = {r["pmcid"] for r in read_jsonl(listed)}
    return have


def core_works(papers: list[dict]) -> list[dict]:
    """Works that name the disease, on human patients."""
    return [p for p in papers if p["tier"] == "core" and not p["is_animal"]]


def readable(p: dict) -> bool:
    """True for a work whose abstract is here to be read. A copy of the public record holds a work's text only
    when one of its own harvests returned the work, so a work kept from an earlier harvest can have an abstract
    (has_abstract) that is not here. Such a work is never handed to a reader, who would be given nothing to
    read, and so it does not wait to be read either. The private repository holds every abstract."""
    return bool(p["has_abstract"] and p.get("abstract"))


def no_text(p: dict, have: set[str]) -> bool:
    """True for a work with an abstract on record that is not here (readable) and no full text on disk either.
    have: held(fulltext), the PMC IDs whose full text is on disk. The verification batch leaves such a work out:
    its checker is given the full text where it is held, so a work held in full text stays in it."""
    return bool(p["has_abstract"]) and not readable(p) and p["pmcid"] not in have


def unreadable(papers: list[dict], have: set[str]) -> list[dict]:
    """Core works whose abstract is on record but not here, and that the skin reader does not take in full text
    (skin_fulltext). The case, drug, stain and look-alike readers read the abstract, so none of the readers whose
    backlog is counted is given them, and they never wait to be read. A work held in full text is counted here
    unless the skin reader takes it. A cited one may still go to the source checker, which reads full text."""
    core = core_works(papers)
    skin = {p["id"] for p in skin_fulltext(core, have)}
    return [p for p in core if p["has_abstract"] and not readable(p) and p["id"] not in skin]


def case_reports(cases: list[dict], by_id: dict[str, dict]) -> list[dict]:
    """Rows of the case registry whose work has an abstract to read. by_id: identity.lookup(papers)."""
    return [c for c in cases if readable(by_id[c["id"]])]


def skin_fulltext(core: list[dict], have: set[str]) -> list[dict]:
    """Works closest to a skin diagnosis that name the disease in the title and are held in full text."""
    return [p for p in core if p["focus"] == "primary" and p["named_in_title"] and p["pmcid"] in have]


def drug_works(core: list[dict]) -> list[dict]:
    """Works whose abstract names a drug or a kind of drug treatment."""
    return [p for p in core if readable(p) and DRUG.search(p["abstract"])]


def drug_trials(trials: list[dict]) -> list[dict]:
    """Trials that name myoepithelial tumours: their records say what drug is being given."""
    return [t for t in trials if t["names_myoepithelial"]]


def is_open(trial: dict, live: set[str] = LIVE) -> bool:
    """The one rule for an open trial, which the reading rules, the trials page and the front page all
    use: its status is one of the open ones and the registry search still returns it. A trial the search
    no longer returns keeps its last status, which says nothing about it now."""
    return trial["status"] in live and not trial.get("last_returned")


def open_trials(trials: list[dict], live: set[str] = LIVE) -> list[dict]:
    """Open treatment trials, whose eligibility a reader judges."""
    return [t for t in trials if is_open(t, live) and t["study_type"] == "INTERVENTIONAL"]


def candidates(catalog: Path, fulltext: Path) -> dict[str, list[str]]:
    """Every id that the rules in prep_reading.py would hand to a reader today, by kind."""
    papers = public_record.read_papers(catalog)
    trials = read_jsonl(catalog / "trials.jsonl")
    by_id = identity.lookup(papers)
    core = core_works(papers)
    return {
        "cases": [c["id"] for c in case_reports(read_jsonl(catalog / "cases.jsonl"), by_id)],
        "trials": [t["nct_id"] for t in open_trials(trials)],
        "drugs": [p["id"] for p in drug_works(core)] + [t["nct_id"] for t in drug_trials(trials)],
        "skin_fulltext": [p["id"] for p in skin_fulltext(core, held(fulltext))],
    }


def _entries(read_dir: Path) -> list[dict]:
    path = read_dir / OFFERED
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else []


def offered(read_dir: Path) -> dict[str, set[str]]:
    """Ids already handed to a reader, from data/read/offered.json."""
    out = {kind: set() for kind in KINDS}
    for entry in _entries(read_dir):
        for kind in KINDS:
            out[kind].update(entry.get(kind) or [])
    return out


def reading_log(read_dir: Path) -> list[dict]:
    """The reading passes in data/read/reading_log.json, or [] when the file is not there, before the first
    pass. Stops, naming the file and the pass, on a log that is not a list of {"date": "YYYY-MM-DD",
    "read": {kind: whole number}}: a page dated from a log it cannot read would print a wrong date."""
    path = read_dir / READING_LOG
    if not path.exists():
        return []
    try:
        log = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as err:
        raise SystemExit("%s is not JSON: %s" % (path, err))
    if not isinstance(log, list):
        raise SystemExit("%s must hold a list of reading passes, and holds something else" % path)
    for n, entry in enumerate(log, 1):
        fault = log_fault(entry)
        if fault:
            raise SystemExit("%s, pass %d: %s" % (path, n, fault))
    return log


def log_fault(entry) -> str:
    """What is wrong with one pass of the reading log, or "" when nothing is."""
    if not isinstance(entry, dict):
        return "a pass must be an object with a date and what was read"
    date = entry.get("date")
    if not isinstance(date, str):
        return "no date" if date is None else "the date must be text written YYYY-MM-DD, not %r" % (date,)
    try:
        ok = re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) and datetime.date.fromisoformat(date)
    except ValueError:
        ok = False
    if not ok:
        return "the date %r is not a day written YYYY-MM-DD" % date
    read = entry.get("read")
    if not isinstance(read, dict):
        return "no object saying how many items of each kind were read"
    for kind, n in read.items():
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            return "the count for %s must be a whole number, not %r" % (kind, n)
    return ""


# Where last_reading_date() takes the date from, in words, for STATUS.md.
LAST_READING_FROM = "the newest date in `data/read/%s`" % READING_LOG


def last_reading_date(read_dir: Path) -> str:
    """The day of the last reading pass, as LAST_READING_FROM says, or "" before the first. Handing ids
    to a reader is not reading them: offered.json does not date a pass."""
    return max((e["date"] for e in reading_log(read_dir)), default="")


def backlog(catalog: Path, read_dir: Path, fulltext: Path) -> dict[str, list[str]]:
    """candidates minus offered, with former ids resolved: an id offered before a later harvest found
    the work or the trial under another id still counts as offered."""
    works = identity.lookup(read_jsonl(catalog / "papers.jsonl"))
    trials = identity.lookup(read_jsonl(catalog / "trials.jsonl"), "nct_id")

    def current(ident):
        if ident in works:
            return works[ident]["id"]
        if ident in trials:
            return trials[ident]["nct_id"]
        return ident

    given = offered(read_dir)
    out = {}
    for kind, ids in candidates(catalog, fulltext).items():
        done = {current(x) for x in given[kind]}
        out[kind] = [x for x in ids if current(x) not in done]
    return out


def record_offer(read_dir: Path, manifest: dict[str, list[str]], date: str) -> None:
    """Record that the ids in manifest, by kind, were handed to a reader on date. Offers made on one
    day are one entry. The file holds ids and dates only: it is copied into the public record."""
    unknown = set(manifest) - set(KINDS)
    if unknown:
        raise ValueError("not a kind of reading: %s" % ", ".join(sorted(unknown)))
    entries = _entries(read_dir)
    entry = next((e for e in entries if e["date"] == date), None)
    if entry is None:
        entry = {"date": date}
        entries.append(entry)
    for kind in KINDS:
        entry[kind] = list(dict.fromkeys((entry.get(kind) or []) + list(manifest.get(kind) or [])))
    entries.sort(key=lambda e: e["date"])
    write_json(read_dir / OFFERED, entries)
