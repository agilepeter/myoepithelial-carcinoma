"""Shared helpers: paths, polite HTTP with retries, gzip and JSONL I/O."""

import datetime
import gzip
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
RAW = DATA / "raw"
CATALOG = DATA / "catalog"
FULLTEXT = DATA / "fulltext"

USER_AGENT = "myo-corpus/0.1 (personal research archive)"
TOOL = "myo-corpus"

_last_call = {}


def log(*parts):
    print(*parts, flush=True)


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch(url, data=None, min_interval=0.4, retries=6, timeout=90, headers=None):
    """GET (or POST when data is given) with per-host spacing and backoff.

    Raises urllib.error.HTTPError straight away on 404 so callers can record a
    missing item; other failures are retried.
    """
    host = urllib.parse.urlsplit(url).netloc
    for attempt in range(retries):
        wait = _last_call.get(host, 0) + min_interval - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _last_call[host] = time.monotonic()
        try:
            req = urllib.request.Request(url, data=data, headers=dict({"User-Agent": USER_AGENT}, **(headers or {})))
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as err:
            if err.code == 404 or attempt == retries - 1:
                raise
            if err.code not in (408, 425, 429, 500, 502, 503, 504):
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
            if attempt == retries - 1:
                raise
        time.sleep(min(60, 2 ** attempt * 2))
    raise RuntimeError("unreachable")


def write_gz(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    # mtime=0 keeps the file byte-identical when the content has not changed.
    with open(path, "wb") as fh:
        with gzip.GzipFile(fileobj=fh, mode="wb", mtime=0) as gz:
            gz.write(payload)


def read_gz(path):
    with gzip.open(path, "rb") as fh:
        return fh.read()


def _write_whole(path, write):
    """Write path whole or not at all: write(fh) fills "<name>.<process id>.partial" beside it, which then
    replaces path in one step (os.replace).

    A write that fails removes its partial file and leaves path as it was. A crash or a kill of the
    process while it writes leaves path as it was too, and leaves its "<name>.<process id>.partial"
    behind: `git status` lists it as untracked. It holds nothing the next build needs; delete it and run
    the build again. Two processes that write one file at once each fill a partial file of their own, so
    the file ends up whole, as the one that replaced it last wrote it. Two writers within one process are
    not kept apart. Nothing here guards against a power loss: the file is synced, its folder is not, and on
    macOS os.fsync() does not flush the drive's own cache."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name("%s.%d.partial" % (path.name, os.getpid()))
    try:
        with open(partial, "w", encoding="utf-8", newline="\n") as fh:
            write(fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(partial, path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise


def write_json(path, obj):
    def write(fh):
        json.dump(obj, fh, ensure_ascii=False, indent=2, sort_keys=True)
        fh.write("\n")
    _write_whole(path, write)


def write_jsonl(path, records):
    def write(fh):
        for rec in records:
            fh.write(json.dumps(rec, ensure_ascii=False, sort_keys=True))
            fh.write("\n")
    _write_whole(path, write)


class NoHarvestDate(ValueError):
    """A build would write the date of the harvest the catalog on disk came from, and none is on record."""


def need_harvest_date(last_harvest, changes, kind, catalog, changes_path, log_path):
    """Raise NoHarvestDate when no harvest is on record (last_harvest is "") and this build would write that
    missing date into the catalog: it marks a work or a trial not returned, or keeps a value from an earlier
    harvest. A catalog built again from the same downloads does neither, so it builds. Call it after the
    catalog is reconciled and before anything is written."""
    if last_harvest:
        return
    what = []
    if changes.get("not_returned"):
        what.append("mark %d %s it no longer finds as not returned" % (len(changes["not_returned"]), kind))
    if changes.get("kept"):
        what.append("keep %d value(s) that this harvest no longer supplies" % len(changes["kept"]))
    if what:
        raise NoHarvestDate(
            "This build would %s, and would date that with the harvest the catalog on disk came from, but no "
            "earlier harvest is on record (%s is missing or holds no harvest). Nothing was written: the catalog "
            "on disk is as it was.\n\n"
            "If the catalog on disk came from a logged harvest, its log is missing: put harvest_log.jsonl back "
            "from git together with the catalog files, from the same commit, and build again.\n\n"
            "If no harvest was ever logged, the catalog on disk was built from downloads that were never logged, "
            "so nothing can date what this build no longer finds. To build from these downloads alone, delete %s "
            "and %s and build again. The new catalog then holds only what these downloads return: the %s this "
            "build no longer finds and the values it would keep are dropped from it for good."
            % (" and ".join(what), log_path, catalog, changes_path, kind))


def main(script, build, stops=()):
    """Run build() for a script. A stop it raises on purpose (NoHarvestDate, or one of stops) is printed for
    a person on standard error, without a traceback, and the script exits with status 1."""
    try:
        return build()
    except (NoHarvestDate,) + tuple(stops) as err:
        sys.exit("%s stopped.\n\n%s" % (script, err))


def read_jsonl(path):
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def last_harvest_date(catalog: Path | None = None) -> str:
    """The newest date in harvest_log.jsonl, or "" before the first harvest is logged. catalog is the
    folder that holds the log, this repository's data/catalog/ unless another is given.

    derive.py logs a harvest after build_catalog.py has built it, so while a new harvest is being
    built this is the date of the one before: the catalog on disk came from it. When a harvest is
    built again after derive.py has logged it, this is that harvest's own date instead. That does no
    harm as long as the catalog on disk is the one that harvest built: the date is used only where no
    date is held yet, and the first build already set every such date. So whoever puts the catalog files
    back with git puts harvest_log.jsonl back with them, from the same commit; a catalog older than the
    log would date the works it no longer finds with a harvest that did not return them."""
    path = (catalog or CATALOG) / "harvest_log.jsonl"
    return max((e["date"] for e in read_jsonl(path)), default="") if path.exists() else ""


def downloads_date(sources) -> str:
    """The day of the newest download among the given folders of data/raw/, from each one's
    query.json, or "" when none has one. Never the clock: a rebuild from the same downloads
    gives the same date."""
    dates = []
    for name in sources:
        path = RAW / name / "query.json"
        if path.exists():
            fetched = json.loads(path.read_text(encoding="utf-8")).get("fetched_at") or ""
            if fetched:
                dates.append(fetched[:10])
    return max(dates, default="")


def replace_batches(folder, pattern, payloads, name_fmt):
    """Swap a folder's raw batch files for a freshly downloaded set."""
    folder.mkdir(parents=True, exist_ok=True)
    for old in folder.glob(pattern):
        old.unlink()
    for i, payload in enumerate(payloads):
        write_gz(folder / (name_fmt % i), payload)


def main_guard(fn):
    try:
        fn()
    except KeyboardInterrupt:
        sys.exit(130)
