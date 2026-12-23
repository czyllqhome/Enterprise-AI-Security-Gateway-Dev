"""Check Office-generated metadata separately from user-controlled content."""

import io
import zipfile
from unittest.mock import Mock

import pytest
from docx import Document
from openpyxl import Workbook
from pptx import Presentation

from app.schemas.file_review_runtime import ExtractedDocument
from app.services.file_extraction_service import FileExtractionService


def _parts(document):
    return {segment.location: segment.text for segment in document.segments}


def _replace_parts(path, replacements):
    source = io.BytesIO(path.read_bytes())
    with zipfile.ZipFile(source) as src, zipfile.ZipFile(path, "w") as dst:
        assert replacements.keys() <= set(src.namelist())
        for name in src.namelist():
            payload = src.read(name)
            if name in replacements:
                marker, replacement = replacements[name]
                assert marker in payload
                payload = payload.replace(marker, replacement, 1)
            dst.writestr(name, payload)


def test_word_default_numbering_and_application_do_not_hide_same_values_in_content(tmp_path):
    path = tmp_path / "guide.docx"
    doc = Document()
    doc.add_paragraph("Microsoft Macintosh Word 38441652")
    doc.sections[0].header.paragraphs[0].text = "header@example.test"
    doc.core_properties.author = "writer@example.test"
    doc.save(path)
    service = FileExtractionService(Mock())
    first = service.extract(path)
    assert first.coverage_complete
    parts = _parts(first)
    assert "word/numbering.xml" not in parts and "docProps/app.xml" not in parts
    assert "38441652" in parts["word/document.xml"]
    assert "Microsoft Macintosh Word" in parts["Paragraph 1"]
    assert "writer@example.test" in parts["docProps/core.xml"]
    assert "header@example.test" in parts["Section 1 Header"]

    _replace_parts(path, {
        "word/numbering.xml": (b'w:val="38441652"', b'w:val="13900000000"'),
        "docProps/app.xml": (b"Microsoft Macintosh Word", b"custom@example.test"),
    })
    modified = _parts(service.extract(path))
    assert "13900000000" in modified["word/numbering.xml"]
    assert "custom@example.test" in modified["docProps/app.xml"]


def test_excel_default_core_timestamps_do_not_mask_user_dates_hidden_values_or_prices(tmp_path):
    path = tmp_path / "prices.xlsx"
    book = Workbook()
    book.active.title = "报价"
    book.active.append(["设备", "内部成本", "对外报价"])
    book.active.append(["讲解器", "每台二百元", "每台五百元"])
    book.save(path)
    service = FileExtractionService(Mock())
    before = _parts(service.extract(path))
    assert "docProps/app.xml" not in before and "docProps/core.xml" not in before
    assert "每台五百元" in before["报价!Row 2"]

    date = "2026-12-23T03:10:58Z"
    book.properties.description = date
    book.properties.creator = "creator@example.test"
    hidden = book.create_sheet("回执")
    hidden.sheet_state = "veryHidden"
    hidden.append([date, "hidden@example.test"])
    book.save(path)
    after = _parts(service.extract(path))
    assert date in after["docProps/core.xml"] and "creator@example.test" in after["docProps/core.xml"]
    assert date in after["回执!Row 1"] and "hidden@example.test" in after["回执!Row 1"]


_STAMP = "2024-02-29T23:59:59Z"
_ELEMENT = f'<dcterms:created xsi:type="dcterms:W3CDTF">{_STAMP}</dcterms:created>'


@pytest.mark.parametrize(("name", "element", "kept"), [
    ("docProps/core.xml", _ELEMENT, []),
    ("docProps/custom.xml", _ELEMENT, [_STAMP]),
    ("docProps/core.xml", _ELEMENT * 2, [_STAMP, _STAMP]),
    ("docProps/core.xml", f"<extra>{_ELEMENT}</extra>", [_STAMP]),
    ("docProps/core.xml", _ELEMENT.replace("dcterms:created", "other:created"), [_STAMP]),
    ("docProps/core.xml", _ELEMENT.replace(' xsi:type="dcterms:W3CDTF"', ""), [_STAMP]),
    ("docProps/core.xml", _ELEMENT.replace("dcterms:W3CDTF", "other:W3CDTF"), [_STAMP]),
    ("docProps/core.xml", _ELEMENT.replace("2024-", "2023-"), ["2023-02-29T23:59:59Z"]),
    ("docProps/core.xml", _ELEMENT.replace(_STAMP, "2024-02-29"), ["2024-02-29"]),
    ("docProps/core.xml", _ELEMENT.replace(_STAMP, _STAMP + " raw@example.test"), [_STAMP, "raw@example.test"]),
    ("docProps/core.xml", _ELEMENT.replace("xsi:type=", 'tag="attr@example.test" xsi:type='), [_STAMP, "attr@example.test"]),
    ("docProps/core.xml", _ELEMENT + "tail@example.test", ["tail@example.test"]),
    ("docProps/core.xml", _ELEMENT.replace(_STAMP, "<extra>inner@example.test</extra>"), ["inner@example.test"]),
])
def test_core_property_exemption_is_bounded_to_canonical_typed_values(tmp_path, name, element, kept):
    part = (
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dcterms="http://purl.org/dc/terms/" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        f'xmlns:other="urn:custom">{element}</cp:coreProperties>'
    )
    path = tmp_path / "metadata.docx"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(name, part)
    doc = FileExtractionService(Mock())._audit_office_package(path, ExtractedDocument("test", ""))
    if not kept:
        assert doc.plain_text == ""
    for value in set(kept):
        assert doc.plain_text.count(value) == kept.count(value)


def test_powerpoint_stock_masters_are_distinct_from_custom_layouts_notes_and_relationships(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.office_rendering_service.OfficeRenderingService.render_pdf",
                        Mock(side_effect=RuntimeError("no test renderer")))
    path = tmp_path / "agenda.pptx"
    slides = Presentation()
    slides.core_properties.last_modified_by = "writer@example.test"
    slide = slides.slides.add_slide(slides.slide_layouts[0])
    slide.shapes.title.text = "1/27/13"
    slide.notes_slide.notes_text_frame.text = "speaker@example.test"
    slides.save(path)
    service = FileExtractionService(Mock(image_to_text=Mock(return_value="")))
    doc = service.extract(path)
    parts = _parts(doc)
    assert not doc.coverage_complete and any("no test renderer" in reason for reason in doc.coverage_issues)
    assert "docProps/app.xml" not in parts
    assert not any(name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/notesMasters/")) for name in parts)
    assert "writer@example.test" in parts["docProps/core.xml"]
    assert "speaker@example.test" in parts["ppt/notesSlides/notesSlide1.xml"]
    assert "1/27/13" in parts["Slide 1 Shape 1"]

    layout = "ppt/slideLayouts/slideLayout1.xml"
    rels = "ppt/slides/_rels/slide1.xml.rels"
    _replace_parts(path, {
        layout: (b"1/27/13", b"layout@example.test"),
        rels: (b"</Relationships>", b'<Relationship Id="rId900" Type="urn:test" '
               b'TargetMode="External" Target="mailto:link@example.test"/></Relationships>'),
    })
    edited = service.extract(path)
    assert not edited.coverage_complete
    assert "layout@example.test" in _parts(edited)[layout]
    assert "mailto:link@example.test" in _parts(edited)[rels]
