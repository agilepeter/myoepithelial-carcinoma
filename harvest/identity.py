"""Carry the catalog from one harvest to the next without losing a work or a value.

Each harvest downloads the indexes afresh and merges what they return. On its own that
would rebuild the catalog from nothing, so a work that an index stops returning would drop
out, a work that comes back under a new identifier would count as lost and as new, and a
value an index stops supplying would vanish. These functions compare the fresh harvest with
the catalog already on disk and keep three things true:

- A work keeps one record. "former_ids" holds every other id the work answers to: the ids it
  had before a harvest found it under a new one, the ids under which an index returned it, and,
  in the same form ("doi:...", "openalex:..."), each identifier it held that now holds another
  value, or that came with a record joined into it. Anything that cites one of them still finds
  the work, and a later harvest that brings one of them back finds the same work. Each id answers
  for one record, and no id the catalog has answered to ever stops answering. A former id stays
  with the record that continued the work, also when another record later holds that identifier
  in a field: what hangs on the id was attached to the work. Building the catalog again from the
  same downloads changes nothing.
- A work that no index returns any more stays in the catalog, with "last_returned" set to
  the date of the last harvest that did return it.
- A value the catalog holds is never replaced by an empty one. A value carried over from an
  earlier harvest is named in "kept", with the date it was last supplied. An identifier is
  carried over too, except one that another record now holds in a field.

Standard library only, and nothing imported from the rest of the project, so the rules can
be checked on small records without a network or a catalog.
"""

import collections
import copy
import json
import re

# The identifier fields. Their order here means nothing: every ranking comes from ID_ORDER below.
ID_FIELDS = ("pmid", "pmcid", "doi", "openalex_id", "epmc_id", "s2_id")
# The order in which identifiers name a work: its id is "pmid:..." when it has a PubMed ID, else
# "doi:...", and so on. Matching ranks shared identifiers in the same order (see match_previous).
ID_ORDER = (("pmid", "pmid"), ("doi", "doi"), ("pmcid", "pmcid"), ("epmc_id", "epmc"), ("openalex_id", "openalex"),
            ("s2_id", "s2"))
RANK = {field: n for n, (field, _) in enumerate(ID_ORDER)}
FIELD_OF = {prefix: field for field, prefix in ID_ORDER}
# An open-access flag is false only because no source said true, so a false is a gap, not a value.
FLAGS = ("is_oa", "in_epmc")
# Content an index may stop supplying. An empty value here is filled from the previous record.
# A citation count is a number that is never replaced by nothing, so it is kept the same way.
KEEP_FIELDS = ("title", "abstract", "affiliation", "journal", "date", "language", "license", "oa_url",
               "year", "authors", "pub_types", "mesh", "keywords", "cited_by") + FLAGS
# What finish() works out from the text. When the abstract text is not held (the public copy of
# the catalog leaves abstracts out), these are taken from the previous record instead.
STICKY = ("tier", "named_in_title", "sites", "is_case_report", "is_review", "is_animal", "focus", "has_abstract")

PAPER_CHANGES = ("added", "reidentified", "joined", "not_returned", "returned_again", "kept", "tier_changed")
TRIAL_CHANGES = ("added", "reidentified", "not_returned", "returned_again", "status_changed")


def _empty(value) -> bool:
    return value is None or value == "" or value == [] or value == {}


def _gap(field: str, value) -> bool:
    return not value if field in FLAGS else _empty(value)


def work_id(rec: dict) -> str:
    """The id a work is known by: its first identifier in ID_ORDER, after that identifier's prefix."""
    for field, prefix in ID_ORDER:
        if rec.get(field):
            return "%s:%s" % (prefix, rec[field])
    return "s2:%s" % rec.get("s2_id")


