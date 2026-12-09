"""Build the site into a temporary folder, so a test can read what the build wrote.

The catalog is copied first, so a test may change its copy without touching data/catalog/,
and the build never writes into site/dist/.
"""

import atexit
import contextlib
import io
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "site"))

import build  # noqa: E402

_SCRATCH = Path(tempfile.mkdtemp(prefix="myo-tests-"))
# Given as build_site(reading_log=NO_READING_LOG), the build runs with no reading log file at all.
NO_READING_LOG = object()
atexit.register(shutil.rmtree, _SCRATCH, True)


def build_site(mutate=None, reading_log=None) -> Path:
    """Copies data/catalog to a temporary folder, applies mutate(folder), points build.CATALOG,
    build.DIST and build.OUT at temporary folders, builds, and returns the output folder.
    The reading log the build reads is a copy too: data/read/reading_log.json, or reading_log
    (a list of passes) when given, or no file with NO_READING_LOG. Tests assert on the files it produced."""
    work = Path(tempfile.mkdtemp(dir=_SCRATCH))
    catalog, read, dist = work / "catalog", work / "read", work / "dist"
    shutil.copytree(build.CATALOG, catalog)
    read.mkdir()
    log = read / "reading_log.json"
    if reading_log is None:
        shutil.copyfile(build.READ / "reading_log.json", log)
    elif reading_log is not NO_READING_LOG:
        log.write_text(json.dumps(reading_log), encoding="utf-8")
    if mutate:
        mutate(catalog)
    saved = build.CATALOG, build.READ, build.DIST, build.OUT
    build.CATALOG, build.READ, build.DIST, build.OUT = catalog, read, dist, dist / build.SLUG
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            build.build()
    finally:
        build.CATALOG, build.READ, build.DIST, build.OUT = saved
        shutil.rmtree(work / "catalog")
        shutil.rmtree(read)
    return dist
