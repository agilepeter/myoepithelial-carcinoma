"""Check and merge what the readers extracted into the catalog.

    python harvest/merge_reading.py data/read                     rebuild the catalog from every reading on record
    python harvest/merge_reading.py DIR [--date YYYY-MM-DD]       merge a reading pass from DIR, a folder of batches

Given data/read, it rebuilds the catalog's reading files from every reading kept there and writes
nothing else: the refresh runs it so, after derive.py has rebuilt the case registry by rule. Given
another folder, it merges a reading pass: the folder that prep_reading.py wrote, with its manifest.json,
and the files the readers wrote into it. A pass is all or nothing. Every id in every reading file must
be one the manifest handed out for that kind, every line must parse, every kind handed out must have
been read, every item handed out for the kinds of reading.KINDS must have a record, and the date may
not be before the newest pass on record; on any fault nothing at all is written. Otherwise the readers'
files are added to data/read beside the earlier ones as <name>_<YYYY-MM-DD>.jsonl (with _2, _3 for a
second or third pass that day), the pass is appended to reading_log.json, the offer is recorded in
offered.json, and the catalog is rebuilt. An earlier reading file is never rewritten. A merge that
stopped part way is finished by running the same command again (see merge_pass). This is the only code that appends to the
reading log, so each pass the changes page lists is one whose readings were merged.

The catalog files it writes:
    data/catalog/cases.jsonl        the registry, with read fields replacing the rule-based ones
    data/catalog/skin_cases.jsonl   patients from skin papers read in full
    data/catalog/treatments.jsonl   drug treatments reported
    data/catalog/trials_read.jsonl  open trials with an eligibility judgment
    data/catalog/stains.jsonl       immunostain rates
    data/catalog/lookalikes.jsonl   tumors it is confused with
    data/catalog/verification.jsonl each cited claim checked against its source

The readings of a kind are taken pass by pass, oldest first: the undated files (cases_read_1.jsonl,
drugs_read.jsonl, ...) are the first pass, then the dated files by date and number. A later reading of
a work or a trial replaces every row an earlier one gave it, as several rows can hold one id (a
regimen, a stain, a look-alike, a patient each). A reading that returned no row for an id replaces
nothing, so an earlier row for it stays.

A reading names a work or a trial by the id it had when it was read. A later
harvest may have found the work under a new id, or the registry may have merged
the trial into another; the old id is then in the record's "former_ids", and
the catalog files name the record by its current id.
"""

import argparse
import datetime
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import identity  # noqa: E402
import reading  # noqa: E402
import common  # noqa: E402
from common import CATALOG, DATA, ROOT, log, read_jsonl, write_jsonl  # noqa: E402

READ = DATA / "read"
SUMMARY = ROOT / "notes" / "verification-summary.md"
GROUPS = {"salivary", "soft_tissue", "skin", "breast", "lung", "bone", "head_neck_other", "gyn", "other"}
# Each kind of reading: what its files are named from (data/read/<name>.jsonl, <name>_1.jsonl and so on
# for the first pass, <name>_<YYYY-MM-DD>[_n].jsonl after it), the catalog file it builds, and the field
# that names the work, the trial or the cited source a row is about.
READINGS = {
    "cases": ("cases_read", "cases.jsonl", "id"),
    "skin_fulltext": ("skin_read", "skin_cases.jsonl", "id"),
    "drugs": ("drugs_read", "treatments.jsonl", "id"),
    "trials": ("trials_read", "trials_read.jsonl", "nct_id"),
    "stains": ("stains_read", "stains.jsonl", "id"),
    "lookalikes": ("lookalikes_read", "lookalikes.jsonl", "id"),
    "verification": ("verification", "verification.jsonl", "key"),
}
# The kinds a pass writes to the reading log. Those of reading.KINDS count the ids offered; stains and
# look-alikes count the works the reading returned a row for (see READING_LOG in reading.py). A check of
# the site's own sources is not a reading of the collection, and is not logged.
LOGGED = reading.KINDS + ("stains", "lookalikes")
MANIFEST = "manifest.json"
# What prep_reading.py writes into a folder of batches besides the manifest.
PREPARED_FILE = re.compile(r"cases_batch_\d+\.jsonl|(skin|drugs|trials|stains|lookalikes)_input\.jsonl"
                           r"|verify_input\.json|essentials_en\.json")
