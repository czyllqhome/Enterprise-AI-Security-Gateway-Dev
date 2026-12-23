"""Real Office containers through the local Presidio and regex review gate."""
import io
import zipfile
from unittest.mock import Mock, patch

import pytest
from docx import Document
from openpyxl import Workbook
from openpyxl.styles import Font
from PIL import Image
from pptx import Presentation

from app.schemas.file_review import FileReviewResult
from app.schemas.file_review_runtime import ExtractedSegmentPayload
from app.schemas.pii import PiiConfig
from app.services.file_extraction_service import FileExtractionService
from app.services.guardrails.llm_guard_service import GuardrailService
from app.services.original_file_review import review_original_document


@pytest.fixture(scope="module")
def guard():
    pytest.importorskip("en_core_web_sm")
    pytest.importorskip("zh_core_web_sm")
    with (patch.object(GuardrailService, "_build_bancode_scanner", return_value=None),
          patch.object(GuardrailService, "_build_qwen3guard_scanner", return_value=None),
          patch.object(GuardrailService, "_build_business_sensitive_scanner", return_value=None)):
        service = GuardrailService()
    try:
        service.warmup_pii(PiiConfig())
        yield service
    finally:
        service.close()


def review(path, guard, expected_status):
    ocr = Mock()
    document = FileExtractionService(ocr).extract(path)
    ocr.image_to_text.assert_not_called()
    assert document.coverage_complete, document.coverage_issues
    document.segments.append(ExtractedSegmentPayload("Original filename", path.name))
    business = Mock(return_value=FileReviewResult(review_decision="allow"))
    result = review_original_document(document, None, guard, ["pii", "custom_regex"], None,
                                      pii_config=PiiConfig(), business_review=business)
    pii = result.pii_result
    assert pii.status == expected_status, (pii.findings, pii.failed_locations)
    assert not pii.failed_locations
    if expected_status == "passed":
        business.assert_called_once_with()
        assert not pii.findings
    else:
        business.assert_not_called()
        assert result.review_decision == "block"
    return {(finding.location, finding.type) for finding in pii.findings}


def test_docx_template_is_clean_and_header_contact_stays_blocked(tmp_path, guard):
    path = tmp_path / "公开培训通知.docx"
    doc = Document()
    doc.add_heading("公开培训通知", 0)
    doc.add_paragraph("各部门请于周五下午参加产品说明会。参会人员请提前阅读公开资料。")
    doc.save(path)
    review(path, guard, "passed")

    doc.sections[0].header.paragraphs[0].text = "联系邮箱：faye@example.test"
    doc.save(path)
    assert ("Section 1 Header", "EMAIL_ADDRESS") in review(path, guard, "blocked")


def test_word_grid_style_is_not_a_place_but_cells_still_scan(tmp_path, guard):
    path = tmp_path / "参观须知.docx"
    doc = Document()
    doc.add_heading("参观须知", 0)
    doc.add_paragraph("本次展览的名称是《星舟蓝图》。")
    table = doc.add_table(rows=2, cols=2, style="Table Grid")
    table.cell(0, 0).text, table.cell(0, 1).text = "区域", "回执邮箱"
    table.cell(1, 0).text, table.cell(1, 1).text = "东区", "booth@example.test"
    doc.save(path)
    extracted = FileExtractionService().extract(path)
    body = next(item.text for item in extracted.segments if item.location == "word/document.xml")
    assert "TableGrid" not in body and "东区" in body and "星舟蓝图" in body
    hits = review(path, guard, "blocked")
    assert ("Table 1 Row 2", "EMAIL_ADDRESS") in hits
    assert all(kind == "EMAIL_ADDRESS" for _, kind in hits)

    table.cell(1, 0).text = "TableGrid"
    doc.save(path)
    body = next(item.text for item in FileExtractionService().extract(path).segments
                if item.location == "word/document.xml")
    assert body.splitlines().count("TableGrid") == 1


def test_excel_cell_coordinates_are_not_treated_as_people_or_places(tmp_path):
    path = tmp_path / "巡查记录.xlsx"
    book = Workbook()
    sheet = book.active
    sheet["B20"] = "C49"
    sheet["B25"] = "A54"
    sheet["C64"] = "lastrow@example.test"
    sheet.row_dimensions[64].hidden = True
    book.save(path)
    doc = FileExtractionService().extract(path)
    xml = next(item.text.splitlines() for item in doc.segments if item.location == "xl/worksheets/sheet1.xml")
    assert not {"B20", "B25", "C64"}.intersection(xml)
    assert {"C49", "A54", "lastrow@example.test"}.issubset(xml)


