"""ClinicalTrials.gov: download trials matching CTGOV_SEARCHES and parse them.

Two groups are kept. Trials whose record names myoepithelial tumours anywhere,
and all salivary gland trials, because those often enrol myoepithelial carcinoma
under "other histologies" without naming it.

    python harvest/ctgov.py         download and write data/catalog/trials.jsonl

A trial already in trials.jsonl that the registry no longer returns stays, with
"last_returned" set. A trial the registry merged into another is the survivor,
which keeps the old id in "former_ids". data/catalog/trials_changes.json says
what the download changed: trials added, found under another id, no longer
returned, returned again, and status changes.
"""

import json
import sys
from pathlib import Path
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))

import common  # noqa: E402
import identity  # noqa: E402
from common import (CATALOG, RAW, downloads_date, fetch, last_harvest_date, log, now, read_gz, read_jsonl,  # noqa: E402
                    replace_batches, write_json, write_jsonl)
from queries import CTGOV_SEARCHES  # noqa: E402

API = "https://clinicaltrials.gov/api/v2/studies"
OUT = RAW / "ctgov"


def download():
    payloads = []
    counts, downloaded = {}, {}
    for label, param, value in CTGOV_SEARCHES:
        token = None
        got = 0
        while True:
            params = {param: value, "pageSize": 100, "countTotal": "true"}
            if token:
                params["pageToken"] = token
            raw = fetch(API + "?" + urlencode(params), timeout=180)
            page = json.loads(raw)
            if "totalCount" in page:
                counts[label] = page["totalCount"]
            payloads.append(raw)
            got += len(page.get("studies", []))
            token = page.get("nextPageToken")
            if not token:
                break
        downloaded[label] = got
        log("ClinicalTrials.gov: %s -> %d of %s" % (label, got, counts.get(label)))
    replace_batches(OUT, "page_*.json.gz", payloads, "page_%04d.json.gz")
    # "searches" is what the registry said matched each search; "downloaded" the studies the pages hold.
    write_json(OUT / "query.json", {"searches": counts, "downloaded": downloaded, "fetched_at": now()})


def parse():
    """Yield one slim record per distinct trial in the raw pages."""
    seen = set()
    for path in sorted(OUT.glob("page_*.json.gz")):
        for study in json.loads(read_gz(path)).get("studies", []):
            ps = study.get("protocolSection") or {}
            ident = ps.get("identificationModule") or {}
            nct = ident.get("nctId")
            if not nct or nct in seen:
                continue
            seen.add(nct)
            status = ps.get("statusModule") or {}
            design = ps.get("designModule") or {}
            cond = ps.get("conditionsModule") or {}
            arms = ps.get("armsInterventionsModule") or {}
            locs = (ps.get("contactsLocationsModule") or {}).get("locations") or []
            criteria = (ps.get("eligibilityModule") or {}).get("eligibilityCriteria") or ""
            blob = json.dumps(study).lower()
            yield {
                "nct_id": nct,
                # When the registry merges two records of one trial, the survivor lists the other's id.
                "former_ids": list(ident.get("nctIdAliases") or []),
                "names_myoepithelial": "myoepitheli" in blob,
                # "adnexal" alone also matches ovarian trials, so require a skin phrase.
                "names_skin_adnexal": any(w in blob for w in (
                    "adnexal carcinoma", "skin adnexal", "cutaneous adnexal", "adnexal skin",
                    "sweat gland", "skin appendage", "chondroid syringoma", "eccrine",
                    "rare dermatological", "rare skin cancer")),
                "title": ident.get("briefTitle") or "",
                "official_title": ident.get("officialTitle") or "",
                "status": status.get("overallStatus") or "",
                "start": (status.get("startDateStruct") or {}).get("date") or "",
                "primary_completion": (status.get("primaryCompletionDateStruct") or {}).get("date") or "",
                "study_type": design.get("studyType") or "",
                "phases": design.get("phases") or [],
                "enrollment": (design.get("enrollmentInfo") or {}).get("count"),
                "conditions": cond.get("conditions") or [],
                "interventions": ["%s: %s" % (i.get("type"), i.get("name"))
                                  for i in arms.get("interventions") or []],
                "sponsor": ((ps.get("sponsorCollaboratorsModule") or {}).get("leadSponsor") or {}).get("name") or "",
                "countries": sorted({l.get("country") for l in locs if l.get("country")}),
                "has_results": bool(study.get("hasResults")),
                "summary": (ps.get("descriptionModule") or {}).get("briefSummary") or "",
                "eligibility": criteria,
                "url": "https://clinicaltrials.gov/study/%s" % nct,
            }


def write_trials(fresh: list[dict], folder: Path, harvest_date: str, last_harvest: str) -> list[dict]:
    """Carry folder/trials.jsonl forward with this download's trials, then write trials_changes.json and
    trials.jsonl into folder. Returns the trials.

    harvest_date is the day of the download. last_harvest dates a trial no longer returned, where
    no date is held yet. Each file is written whole or not at all, the changes file first, so a build
    stopped between the two is put right by building the same download again (see
    build_catalog.write_catalog). With no harvest on record (last_harvest is ""), a build that would mark a
    trial not returned stops with common.NoHarvestDate and writes nothing."""
    path = folder / "trials.jsonl"
    previous = read_jsonl(path) if path.exists() else []
    trials, changes = identity.retain(previous, fresh, "nct_id", last_harvest)
    common.need_harvest_date(last_harvest, changes, "trials", path, folder / "trials_changes.json",
                             folder / "harvest_log.jsonl")
    changes["date"] = harvest_date
    trials.sort(key=lambda t: (not t["names_myoepithelial"], t["nct_id"]))
    changes_path = folder / "trials_changes.json"
    before = json.loads(changes_path.read_text(encoding="utf-8")) if changes_path.exists() else None
    write_json(changes_path, identity.merge_changes(before, changes))
    write_jsonl(path, trials)
    named = sum(t["names_myoepithelial"] for t in trials)
    adnexal = sum(t["names_skin_adnexal"] for t in trials)
    log("ClinicalTrials.gov: %d trials, %d name myoepithelial tumours, %d name skin adnexal tumours"
        % (len(trials), named, adnexal))
    log("changes: %s" % ", ".join("%d %s" % (len(v), k.replace("_", " ")) for k, v in changes.items() if isinstance(v, list)))
    return trials


def build() -> list[dict]:
    return write_trials(list(parse()), CATALOG, downloads_date(["ctgov"]), last_harvest_date())


if __name__ == "__main__":
    download()
    common.main("ctgov.py", build)
