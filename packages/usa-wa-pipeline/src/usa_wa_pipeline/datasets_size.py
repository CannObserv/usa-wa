"""How large the published tree is, and whether it has outgrown its limit (#670 D7).

    python -m usa_wa_pipeline.datasets_size [--root PATH]

The publisher keeps every version it mints, and for a year nothing watched what that costs:
the docs named a size at which to act and no job read it. This stage of the nightly, after
publish, reports it every night and exits ``4`` past :data:`LIMIT_BYTES`. The night is then
reported degraded, over a publish that stands.

**Real bytes.** An unchanged partition is a hard link to the version before's (#28), so each
file is counted once however many versions hold it. ``largest`` counts each dataset the same way.

Exit ``0`` within the limit · ``4`` past it · ``1`` there is no tree to measure.
"""

from __future__ import annotations

import argparse
import os
import stat
from collections import Counter
from pathlib import Path
from typing import Any

from clearinghouse_core.job import JobContext, JobResult, run_job
from clearinghouse_core.logging import get_logger

logger = get_logger(__name__)

#: Stable ledger identity (#178).
JOB_SLUG = "datasets-size"
#: The owner's (2026-12-24): well past what the tree should reach before the pruner runs, so it
#: speaks only if the pruner slips. The pruner lowers it.
LIMIT_BYTES = 2 * 1024**3
_LARGEST = 5


def measure(root: Path, *, limit: int = LIMIT_BYTES) -> JobResult:
    """The tree's size in real bytes, ``degraded`` when that is more than ``limit``;
    ``failed`` when there is none."""
    if not root.is_dir():
        return JobResult.failed({"error": f"no published tree at {root}"})
    seen: set[tuple[int, int]] = set()
    by_dataset: Counter[str] = Counter()
    for directory, _, files in os.walk(root):
        within = Path(directory).relative_to(root).parts
        for name in files:
            try:
                info = os.lstat(os.path.join(directory, name))
            except FileNotFoundError:  # a publish's own working file, finished since
                continue
            inode = (info.st_dev, info.st_ino)
            if inode in seen or not stat.S_ISREG(info.st_mode):
                continue
            seen.add(inode)
            by_dataset[within[0] if within else ""] += info.st_size
    datasets = [d for d in root.iterdir() if d.is_dir() and not d.name.startswith(".")]
    total = by_dataset.total()
    named = Counter({name: size for name, size in by_dataset.items() if name[:1] not in ("", ".")})
    counters: dict[str, Any] = {
        "bytes": total,
        "limit_bytes": limit,
        "datasets": len(datasets),
        "versions": sum(1 for d in datasets for version in d.iterdir() if version.is_dir()),
        "largest": dict(named.most_common(_LARGEST)),
    }
    if total <= limit:
        return JobResult.ok(counters)
    over = f"{root} is past its limit: docs/PIPELINE-PUBLICATION.md, Retention"
    logger.warning("datasets_size_over_limit", extra={"bytes": total, "limit_bytes": limit})
    return JobResult.degraded({**counters, "over_limit": over})


def _add_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--root",
        default=None,
        help="Published tree (default USA_WA_DATASETS_ROOT, else data/datasets).",
    )


async def _size_job(ctx: JobContext) -> JobResult:
    root = Path(ctx.args.root or os.environ.get("USA_WA_DATASETS_ROOT", "data/datasets"))
    return measure(root)


def main(argv: list[str] | None = None) -> int:
    """Measure the published tree. Exit ``4`` = past its limit; what published stands."""
    return run_job(
        JOB_SLUG,
        _size_job,
        argv=argv,
        prog="python -m usa_wa_pipeline.datasets_size",
        description="Write-free: the published tree's real size, against its limit (#670).",
        extra_args=_add_args,
        needs_db=False,
        ledger=True,
        dry_run=False,
    )


if __name__ == "__main__":
    raise SystemExit(main())