def test_slide_formatting_is_not_a_credential_but_notes_and_author_are_reviewed(tmp_path, guard, monkeypatch):
    def unavailable(*args):
        raise RuntimeError("renderer unavailable")

    monkeypatch.setattr("app.services.office_rendering_service.OfficeRenderingService.render_pdf", unavailable)
    path = tmp_path / "说明会.pptx"
    slides = Presentation()
    slides.core_properties.last_modified_by = "author@example.test"
    slide = slides.slides.add_slide(slides.slide_layouts[0])
    slide.shapes.title.text = "志愿者说明会"
    slide.notes_slide.notes_text_frame.text = "回执邮箱：speaker@example.test"
    slides.save(path)
    document = FileExtractionService(Mock(image_to_text=Mock(return_value=""))).extract(path)
    assert not document.coverage_complete
    assert "author@example.test" in document.plain_text and "speaker@example.test" in document.plain_text
    result = review_original_document(document, None, guard, ["pii", "custom_regex"], None, pii_config=PiiConfig())
    assert result.review_decision == "block"
    assert {(item.location, item.type) for item in result.pii_result.findings} == {
        ("docProps/core.xml", "EMAIL_ADDRESS"), ("ppt/notesSlides/notesSlide1.xml", "EMAIL_ADDRESS"),
    }


def test_workbook_formatting_is_clean_and_hidden_sheet_stays_blocked(tmp_path, guard):
    path = tmp_path / "会议安排.xlsx"
    book = Workbook()
    book.active.title = "公开日程"
    book.active.append(["场次", "模块", "时长（分钟）"])
    book.active.append(["上午", "产品介绍", 45])
    book.active.append(["下午", "公开演示", 30])
    book.active["A1"].font = Font(name="Carlito", color="FF11374D")
    book.active["B1"].font = Font(name="Helvetica Neue")
    book.save(path)
    review(path, guard, "passed")

    hidden = book.create_sheet("备注")
    hidden["A1"] = "报名邮箱：lee@example.test"
    hidden.sheet_state = "hidden"
    book.save(path)
    assert ("备注!Row 1", "EMAIL_ADDRESS") in review(path, guard, "blocked")


def test_metadata_filter_preserves_user_values_and_external_links(tmp_path):
    path = tmp_path / "schedule.xlsx"
    book = Workbook()
    book.properties.creator = "author@example.org"
    sheet = book.active
    sheet["A1"] = "FF11374D"
    sheet["A1"].font = Font(name="style@example.org")
    sheet["A1"].hyperlink = "mailto:contact@example.org"
    sheet["B1"] = "Raa6c34ab69fe40d5"
    sheet["C1"] = "Carlito"
    book.save(path)
    extracted = FileExtractionService().extract(path)
    assert extracted.coverage_complete
    for value in ("author@example.org", "style@example.org", "mailto:contact@example.org",
                  "FF11374D", "Raa6c34ab69fe40d5", "Carlito"):
        assert value in extracted.plain_text


def test_shared_string_text_survives_removing_the_package_mime_and_relation_id(tmp_path):
    from openpyxl.xml.constants import SHARED_STRINGS, SHEET_MAIN_NS

    path = tmp_path / "schedule.xlsx"
    source = io.BytesIO()
    book = Workbook()
    book.active["A1"] = "培训安排"
    book.save(source)
    shared_strings = (
        f'<sst xmlns="{SHEET_MAIN_NS}"><si><t>archive@example.org</t></si></sst>'
    )
    declaration = f'<Override PartName="/xl/sharedStrings.xml" ContentType="{SHARED_STRINGS}"/>'
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(path, "w") as output:
        for name in src.namelist():
            payload = src.read(name)
            if name == "[Content_Types].xml":
                payload = payload.replace(b"</Types>", declaration.encode() + b"</Types>")
            if name in {"xl/workbook.xml", "xl/_rels/workbook.xml.rels"}:
                payload = payload.replace(b"rId1", b"R47e7e9a51c7b4972")
            output.writestr(name, payload)
        output.writestr("xl/sharedStrings.xml", shared_strings)
    extracted = FileExtractionService().extract(path)
    assert extracted.coverage_complete
    assert "archive@example.org" in extracted.plain_text
    assert SHARED_STRINGS not in extracted.plain_text
    assert "R47e7e9a51c7b4972" not in extracted.plain_text


def test_nonblank_docx_thumbnail_still_requires_ocr(tmp_path):
    path = tmp_path / "notice.docx"
    source, preview = io.BytesIO(), io.BytesIO()
    doc = Document()
    doc.add_paragraph("培训安排")
    doc.save(source)
    Image.new("RGB", (32, 32), "gray").save(preview, format="JPEG")
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(path, "w") as output:
        for name in src.namelist():
            output.writestr(name, preview.getvalue() if name == "docProps/thumbnail.jpeg" else src.read(name))
    ocr = Mock()
    ocr.image_to_text.return_value = ""
    extracted = FileExtractionService(ocr).extract(path)
    ocr.image_to_text.assert_called_once()
    assert not extracted.coverage_complete
    assert any("thumbnail.jpeg" in issue for issue in extracted.coverage_issues)