def join(base: dict, extra: dict) -> None:
    """Join extra, another record of the same work from the same harvest, into base: fill each empty
    field of base, add the sources, let a true open-access flag win and take the larger citation count.
    build_catalog.py joins the records several sources give for one work with this too."""
    for field, value in extra.items():
        if field == "sources":
            have = base.setdefault("sources", [])
            for source in value:
                if source not in have:
                    have.append(source)
        elif field in FLAGS:
            if value:
                base[field] = True
        elif field == "cited_by":
            if value is not None:
                base[field] = max(base.get(field) or 0, value)
        elif _empty(base.get(field)) and not _empty(value):
            base[field] = copy.deepcopy(value)


def _norm(text) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(text or "").lower())


def _key(field: str, value) -> tuple[str, str]:
    # DOIs differ in case between indexes.
    return field, str(value).strip().lower()


def _ids(rec: dict) -> set[tuple[str, str]]:
    """(field, value) for each identifier a record carries."""
    return {_key(f, rec[f]) for f in ID_FIELDS if not _empty(rec.get(f))}


def _first_author(rec: dict) -> str:
    authors = rec.get("authors") or []
    return _norm(authors[0]) if authors else ""


def same_work(prev: dict, new: dict) -> bool:
    """True when the two records share any identifier in ID_FIELDS. When they share none: True only
    if neither carries a different value for the same identifier, the normalised titles are equal
    and at least 25 characters long, the years are equal, and the journal or the first author agrees."""
    if _ids(prev) & _ids(new):
        return True
    # Two PubMed IDs, or two DOIs, are two works however alike the rest looks. A wrong merge would
    # hide a paper; a missed one only leaves a duplicate.
    if {f for f, _ in _ids(prev)} & {f for f, _ in _ids(new)}:
        return False
    title = _norm(prev.get("title"))
    if len(title) < 25 or title != _norm(new.get("title")):
        return False
    if prev.get("year") is None or prev.get("year") != new.get("year"):
        return False
    journal, author = _norm(prev.get("journal")), _first_author(prev)
    return bool(journal and journal == _norm(new.get("journal"))) or bool(author and author == _first_author(new))


def _id_key(ident: str) -> tuple[str, str] | None:
    """(field, value) of the identifier an id is made of ("doi:10.1/x" -> ("doi", "10.1/x")), or None
    when it names none. "None" is skipped: work_id() gives "s2:None" for a record with no identifier."""
    prefix, _, value = ident.partition(":")
    if prefix in FIELD_OF and value and value != "None":
        return _key(FIELD_OF[prefix], value)
    return None


def _former_keys(rec: dict) -> set[tuple[str, str]]:
    """(field, value) for each id in a record's former_ids."""
    return {key for key in map(_id_key, rec.get("former_ids") or []) if key}


def _other_ids(rec: dict, other: dict) -> list[str]:
    """Each identifier other holds that rec does not hold in that field, in the form of an id."""
    return ["%s:%s" % (prefix, other[field]) for field, prefix in ID_ORDER
            if not _empty(other.get(field)) and (_empty(rec.get(field)) or _key(field, rec[field]) != _key(field, other[field]))]


def _shared(previous: list[dict], fresh: list[dict]) -> list[dict[int, list[int]]]:
    """For each fresh record: index in previous -> the rank of each identifier the two share. An
    identifier the previous record holds ranks by RANK; one among its former ids ranks after all of those."""
    index: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for j, rec in enumerate(previous):
        for key in _ids(rec):
            index.setdefault(key, []).append((j, RANK[key[0]]))
        for key in _former_keys(rec):
            index.setdefault(key, []).append((j, len(ID_ORDER) + RANK[key[0]]))
    out = []
    for rec in fresh:
        shared: dict[int, list[int]] = {}
        for key in _ids(rec):
            for j, rank in index.get(key, ()):
                shared.setdefault(j, []).append(rank)
        out.append(shared)
    return out


def _id_rank(ident: str) -> tuple[int, str]:
    """An id's place in ID_ORDER, by the identifier it is made of, then the id itself."""
    return RANK.get(FIELD_OF.get(ident.partition(":")[0], ""), len(ID_ORDER)), ident


