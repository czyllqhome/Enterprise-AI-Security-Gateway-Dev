from __future__ import annotations

import logging
import io
import json
import re
import tempfile
import zipfile
from datetime import datetime
from functools import lru_cache
from xml.etree import ElementTree
from pathlib import Path

from ..schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload, VisualReviewUnit
from .file_ocr_service import FileOCRService, submit_ocr

logger = logging.getLogger(__name__)

_RELATIONSHIP_NS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_RELATIONSHIP_TAG = _RELATIONSHIP_NS + "Relationship"
_RELATIONSHIP_ID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_DRAWING_NS = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_CORE_PROPERTIES = "{http://schemas.openxmlformats.org/package/2006/metadata/core-properties}coreProperties"
_CORE_TIME_FIELDS = ("{http://purl.org/dc/terms/}created", "{http://purl.org/dc/terms/}modified")
_CORE_TIME_TYPE = {"{http://www.w3.org/2001/XMLSchema-instance}type": "dcterms:W3CDTF"}
_WORKSHEET_PART = re.compile(r"xl/worksheets/sheet[0-9]{1,5}\.xml")
_WORKSHEET_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet"
# Actual part read by openpyxl -> (visible worksheet name, rendered rows by number).
_WorksheetIndex = dict[str, tuple[str, dict[int, str]]]
_CELL_REFERENCE = re.compile(r"(?:[A-Z]{1,2}|[A-W][A-Z]{2}|X[A-E][A-Z]|XF[A-D])([1-9][0-9]{0,6})")
_OFFICE_PART_PATH = re.compile(
    r"/?(?:xl/(?:workbook|styles|sharedStrings|theme/theme[0-9]{1,5}|worksheets/sheet[0-9]{1,5}|tables/table[0-9]{1,5})"
    r"|word/(?:document|header[0-9]{1,5}|footer[0-9]{1,5}))\.xml"
)


def _is_office_format_value(name: str, node: ElementTree.Element, key: str, value: str,
                            fixed_attributes: set[tuple[str, str, str]]) -> bool:
    """Recognize only typed package bookkeeping, not free-form identifiers or links."""
    relationship = name.endswith(".rels") and node.tag == _RELATIONSHIP_TAG
    if relationship and key == "Target" and node.get("TargetMode", "Internal") != "Internal":
        return False
    if (node.tag, key, value) in fixed_attributes:
        return True
    if (relationship and key == "Id") or (name.startswith(("word/", "xl/")) and key == _RELATIONSHIP_ID):
        return bool(re.fullmatch(r"rId[0-9]{1,8}|R[0-9a-fA-F]{16}", value))
    if ((relationship and key == "Target")
            or (name == "[Content_Types].xml" and key == "PartName")):
        return bool(_OFFICE_PART_PATH.fullmatch(value))
    if key == "r" and node.tag == _SHEET_NS + "c" and _WORKSHEET_PART.fullmatch(name):
        # The cell coordinate, e.g. B20, is not the cell value. Restrict this
        # to Excel's A1:XFD1048576 range so malformed attributes stay visible.
        match = _CELL_REFERENCE.fullmatch(value)
        return bool(match and int(match.group(1)) <= 1_048_576)
    if name == "xl/styles.xml" and key == "rgb" and node.tag in {
        _SHEET_NS + tag for tag in ("color", "fgColor", "bgColor", "rgbColor")
    }:
        return bool(re.fullmatch(r"[0-9a-fA-F]{8}", value))
    if name == "xl/theme/theme1.xml":
        if node.tag == _DRAWING_NS + "srgbClr" and key == "val":
            return bool(re.fullmatch(r"[0-9a-fA-F]{6}", value))
        if key == "name" and node.tag in {_DRAWING_NS + tag for tag in ("theme", "clrScheme", "fmtScheme")}:
            return value in {"Office", "ChatGPT", "LibreOffice"}
    return False


