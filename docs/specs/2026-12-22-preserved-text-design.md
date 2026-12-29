# Preserved text: keeping the bills and amendments themselves (#748)

**Status:** design, approved. The owner decided D1–D6 on 2026-12-22 (§ Decisions), and the same
day approved the request budget and updates during the freeze (§ Network budget). **Issues:** #748 (this design),
#719 (amendments), #28 (bills) · **Waiting on it:** #762 (section text), and through it #764, #765
and #766 · **Epics:** #642, #754 · **Builds on:**
[the text audit](../research/2026-12-22-preserved-text-audit.md),
[the RCW and WAC design](2026-12-21-rcw-wac-design.md), the backup (#434,
[RECOVERY.md](../RECOVERY.md)).

## Intent

This service publishes what bills and amendments *are*: number, sponsor, status, actions. It
links to their text on the Legislature's file server and keeps none of it.

That isn't enough, for two reasons:

- **The text changes under the link.** The server rewrites a bill when it is introduced and an
  amendment when it is acted on, and keeps no earlier copy (audit, finding 3).
- **Later work reads the text.** #766 needs a bill's struck and added words to show what it would
  change in a statute. A separate git project wants the law's text by date (#762).

So this service fetches each document's text, keeps every version it sees, and publishes a dataset
that says which bytes are which document.

## Decisions (owner, 2026-12-22)

| | Decision |
|---|---|
| **D1. Scope and order** | `Bills` and `Amendments`. **2027-28 and 2025-26 before 2027-01-11, to prove the whole path.** Then earlier bienniums, as far back as the time allows, up to that date. Then quiet: during session only 2027-28 is fetched. The rest of history resumes after 2027-04-25. |
| **D2. Format** | HTM only. The PDF links stay as citations. |
| **D3. Store** | A new bucket, plus a compressed local copy the pipeline reads. The VM's disk can be enlarged if needed. |
| **D4. Published row** | A new dataset with one row per captured version, carrying the `sha256` and a `gs://` address |
| **D5. New version** | Every distinct file is a version. No "only the action line changed" flag until there are real pairs to test it on. |
| **D6. Readers** | Public access off. Only the backup account has access now. The git project's account gets read-only access when it exists. |

## Goals, non-goals, anti-goals

**Goals**

- Every version of every 2027-28 bill and amendment text that a nightly look can catch.
- 2025-26 complete, as the proof that the path works at full size.
- One store for all preserved text, #762's sections included.
- An outside reader can go from a published row to the bytes with nothing but read access.

**Non-goals**

- Reading the text. Normalizing sections is #762's, and interpreting bills is #766's.
- PDFs, bill reports, digests and the other document classes.
- Catching a file that is created and rewritten between two nightly looks.

**Anti-goals.** Each would be a failure even if the code worked:

- **Overwriting or deleting a captured version.**
- **Publishing an address that doesn't resolve.** A row appears only once its bytes are in the
  bucket.
- **Crowding the file server in session,** when the public is reading bills there.
- **A failed text fetch or upload holding back the nightly** for legislators, bills and everything
  else.

## How it works

```
08:00  nightly pipeline   WSL document lists (2 calls) → raw/
                          publish: rows for text already confirmed in the bucket
08:45  text harvest       lists → plan → GET new and changed files → text/ (compressed)
10:17  nightly backup     raw/ → backup bucket (as today)
                          text/ → text bucket, then a receipt of what is confirmed there
13:30  text history       same harvest, older bienniums; enabled only inside its window
```

All times are UTC. A document changed on Monday is fetched and uploaded early Tuesday and
published early Wednesday.

### The text store

**A second root beside `raw/`: `text/`** (`USA_WA_TEXT_ROOT`, git-ignored), with the raw store's
layout:

```
text/<source>/objects/<aa>/<sha256>.gz     one file per distinct body
text/<source>/runs/<run_id>.json           what each run asked for and got
text/<source>/latest.json                  rebuildable index
```

