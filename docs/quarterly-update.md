# The quarterly update

The runbook for bringing the records up to date, four times a year. Read
`AGENTS.md` first: its rules hold at every step. Run every command from the
top of the repository. `python` below means any Python 3.11 or newer; where
`python` is missing or older, use `python3` if that one is 3.11 or newer.

Each step gives the command, how long it takes, what a good result looks
like, what to do when it is not, and whether a person must decide. When a
step goes wrong in a way this runbook does not cover, stop, write down what
you saw, and do not try fixes one after another.

Keep a scratch folder outside the repository for the whole update, for
example one made with `mktemp -d`. Call it `WORK` below. It holds the
refresh's messages, the reading batches, the proposals of step 5 and the
release notes. It does not outlive the session that made it, so everything
in it worth keeping goes into the repository before you stop: the
proposals, the summary and any stop message. Delete it only after that, or
after the update has finished, and never leave it behind, because the
batches hold abstracts and full text. `WORK` and the temporary folder that a
dry run uses are the only places outside the repository the update writes to.

### A rehearsal

To rehearse the update without changing anything (for example, when you are
asked to carry it out "as a dry run"), do step 1, then step 2 with
`python harvest/refresh.py --dry-run > WORK/report.txt 2> WORK/refresh.log`.
A dry run refreshes a temporary copy of the repository and throws the copy
away at the end. When no check stopped it, it first prints the copy's
`data/catalog/refresh_report.json` and then its `STATUS.md` on standard
output, which is why standard output is kept too: `WORK/report.txt` is the
report. Do step 3 from it (there is no diff and nothing to commit), and stop
there. When a check stopped it, `WORK/report.txt` is empty and the reason is
under `refresh stopped` in `WORK/refresh.log`.

