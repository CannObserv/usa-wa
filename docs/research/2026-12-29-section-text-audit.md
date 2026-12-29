# The WAC's and the RCW's section files on the Code Reviser's server (#762)

What it takes to keep the text of every section of the Washington Administrative Code: what a
chapter's directory holds, what a listed date means, and what happens to a section that is
repealed. Made before the harvest was built
([ARCHITECTURE.md § Audit before you build](../ARCHITECTURE.md#audit-before-you-build)). It extends
[#754's audit](2026-12-21-ocr-files-audit.md) and [#748's](2026-12-22-preserved-text-audit.md) of
the same server.

**Audited 2026-12-29, 00:23Z: 8 GETs to `lawfilesext.leg.wa.gov`**, each answered, at least a
second apart, under the generic User-Agent. Each is recorded with vcrpy, one request per file, under
[`cassettes/762/`](cassettes/762/) ([`LEDGER.tsv`](cassettes/762/LEDGER.tsv)): the listings of
chapters 1-06, 296-17, 308-14 and 314-55, and four requests for section files. The rest was read
offline, from the listings and digests the raw store already held.

## Verdict

- **Keep a copy after every publication.** The server deletes a repealed section's file and
  rewrites a changed one in place. A text not taken before the next publication is lost.
- **The first full copy is about 54,600 requests**: 2,863 chapter listings and 51,733 section files.
  A later publication costs one listing a chapter, plus the files it changed.
- **It is small**: about 10 KB a section in the chapters sampled, so some 500 MB as served and about
  a quarter of that compressed.
- **A listed date must be read at the UTC offset of the day it was asked for** (finding 3).

## Findings

1. **A chapter's directory holds its digest and one file per section in force.** The four
   listings name 170 section files (16, 59, 10 and 85), and every name read. None is
   for a section its digest calls repealed: 608 such rows, no file.
   *Added after the first live run:* some WAC chapters outside the sample (4-30, 16-19) also list
   heading files, named `-009999 SUBCAPTION`. They are article markers, not sections. The first
   night kept those it met as sections; the copies stay in the text store and are asked for no
   more.
2. **A few sections in force have no file.** Chapter 296-17's digest lists 62 current sections and
   its directory holds 59: 296-17-880, -890 and -895 are missing. The harvest counts these
   (`no_file`) and doesn't call them a fault.
3. **Listed times are printed at the offset in force when the listing is asked for**, whatever the
   file's own season. Over 5,648 chapters of both codes, all listed in winter, with the winter
   offset no directory is older than the `Last-Modified` of the digest in it. Read as Pacific civil
   time, 3,400 are. A harvest that compared dates as printed would see every file change on
   2027-03-14, and ask for all 52,000 again.
4. **A section's listed date is its `Last-Modified`**, to the minute, once read that way (308-14-200,
   314-55-083).
5. **A directory's date moves when a file in it is rewritten.** Finding 3's 5,648 pairs are the
   evidence. It has not been watched through a publication, so the harvest lists every chapter once
   a publication until it has been.
6. **`If-Modified-Since` works and the `ETag` can't be relied on.** 308-14-200 answered 304 to its
   own date, with a different `ETag` from the 200's a second before (#748's finding 8, again).
7. **The page carries more than the rule**: the statutory authority, and each WSR filing with its
   effective date. Later work (#754 P3, P4) can read them from the copies held.

## When each code changes

From the directory dates held on 2026-12-28, which show only the last change to each chapter:

- **WAC**: the second and fourth Wednesdays of each month. Next: 2027-01-13 and 01-27, 02-10 and
  02-24, 03-10 and 03-24, 04-14 and 04-28.
- **RCW**: one large update after each session (1,815 chapters last changed 2024-07-12, 296 on
  2025-08-20 and 21, 614 on 2026-10-22), and small ones between (2024-12-12: 6; 2025-11-06: 1;
  2026-01-13: 1; 2026-07-11: 2; 2026-12-14: 16).

## The RCW's section files

**A second round, 2026-12-29, 01:44Z: 10 more GETs**, recorded the same way (`rcw_*`): the listings
of chapters 43.24, 46.20, 51.36 and 62A.9A, four section files, one article marker, and one
conditional request. The rest is from the held digests of all 2,785 chapters.

1. **One file per cite, however many versions are in force.** 19 cites have several rows in their
   chapter's digest, 27 rows beyond the first. The three sampled (43.24.150, 46.20.2892, 51.36.010)
   each have one file holding every version in turn: two, three and four.
2. **The versions' effective dates are printed in the page, where it has them, and not in the index.** 51.36.010 reads
   "Effective until June 30, 2027", "Effective June 30, 2027, until January 1, 2028", "Effective
   June 30, 2027" and "Effective January 1, 2028". Its digest's captions say only which 2026 act
   amended each. So changes that take effect between publications can be followed from the text.
3. **The WAC's harvest can read these listings as it is.** All 320 section files in the four
   listings read, and none of the digests' sections lacks a file. The 24 article markers are left
   out; the one read holds an article's heading, which its chapter's digest also prints.
4. **The same rules hold**: a page closes its `html`, carries a `Last-Modified` equal to its listed
   date, and answers 304 to it.
5. **The first full copy would be about 54,800 requests**: 2,785 listings and 52,037 files. The files
   sampled average 5 KB; one with several versions can be far larger (51.36.010 is 103 KB).

## Not known

- Whether a directory's date moves on every change (finding 5). The harvest reports each chapter
  where it didn't (`changed_unmoved`).
- How many RCW sections print an effective date. Only the text says, so a full copy would tell.
- Whether a version's page is rewritten on the day it takes effect, or at the next publication.
