"""``stg_bill_text_versions`` as dbt runs it (#748): the model hands its own last rows back."""

from __future__ import annotations

from datetime import UTC, datetime

import duckdb
import pytest
from dbt.cli.main import dbtRunner

import usa_wa_pipeline
from clearinghouse_core.textstore import TextStore
from usa_wa_adapter_legislature.bill_text.coverage import BILL_TEXT_SOURCE_SLUG

LISTED = {
    "Type": "House Bills",
    "ShortFriendlyName": "Original Bill",
    "BillId": "HB 1217",
    "PdfUrl": None,
    "HtmCreateDate": None,
    "HtmLastModifiedDate": None,
}


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_a_version_outlives_the_run_that_brought_it(tmp_path, monkeypatch) -> None:
    """CR 12: were the last rows not read back, the replaced text would be current again."""
    db = tmp_path / "test.duckdb"
    monkeypatch.setenv("USA_WA_PIPELINE_DB", str(db))
    monkeypatch.setenv("USA_WA_PIPELINE_HERMETIC", "1")
    monkeypatch.setenv("USA_WA_RAW_ROOT", str(tmp_path / "raw"))
    monkeypatch.setenv("USA_WA_TEXT_ROOT", str(tmp_path / "text"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    store = TextStore(tmp_path / "text", BILL_TEXT_SOURCE_SLUG)
    for day, body in ((1, b"one"), (2, b"two")):
        run = store.open_run(run_id=f"2027010{day}T084500")
        run.record(
            "bill-text:2027-28:Bills:1217",
            body,
            url="https://lawfilesext.leg.wa.gov/x.htm",
            status="ok",
            fetched_at=datetime(2027, 1, day, 8, 45, tzinfo=UTC),
            extra={"listed_document": LISTED},
        )
        run.close()

    def build() -> list[tuple]:
        project = str(usa_wa_pipeline.PROJECT_DIR)
        result = dbtRunner().invoke(
            ["build", "--select", "stg_bill_text_versions", "--project-dir", project]
            + ["--profiles-dir", project, "--target-path", str(tmp_path / "target")]
            + ["--log-path", str(tmp_path / "logs")]
        )
        assert result.success, result.exception
        with duckdb.connect(str(db)) as con:
            return con.execute("from stg_bill_text_versions order by captured_at").fetchall()

    whole = build()
    assert len(whole) == 2
    (store.runs_dir / "20270102T084500.json").unlink()
    assert build() == whole