A rehearsal covers steps 1 to 3. The reading pass and the build (steps 4 to
6) need a real refresh, whose catalog stays. When you are asked to rehearse
the update "up to the publish step", the answer is the same: steps 1 to 3,
and say in your reply that steps 4 to 6 wait for a real refresh. When a
required source refuses in a rehearsal, run the dry run once more with
`--allow-stale` for that source, so that every other source is rehearsed,
and report both runs. The exit
codes of a dry run mean what they mean for a real run (step 2). A rehearsal commits nothing and
writes nothing to the repository: its summary is your reply to whoever asked
for it: what each step found, the sources that stayed stale, and the steps
not rehearsed. The rehearsal is finished when that reply is written; delete
`WORK` then. `--allow-stale` may be used in a rehearsal without asking anyone,
because nothing is kept, with one exception: in a copy of the public record,
a dry run must download OpenAlex every time, not only on the first refresh.
git ignores `data/raw/` there, and a dry run copies nothing git ignores, so
its copy never holds the OpenAlex pages of an earlier refresh. When OpenAlex
is not downloaded, `--allow-stale openalex` does not let a public copy go
on: it stops at `harvest/derive.py`. Run that second dry run all the same:
it rehearses ClinicalTrials.gov, the smaller sources, the catalog build and
the full text before it stops. A dry run that stopped prints no report, so
give step 3 from the lines of `WORK/refresh.log` (each harvester's counts,
the catalog's "added" and "not returned", the full text on disk), and say
that they come from a run that stopped, before `harvest/derive.py`, the case
registry and the share image were reached.

## 1. Preconditions

Command:

```
git status --short
python -m unittest discover -s tests -t . -q
python site/build.py
```

Time: about three minutes, nearly all of it the tests.

Good: `git status --short` prints nothing, the tests end with `OK` (a line
`OK (skipped=1)` is good: one test runs only in the other kind of copy, and
says why when the tests are run with `-v`), and the build prints
one line starting `built site/dist/myoepithelial-carcinoma`. `site/dist/` is
the built site; git ignores it and it may stay.

Also check:

- Nobody else is working in this checkout, and nobody will edit it while the
  refresh runs: a refresh whose check fails puts the whole tree back to the
  last commit, and that would take their edits with it. When there is nobody
  to ask, a clean `git status` and the two `pgrep` checks below printing
  nothing are enough to go on.
- No file named like `<name>.<pid>.partial` is anywhere under `data/catalog/`,
  `data/read/` or `data/raw/` (each harvester writes
  `data/raw/<source>/query.json` that way). One is left when a write was killed. Delete it and build again. It
  is the only kind of file this runbook ever tells you to delete from the
  tree. While one is there, `harvest/refresh.py` refuses to start, because
  the tree is not clean, and names it.
- Nothing in the temporary folder (`echo $TMPDIR`) starts with
  `myo-refresh-` or `myo-tests-`. Those are left by a run that was killed,
  but a run in progress has one too. First check that none is running:
  `pgrep -fl "[h]arvest/refresh.py"` and `pgrep -fl "[u]nittest discover"`
  must print nothing. (The brackets keep `pgrep` from matching a shell whose
  own command line holds the search, such as a loop that waits on it.) Only then delete them. A `myo-refresh-` folder holds private
  material. If a run is going, leave every such folder alone and go on:
  `pgrep` cannot tell which checkout a run belongs to, and no run uses
  another's folder.
- If git ever says `.git/index.lock` exists, check that no git command is
  running, delete that file, run `git status`, and only then go on.
- A link check that fails with a certificate error ("self-signed
  certificate in certificate chain", for example) while `curl -sI` reaches
  the same address is a fault on this side, not the site's: the list of
  trusted roots Python was given lacks the site's root. First run
  `echo "$SSL_CERT_FILE"`. When it is set, it replaces Python's own list for
  every Python started from that shell (a file such as `/etc/ssl/cert.pem`
  can be older than Python's own). In a real run, run the refresh again with
  it unset, on one line:

  ```
  env -u SSL_CERT_FILE python harvest/refresh.py
  ```

  with the same arguments and redirections as before, and say so in the
  summary. When it is
  not set, Python's own list is out of date: run again with another Python
  3.11 or newer. If neither helps, report the organisation as failed on this
  side (step 3). In a rehearsal, do not run again for it: say so in the
  reply. One request to the address from Python with `SSL_CERT_FILE` unset,
  to confirm the cause, is allowed in a rehearsal too.
- `OPENALEX_API_KEY` is set in the shell if you have one. It is never
  committed. Do not look for one outside the repository: without it, run
  without it. Without a key OpenAlex sometimes refuses part way (HTTP 429),
  counting every run from the same machine together, and a later run can
  still get through: on 2026-12-09 a run at 00:10 UTC was refused at page 22
  and another soon after at page 5, while a run at 01:23 UTC downloaded all
  of it (about 57 pages) in 106 seconds. When it refuses, the run stops with
  "openalex was not downloaded again": wait an hour or more and run again,
  and tell the owner if it keeps refusing; a key avoids it. In the private
  repository the owner may decide to refresh the rest with
  `--allow-stale openalex`; a copy of the public record cannot go on
  without it.
- `STATUS.md` shows when the records were last downloaded and what waits to
  be read. Note the date.
- Every page of the site carries a hidden line saying the records may have
  stopped being updated. The page's script shows it once the newest download
  in `data/catalog/harvest_log.jsonl` is more than 200 days old, so from day
  201 (`STALE_AFTER_DAYS` in `site/content.py`). Only a refresh that is
  published moves that date on the live site. Aim to finish each quarter's
  update well before day 200.

Not good: a test fails or the build stops. Do not refresh on a broken tree.
Find the cause first (see "Checks, and what a failure means" in
`AGENTS.md`).

A person decides: no.

## 2. The refresh

Command:

```
python harvest/refresh.py 2> WORK/refresh.log
echo "exit code $?"
```

Keep standard error. When a check stops the run, the reason is written there
and nowhere else. A full run takes about ten minutes: when your tools cannot
wait that long in the foreground, start it in the background with its output
going to `WORK` and wait for that process to end, then read the exit code. A dry run first (`python harvest/refresh.py --dry-run`) is
allowed and changes nothing here, but without a key it adds to the OpenAlex
requests that may be refused (step 1).

In a copy of the public record, the first refresh must download OpenAlex:
the centers table and the country of each published case are read from that
download, and a copy carries no downloads. Do not use `--allow-stale
openalex` on it; `harvest/derive.py` stops the run if you do. The same holds
for every dry run of a copy, the first or not (see "A rehearsal" above).

Time: one timed run on 2026-11-16, a full re-harvest, took 429 s in all:
PubMed 27 s, Europe PMC 69 s, OpenAlex 97 s, ClinicalTrials.gov 4 s, the
smaller sources (`harvest/extras.py`) 208 s, `harvest/build_catalog.py` 17 s,
`harvest/fulltext.py` 2 s, `harvest/derive.py` 3 s and the site build 2 s.
That run's record has no time for `harvest/merge_reading.py data/read` or
`harvest/reading_list.py`.

Each step has a time limit (`TIME_LIMITS` in `harvest/refresh.py`), and a
step that runs past it stops the run. The limits are many times the timed
run, so a server that is slow but working does not stop it: PubMed and
Europe PMC 30 min each, OpenAlex 45 min, ClinicalTrials.gov 15 min,
`harvest/extras.py` 60 min, `harvest/build_catalog.py` 20 min,
`harvest/fulltext.py` 3 hours, `harvest/derive.py` 15 min,
`harvest/merge_reading.py` and `harvest/reading_list.py` 10 min each,
`site/build.py` 10 min and the publishing check 15 min. The long limit for
full text is for a clone with none of it, where `harvest/fulltext.py all`
downloads every paper. In the private repository, where the downloads are
committed, one refresh adds about 24 MB.

Good: exit code 0. The last line of the log starts `refreshed:` and gives the
works and trials, how many are new, what stayed stale, what waits to be read,
and whether the share image matches the catalog. `STATUS.md` and
`data/catalog/refresh_report.json` are rewritten, and `git status` shows the
changed catalog, and in the private repository the changed downloads too (a
copy of the public record keeps them out of git).

Exit code 2: refreshed, but a part of `harvest/extras.py` failed and kept its
previous file. The report names it under `stale` as `extras:<part>`. Go on,
and say so in the summary.

Exit code 1: a check stopped the run, or it could not begin. The tree is back
as it was. Read the lines after `refresh stopped` in the log:

- "the working tree has uncommitted changes. Commit them first, so that a run
  that fails a check can be undone without touching them.", followed by the
  files: read the list. A stale `*.partial` file is the one kind you may
  delete (see step 1). Anything else is someone's work: stop and find out
  why it is there. Never discard changes you did not make; no `git checkout`,
  `git restore`, `git clean` or `git stash` of them. Run again only on a
  clean tree.
- "refresh stopped before it began: ... is not a git repository, so a run
  that fails a check could not be undone" or "... is not the top of a git
  repository (it is inside ...), so a run that fails a check could not be
  undone": run the refresh from a clone of this repository, from its top
  folder, as `python harvest/refresh.py`.
- "X was not downloaded again": the source did not answer, or OpenAlex's
  daily allowance ran out. In brackets come the harvester's exit code and
  its own last line. For OpenAlex that line is "run incomplete (stopped on
  HTTP N at page ...), existing data left untouched"; 429 is the
  allowance. An exit code of 0 there is not a contradiction: the OpenAlex
  harvester exits 0 when it is refused and keeps its earlier files, and the
  refresh sees that nothing was downloaded. Run again the next day. If one source keeps failing
  and the rest are needed now, `--allow-stale X` lets the run go on without it,
  and the report says so. A person decides whether to do that.
- "the query ... returned N records, M last time: more than 2 percent fewer"
  or "downloaded N of the M records the index said match it": a download that
  stopped part way. Run again later. If it repeats on a later day, the index
  itself has shrunk: stop and ask the owner.
- "X: the query Y was downloaded last time and not this time": a query of
  that source came back missing. Run again later. If it repeats, a search in
  `harvest/queries.py` may have changed or the source dropped it: stop and
  ask the owner.
- "X was allowed to stay stale, but data/raw/X/ changed while its query.json
  did not": the source was let off with `--allow-stale`, but its download
  died part way and replaced files. The tree was put back. Run again later,
  without `--allow-stale` if the source answers.
- "N works are no longer in the catalog under any id they have had": the
  catalog would lose records. Do not work around it. Stop and ask the owner.
- "build_catalog stopped with exit code 1: ...": the build's own message
  follows, its last line; the rest of it is above, in the log. See "When the catalog cannot be built" below. If the
  message says "no earlier harvest is on record" instead, see the next item.
- "ctgov stopped with exit code 1 after its download: ...": the trials were
  downloaded, but `harvest/ctgov.py` stopped. Its message follows, its last
  line; the rest of it is above, in the log. When it says "no earlier harvest is on record", the harvest log is
  missing or empty: put `data/catalog/harvest_log.jsonl` back from git,
  together with the catalog files, from the same commit (the refresh has
  already put the tree back, so look at
  `git log -- data/catalog/harvest_log.jsonl`), and run again. Any other way out of that message drops records for good and
  needs the owner. The same stop can come from `harvest/build_catalog.py`.
- "site/build.py failed" or "site/publish.py failed": the last line of that
  script's message is given. Fix the cause in the code or the text, with a
  test, commit, and run again.
- "X ran longer than its limit": the server was very slow. Run again later.
- "derive stopped with exit code 1: derive.py stopped: data/raw/openalex/
  holds no pages of the OpenAlex download", under `refresh stopped`: a copy
  of the public record ran its first refresh, or any dry run, without
  OpenAlex. The skin query's pages that `harvest/extras.py` adds do not
  count. Nothing was kept. Run again later, or with a key, without
  `--allow-stale openalex`.
- "derive.py stopped: the abstract of N case reports is not held here, and
  the case registry on disk has no row for them, or a row without the
  fields found in the text": in a copy of the public record, case reports
  whose text this copy does not hold could be neither derived again nor
  kept, and the registry would lose them. A kept work becomes a new case
  when the rules for a case report change, or the registry on disk was
  edited or cut. Nothing was kept. Stop and ask the owner.

Exit code 130, or 128 plus another number: the run was stopped by Ctrl-C or a
signal, and the tree was put back. Look for `myo-refresh-` folders in the
temporary folder and delete them; this also covers a signal that lands during
the clean-up after a successful dry run. Never stop a refresh with
`kill -9`: each step runs in a session of its own and would keep running, and
a dry run's copy would stay in the temporary folder. A Ctrl-C before any
download starts, in the moment `git status` rewrites the index, can leave
`.git/index.lock` behind; the run says it was interrupted, exits 130 and leaves
the tree unchanged. See step 1 for the lock.

A person decides: no, except `--allow-stale` on a real run (in a
rehearsal it needs nobody, see "A rehearsal" above).

### When the catalog cannot be built

`harvest/build_catalog.py` stops with "The catalog cannot be built from this
harvest", followed by "N id(s) would answer to more than one record", the
records themselves, and "Nothing was written: the catalog on disk is as it
was". The refresh then puts the tree back and exits 1. It will stop the same
way at every refresh until someone changes the code or the catalog. The comment
at the carry-over in `harvest/identity.py` explains the known causes:

- two works that both held one identifier (a PMC ID or a DOI) come back in one
  harvest without it;
- two entries of one index have no id at all.

Neither has been seen in the committed downloads or in four live rehearsals.
Changing the matching needs the owner. Write down the message whole and stop.

### Other limits of the matching

None of these stops a build or loses an id. Know them when reading the report.

- In one rare sequence, a second build from the same downloads orders the
  records and the changes lists differently.
- A returned work can lose an identifier for good when a work kept as not
  returned holds it.
- A former id stays with the record that continued the work.
- Reading rows are counted by their raw id, so after a harvest that joins two
  works, run `python harvest/merge_reading.py data/read` again.
- The feed's entry id follows the work's id, so a re-identified work may show
  again as new in a feed reader.
- A trial the registry no longer returns is kept, and is not offered to a
  reader. On the site it reads as "<status> when the registry last returned
  it, on <date>".

## 3. Reading the report

Command: read `data/catalog/refresh_report.json` and `STATUS.md`, and
`git diff --stat`.

Time: a few minutes.

What it holds:

- `counts`: every figure of `STATUS.md`, before and after.
- `sources`: for each required source, the records before and after, and per
  query what the index said matched and what was downloaded. A `_before`
  value of `null` means the earlier download did not record that figure, or
  that the query is new in this run; neither is a fault. ClinicalTrials.gov's
  three searches overlap (one trial can match two of them), so their counts
  add up to more than the trials.
- `stale`: sources not downloaded again in this run.
- `works`: `added` by tier, `reidentified` (a work found under a new id; it is
  the same work), `not_returned` (kept, with the date it was last returned),
  `tier_changed`.
- `trials`: `added`, `status_changed`, and `no_longer_listed`, the read trials
  the trials page no longer lists as open. In `no_longer_listed`,
  `last_returned: null` means the registry returned the trial this time and
  its `status` is no longer an open one; a date means the registry stopped
  returning it, and it keeps the status it last had.
- `backlog`: what waits to be read, by kind.
- `share_image`: whether the share image's numbers still match the catalog.

Good: counts went up or stayed, `stale` is empty, and nothing surprising is in
`not_returned` or `tier_changed`. A work dated next year is usually one
published online ahead of its issue.

A few works `not_returned` by a source that did answer is normal: the indexes
merge and drop records between harvests. Each is kept. Write their ids down
for the owner when there are more than a few, or when an id looks malformed
(two identifiers in one, for example).

In `status_changed`, each trial has its old status (`from`) and its new one
(`to`), both as the registry gave them, so the change is the registry's. A
trial is only listed there when the registry returned it this time.
`returned_again: true` means the registry had stopped returning it in an
earlier harvest and returns it again now.

How many trials name the disease is `trials_named` in the counts, before and
after. The line "N trials, M name myoepithelial tumours" of
`harvest/ctgov.py` in the log is the same count after the run; the number
before is the one in `STATUS.md`. Which new ones do is `names_myoepithelial` in
`data/catalog/trials.jsonl` after a real refresh; a rehearsal has only the
counts, so say "the count went from N to M" rather than naming trials.

The organisations in the counts are those whose link answered with the text
expected. One that failed is named, with the reason, in the lines of
`harvest/extras.py` in `WORK/refresh.log`, and it is left off the support
page until a later run reaches it. Open its link yourself. If it works, the
failure was on this side (a certificate error, for example): say so in the
summary. Whether to publish without it is the owner's decision.

A line "batch at N failed: ..." from `harvest/fulltext.py` in
`WORK/refresh.log` means one batch of papers' full text was not downloaded
this time. Nothing is lost and nothing is reported stale: `data/fulltext/`
keeps what it held, and the next run tries those papers again. Name it in
the summary when it happens on a real run.

When a required source stayed stale (`stale` names it, after
`--allow-stale`), every work that only that source returns counts as
`not_returned` and is kept, with its record as it was: in a copy of the
public record with OpenAlex stale, several thousand works. That is not a
loss.
The check for a loss is the refresh's own: a work no longer in the catalog
under any id it has had stops the run ("N works are no longer in the catalog
under any id they have had"), so a run that finished lost none.

Not good: a count fell by more than a few, many works are `not_returned`
while no source was stale, or many core works changed tier. The refresh's
checks passed, so nothing was lost, but write it down for the owner in the
summary, with the ids.

Commit the refresh now, by path, so the reading pass starts from a clean tree.
A refresh writes only these: the downloads under `data/raw/`, the catalog
under `data/catalog/`, full text under `data/fulltext/`, `STATUS.md`,
`notes/reading-list-skin.md` (written by `harvest/reading_list.py`) and
`notes/verification-summary.md` (written by
`harvest/merge_reading.py data/read`). It writes nothing into `data/read/`.

First run `git status --short` and read every line. If it lists anything
other than those paths, stop and find out why before committing: a note or a
change made by hand during steps 2 and 3 is not part of the refresh and is
not committed with it. Only when every line is one of those paths, commit.

In a copy of the public record, what belongs to other people stays out of
git. The downloads in `data/raw/` and the full text in `data/fulltext/` hold
abstracts and whole papers; `.gitignore` keeps them out and they are never
committed. The refresh also brings abstracts and authors' email addresses
back into the catalog, and in a copy it takes them out again before it
finishes: no file of `data/catalog/` then holds an abstract or an email
address ("[address removed]" stands where one was), so `data/catalog/` is
safe to commit. The text it took out of `data/catalog/papers.jsonl` is kept
in `data/catalog_text/`, which `.gitignore` also keeps out, for the reading
pass. Commit the rest:

```
git add -- data/catalog STATUS.md notes/reading-list-skin.md notes/verification-summary.md
git commit -m "The records are downloaded again on YYYY-MM-DD." -- data/catalog STATUS.md notes/reading-list-skin.md notes/verification-summary.md
git status --short
```

Never use `git add -f` (or `--force`) on `data/raw/`, `data/fulltext/` or
`data/catalog_text/`, whatever git suggests.

The last `git status --short` must print nothing. Do not start step 4 until
it does.

A person decides: no.

## 4. The reading pass

Follow "A quarterly reading pass" in `notes/reading-instructions.md`
exactly. In short:

```
python harvest/prep_reading.py --new WORK/batches
# each batch is read by its own model reader, and checked by a second model
python harvest/merge_reading.py WORK/batches --date YYYY-MM-DD
```

Time: the two commands take seconds. The reading and its check take as long
as the model readers need for the items waiting (the "Waiting to be read"
table of `STATUS.md`); no quarterly pass has been timed yet. With nothing
waiting, the pass ends at once.

Good: `harvest/prep_reading.py` prints how many items of each kind it handed
out, or "Nothing new to read" and writes nothing.
`harvest/merge_reading.py` logs "reading pass of YYYY-MM-DD merged" with the
count of each kind. A new entry is
at the end of `data/read/reading_log.json`.

Not good:

- The merge refuses the pass and lists the faults. Nothing was written. It
  refuses when a reading leaves out an item it was given, when its date is
  before the newest pass on record, and when a file is named for another day.
  Fix the readings in `WORK/batches` (read the missing items again, or rename
  the file) and run the same command again.
- The merge stopped part way (a crash, a kill). Run the same command again,
  with the same folder and the same `--date`: it finishes the pass, and run on
  a finished pass it changes nothing.
- Delete `WORK/batches` only after the merge has finished.
- After a full pass (`python harvest/prep_reading.py DIR`, not the quarterly
  one), the checker's summary (verification_summary.md) and the skin reader's
  reviews (skin_reviews.json) are placed by hand into `data/read/`, replacing
  `data/read/verification_summary.md` and `data/read/skin_reviews.json`; then
  `python harvest/merge_reading.py data/read` rebuilds.
- A new kind of reading needs a line in `READ_KINDS` in `site/pages.py`, or
  the build stops and names the kind.

When `harvest/prep_reading.py --new` printed "Nothing new to read", there
is no pass: skip the merge and this commit (with nothing to commit,
`git commit` would exit 1), and go on to step 5.

Otherwise, build, and commit what the merge wrote. A merge writes the new reading
files, `data/read/reading_log.json` and `data/read/offered.json` under
`data/read/`, the reading files of the catalog under `data/catalog/`, and
`notes/verification-summary.md` (rebuilt from
`data/read/verification_summary.md`). None of these holds an abstract: the
readers' records hold what they extracted, and the batches, which do hold
abstracts, stay in `WORK`, outside the repository. Run `git status --short`
and read every line. If it lists anything other than those paths, stop and
find out why before committing. Then:

```
git add -- data/read data/catalog notes/verification-summary.md
git commit -m "A reading pass of YYYY-MM-DD is merged." -- data/read data/catalog notes/verification-summary.md
git status --short
```

The last `git status --short` must print nothing.

A person decides: no.

## 5. Does anything new change what a page says?

The tables, counts and lists of the site are computed from the catalog, and
change by themselves. The sentences do not. This step looks for new material
that would make a sentence wrong or incomplete, and writes proposals. It
never edits page text.

Look through what the report lists as added, and the new readings, for:

- a new series with survival or recurrence figures, which a sentence about
  outcomes in `site/content.py` or `site/content_pages.py` should weigh;
- a new trial that names the disease (`names_myoepithelial` in
  `data/catalog/trials.jsonl`);
- a retraction, an erratum or a correction of a source the site cites (the
  keys in `REFS` in `site/content.py`). For a work with a PubMed ID, its
  PubMed record lists "Retraction in", "Erratum in" and "Comment in"
  notices (on its PubMed page, or in the `CommentsCorrectionsList` of its
  record from NCBI's E-utilities `efetch`). For a work with only a DOI, its
  Crossref record (`https://api.crossref.org/works/<DOI>`) lists updates
  under `update-to` and `relation`; when Crossref has none, open the
  publisher's page. Check every cited work, not only those with a PubMed ID;
- a new case report closest to the skin form (`focus == "primary"`), which
  belongs on the reading list and may bear on the skin page.

Write the result to `WORK/proposals.md` as a list. Each proposal gives the
source id (`pmid:`, `doi:` or `NCT`), the file and the sentence it would
change, the sentence as it would read, and one line on why. When nothing
qualifies, write "No proposals" and why.

Time: under an hour.

Good: a short list in which every item has a source id, or "No proposals".

A person decides: yes. A proposal becomes a change only when a person agrees
to it. An agreed change of substance gets a dated entry in `CHANGES` in
`site/content_pages.py`, and a change to text that is translated needs an
independent back-translation before it is published. Do not change any file
in `site/translations/` without one.

## 6. Build, checks and a look at the changed pages

Command:

```
python -m unittest discover -s tests -t . -q
python site/build.py --serve
```

Time: about three minutes for the tests, a second for the build, and ten
minutes for the look.

Good: the tests end with `OK`. At http://localhost:8000/myoepithelial-carcinoma/
the date of the records is the new harvest's, the changes page has a dated
entry for the harvest and one for the reading pass, and the pages whose tables
changed (the new page, the trials page, the cases page, the treatments page)
read well on a wide screen and at 360 and 390 px. If the report said the share
image is out of date, redraw it with `python site/og_card.py`, under a new
file name (see `AGENTS.md`).

Not good: fix the cause, with a test, and commit before going on.

A person decides: no.

