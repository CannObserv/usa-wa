"""A tiny synthetic results-archive workbook (#638), built with the stdlib.

The real workbook is ~2.5 MB, over the 256 K cassette ceiling, so the tests and the
hand-built cassettes carry this instead: a valid ``.xlsx`` with one sheet, built
deterministically (fixed member timestamps) so the cassette bodies are reproducible.
"""

from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

_CONTENT_TYPES = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" '
    'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Default Extension="xml" ContentType="application/xml"/>'
    '<Override PartName="/xl/workbook.xml" ContentType="application/'
    'vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    "</Types>"
)
_WORKBOOK_RELS = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/worksheet" Target="worksheets/sheet1.xml"/>'
    "</Relationships>"
)
_SHEET = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
    '<sheetData><row r="1"><c r="A1" t="inlineStr"><is><t>ElectionID</t></is></c></row>'
    "</sheetData></worksheet>"
)


def _workbook_xml(sheets: tuple[str, ...]) -> str:
    entries = "".join(
        f'<sheet name="{name}" sheetId="{i}" r:id="rId{i}"/>' for i, name in enumerate(sheets, 1)
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{entries}</sheets></workbook>"
    )


def archive_workbook(
    *, sheets: tuple[str, ...] = ("Elections Database",), edition: str = ""
) -> bytes:
    """A minimal valid workbook; ``edition`` varies the bytes to stand in for a re-upload."""
    members = {
        "[Content_Types].xml": _CONTENT_TYPES,
        "_rels/.rels": "",
        "xl/workbook.xml": _workbook_xml(sheets),
        "xl/_rels/workbook.xml.rels": _WORKBOOK_RELS,
        "xl/worksheets/sheet1.xml": _SHEET + (f"<!-- {edition} -->" if edition else ""),
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in members.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 4, 15, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, text)
    return buffer.getvalue()


#: The archive sheet's 16 columns, in the order #585 measured.
ARCHIVE_HEADER = (
    "ElectionID",
    "ElectionDate",
    "Description",
    "ElectionTypeID",
    "OfficeID",
    "OfficeType",
    "OfficeName",
    "OfficePosition",
    "OfficeKey",
    "MeasureText",
    "FirstName",
    "LastName",
    "BallotName",
    "BallotOrder",
    "PartyName",
    "Votes",
)


def archive_row(
    year: int,
    ld: int,
    position: int | None,
    ballot_name: str,
    votes: int | None,
    *,
    kind: str = "General",
    party: str | None = "Democratic",
    office_type: str = "Legislative",
    office: str | None = None,
    election_id: int | None = None,
    election_date: int = 33178,
    last_name: object = None,
) -> dict[str, object]:
    """One sheet row as the archive files it: a House race when ``position`` is given, else
    the district's Senate race. ``election_date`` is a date serial, as the real cells are."""
    chamber = "Representative" if position is not None else "Senator"
    return {
        "ElectionID": election_id if election_id is not None else year * 10 + (kind == "General"),
        "ElectionDate": election_date,
        "Description": f"{year} {kind}",
        "ElectionTypeID": kind,
        "OfficeType": office_type,
        "OfficeName": office or f"State {chamber} District #{ld}",
        "OfficePosition": f"Position #{position}" if position is not None else None,
        "LastName": last_name if last_name is not None else ballot_name.split()[-1],
        "BallotName": ballot_name,
        "PartyName": party,
        "Votes": votes,
    }


def archive_table_workbook(
    rows: list[dict[str, object]], *, header: tuple[str, ...] = ARCHIVE_HEADER
) -> bytes:
    """A one-sheet archive workbook of ``rows``: inline strings, ``<v>`` numbers, booleans as
    ``t="b"`` (the cell type ``LastName`` takes for the surname ``True``)."""
    cells = [_cells(1, list(header))]
    for r, row in enumerate(rows, start=2):
        cells.append(_cells(r, [row.get(name) for name in header]))
    sheet = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"<sheetData>{''.join(cells)}</sheetData></worksheet>"
    )
    members = {
        "[Content_Types].xml": _CONTENT_TYPES,
        "_rels/.rels": "",
        "xl/workbook.xml": _workbook_xml(("Elections Database",)),
        "xl/_rels/workbook.xml.rels": _WORKBOOK_RELS,
        "xl/worksheets/sheet1.xml": sheet,
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in members.items():
            info = zipfile.ZipInfo(name, date_time=(2026, 4, 15, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, text)
    return buffer.getvalue()


def _cells(r: int, values: list[object]) -> str:
    out = []
    for c, value in enumerate(values):
        ref = f"{chr(65 + c)}{r}"
        if value is None:
            continue
        if isinstance(value, bool):
            out.append(f'<c r="{ref}" t="b"><v>{int(value)}</v></c>')
        elif isinstance(value, int):
            out.append(f'<c r="{ref}"><v>{value}</v></c>')
        else:
            out.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(value))}</t></is></c>')
    return f'<row r="{r}">{"".join(out)}</row>'
