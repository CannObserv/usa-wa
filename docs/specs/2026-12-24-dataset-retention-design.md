# Published-dataset retention: copy off the host, then prune (#670)

**Status:** approved by the owner 2026-12-24, layout and D1 to D7 as recommended. PR A is the
upload. PR B, the pruner, is built after 2027-01-14.

## Intent

`data/datasets/` keeps every version ever published. It was 704 MB on 2026-12-23, growing 27 to
56 MB a night, and it has no copy off the host. Old versions should **move** to cold storage: a
version leaves the host only once its copy is proven, and history stays recoverable.

**Goals**

- Every published version is in the bucket the night it appears.
- A receipt on the host says which versions are proven there. PR B deletes by it.
- An operator can read any version back.
- Something watches the tree's size.

**Not goals:** compressing the published files (#739), restoring the whole tree in one command,
and any automated job that needs the bucket to read.

**It would be a failure if** a version could leave the host on the strength of a copy nobody had
checked, or if this part cost the night its database dump.

## Decisions

| | |
|---|---|
| **D1** What stays on the host | The catalog's latest version, the newest 7, and 90 days of `person_crosswalk` and `org_crosswalk`, which the restore checks. Delisted datasets stay whole. Each month's first version goes to cold storage with the rest. A test ties the two names to what the restore reads (PR B) |
| **D2** What is uploaded | Every version, the night it appears |
| **D3** Where | `datasets/` in `co-gcs-usa-wa-backup`. Not the text bucket, which an outside project will read |
| **D4** Storage class | Archive, set on each object |
| **D5** Compression | None: an object's bytes hash to its name |
| **D6** When deleting starts | After 2027-01-14: a week report-only, then the owner's OK |
| **D7** Size warning | A check after publish. It reports the real size and fails the night past 2 GiB |

D1 would have freed 342 MB of 704 on 2026-12-23. The rule written in #396 would have freed about
40, because it kept 90 days of every dataset.

## PR A

### In the bucket

```
datasets/<name>/objects/<aa>/<sha256>      one object per distinct file
datasets/<name>/versions/<version>.json    that version's datapackage.json, byte for byte
```

The manifest already names each file with its sha256. A file that several versions share by hard
link is one object.

### The upload

The fourth part of `usa-wa-backup`, **last**, so it can't delay the other three. It gets
10 minutes, and never goes past minute 46 of the run: the unit is killed at 60, one upload may
run for 10, and the last listing and the check-in come after it.

- **Oldest version first: its files, then its manifest.** What is left waits for the next night.
- **Skipped without a word:** `.tmp-*` and `catalog.json`.
- **Skipped and counted:** a version newer than its dataset's catalog entry (or than the
  catalog, for a dataset it doesn't list), which a crash or a publish in progress left there. Once
  that dataset mints again nothing tells the two apart, and it goes up. It is complete either way:
  the publisher renames only finished directories.
- **A version that disappears mid-run** is counted, not a failure.
- **A damaged or missing file** is refused, reported every night, and holds back only the versions
  that use it. So does a file in a version that its manifest doesn't name: a delete would lose it.
- **`USA_WA_DATASETS_ROOT` is the switch.** Unset, the part is skipped with a warning. The unit
  sets it, so installing the unit turns the upload on.

### The proof

A version is confirmed when all of these hold:

- each local file hashes to what its manifest says;
- the bucket lists each file and the manifest;
- the MD5 Google computed for each equals the local file's.

The listing carries that MD5. The bucket is listed before the uploads and again after them, and the
receipt is written from each listing. It never takes an upload's own word.

### The receipt

`/var/lib/usa-wa-receipts/datasets.json`, a `StoreReceipt` as it stands: the dataset is the source
and the version is the run. Only a version still on this host is named, and only a confirmed one, so
each version's list of missing objects is always empty.

### The read-back

`restore --list-datasets [NAME]` and `restore --dataset NAME/VERSION --download-only DIR`, which
writes `DIR/<name>/<version>/` and checks every file. The restore's `--datasets-root` can point at
`DIR`, so a replacement host can check its registry against the published crosswalks. Today that
check is skipped there.

### The size check

`usa_wa_pipeline.datasets_size`, a stage of its own after publish. It counts each hard-linked file
once. It leaves `publish.py` alone, which #781 and #783 are editing.

## PR B, for later

- It lives in `publish.py`, after the catalog flip, and can never undo or fail a publish that has
  happened.
- **No receipt, or a bad one: nothing is deleted.** A receipt that names fewer versions than the
  last is normal once pruning starts, so don't copy `text_receipt`'s rule about that.
- It re-hashes the local files, and refuses any delete that would move a shrink baseline.
- It reports the bytes really freed: a hard-linked file frees nothing until its last link goes.
- It lowers D7's limit.

## Approaches considered

- **A. One object per distinct file, plus each version's manifest: chosen.** 681 MB. It fits the
  receipt as it is, and an object can be checked by its name.
- **B. A plain copy of the tree.** Easier to browse, but 1,086 MB, because shared files repeat.
- **C. One archive per version.** Compresses well, but shared files repeat and a version must be
  unpacked to be checked or read.

## Build steps

Each red first.

1. `create_object` takes a storage class. A listing with checksums, and the fakes to match.
2. `backup/dataset_mirror.py`: read the tree, upload, confirm, receipt.
3. The fourth part in `backup/run.py`: time limits, failures, the check-in's figures.
4. The read-back in `backup/restore.py`.
5. `usa_wa_pipeline.datasets_size` and its stage in `pipeline-nightly.sh`.
6. The unit file, and the tests that pin it.
7. A rehearsal on a copy of production's tree with a fake bucket: upload, second pass, read back,
   compare.
8. Docs: PIPELINE-PUBLICATION § Retention, RECOVERY, RECOVERY-RESTORE, ENVIRONMENT, COMMANDS,
   DEPLOYMENT, the module reference.

## Known limits

- The real bucket is first tried by the first run, which needs the owner's OK.
- A version published and damaged between two nights is never confirmed.
- The receipt can be a day old.