@lru_cache(maxsize=3)
def _office_template_defaults(extension: str) -> tuple[dict[str, set[tuple[str, str, str]]], dict[str, bytes]]:
    """Index formatting defaults from the installed writers, never from an upload.

    Flattening font names, PANOSE codes and MIME types into prose creates bogus
    people, card numbers and tokens. Match the exact part, qualified element,
    attribute and value so custom attributes and hidden text remain reviewable.
    For parts containing generated text, require an exact byte-for-byte match
    with the same named part of the local blank document.
    """
    template = io.BytesIO()
    stock_parts = {"docProps/app.xml"}
    if extension == ".docx":
        from docx import Document
        document = Document()
        document.add_table(rows=1, cols=2, style="Table Grid")
        document.save(template)
        # Numbering includes numeric template IDs, but a custom list can also
        # carry arbitrary user-defined labels. Only omit the unmodified part.
        stock_parts.add("word/numbering.xml")
        parts = {"word/document.xml", "word/styles.xml", "word/stylesWithEffects.xml", "word/fontTable.xml",
                 "word/settings.xml", "word/theme/theme1.xml", "word/_rels/document.xml.rels"}
    elif extension == ".pptx":
        from pptx import Presentation
        slides = Presentation()
        slide = slides.slides.add_slide(slides.slide_layouts[0])
        slide.notes_slide.notes_text_frame.text = ""
        slides.save(template)
        # Layouts and masters contain date and slide-number placeholders.
        # Do not generalize their text to actual slides or speaker notes.
        parts = {"ppt/presentation.xml", "ppt/notesSlides/notesSlide1.xml"}
        stock_parts.update({"ppt/presProps.xml", "ppt/viewProps.xml", "ppt/tableStyles.xml"})
    else:
        from openpyxl import Workbook
        Workbook().save(template)
        parts = {"xl/styles.xml", "xl/theme/theme1.xml", "xl/_rels/workbook.xml.rels"}

    parts.update({"[Content_Types].xml", "_rels/.rels"})
    defaults = {}
    with zipfile.ZipFile(template) as archive:
        if extension == ".pptx":
            for name in archive.namelist():
                if name.endswith(".xml") and name.startswith(("ppt/slideMasters/", "ppt/slideLayouts/", "ppt/notesMasters/")):
                    parts.add(name)
                    stock_parts.add(name)
                elif name.startswith("ppt/theme/") and name.endswith(".xml"):
                    parts.add(name)
                elif name.startswith("ppt/") and name.endswith(".rels"):
                    stock_parts.add(name)
        stock = {name: archive.read(name) for name in stock_parts.intersection(archive.namelist())}
        for name in parts.intersection(archive.namelist()):
            root = ElementTree.fromstring(stock.get(name) or archive.read(name))
            defaults[name] = {(node.tag, key, value) for node in root.iter() for key, value in node.attrib.items()}
    if extension == ".xlsx":
        # Other writers also use shared strings and compatible spreadsheet fonts.
        from openpyxl.xml.constants import CONTYPES_NS, SHARED_STRINGS
        defaults["[Content_Types].xml"].add((f"{{{CONTYPES_NS}}}Override", "ContentType", SHARED_STRINGS))
        defaults["xl/styles.xml"].update(
            (_SHEET_NS + "name", "val", font) for font in ("Carlito", "Helvetica Neue")
        )
    return defaults, stock


def _generated_core_properties(root: ElementTree.Element, extension: str) -> set[ElementTree.Element]:
    """Only recognize single, direct, typed properties in the OOXML core part."""
    generated = set()
    if root.tag != _CORE_PROPERTIES:
        return generated
    if extension == ".xlsx":
        authors = root.findall("{http://purl.org/dc/elements/1.1/}creator")
        if len(authors) == 1 and not authors[0].attrib and len(authors[0]) == 0 and authors[0].text == "openpyxl":
            generated.add(authors[0])
    for field in _CORE_TIME_FIELDS:
        matches = root.findall(field)
        if len(matches) != 1:
            continue
        node = matches[0]
        if len(node) or node.attrib != _CORE_TIME_TYPE or not re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", node.text or ""
        ):
            continue
        try:
            datetime.fromisoformat(node.text)
        except ValueError:
            continue
        generated.add(node)
    return generated