def _base_order(fresh: list[dict], previous: list[dict], members: list[int], j: int) -> list[int]:
    """members, the fresh records that continue previous record j, in the order in which they give their
    values: by the kind of their own id (work_id()) in ID_ORDER, then by own id, then by index in fresh.

    The second sort key is read from the previous record, and only for one tie: it is False for a record
    whose own id is of the best kind present in members and is the work's current id (previous[j]["id"]),
    and True for every other record of that kind, so that record comes first among them. For records of a
    lesser kind it is always False, so they are ordered by the fresh records alone. Two PubMed IDs of one
    work so leave the work under the one it has. The key can only change which record becomes the base,
    and so the work's id: if the current id is among the best kind, the base keeps it and a rebuild meets
    the same id and the same choice; if not, the key is True for the whole best kind and the order reads
    the fresh records alone."""
    own = {i: work_id(fresh[i]) for i in members}
    best = min(_id_rank(own[i])[0] for i in members)
    return sorted(members, key=lambda i: (_id_rank(own[i])[0], _id_rank(own[i])[0] == best and own[i] != previous[j]["id"],
                                          own[i], i))


def match_previous(previous: list[dict], fresh: list[dict]) -> dict[int, int]:
    """Index in fresh -> index in previous: the previous record each fresh record continues.

    A fresh record continues the previous record that answers to its own id (work_id()), as its id or
    a former id, whatever its PubMed ID: the catalog has already said they are one work. Failing that,
    the previous record it shares its best identifier with: the shared identifier that comes first in
    ID_ORDER, held in a field before held as a former id; then the previous record sharing more
    identifiers with it; then the lower previous id. A fresh record that shares no identifier with any
    previous record may continue one by title (same_work()), one to one, among previous records nothing
    else continues.

    Several fresh records may continue one previous record: an index returned that work as several
    records, and reconcile() joins them into one. Never with a PubMed ID the previous record does not
    answer to, when the work already has another: build_catalog keeps two PubMed records apart within a
    harvest, and they are two works. Such a fresh record goes to its next choice, or is new. A PubMed ID
    the previous record answers to is the same work under an ID PubMed has replaced.

    reconcile() makes the record it writes answer to the own id of every fresh record it was built
    from, and no other record answers to that id, whatever other record holds the identifier in a
    field. So when the catalog is built again from the same downloads, each fresh record finds the
    record it went into by the first rule alone, and the rebuild gives the same catalog."""
    # Which previous record answers to an id. A current id names its own record before it names another
    # as a former id, as in _settle().
    answer = {rec["id"]: j for j, rec in reversed(list(enumerate(previous)))}
    for j, rec in enumerate(previous):
        for x in rec.get("former_ids") or []:
            answer.setdefault(x, j)
    shared = _shared(previous, fresh)
    matches: dict[int, int] = {}
    pmids: dict[int, set] = collections.defaultdict(set)

    def take(i, j):
        # A PubMed ID the previous record does not answer to never joins a work that holds another one.
        pmid = fresh[i].get("pmid")
        if pmid and pmids[j] - {pmid} and answer.get("pmid:%s" % pmid) != j:
            return False
        matches[i] = j
        if pmid:
            pmids[j].add(pmid)
        return True

    own = {i: work_id(rec) for i, rec in enumerate(fresh)}
    by_own_id = sorted(range(len(fresh)), key=lambda i: (_id_rank(own[i]), i))
    # A previous record that answers to a fresh record's own id takes it, whatever its PubMed ID: the
    # catalog has already said the two are one work.
    for i in by_own_id:
        if _ids(fresh[i]) and own[i] in answer:
            take(i, answer[own[i]])
    for i in by_own_id:
        if i in matches or not shared[i]:
            continue
        by_prev = shared[i]
        for j in sorted(by_prev, key=lambda j: (min(by_prev[j]), -len(by_prev[j]), previous[j]["id"])):
            if take(i, j):
                break
    used = set(matches.values())
    by_title: dict[str, list[int]] = {}
    for j, rec in enumerate(previous):
        if j not in used:
            by_title.setdefault(_norm(rec.get("title")), []).append(j)
    for i, rec in enumerate(fresh):
        # A record that shares an identifier with a previous record continues one of those or is new,
        # never another work by its title.
        if i in matches or shared[i]:
            continue
        for j in by_title.get(_norm(rec.get("title")), ()):
            if j not in used and same_work(previous[j], rec):
                matches[i] = j
                used.add(j)
                break
    return matches


