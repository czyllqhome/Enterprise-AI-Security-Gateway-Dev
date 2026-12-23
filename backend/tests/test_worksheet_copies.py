"""Only remove structurally verified copies of rows in the XLSX package scan."""

from io import BytesIO
from unittest.mock import Mock
from xml.etree import ElementTree
from zipfile import ZipFile

import pytest
from openpyxl import Workbook

from app.services.file_extraction_service import (
    FileExtractionService, _remove_repeated_plain_rows, _verified_worksheets,
)


SHEET = "xl/worksheets/sheet1.xml"
RELS = "xl/_rels/workbook.xml.rels"


def _long_book():
    book = Workbook()
    sheet = book.active
    sheet.title = "巡查记录"
    for index in range(1, 162):
        sheet.append([index, "repeated@example.test", "检查展台及照明"])
    sheet.append([162, "last@example.test", "闭馆"])
    return book


def _rewrite(path, name, before, after):
    source = BytesIO(path.read_bytes())
    with ZipFile(source) as src, ZipFile(path, "w") as dst:
        assert name in src.namelist()
        for part in src.namelist():
            payload = src.read(part)
            if name == part:
                assert before in payload
                payload = payload.replace(before, after, 1)
            dst.writestr(part, payload)


def test_long_sheet_preserves_every_row_and_scans_distinct_xml_evidence(tmp_path):
    path = tmp_path / "record.xlsx"
    _long_book().save(path)
    doc = FileExtractionService(Mock()).extract(path)
    rows = [item for item in doc.segments if item.source_kind == "table"]
    assert doc.coverage_complete and len(rows) == 162
    assert [item.location for item in rows] == [f"巡查记录!Row {i}" for i in range(1, 163)]
    assert sum("repeated@example.test" in item.text for item in rows) == 161
    assert rows[-1].text == "162 | last@example.test | 闭馆"
    xml = next(item for item in doc.segments if item.location == SHEET)
    assert xml.source_kind == "worksheet_extra"
    assert "inlineStr" not in xml.text and "@example.test" not in xml.text
    assert len(xml.text) < 200


def test_hidden_data_formula_cache_links_and_custom_metadata_are_preserved(tmp_path):
    path = tmp_path / "record.xlsx"
    book = _long_book()
    sheet = book.active
    sheet.row_dimensions[12].hidden = True
    sheet["A15"] = "=SUM(A1:A4)"
    sheet["A17"].hyperlink = "mailto:link@example.test"
    sheet["C20"] = "a | b"
    hidden = book.create_sheet("隐藏")
    hidden.sheet_state = "veryHidden"
    for index in range(20):
        hidden.append([index, "hidden@example.test"])
    book.save(path)
    _rewrite(path, SHEET, b"<f>SUM(A1:A4)</f><v></v>", b"<f>SUM(A1:A4)</f><v>13900000000</v>")
    _rewrite(path, SHEET, b'<c r="B30"', b'<c data="attr@example.test" r="B30"')
    # Content not returned by openpyxl, including a second occurrence of an
    # otherwise identical email in a custom element outside the data rows.
    _rewrite(path, SHEET, b"</worksheet>", b'<extra>last@example.test</extra></worksheet>')
    doc = FileExtractionService(Mock()).extract(path)
    parts = {item.location: item.text for item in doc.segments}
    assert "last@example.test" in parts["巡查记录!Row 162"] and "last@example.test" in parts[SHEET]
    assert "repeated@example.test" in parts["巡查记录!Row 12"]
    assert parts[SHEET].count("repeated@example.test") == 4  # hidden, formula, delimiter, custom attribute
    for value in ("SUM(A1:A4)", "13900000000", "attr@example.test", "a | b"):
        assert value in parts[SHEET]
    assert "mailto:link@example.test" in parts["xl/worksheets/_rels/sheet1.xml.rels"]
    assert "hidden@example.test" in parts["隐藏!Row 20"]
    assert parts["xl/worksheets/sheet2.xml"].count("hidden@example.test") == 20


@pytest.mark.parametrize(("before", "after"), [
    (b'Id="rId1"', b'Id="rId2"'),
    (b'Id="rId1"', b'TargetMode="External" Id="rId1"'),
    (b'Target="/xl/worksheets/sheet1.xml"', b'Target="/xl/worksheets/sheet2.xml"'),
    (b'/relationships/worksheet"', b'/relationships/other"'),
])
def test_ambiguous_or_external_sheet_relationships_cannot_prove_row_coverage(tmp_path, before, after):
    path = tmp_path / "record.xlsx"
    _long_book().save(path)
    _rewrite(path, RELS, before, after)
    with ZipFile(path) as archive:
        assert not _verified_worksheets(archive, {SHEET: ("巡查记录", {1: "sample"})})


@pytest.mark.parametrize(("before", "after"), [
    (b'<row r="162">', b'<row r="161">'),
    (b"<sheetData>", b'<cols><col min="2" max="2" hidden="1"/></cols><sheetData>'),
    (b"<v>1</v>", b'<f t="array" ref="A1:A2">1</f><v>1</v>'),
])
def test_ambiguous_rows_hidden_columns_and_shared_formulas_retain_full_xml(tmp_path, before, after):
    path = tmp_path / "record.xlsx"
    _long_book().save(path)
    _rewrite(path, SHEET, before, after)
    with ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read(SHEET))
    assert not _remove_repeated_plain_rows(root, {1: "1 | repeated@example.test | 检查展台及照明"})
    assert "repeated@example.test" in "".join(root.itertext())


@pytest.mark.parametrize(("before", "after"), [
    (b'r="B1"', b'r="B4"'),
    (b'r="B1"', b'r="A1"'),
    (b'repeated@example.test', b'other@example.test'),
    (b'<v>1</v>', b'<v>001</v>'),
    (b'<v>1</v>', b'<v>1</v>tail@example.test'),
    (b'<v>1</v>', b'<v>1</v><v>extra@example.test</v>'),
    (b'<v>1</v>', b'<v note="tag@example.test">1</v>'),
    (b't="n"', b't="s"'),
])
def test_exact_cell_coordinates_values_and_structure_are_required(tmp_path, before, after):
    path = tmp_path / "record.xlsx"
    _long_book().save(path)
    _rewrite(path, SHEET, before, after)
    with ZipFile(path) as archive:
        root = ElementTree.fromstring(archive.read(SHEET))
    initial = ElementTree.tostring(root)
    assert not _remove_repeated_plain_rows(root, {1: "1 | repeated@example.test | 检查展台及照明"})
    assert ElementTree.tostring(root) == initial