def _verified_worksheets(archive: zipfile.ZipFile, candidates: _WorksheetIndex) -> _WorksheetIndex:
    """Require an unambiguous internal workbook link to the part actually read."""
    if not candidates:
        return {}
    names = archive.namelist()
    if len(set(names)) != len(names):
        return {}
    try:
        parts = [archive.read(name) for name in ("xl/workbook.xml", "xl/_rels/workbook.xml.rels")]
        if any(b"<!DOCTYPE" in part.upper() or b"<!ENTITY" in part.upper() for part in parts):
            return {}
        workbook, links = map(ElementTree.fromstring, parts)
    except (KeyError, ElementTree.ParseError):
        return {}
    groups = workbook.findall(_SHEET_NS + "sheets")
    if (workbook.tag != _SHEET_NS + "workbook" or len(groups) != 1
            or links.tag != _RELATIONSHIP_NS + "Relationships"):
        return {}
    by_id = {rel.get("Id"): rel for rel in links if rel.tag == _RELATIONSHIP_TAG}
    if len(by_id) != len(links) or None in by_id:
        return {}
    verified = {}
    seen, titles, sheet_ids = set(), set(), set()
    for sheet in groups[0]:
        rel = by_id.get(sheet.get(_RELATIONSHIP_ID))
        if (sheet.tag != _SHEET_NS + "sheet" or rel is None or rel.get("Type") != _WORKSHEET_REL
                or rel.get("TargetMode", "Internal") != "Internal"):
            return {}
        target = rel.get("Target", "")
        part = target[1:] if target.startswith("/") else "xl/" + target
        title = sheet.get("name", "")
        sheet_id = sheet.get("sheetId", "")
        if (not _WORKSHEET_PART.fullmatch(part) or part in seen or not title or title.casefold() in titles
                or not sheet_id.isdecimal() or sheet_id in sheet_ids):
            return {}
        seen.add(part)
        titles.add(title.casefold())
        sheet_ids.add(sheet_id)
        if (part in candidates and candidates[part][0] == title
                and sheet.get("state", "visible") == "visible"):
            verified[part] = candidates[part]
    return verified


def _remove_repeated_plain_rows(root: ElementTree.Element, rows: dict[int, str]) -> bool:
    """Prune only exact copies in this transient XML tree, never the native rows."""
    from openpyxl.utils import get_column_letter

    data = root.findall(_SHEET_NS + "sheetData")
    if root.tag != _SHEET_NS + "worksheet" or len(data) != 1:
        return False
    if any(col.get("hidden") not in (None, "0", "false") for col in root.iter(_SHEET_NS + "col")):
        return False
    if any(fmt.get("zeroHeight") not in (None, "0", "false") for fmt in root.iter(_SHEET_NS + "sheetFormatPr")):
        return False
    # A multi-cell formula can cache its other results in ordinary-looking
    # numeric cells. Leave those worksheets untouched.
    if any("ref" in formula.attrib or formula.get("t", "normal") != "normal"
           for formula in root.iter(_SHEET_NS + "f")):
        return False
    matched = []
    previous = 0
    for row in data[0]:
        number = row.get("r", "")
        if row.tag != _SHEET_NS + "row" or not re.fullmatch(r"[1-9][0-9]{0,6}", number):
            return False
        index = int(number)
        if not previous < index <= 1_048_576:
            return False
        previous = index
        # Keep nonstandard, hidden, styled and mixed-content rows in full.
        if index not in rows or len(row.attrib) != 1 or (row.text or "").strip() or (row.tail or "").strip():
            continue
        expected = rows[index].split(" | ")
        if len(row) != len(expected) or len(row) > 16_384:
            continue
        for column, (cell, value) in enumerate(zip(row, expected), 1):
            kind = cell.get("t")
            if (cell.tag != _SHEET_NS + "c" or len(cell) != 1 or len(cell.attrib) != 2
                    or cell.get("r") != get_column_letter(column) + number
                    or (cell.text or "").strip() or (cell.tail or "").strip()):
                break
            node = cell[0]
            if kind == "inlineStr" and node.tag == _SHEET_NS + "is":
                if len(node) != 1 or node.attrib or (node.text or "").strip() or (node.tail or "").strip():
                    break
                node = node[0]
                if node.tag != _SHEET_NS + "t":
                    break
            elif kind != "n" or node.tag != _SHEET_NS + "v" or not re.fullmatch(r"-?[0-9]+", value):
                break
            if len(node) or node.attrib or node.text != value or (node.tail or "").strip():
                break
        else:
            matched.append(row)
    # A malformed or duplicate row later in the sheet cancels the entire pass.
    for row in matched:
        row.clear()
    return bool(matched)