def carry_over(new: dict, prev: dict, last_harvest: str) -> None:
    """Fill each empty KEEP_FIELD of new from prev and note it in new["kept"]. Never overwrite a value."""
    kept = new.setdefault("kept", {})
    held = prev.get("kept") or {}
    # An identifier is filled too, without a note, so a work keeps its id when the index that
    # supplied the identifier stops returning it. An id then changes only when a harvest brings
    # a higher identifier.
    for field in ID_FIELDS:
        if _empty(new.get(field)) and not _empty(prev.get(field)):
            new[field] = prev[field]
    for field in KEEP_FIELDS:
        if _gap(field, new.get(field)) and not _gap(field, prev.get(field)):
            new[field] = copy.deepcopy(prev[field])
            # The date is the last harvest that supplied the value. Once noted it never moves.
            kept[field] = held.get(field) or last_harvest


def _trust(rec: dict, prev: dict, last_harvest: str) -> None:
    """Keep the previous classification when the abstract it was read from is not held."""
    if rec.get("abstract") or not prev.get("has_abstract"):
        return
    for field in STICKY:
        if field in prev:
            rec[field] = copy.deepcopy(prev[field])
    rec.setdefault("kept", {})["classification"] = (prev.get("kept") or {}).get("classification") or last_harvest