- **The address is the SHA-256 of the original bytes,** not of the compressed file. The bytes are
  stored exactly as served, undecoded: the 1991-92 files are `windows-1252`.
- **It is a sibling class of `RawStore` in `clearinghouse_core`,** sharing its manifests, index and
  locking. Only the object read and write differ. How the code is shared is the builder's choice.
- **Why not under `raw/`:**
  - `stg_raw_fetches` would gain a row per document, about 310 bytes each in every nightly
    version.
  - The backup would copy it all into the bucket that holds the database dumps.
- **The weekly integrity sweep covers it too,** with its own cursor and byte budget: decompress,
  hash, compare with the name.
- **Source slugs:** `usa_wa_bill_text` for this issue. #762 adds its text under its own two slugs,
  in the same store.

**Size** `[estimate]`, against 6.9 GB free on `/` today:

| | |
|---|---|
| All history, compressed | about 1.3 GB |
| Rounding 180,000 small files up to whole disk blocks | up to 0.5 GB |
| Run manifests, uncompressed, about 1 KB a document | about 0.2 GB |
| Nightly `Bills` lists in `raw/`: a new object of up to 4.8 MB each night it changes | about 0.5 GB a biennium |

That is about 2.5 GB by the end of 2027-28, if all history is in. The owner can enlarge the disk.

### The harvest

One subpackage, `usa_wa_adapter_legislature.bill_text`, with a pure planner and a job:

```
python -m usa_wa_adapter_legislature.bill_text.harvest
    [--mode nightly|history] [--biennium YYYY-YY ...] [--max-requests N] [--budget-minutes M]
```