PREPARED_FOLDERS = {"skin_fulltext", "verify_fulltext"}


def current_ids():
    """A function giving the current id of a work or a trial named by any id it has had. Ids of
    neither (a REFS key, a work not in the catalog) come back as they are."""
    def found(name, key):
        path = CATALOG / name
        return identity.lookup(read_jsonl(path), key) if path.exists() else {}
    works, trials = found("papers.jsonl", "id"), found("trials.jsonl", "nct_id")

    def current(ident):
        if ident in works:
            return works[ident]["id"]
        if ident in trials:
            return trials[ident]["nct_id"]
        return ident
    return current


def resolve(rows, current):
    """Name each row's work or trial by its current id. The copy in data/read/ keeps what the reader wrote."""
    for row in rows:
        for field in ("id", "nct_id"):
            if row.get(field):
                row[field] = current(row[field])
    return rows


def load(path):
    """Read JSONL, skipping lines that do not parse, and say how many were skipped."""
    rows, bad = [], 0
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except ValueError:
            bad += 1
    if bad:
        log("  %s: %d unparseable lines skipped" % (path.name, bad))
    return rows


def place(name, stem):
    """Where a file of data/read named name stands among the readings named from stem, as a sort key:
    ("", n) for the first pass's undated files, (date, n) for the nth pass of that date. None when the
    file is not one of them."""
    m = re.fullmatch(re.escape(stem) + r"(?:_(\d{4}-\d{2}-\d{2})(?:_(\d+))?|_(\d+))?\.jsonl", name)
    if not m:
        return None
    date, n, batch = m.groups()
    return (date, int(n or 1)) if date else ("", int(batch or 0))


def all_files(read_dir):
    """[(kind, place, path)] for every reading file in read_dir, merged or not."""
    found = []
    for path in read_dir.glob("*.jsonl"):
        for kind, (stem, _, _) in READINGS.items():
            at = place(path.name, stem)
            if at:
                found.append((kind, at, path))
    return found


def merged(at, passes):
    """Whether the reading file at place at belongs to a pass in the reading log, passes. The undated
    files are the first pass; the nth pass of a day is merged once the log holds n passes of that day."""
    date, n = at
    return not date or n <= sum(1 for e in passes if e["date"] == date)


def on_record(read_dir):
    """{kind: [(place, path)]}, every reading file of a pass in the reading log, oldest pass first. The
    files of a pass whose merge stopped before its log entry was written are left out (see unfinished)."""
    passes = reading.reading_log(read_dir)
    found = {kind: [] for kind in READINGS}
    for kind, at, path in all_files(read_dir):
        if merged(at, passes):
            found[kind].append((at, path))
    return {kind: sorted(files) for kind, files in found.items()}


def unfinished(read_dir):
    """The reading files in read_dir of a pass not in the reading log: a merge stopped part way."""
    passes = reading.reading_log(read_dir)
    return sorted(path for _, at, path in all_files(read_dir) if not merged(at, passes))


def combined(sources, field, current):
    """The rows of one kind from sources, [(place, rows)], taken oldest first: the rows a reading gives
    a work or a trial replace every row an earlier reading gave it."""
    out = []
    for _, rows in sorted(sources, key=lambda s: s[0]):
        rows = resolve([dict(r) for r in rows], current)
        ids = {r.get(field) for r in rows}
        out = [r for r in out if r.get(field) not in ids] + rows
    return out