def reconcile(previous: list[dict], fresh: list[dict], finish, last_harvest: str) -> tuple[list[dict], dict]:
    """previous: the catalog on disk. fresh: this harvest's merged records, before finish().
    Returns (records, changes). Every previous record is in records, as itself or as a former id.
    changes = {"date": ..., "added": [ids], "reidentified": [{"from": id, "to": id}],
               "joined": [{"into": id, "id": the id the joined record would have had}],
               "not_returned": [ids], "returned_again": [ids],
               "kept": [{"id": id, "field": name}], "tier_changed": [{"id": id, "from": t, "to": t}]}

    Each record's former_ids is every other id the work answers to: ids it had before, the own id of
    each fresh record it was built from, and each identifier it held, or a fresh record joined into it
    brought, that is not in a field of any record now. A field keeps the value of the fresh record that
    comes first in _base_order(). An identifier the previous record held, and the fresh records do not
    bring, is carried over unless another record of this harvest or a work kept as not returned holds it
    in a field: carried over, it could give the work that other record's id. No id answers for two
    records (see _settle), and a former id stays with its record whatever record holds the identifier
    in a field later.

    Which record's values win reads the fresh records, and the work's current id only to break a tie
    among the records whose own id is of the best kind present (see _base_order()), never how they were
    matched; and the record written answers to every fresh record's own id, so
    reconcile(reconcile(P, F), F) gives the same records and no new change.

    last_harvest is the date of the harvest the previous catalog came from. It is written only where
    no date is held yet. changes["date"] is None: the caller sets it to the date of the downloads.
    Neither list is changed."""
    matches = match_previous(previous, fresh)
    # Fresh records that continue one previous record are one work. They give their values in
    # _base_order(): the first fills every field it has, the others fill the gaps, never by how they
    # were matched.
    groups = collections.defaultdict(list)
    for i, j in matches.items():
        groups[j].append(i)
    work = [(j, _base_order(fresh, previous, groups[j], j)) for j in groups]
    work += [(None, [i]) for i in range(len(fresh)) if i not in matches]
    # Records come out in the order of the fresh records, which build_catalog's lists of works that
    # share a title (same_title_ids) follow.
    work.sort(key=lambda entry: min(entry[1]))
    built = []
    for _, members in work:
        rec = copy.deepcopy(fresh[members[0]])
        for i in members[1:]:
            join(rec, copy.deepcopy(fresh[i]))
        built.append(rec)
    # Who holds each identifier in a field: the records of this harvest (by their place in built), and the
    # works kept as not returned (by -1 - their index in previous), which keep their fields as they are.
    holders: dict[tuple[str, str], set[int]] = {}
    for w, rec in enumerate(built):
        for key in _ids(rec):
            holders.setdefault(key, set()).add(w)
    for j, prev in enumerate(previous):
        if j not in groups:
            for key in _ids(prev):
                holders.setdefault(key, set()).add(-1 - j)
    changes = {"date": None, **{name: [] for name in PAPER_CHANGES}}
    records, claims = [], []

    def follow(rec, prev, own, others):
        """The record that continues prev: its former ids, and what changed between the two. own are the
        own ids of the fresh records it was built from; others are identifiers it no longer holds in a
        field. _settle() decides which of them it answers to."""
        _trust(rec, prev, last_harvest)
        former = [x for x in prev.get("former_ids") or [] if x != rec["id"]]
        if prev["id"] != rec["id"]:
            former.append(prev["id"])
            changes["reidentified"].append({"from": prev["id"], "to": rec["id"]})
        rec["former_ids"] = list(dict.fromkeys(former))
        claims.append((rec, [x for x in own if x != rec["id"]], others))
        for field in rec["kept"]:
            if field not in (prev.get("kept") or {}):
                changes["kept"].append({"id": rec["id"], "field": field})
        if prev.get("tier") != rec["tier"]:
            changes["tier_changed"].append({"id": rec["id"], "from": prev.get("tier"), "to": rec["tier"]})
        records.append(rec)

    for w, ((j, members), rec) in enumerate(zip(work, built)):
        rec["kept"] = {}
        if j is None:
            rec = finish(rec)
            rec["former_ids"], rec["last_returned"] = [], None
            changes["added"].append(rec["id"])
            records.append(rec)
            continue
        prev = previous[j]
        # An identifier that another record of this harvest, or a work kept as not returned, holds
        # stays with that record: carried over, it could give this work that record's id. This does
        # not cover two works that both held one identifier and both come back without it: both
        # carry it over, and when it makes the id of each, both take that id and the build stops at
        # its guard. That is a recorded limit, left as it is by the owner's decision.
        carry_from = {k: v for k, v in prev.items()
                      if k not in ID_FIELDS or _empty(v) or not holders.get(_key(k, v), set()) - {w}}
        carry_over(rec, carry_from, last_harvest)
        rec = finish(rec)
        rec["last_returned"] = None
        if prev.get("last_returned"):
            changes["returned_again"].append(rec["id"])
        own = [work_id(fresh[i]) for i in members]
        # The id each joined record would have had alone. It comes after the base in _base_order(), and the
        # record's id is the base's own id or a better one carried over, so the two differ unless two fresh
        # records came with one own id.
        changes["joined"].extend({"into": rec["id"], "id": x} for x in own[1:] if x != rec["id"])
        displaced = [x for i in members[1:] for x in _other_ids(rec, fresh[i])] + _other_ids(rec, prev)
        follow(rec, prev, own, displaced)

    matched = set(matches.values())
    for j, prev in enumerate(previous):
        if j in matched:
            continue
        # Its last known record stays. finish() runs again so the record follows the current rules
        # and carries every field; _trust() keeps its tier where the abstract is not held.
        rec = finish(copy.deepcopy(prev))
        rec.setdefault("kept", {})
        rec["last_returned"] = prev.get("last_returned") or last_harvest
        if not prev.get("last_returned"):
            changes["not_returned"].append(rec["id"])
        follow(rec, prev, [], [])

    _settle(records, claims)
    _check(previous, records)
    return records, changes