def _is_pdf_timestamp(key: str, value: str) -> bool:
    # A PDF producer's 14-digit creation/modification time looks like a card
    # number when flattened. Keep nonstandard values and all free-text metadata.
    if key not in {"creationDate", "modDate"} or not re.fullmatch(
        r"D:[0-9]{14}(?:Z|[+-](?:[01][0-9]|2[0-3])'?[0-5][0-9]'?)?", value
    ):
        return False
    try:
        datetime.strptime(value[2:16], "%Y%m%d%H%M%S")
    except ValueError:
        return False
    return True


def _normalize_image_metadata(value):
    """Keep metadata reviewable without exposing binary float representation noise."""
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, bytes):
        return f"<binary data: {len(value)} bytes>"
    if isinstance(value, dict):
        return {str(key): _normalize_image_metadata(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_normalize_image_metadata(item) for item in value]
    if value is None or isinstance(value, (str, int, bool)):
        return value
    return str(value)


def _serialize_image_metadata(image) -> str:
    metadata = {
        "info": _normalize_image_metadata(dict(image.info)),
        "exif": _normalize_image_metadata(dict(image.getexif())),
    }
    return json.dumps(metadata, ensure_ascii=False, sort_keys=True)


def image_metadata_document(path: Path) -> ExtractedDocument:
    from PIL import Image
    with Image.open(path) as image:
        metadata = _serialize_image_metadata(image)
        frames = getattr(image, "n_frames", 1)
    if frames > 200:
        raise ValueError("Image exceeds the 200-frame review budget.")
    issues = ["Animated or multi-frame images are not fully covered."] if frames != 1 else []
    return ExtractedDocument(summary="Image metadata extracted locally", plain_text=metadata,
                             segments=[ExtractedSegmentPayload("Image metadata", metadata, source_kind="metadata")],
                             coverage_complete=not issues, coverage_issues=issues)


class UnsupportedFileTypeError(Exception):
    pass


class FileExtractionService:
    SUPPORTED_EXTENSIONS = {".docx", ".xlsx", ".pptx", ".pdf", ".png", ".jpg", ".jpeg", ".bmp", ".webp"}

    def __init__(self, ocr_service: FileOCRService | None = None) -> None:
        self.ocr_service = ocr_service

    def _image_to_text(self, path: Path) -> str:
        if self.ocr_service is not None:
            return self.ocr_service.image_to_text(path)
        try:
            return submit_ocr(path).result()
        except Exception:
            logger.warning("Local OCR could not complete the image review.")
            return ""

    def extract(self, file_path: str | Path) -> ExtractedDocument:
        path = Path(file_path)
        extension = path.suffix.lower()
        if extension not in self.SUPPORTED_EXTENSIONS:
            raise UnsupportedFileTypeError(f"Unsupported file type: {extension or 'unknown'}")
        if extension == ".docx":
            return self._mark_office_media_coverage(path, self._extract_docx(path))
        if extension == ".xlsx":
            worksheets: _WorksheetIndex = {}
            extracted = self._extract_xlsx(path, worksheets)
            return self._mark_office_media_coverage(path, extracted, worksheets)
        if extension == ".pptx":
            return self._mark_office_media_coverage(path, self._extract_pptx(path))
        if extension == ".pdf":
            return self._extract_pdf(path)
        return self._extract_image(path)

    def _extract_docx(self, path: Path) -> ExtractedDocument:
        from docx import Document

        document = Document(path)
        segments: list[ExtractedSegmentPayload] = []
        paragraphs = [paragraph.text.strip() for paragraph in document.paragraphs if paragraph.text.strip()]
        for index, text in enumerate(paragraphs, start=1):
            segments.append(ExtractedSegmentPayload(location=f"Paragraph {index}", text=text))

        for section_index, section in enumerate(document.sections, start=1):
            for area_name, area in (("Header", section.header), ("Footer", section.footer)):
                text = "\n".join(paragraph.text.strip() for paragraph in area.paragraphs if paragraph.text.strip())
                if text:
                    segments.append(ExtractedSegmentPayload(
                        location=f"Section {section_index} {area_name}", text=text, source_kind="header_footer",
                    ))

        for table_index, table in enumerate(document.tables, start=1):
            for row_index, row in enumerate(table.rows, start=1):
                cell_texts = [cell.text.strip() for cell in row.cells]
                if not any(cell_texts):
                    continue
                text = " | ".join(cell_texts)
                segments.append(
                    ExtractedSegmentPayload(
                        location=f"Table {table_index} Row {row_index}",
                        text=text,
                        source_kind="table",
                    )
                )

        combined = "\n".join(segment.text for segment in segments)
        return ExtractedDocument(summary=f"{len(segments)} extracted segments", plain_text=combined,
                                 segments=segments, coverage_complete=bool(segments),
                                 coverage_issues=[] if segments else ["No extractable Office text was found."])

    def _extract_xlsx(self, path: Path, worksheets: _WorksheetIndex | None = None) -> ExtractedDocument:
        from openpyxl import load_workbook

        workbook = load_workbook(filename=path, read_only=True, data_only=False)
        segments: list[ExtractedSegmentPayload] = []
        for sheet in workbook.worksheets:
            # Use the part opened by the read-only reader, not a guessed index.
            # If a future openpyxl stops exposing this path, retain all XML.
            part = getattr(sheet, "_worksheet_path", "")
            eligible = (worksheets is not None and sheet.sheet_state == "visible"
                        and isinstance(part, str) and _WORKSHEET_PART.fullmatch(part))
            rows = {}
            for row_index, row in enumerate(sheet.iter_rows(values_only=True), start=1):
                values = [str(value).strip() if value is not None else "" for value in row]
                if not any(values):
                    continue
                text = " | ".join(values)
                if eligible and all(value and "|" not in value for value in values):
                    rows[row_index] = text
                segments.append(
                    ExtractedSegmentPayload(
                        location=f"{sheet.title}!Row {row_index}",
                        text=text,
                        sheet_name=sheet.title,
                        source_kind="table",
                    )
                )
            # Small tables fit the normal scan group. Avoid an extra XML pass.
            if eligible and len(rows) > 16:
                worksheets[part] = (sheet.title, rows)

        workbook.close()
        combined = "\n".join(segment.text for segment in segments)
        return ExtractedDocument(summary=f"{len(segments)} extracted rows", plain_text=combined,
                                 segments=segments, coverage_complete=bool(segments),
                                 coverage_issues=[] if segments else ["No extractable Office text was found."])

    def _mark_office_media_coverage(self, path: Path, extracted: ExtractedDocument,
                                    worksheets: _WorksheetIndex | None = None) -> ExtractedDocument:
        extracted = self._audit_office_package(path, extracted, worksheets)
        if any(any(marker in issue for marker in ("rendered Office visual review", "composed drawing", "Slide layouts"))
               for issue in extracted.coverage_issues):
            extracted = self._with_office_render(path, extracted)
        for unit in extracted.visual_units:
            try:
                text = self._ocr_bytes(unit.image_bytes, suffix=".png")
                if not text.strip():
                    raise ValueError("No readable OCR text")
                extracted.segments.append(ExtractedSegmentPayload(location=unit.location, text=text, source_kind="image_ocr"))
            except Exception:
                extracted.coverage_issues.append(f"{unit.location}: local OCR coverage is incomplete.")
        extracted.visual_units = []
        extracted.coverage_complete = not extracted.coverage_issues
        extracted.plain_text = "\n".join(segment.text for segment in extracted.segments)
        return extracted

    def _audit_office_package(self, path: Path, extracted: ExtractedDocument,
                              worksheets: _WorksheetIndex | None = None) -> ExtractedDocument:
        """Include hidden XML text, relationships, metadata and media in the guardrail inventory."""
        from PIL import Image
        issues = []
        extension = path.suffix.lower()
        defaults, stock = _office_template_defaults(extension)
        with zipfile.ZipFile(path) as archive:
            verified = _verified_worksheets(archive, worksheets or {})
            for entry in archive.infolist():
                if entry.is_dir():
                    continue
                name = entry.filename
                payload = archive.read(entry)
                if name.endswith((".xml", ".rels")):
                    if b"<!DOCTYPE" in payload.upper() or b"<!ENTITY" in payload.upper():
                        issues.append(f"{name}: XML entity declarations are not supported.")
                        continue
                    try:
                        root = ElementTree.fromstring(payload)
                    except ElementTree.ParseError:
                        issues.append(f"{name}: invalid XML.")
                        continue
                    values = []
                    compacted = name in verified and _remove_repeated_plain_rows(root, verified[name][1])
                    fixed_attributes = defaults.get(name, set())
                    stock_part = payload == stock.get(name)
                    generated = _generated_core_properties(root, extension) if name == "docProps/core.xml" else set()
                    for node in root.iter():
                        if node.tag.rsplit("}", 1)[-1] in {"wsp", "shape", "grpSp"}:
                            issues.append(f"{name}: composed drawing needs rendered visual review.")
                        if not stock_part and node not in generated:
                            if node.text and node.text.strip():
                                values.append(node.text.strip())
                            # Attributes include external links, field settings, alternative text and names.
                            values.extend(value for key, value in node.attrib.items()
                                          if value.strip() and not _is_office_format_value(
                                              name, node, key, value, fixed_attributes))
                        # Keep mixed content next to a generated timestamp.
                        if node.tail and node.tail.strip():
                            values.append(node.tail.strip())
                    if values:
                        # Residual XML can contain a hidden occurrence equal to
                        # a visible one. It is no longer a mirror of native rows.
                        extracted.segments.append(ExtractedSegmentPayload(
                            location=name, text="\n".join(values),
                            source_kind="worksheet_extra" if compacted else "package_xml"))
                    if any(part in name for part in ("/charts/", "/diagrams/", "/drawings/", "vmlDrawing")):
                        issues.append(f"{name}: rendered Office visual review is required.")
                else:
                    try:
                        with Image.open(io.BytesIO(payload)) as image:
                            frames = getattr(image, "n_frames", 1)
                            if frames > 200:
                                raise ValueError("Too many image frames")
                            extracted.segments.append(ExtractedSegmentPayload(
                                location=name + " metadata", text=_serialize_image_metadata(image)))
                            for index in range(frames):
                                image.seek(index)
                                # python-docx ships a blank white preview. Keep its metadata
                                # above, and still require OCR for every nonblank preview.
                                rgb = image.convert("RGB")
                                if (name == "docProps/thumbnail.jpeg" and image.format == "JPEG"
                                        and rgb.getextrema() == ((255, 255),) * 3):
                                    continue
                                buffer = io.BytesIO()
                                rgb.save(buffer, format="PNG")
                                extracted.visual_units.append(VisualReviewUnit(f"{name} frame {index + 1}", buffer.getvalue()))
                    except Exception:
                        issues.append(f"{name}: embedded binary content requires additional review.")
        if path.suffix.lower() == ".pptx":
            issues.append("Slide layouts require rendered visual review.")
        extracted.coverage_issues = issues
        extracted.coverage_complete = not issues
        extracted.plain_text = "\n".join(segment.text for segment in extracted.segments)
        return extracted

    def _with_office_render(self, path: Path, extracted: ExtractedDocument) -> ExtractedDocument:
        from .office_rendering_service import OfficeRenderingService
        try:
            with tempfile.TemporaryDirectory(prefix="gateway-office-") as directory:
                output = Path(directory)
                rendered = OfficeRenderingService().render_pdf(path, output)
                import fitz
                with fitz.open(rendered) as document:
                    for page_index, page in enumerate(document, 1):
                        text = (page.get_text("text") or "").strip()
                        if text:
                            extracted.segments.append(ExtractedSegmentPayload(
                                location=f"Rendered page {page_index}", text=text, page_number=page_index,
                                source_kind="office_render"))
                        image = page.get_pixmap(dpi=160).tobytes("png")
                        extracted.visual_units.append(VisualReviewUnit(f"Rendered page {page_index}", image))
            # Rendering supplies the visual surface for package drawings/layouts. Other binary issues remain.
            extracted.coverage_issues = [issue for issue in extracted.coverage_issues if not any(
                marker in issue for marker in ("rendered Office visual review", "composed drawing", "Slide layouts"))]
            extracted.coverage_complete = not extracted.coverage_issues
            extracted.plain_text = "\n".join(segment.text for segment in extracted.segments)
        except Exception as exc:
            extracted.coverage_complete = False
            extracted.coverage_issues.append(f"Office rendering unavailable: {exc}")
        return extracted

    def _extract_pptx(self, path: Path) -> ExtractedDocument:
        from pptx import Presentation

        presentation = Presentation(path)
        segments: list[ExtractedSegmentPayload] = []

        for slide_index, slide in enumerate(presentation.slides, start=1):
            for shape_index, shape in enumerate(slide.shapes, start=1):
                if getattr(shape, "has_text_frame", False):
                    text = "\n".join(paragraph.text.strip() for paragraph in shape.text_frame.paragraphs if paragraph.text.strip())
                    if text:
                        segments.append(
                            ExtractedSegmentPayload(
                                location=f"Slide {slide_index} Shape {shape_index}",
                                text=text,
                                slide_number=slide_index,
                            )
                        )
                if getattr(shape, "has_table", False):
                    for row_index, row in enumerate(shape.table.rows, start=1):
                        text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
                        if text:
                            segments.append(ExtractedSegmentPayload(
                                location=f"Slide {slide_index} Table {shape_index} Row {row_index}", text=text,
                                slide_number=slide_index, source_kind="table",
                            ))

        combined = "\n".join(segment.text for segment in segments)
        return ExtractedDocument(summary=f"{len(segments)} extracted slide items", plain_text=combined,
                                 segments=segments, coverage_complete=bool(segments),
                                 coverage_issues=[] if segments else ["No extractable Office text was found."])

    def _extract_pdf(self, path: Path) -> ExtractedDocument:
        import fitz

        segments: list[ExtractedSegmentPayload] = []
        issues: list[str] = []
        with fitz.open(path) as document:
            if document.needs_pass:
                raise ValueError("Encrypted PDFs cannot be reviewed.")
            if document.embfile_count() or document.get_ocgs():
                issues.append("PDF embedded files or optional layers require additional review.")
            for xref in range(1, document.xref_length()):
                obj = document.xref_object(xref)
                if any(marker in obj for marker in ("/JavaScript", "/JS", "/Launch", "/RichMedia", "/XFA", "/Filespec")):
                    issues.append(f"PDF object {xref} contains unsupported active or embedded content.")
            metadata = "\n".join(f"{key}: {value}" for key, value in document.metadata.items()
                                 if value and not _is_pdf_timestamp(key, value))
            metadata += "\n" + (document.get_xml_metadata() or "")
            if metadata.strip():
                segments.append(ExtractedSegmentPayload(location="PDF metadata", text=metadata))
            for page_index, page in enumerate(document, start=1):
                text = (page.get_text("text") or "").strip()
                if text:
                    segments.append(ExtractedSegmentPayload(location=f"Page {page_index}", text=text, page_number=page_index))
                links = "\n".join(str(link.get("uri") or link.get("file") or "") for link in page.get_links())
                if links.strip():
                    segments.append(ExtractedSegmentPayload(location=f"Page {page_index} links", text=links))
                visual = bool(page.get_images(full=True) or page.get_drawings())
                if list(page.annots() or []) or list(page.widgets() or []):
                    issues.append(f"Page {page_index}: annotations or form fields require additional review.")
                if visual or not text:
                    # Mixed pages must not skip OCR merely because some native text exists.
                    try:
                        pixmap = page.get_pixmap(dpi=160)
                        image_bytes = pixmap.tobytes("png")
                        ocr_text = self._ocr_bytes(image_bytes, suffix=".png")
                        if ocr_text:
                            segments.append(ExtractedSegmentPayload(location=f"Page {page_index} OCR", text=ocr_text,
                                                                    page_number=page_index, source_kind="image_ocr"))
                        else:
                            issues.append(f"Page {page_index}: local OCR found no readable text.")
                    except Exception:
                        issues.append(f"Page {page_index}: OCR failed.")
        combined = "\n".join(segment.text for segment in segments)
        return ExtractedDocument(summary=f"{len(segments)} extracted PDF items", plain_text=combined,
                                 segments=segments, coverage_complete=not issues, coverage_issues=issues,
                                 visual_units=[])

    def _extract_image(self, path: Path) -> ExtractedDocument:
        document = image_metadata_document(path)
        text = self._image_to_text(path)
        if text:
            document.segments.insert(0, ExtractedSegmentPayload("Image", text, source_kind="image_ocr"))
            document.plain_text = text + "\n" + document.plain_text
        else:
            document.coverage_complete = False
            document.coverage_issues.append("Local OCR found no readable image text.")
        document.summary = "Image text and metadata extracted locally"
        return document

    def _ocr_bytes(self, payload: bytes, *, suffix: str) -> str:
        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as handle:
            handle.write(payload)
            temp_path = Path(handle.name)
        try:
            return self._image_to_text(temp_path)
        finally:
            temp_path.unlink(missing_ok=True)