def cases(rows):
    """The case registry with the read fields of rows put in, or None with nothing read."""
    read = {row.get("id"): row for row in rows}
    if not read:
        return None
    registry = read_jsonl(CATALOG / "cases.jsonl")
    merged = 0
    for c in registry:
        r = read.get(c["id"])
        c["read"] = bool(r)
        if not r:
            c.setdefault("status", None)
            continue
        merged += 1
        c["not_this_disease"] = r.get("is_myoepithelial_carcinoma") is False
        c["patients_in_report"] = r.get("patients_in_report") or 1
        c["age"], c["age_unit"] = r.get("age"), r.get("age_unit") if r.get("age") is not None else None
        c["age_years"] = None
        if isinstance(c["age"], (int, float)):
            unit = c["age_unit"] or "year"
            c["age_years"] = c["age"] if unit == "year" else round(c["age"] / {"month": 12.0, "week": 52.0, "day": 365.0}.get(unit, 1.0), 1)
        c["child"] = c["age_years"] is not None and c["age_years"] < 18
        c["sex"] = r.get("sex") or ""
        c["site"] = (r.get("primary_site") or "").strip().capitalize()
        if r.get("site_group") in GROUPS:
            c["site_group"] = "" if r["site_group"] == "other" else r["site_group"]
        c["arose_in"] = r.get("arose_in")
        c["size_cm"] = r.get("size_cm") if isinstance(r.get("size_cm"), (int, float)) else None
        c["treatments"] = [t for t in r.get("treatments") or [] if isinstance(t, str)]
        c["drugs"] = [d for d in r.get("drugs") or [] if isinstance(d, str)]
        c["margin"] = r.get("margin")
        c["genes"] = [g for g in r.get("genes_or_fusions") or [] if isinstance(g, str)]
        c["recurrence"], c["metastasis"] = r.get("recurrence"), r.get("metastasis")
        c["metastasis_sites"] = [s for s in r.get("metastasis_sites") or [] if isinstance(s, str)]
        c["follow_up_months"] = r.get("follow_up_months") if isinstance(r.get("follow_up_months"), (int, float)) else None
        c["status"] = r.get("status_at_last_follow_up")
        c["confidence"] = r.get("confidence")
        c["events"] = [name for name, on in (("recurrence", c["recurrence"] == "yes"), ("metastasis", c["metastasis"] == "yes"),
                                             ("death", (c["status"] or "").startswith("died"))) if on]
    log("cases: %d of %d registry entries now come from a read abstract; %d flagged as a different diagnosis; %d describe several patients"
        % (merged, len(registry), sum(1 for c in registry if c.get("not_this_disease")),
           sum(1 for c in registry if (c.get("patients_in_report") or 1) > 1)))
    return registry



def catalog_files(sources, current):
    """{catalog file: rows} built from sources, {kind: [(place, rows)]}. A kind with no reading is left out."""
    files = {}
    for kind, (_, target, field) in READINGS.items():
        if not sources.get(kind):
            continue
        rows = combined(sources[kind], field, current)
        if kind == "cases":
            rows = cases(rows)
            if rows is None:
                continue
        else:
            log("%s: %d lines, %d distinct %s" % (target, len(rows), len({r.get(field) for r in rows}), field))
        files[target] = rows
    return files


def rebuild(read_dir):
    """Rebuild the catalog from every reading in read_dir. Writes nothing into read_dir."""
    current = current_ids()
    for path in unfinished(read_dir):
        log("  %s is left out: the merge of its pass stopped before the pass was logged. Run that merge again, "
            "with the same folder and date, to finish it" % path.name)
    sources = {kind: [(at, load(path)) for at, path in files] for kind, files in on_record(read_dir).items()}
    for target, rows in catalog_files(sources, current).items():
        write_jsonl(CATALOG / target, rows)
    path = read_dir / "skin_reviews.json"
    if path.exists():
        reviews = resolve(json.loads(path.read_text(encoding="utf-8")), current)
        (CATALOG / "skin_reviews.json").write_text(json.dumps(reviews, ensure_ascii=False, indent=2) + "\n",
                                                   encoding="utf-8", newline="\n")
    path = read_dir / "verification_summary.md"
    if path.exists():
        summary(path, SUMMARY)


def kind_of(name):
    for kind, (stem, _, _) in READINGS.items():
        if name == stem + ".jsonl" or (name.startswith(stem + "_") and name.endswith(".jsonl")):
            return kind
    return None