class CatalogConflict(ValueError):
    """reconcile() cannot build a catalog from this harvest that keeps its rules. It raises this before
    anything is written, so the catalog on disk stays as it was. A ValueError, as the check always raised."""


def _describe(rec: dict) -> str:
    """One record, for a person reading a stopped build: id, title, identifier fields, former ids."""
    held = ", ".join("%s %s" % (field, rec[field]) for field in ID_FIELDS if not _empty(rec.get(field)))
    return '    %s  "%s"  (%s; former ids: %s)' % (rec["id"], rec.get("title") or "", held or "no identifier",
                                                  ", ".join(rec.get("former_ids") or []) or "none")


def _check(previous: list[dict], records: list[dict]) -> None:
    """Raise CatalogConflict, with one paragraph per kind of failure, when a work of the catalog on disk
    would answer to nothing, or when an id would answer to more than one record."""
    answering: dict[str, list[dict]] = collections.defaultdict(list)
    for rec in records:
        for x in [rec["id"]] + rec["former_ids"]:
            answering[x].append(rec)
    lost = [p for p in previous if p["id"] not in answering]
    twice = sorted(x for x, recs in answering.items() if len(recs) > 1)
    def shown(items):
        return " (first 10 of %d shown)" % len(items) if len(items) > 10 else ""
    problems = []
    if lost:
        problems.append("%d work(s) of the catalog on disk would answer to no record of the new catalog%s:\n%s"
                        % (len(lost), shown(lost), "\n".join(_describe(p) for p in lost[:10])))
    if twice:
        problems.append("%d id(s) would answer to more than one record%s:\n%s\n\nA known cause is described in the "
                        "comment at the carry-over in identity.reconcile(): two works that both held one identifier "
                        "both come back without it." % (len(twice), shown(twice), "\n".join(
                            "  %s answers to:\n%s" % (x, "\n".join(_describe(r) for r in answering[x])) for x in twice[:10])))
    if problems:
        raise CatalogConflict("The catalog cannot be built from this harvest.\n\n%s\n\nreconcile() wrote nothing."
                              % "\n\n".join(problems))


def _settle(records: list[dict], claims: list[tuple[dict, list[str], list[str]]]) -> None:
    """Make each id answer for one record only. claims: (record, own ids of the fresh records it was
    built from, identifiers it no longer holds in a field).

    In this order: a record's own id is always its own, and no other record keeps it as a former id;
    then the ids a record had before (already in former_ids); then the own ids of the fresh records it
    was built from, which is how a rebuild finds it again; then the identifiers it no longer holds,
    and those only where no record holds the identifier in a field, since an identifier another work
    holds is not lost. When two records claim one id at the same step, the record whose id sorts first
    keeps it, as when two PubMed records share a DOI and both lose it. A former id, once a record has
    it, stays with that record unless the id becomes another record's current id.

    Two records do not claim one fresh record's own id: a record that answered to it in the previous
    catalog takes that fresh record, whatever its PubMed ID. Two fresh records with one own id hold one
    identifier, which build_catalog joins within a harvest when it is a PMID, DOI or PMC ID; with any
    other identifier the check at the end of reconcile() stops the build rather than give the id to
    both."""
    taken = {r["id"] for r in records}
    for rec in sorted(records, key=lambda r: r["id"]):
        rec["former_ids"] = [x for x in rec["former_ids"] if x not in taken]
        taken.update(rec["former_ids"])
    held = {key for r in records for key in _ids(r)}
    ordered = sorted(claims, key=lambda claim: claim[0]["id"])
    for step in (1, 2):
        for rec, own, others in ordered:
            for x in dict.fromkeys(own if step == 1 else others):
                if x not in taken and (step == 1 or _id_key(x) not in held):
                    rec["former_ids"].append(x)
                    taken.add(x)