**1. The lists.** WSL's `GetAllDocumentsByClass(biennium, class)` names every document. The nightly
already fetches `Amendments` for the current biennium (#719). It gains `Bills`, recorded as
`bill-documents:<biennium>` beside `amendment-documents:<biennium>`, with #719's rule for a
biennium WSL hasn't opened yet: counted, and not a failure.

**The nightly mode checks its lists are fresh.** Each must have been fetched since the last 08:00
pipeline began, or have been refused as a biennium not open yet. If one wasn't, it waits for a
running pipeline, then works from the list it has and reports degraded. A stale list would
otherwise look like a quiet night.

**Two `Bills` lists are already held** as research recordings, 2025-26 and 2021-22
(`research:719:ldoc_all_<biennium>_bills`). The harvest adopts both under their own ids, as #719
did with its three (`amendments/adoption.py`), and never asks WSL for them again.

**2. The plan.** For each listed document, compare the list with what `text/` holds:

| Held | Action |
|---|---|
| Never captured | GET |
| Captured, and the list's `HtmLastModifiedDate` is the one recorded then | nothing |
| Captured, and the date differs | conditional GET by date (`If-Modified-Since`) |

- **A new list date counts as handled only when the server has caught up:** the served file's date
  has reached it, to the minute. After a 200 that is the response's `Last-Modified`. This server's
  304s carry none, so after a 304 it is the held copy's, the date that was sent. If the server
  still serves the older file, by a
  304 or a 200, the entry keeps the old list date and counts a try. The document is asked for again
  on each of the next three runs, then once a week until the server catches up, and is counted as
  `lagging` throughout. (No 2025-26 file lags; some old ones may, for good.)
- **Never send the `ETag`.** The server gives one unchanged file different `ETag`s, and answers with
  the whole file when the one sent doesn't match, even if the date is sent too (audit, finding 8).
  By date it answers 304. `ocrfiles`' client already takes the date alone. The `ETag` is still
  recorded.
- **The comparison is between two list values,** never between the list and the server's
  `Last-Modified`. The two can disagree on old files (audit, finding 2).
- **Order:** never-captured first, then changed, newest list date first. A run that hits its cap
  leaves the least urgent.
- **The URL comes from the list,** never built from a name (audit, finding 2).
- **Its path is percent-encoded before it is sent.** 18 amendments of 1991-92 have a `#` in the file
  name (`1028 #206.htm`), and `https_url` leaves it raw, so everything after it would never reach
  the server. One of those names is a test case.

**3. The record.** Resource ids are `bill-text:<biennium>:<class>:<name>`. Each entry keeps the
URL, the time, the answer, the validator sent, `ETag` and `Last-Modified`, the number of HTTP
requests it took (retries included), **the document's whole row from the list**, and when that list
was fetched. Manifests are never rewritten, and a document can leave the list later, so what isn't
kept at capture is lost. A 304 on a held copy whose date has reached the list's is recorded as
`not_modified` with the list's date, so the document isn't asked for again; a lagging one follows step 2.
The `ocrfiles` harvest records a 304 in the same form.

**4. The 404s.** A listed document the server doesn't have is recorded `absent`. The run reports
degraded the first time; a second 404 in a later run settles it until its list date moves.

**5. Politeness.** It reuses `ocrfiles.transport` (the client, the one-a-second limiter,
`https_url`) and takes the `ocrfiles` lock. If the lock is held, it waits up to 10 minutes, then
stops and reports degraded, which sends the email: a rewrite missed that night can't be caught up
later.

**Prefiled 2027-28 bills.** They are rewritten when session opens, so only copies taken before
2027-01-11 show the prefiled form. WSL's `Bills` list is already open and named 292 documents on
2026-12-22 (audit, finding 7), so they need no special path. The `Amendments` list was still
refused that morning; #719's rule covers it.

### The upload

The nightly backup (`usa_wa_api.backup`) gains a third part beside the database dump and the
`raw/` mirror:

- **It mirrors `text/` to the text bucket,** create-only, by the same rules as `raw/`: hash first,
  refuse a mismatch, never overwrite, never delete.
- **Objects are uploaded uncompressed,** as `text/<source>/objects/<aa>/<sha256>`. A reader can check
  the hash against the name with no knowledge of our compression. Run manifests go up as they are.
  Everything sits under `text/`, so a restore lists only that prefix and never meets the
  permanent probe object (§ The bucket).
- **It uploads run by run, oldest first: a run's objects, then its manifest.** The `raw/` mirror
  sends every object before any manifest, which here would let a backlog go up for nights with
  nothing confirmed.
- **It runs last, inside its own time budget of 30 minutes.** The unit stops at 60 minutes for all
  parts together, and being killed there would lose the check-in for a database dump that did
  ship. What is left waits for the next night, counted and not a failure. The 12-22 mirror took 10
  minutes for 5,851 files, so a 5,000-file day fits in about 9. A backlog from before the bucket
  exists takes a few nights; the builder may upload in parallel.
- **It uses the existing key.** `co-usa-wa-backup` gets the same two create-only roles on the new
  bucket. There is no second credentialed unit.
- **A failure is its own.** Any of the three parts failing fails the run and sends the email; none
  stops the others. With no text bucket configured, the part is skipped with a warning, so the
  code can ship first.

**The receipt.** The job writes, to a local file the pipeline can read, the bucket's name and what
is confirmed in it: the run ids whose manifest is there, and beside each run any object that is
not. The pipeline publishes only versions whose bytes are confirmed, and builds `raw_uri` from that
bucket name: it doesn't load `backup.env`.

- **It is rebuilt from the bucket's own listing,** which the upload reads first anyway, and written
  once before uploading and again as the upload goes. So it never names less than the bucket
  holds, a pass that stops early still confirms what it finished, and a rebuilt host gets a full
  one from its first backup run. The restore runbook does that before the first pipeline run.
- **One bad object holds back only itself.** A local file that no longer matches its name is
  refused, reported each night, and named in the receipt. The repair is by hand: move the file
  aside and restore it from the bucket or fetch it again.
- **A bad receipt never empties the dataset.** The publisher refuses *every* dataset when one falls
  below its floor. So the pipeline keeps a copy of the last good receipt. It uses that copy when
  the new one is missing, unreadable or names fewer confirmed objects, and reports the night
  degraded after publishing.
- Past that, this is an ordinary dataset. A broken model or a tripped gate holds the whole
  publish, as it does for every other one.
- The backup unit's file system is read-only and its user is temporary, so the file needs one
  writable directory outside `/home`, owned by a dedicated group. The pipeline only reads it.
- **#670 needs the same thing** (upload, then a receipt, then act on it). Whichever is built first
  builds the mechanism for both.

### The dataset

**`legislative_document_versions`**, conformed tier, schema `1.0.0`, partitioned by `biennium`:
one row per document per **unbroken run of identical bytes**. A file that changes and changes back
gets a third row.

| Column | Type | Meaning |
|---|---|---|
| `biennium`, `document_class`, `document_name` | text, key | `2025-26`, `Bills`, `1217-S` |
| `captured_at` | timestamp, key | when this service first fetched this version |
| `superseded_at` | timestamp | when it first fetched the next one. Null while newest |
| `document_type` | text | WSL's `Type`: `House Bills`, `Session Laws` |
| `document_kind` | text | WSL's `ShortFriendlyName`: `Substitute Bill`. For an amendment, its short description |
| `bill_id` | text | WSL's `BillId` |
| `bill_key` | text | the bill, by (`biennium`, `bill_id`) in `bill_versions`. Null when it doesn't match |
| `raw_sha256` | text | the address of the bytes |
| `raw_uri` | text | `gs://<bucket>/text/usa_wa_bill_text/objects/<aa>/<sha256>` |
| `raw_bytes` | integer | size, uncompressed |
| `htm_url`, `pdf_url` | text | where the document was, at capture |
| `document_created_at` | timestamp | the list's HTM creation date, as UTC |
| `listed_modified_at` | timestamp | the list's HTM change date at capture, as UTC |
| `served_modified_at` | timestamp | the response's `Last-Modified` |
| `source`, `resource_id` | text | the list the row was read from, as in every conformed dataset (#313) |

- **`bill_key` is a link, not an identity.** An original bill and its engrossed text can carry the
  same `BillId`.
- **Four columns describe the document, not the version:** `document_type`, `document_kind`,
  `bill_id` and `bill_key` follow the newest list, because WSL updates them. A document that has
  left the list keeps the values recorded at capture. The URLs and dates stay as of capture.
- **So a published row can change:** those four columns may move, and `superseded_at` is filled in
  when the next version arrives. The bytes a row names never change.
- **Three times, published as served.** `captured_at` is when we looked. The two change dates agree
  for all of 2025-26. When they don't, neither is simply right:
  - a file rewritten after the list was read has a later `served_modified_at`;
  - old files were rewritten in bulk. The 2003-04 and 2005 samples were both served as
    2012-08-29, and the 2005 one is listed as 2005-04-23.
- **A document that leaves WSL's list keeps its rows.** Everywhere else in the catalog, absence
  means retraction. Here the row says "we hold this text", which stays true.
- **Joining amendments:** (`biennium`, `document_name`) with `document_class = 'Amendments'` matches
  `amendments` on (`biennium`, `name`). It finds a document for all but 16 of 36,121 rows.
- **It enters `PUBLISHED_DATASETS` only once 2025-26 is confirmed in the bucket.** `min_rows` is set
  from that build. The usual 10% shrink gate applies. As built, `document_class` is an `enum`
  (`Bills`, `Amendments`): adding a class is a version bump.

**Adding later, without a breaking change:** `text_sha256` and `text_uri` for normalized text, and
D5's flag.

## Network budget

**Approved by the owner, 2026-12-22.** The proposal was 10,000 history requests a day; the owner
approved 5,000. It is read here as **the day's cap for all text requests to `lawfilesext`**, the
nightly's included. The rate never passes one request a second, and every run sends the generic
User-Agent.

| What | Requests | When (UTC) |
|---|---|---|
| Nightly `Bills` list | 1 WSL call, up to 4.8 MB | in the 08:00 pipeline |
| Nightly text, 2027-28 | up to **1,000** to `lawfilesext` | 08:45, daily, session included |
| Older lists | 20 WSL calls once: 16 `Bills`, 4 `Amendments`, each when its biennium's turn comes | with the history runs |
| History text | what the day's **5,000** has left, about 1 h 20 min | 13:30, from the day it ships to 2027-01-10; then from 2027-04-26 |

- **The day's count is read from the manifests,** as the `ocrfiles` harvest does, so a restart or a
  second run can't exceed it. Retries count.
- **How far back it reaches by 01-10:** with a first run on 12-30 there are 12 runs, so at most
  60,000 requests: about back to 2015-16. A biennium is 8,000 to 12,000 documents; all 18 are
  about 180,000 `[estimate]`. Two days' delay costs about one biennium.
- **Order:** 2025-26 first, then newest to oldest. A biennium is finished before the next starts,
  so what is held is easy to state.
- **Not shared with the RCW and WAC cap.** That cap counts the two `usa_wa_ocr_*` sources. This
  budget is its own, on the same lock and limiter.
- **It keeps clear of** 08:00–08:30 and, while the RCW backfill's timer is on, 12:15–13:10.
- **The history job guards itself in code,** whatever its timer says. It refuses to start from
  2027-01-11 to 2027-04-25. It also refuses, or stops, when the 08:00 pipeline or the 08:45 text
  harvest is running or due within 15 minutes, as `pipeline_conflict` does for the older
  backfills. A catch-up run after a reboot could otherwise hold the lock through the nightly look.
- **Nothing is fetched from `app.leg.wa.gov`.**

**The publish freeze (2027-01-08 → 01-14)** bars history-changing publishes.

- **The dataset's first publish** lands by 01-07 or waits until after 01-14. It happens at the
  first 08:00 UTC nightly after the prod pull, so the pull comes before the 01-07 nightly.
- **Updates during the freeze are allowed** (owner, 2026-12-22). Session opens on 01-11, when
  prefiled bills are rewritten, so new versions will arrive then. Publishing them adds rows and
  fills in `superseded_at` on existing ones. The history run adds older bienniums too.
- Fetching carries on through the freeze either way.

## The bucket: commands for the owner

This host has no `gcloud` and no right to create a bucket. From a workstation with the roles
RECOVERY.md § Provisioning names:

```bash
PROJECT=co-gcs
BUCKET=co-gcs-usa-wa-text
WRITER=co-usa-wa-backup@$PROJECT.iam.gserviceaccount.com
LOCATION=$(gcloud storage buckets describe gs://co-gcs-usa-wa-backup --format="value(location)")
echo "location: $LOCATION"    # must print one

gcloud storage buckets create "gs://$BUCKET" --project="$PROJECT" --location="$LOCATION" \
    --uniform-bucket-level-access --public-access-prevention
for role in roles/storage.objectCreator roles/storage.objectViewer; do
    gcloud storage buckets add-iam-policy-binding "gs://$BUCKET" \
        --member="serviceAccount:$WRITER" --role="$role"
done
gcloud storage buckets get-iam-policy "gs://$BUCKET" \
    --flatten="bindings[].members" --format="table(bindings.role, bindings.members)"
```

- **No lifecycle rule:** nothing here is ever deleted. Standard storage class, because the set is
  small and readers may come at any time.
- **The git project's reader, later (D6):** one `roles/storage.objectViewer` binding for its
  account, on this bucket only.
- On the host: add `USA_WA_TEXT_BUCKET=co-gcs-usa-wa-text` to `/etc/usa-wa/backup.env`.
- Prove it as RECOVERY.md does: a create succeeds, an overwrite and a delete both answer 403. The
  probe object, `probe/<timestamp>`, stays: this account can't delete it, and it sits outside
  `text/`, so nothing reads it.

## Build order

Three pull requests, so that capture starts first. Text is safe on the host before the bucket
exists.

| PR | What | Lets us |
|---|---|---|
| **A** | The text store, the `Bills` list, the harvest in both modes, two timers, the integrity sweep | start fetching 2027-28 and 2025-26 |
| **B** | The upload and the receipt. Needs the bucket | hold the text off the host |
| **C** | The staging and conformed models and the published dataset. Needs a confirmed 2025-26 | publish, by 01-07 or after 01-14 |

**It is proven when:**

- all 10,456 listed 2025-26 documents are captured or settled absent;
- every object hashes to its name, on the host and in the bucket;
- a published row's `raw_uri`, fetched with read-only access, hashes to its `raw_sha256`;
- a second run over 2025-26 asks for nothing, and a second night of 2027-28 asks only for what its
  lists say changed;
- `text/` restored from the bucket into an empty directory equals the original.

The build also updates RECOVERY.md (provisioning, restore), COMMANDS.md, ENVIRONMENT.md,
PIPELINE-PUBLICATION.md, the unit tables in DEPLOYMENT.md, and the module reference.

## Approaches considered

**The store (D3)**

- **A. The raw store, as every source does.** No new code. But the full history uncompressed is
  about 6.5 GB, the ledger grows with every document, and the backup bucket can't be opened to the
  git project.
- **B. A new bucket only, written by the harvester.** No disk used. But the harvester needs a
  second GCS key, and the pipeline can't read GCS, so every parser change would download the text
  again.
- **C. A new bucket plus a compressed local copy: chosen.** The pipeline keeps reading local
  files, and one credentialed job does all the uploading. It costs about 2 GB of disk and a
  day's delay before a row is published.

**Finding what changed**

- **WSL's list: chosen.** One call, exact dates, and the bill each document belongs to.
- **Directory listings.** 16 requests for the same dates plus sizes, but no `BillId` and no names
  for resolutions.
- **A conditional GET for every document.** 10,000 requests a night to learn what one list says.

## For later issues

**#762, section text.** This settles the question its spec left open:

- Section HTML goes to `text/`, not `raw/`, under `usa_wa_ocr_statute` and `usa_wa_ocr_code`. The
  chapter listings stay in `raw/`.
- `raw_uri` is `gs://co-gcs-usa-wa-text/text/<source>/objects/<aa>/<sha256>`, and `text_uri` has the
  same form. Normalized text is one more object in the same store, recorded by its own run manifest, so
  it is uploaded and confirmed the same way.
- The fallback of putting text inline in a dataset isn't needed.

**#761 and #762, conditional requests.** Send the date alone, not the `ETag`: finding 8 applies to
the same server. The `ocrfiles` harvest sends both today, which can download unchanged digests in a
sweep. It costs bytes, not requests, and its change count compares hashes, so its results stand.

**#764, #765, #766.** They read text from the local store, offline. #766 should expect at least five
markup dialects (audit, finding 5).

**#670, dataset retention.** Share the receipt. Don't put old dataset versions in this bucket: an
outside project will read it.

## Left to the builder

- Module, class and staging-model names, and how the text store shares `RawStore`'s code.
- The receipt's exact format, directory and group, and how often it is written. The backup user must not be able to make the
  pipeline read anything but the receipt.
- Retry and backoff values, manifest size, time budgets per run, and `min_rows`.
- Whether the text integrity sweep is its own timer or part of the weekly one.

## Known limits

- **One look a night.** An amendment filed and acted on between two looks is caught only in its
  final form. In 2025-26, 35% of amendments were last changed within a day of creation.
- **2025-26 and older are captured once, in final form.** Their earlier versions are gone.
- **History's size is an estimate** from 2025-26's averages. Only three older bills were read.
- **Whether a rewrite ever changes the words of a bill or amendment is unknown.** The first months
  of 2027 will show it, and D5's flag waits for that.
- **The deadline is tight.** The first run needs PR A merged.