def check_pass(src, date):
    """What a pass from src dated date would add, or the faults that stop it: (faults, manifest, {kind: text
    of the new file}, log entry)."""
    faults, texts, rows = [], {}, {}
    try:
        manifest = json.loads((src / MANIFEST).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ["%s has no %s: write the batches with harvest/prep_reading.py, which writes it" % (src, MANIFEST)], {}, {}, {}
    except ValueError as err:
        return ["%s is not JSON: %s" % (src / MANIFEST, err)], {}, {}, {}
    if not isinstance(manifest, dict) or any(k not in READINGS or not isinstance(v, list) for k, v in manifest.items()):
        return ["%s must hold, for kinds of reading only, the list of ids handed out" % (src / MANIFEST)], {}, {}, {}
    handed = {kind: set(ids) for kind, ids in manifest.items()}
    for path in sorted(src.iterdir()):
        name = path.name
        if name.startswith(".") or name == MANIFEST or (path.is_dir() and name in PREPARED_FOLDERS) \
                or (path.is_file() and PREPARED_FILE.fullmatch(name)):
            continue
        kind = kind_of(name) if path.is_file() else None
        if kind is None:
            faults.append("%s is neither a batch nor a reading file: a reading of a kind is named %s"
                          % (name, ", ".join("%s_<date>.jsonl" % stem for stem, _, _ in READINGS.values())))
            continue
        named = re.findall(r"\d{4}-\d{2}-\d{2}", name)
        if any(day != date for day in named):
            faults.append("%s is named for %s, and this pass is dated %s" % (name, named[0], date))
        field = READINGS[kind][2]
        text = path.read_text(encoding="utf-8")
        for n, line in enumerate(text.splitlines(), 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                faults.append("%s, line %d does not parse" % (name, n))
                continue
            if not isinstance(row, dict):
                faults.append("%s, line %d is not a record" % (name, n))
            elif row.get(field) not in handed.get(kind, ()):
                faults.append("%s, line %d: %s %r was not handed out for %s in %s"
                              % (name, n, field, row.get(field), kind, MANIFEST))
            else:
                rows.setdefault(kind, []).append(row)
        texts[kind] = texts.get(kind, "") + text + ("" if text.endswith("\n") or not text else "\n")
    for kind, ids in manifest.items():
        if ids and kind not in texts:
            faults.append("%d ids were handed out for %s and no reading of them is in %s" % (len(ids), kind, src))
        elif kind in reading.KINDS:
            # Every reader of these kinds writes a record for each item, also one it found nothing in, so
            # an item with no record was not read: the file was cut short.
            missing = sorted(handed[kind] - {r.get(READINGS[kind][2]) for r in rows.get(kind, [])})
            if missing:
                faults.append("%d of the ids handed out for %s have no record in the reading, such as %s"
                              % (len(missing), kind, ", ".join(missing[:3])))
    if not texts:
        faults.append("%s holds no reading" % src)
    counts = {kind: len(handed[kind]) for kind in reading.KINDS if kind in manifest}
    counts.update({kind: len({r.get(READINGS[kind][2]) for r in rows.get(kind, [])}) for kind in LOGGED
                   if kind not in reading.KINDS and kind in manifest})
    entry = {"date": date, "read": counts}
    fault = reading.log_fault(entry)
    if fault:
        faults.append("the reading log entry of this pass: " + fault)
    return faults, manifest, texts, entry


def file_name(kind, date, n):
    return "%s_%s%s.jsonl" % (READINGS[kind][0], date, "_%d" % n if n > 1 else "")


def refuse(src, faults):
    for fault in faults:
        log("  " + fault)
    raise SystemExit("The reading pass in %s was not merged, and nothing was written: %d faults, listed above."
                     % (src, len(faults)))


def merge_pass(src, date):
    """Merge the reading pass in src, dated date, or write nothing and stop, naming every fault.

    The pass is written in this order: the readers' files, its entry in the reading log, the offer, the
    catalog. Until the log entry is written its files count for nothing (see on_record), and an error
    before then takes away the files this run placed. Running the same command again after a merge that
    stopped part way finishes it: files already placed whole are taken as placed, and a pass already in
    the log gets its offer and its catalog written again, which changes nothing when they are there."""
    passes = reading.reading_log(READ)       # stops on a log it cannot read, before anything is written
    faults, manifest, texts, entry = check_pass(src, date)
    if faults:
        refuse(src, faults)
    newest = max([e["date"] for e in passes] + [at[0] for _, at, _ in all_files(READ) if at[0]])
    if date < newest:
        refuse(src, ["the pass is dated %s, before the newest pass on record, of %s: a pass is never dated "
                     "before one already merged" % (date, newest)])
    logged = sum(1 for e in passes if e["date"] == date)
    on_disk = {path.name: path for _, _, path in all_files(READ)}

    def holds(n):
        """Whether data/read holds this pass's files, whole, as the nth pass of the day."""
        mine = {file_name(kind, date, n) for kind in texts}
        theirs = {path.name for _, at, path in all_files(READ) if at == (date, n)}
        return mine == theirs and all(on_disk[file_name(kind, date, n)].read_text(encoding="utf-8") == text
                                      for kind, text in texts.items())

    done = next((n for n in range(1, logged + 1) if holds(n)), None)
    if done is None:
        n = logged + 1
        stray = [p.name for p in unfinished(READ) if p.name not in {file_name(kind, date, n) for kind in texts}]
        stray += [file_name(kind, date, n) for kind, text in texts.items() if file_name(kind, date, n) in on_disk
                  and on_disk[file_name(kind, date, n)].read_text(encoding="utf-8") != text]
        if stray:
            refuse(src, ["data/read holds %s from a merge that stopped before its pass was logged. Run that merge "
                         "again with its own folder and date to finish it; if its folder is gone, delete those "
                         "files and read that batch again" % ", ".join(sorted(set(stray)))])
        for kind, files in on_record(READ).items():
            for _, path in files:
                if texts.get(kind) and path.read_text(encoding="utf-8") == texts[kind]:
                    refuse(src, ["the %s reading is already in data/read as %s: this folder was merged before"
                                 % (kind, path.name)])
        placed = []
        try:
            for kind, text in texts.items():
                path = READ / file_name(kind, date, n)
                if not path.exists():
                    common._write_whole(path, lambda fh, text=text: fh.write(text))
                    placed.append(path)
            common.write_json(READ / reading.READING_LOG, passes + [entry])
        except BaseException:
            for path in placed:
                path.unlink(missing_ok=True)
            raise
        log("reading pass of %s merged: %s" % (date, ", ".join("%s %d" % kv for kv in sorted(entry["read"].items()))))
    else:
        log("the reading pass in %s is already in the reading log, as pass %d of %s: its offer and the catalog are "
            "brought up to date, and nothing is added" % (src, done, date))
    offer = {kind: manifest[kind] for kind in reading.KINDS if manifest.get(kind)}
    if offer:
        reading.record_offer(READ, offer, date)
    rebuild(READ)


def main(src, date=None):
    """Rebuild from data/read, or merge the reading pass in src dated date (YYYY-MM-DD)."""
    if Path(src).resolve() == READ.resolve():
        rebuild(READ)
        return
    if date is None:
        raise ValueError("a reading pass needs its date")
    merge_pass(Path(src), date)


def summary(path, dest):
    """Copy the checker's summary into notes/, keeping the corrections recorded below it there."""
    text = path.read_text(encoding="utf-8")
    if dest.exists():
        old = dest.read_text(encoding="utf-8")
        at = old.find("\n## Corrections applied")
        if at != -1:
            text = text.rstrip("\n") + "\n\n" + old[at:]
    dest.write_text(text, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Rebuild the catalog from data/read, or merge a reading pass.")
    parser.add_argument("src", type=Path, help="data/read, or a folder of batches with the readers' files")
    parser.add_argument("--date", default=datetime.date.today().isoformat(), help="the day of the pass, YYYY-MM-DD")
    args = parser.parse_args()
    main(args.src, args.date)