def retain(previous: list[dict], fresh: list[dict], key: str, last_harvest: str) -> tuple[list[dict], dict]:
    """For records with a stable key (trials by nct_id). changes = {"added": [...], "not_returned": [...],
    "returned_again": [...], "status_changed": [{"nct_id": id, "from": s, "to": s, "returned_again": bool}],
    "reidentified": [{"from": id, "to": id}]}

    A record the harvest returns is taken as the registry gives it now. When the registry merges one
    record into another, the survivor names the old key among its former_ids: a previous record under
    that key is the survivor, not a record of its own. A previous record the harvest does not return
    stays, with last_returned. Records that lack former_ids are read as having none.
    changes["date"] is None: the caller sets it."""
    before = {r[key]: r for r in previous}
    returned = {r[key] for r in fresh}
    changes = {"date": None, **{name: [] for name in TRIAL_CHANGES}}
    records, seen = [], set()
    for harvested in fresh:
        rec = dict(harvested, last_returned=None)
        merged_in = [old for old in rec.get("former_ids") or [] if old in before and old not in returned]
        earlier = ([before[rec[key]]] if rec[key] in before else []) + [before[old] for old in merged_in]
        # The ids the record had before stay with it, whether or not the registry still lists them.
        former = list(rec.get("former_ids") or []) + [x for old in earlier for x in old.get("former_ids") or []]
        rec["former_ids"] = [x for x in dict.fromkeys(former) if x != rec[key]]
        if not earlier:
            changes["added"].append(rec[key])
        else:
            if earlier[0].get("last_returned"):
                changes["returned_again"].append(rec[key])
            if earlier[0].get("status") != rec.get("status"):
                # Whether the record was returned before goes with the change itself: two builds of one date
                # merge their lists, and a record returned again by the first is returned by the second.
                changes["status_changed"].append({key: rec[key], "from": earlier[0].get("status"), "to": rec.get("status"),
                                                  "returned_again": bool(earlier[0].get("last_returned"))})
        changes["reidentified"].extend({"from": old, "to": rec[key]} for old in merged_in)
        seen.update([rec[key]] + merged_in)
        records.append(rec)
    for old in previous:
        if old[key] in seen:
            continue
        rec = dict(old, last_returned=old.get("last_returned") or last_harvest, former_ids=old.get("former_ids") or [])
        if not old.get("last_returned"):
            changes["not_returned"].append(old[key])
        records.append(rec)
    return records, changes


def merge_changes(old: dict | None, new: dict) -> dict:
    """What a harvest changed, when the catalog is built again from the same downloads.

    The second build compares the downloads with a catalog that already holds them, so on its own
    it would find nothing changed. Its findings are added to those of the first build of the same
    date instead of replacing them."""
    if not old or old.get("date") != new.get("date"):
        return new
    merged = dict(new)
    for name, items in new.items():
        if isinstance(items, list):
            have = list(old.get(name) or [])
            seen = {json.dumps(x, sort_keys=True) for x in have}
            merged[name] = have + [x for x in items if json.dumps(x, sort_keys=True) not in seen]
    return merged


def alias_map(records: list[dict], key: str = "id") -> dict[str, str]:
    """former id -> current id. key names the id field: "id" for works, "nct_id" for trials."""
    current = {r[key] for r in records}
    # A current id is never redirected, even if another record once had it.
    return {old: r[key] for r in records for old in r.get("former_ids") or [] if old not in current}


def lookup(records: list[dict], key: str = "id") -> dict[str, dict]:
    """Each record under its current id and under each of its former ids. Every place that looks a
    work or a trial up by id uses this, so an id saved before the record took a new one still finds it."""
    found = {r[key]: r for r in records}
    found.update({old: found[new] for old, new in alias_map(records, key).items()})
    return found
