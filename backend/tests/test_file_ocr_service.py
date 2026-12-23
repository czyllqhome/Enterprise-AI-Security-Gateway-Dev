import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from app.services import file_ocr_service as ocr
from app.services.file_extraction_service import FileExtractionService
from app.services.file_ocr_service import FileOCRService


def service_with_paths(det: Path, rec: Path, cls: Path) -> FileOCRService:
    service = FileOCRService.__new__(FileOCRService)
    service._ocr_engine = None
    service._load_error = None
    service.device = "cpu"
    service.settings = SimpleNamespace(
        file_ocr_det_model_dir=str(det),
        file_ocr_rec_model_dir=str(rec),
        file_ocr_cls_model_dir=str(cls),
    )
    return service


def test_corrupt_cached_archive_is_removed_before_engine_start(tmp_path, monkeypatch):
    det, rec, cls_dir = tmp_path / "det", tmp_path / "rec", tmp_path / "cls"
    det.mkdir()
    corrupt_archive = det / "det-model.tar"
    corrupt_archive.write_bytes(b"truncated archive")
    engine = object()

    class FakePaddleOCR:
        def __new__(cls, **kwargs):
            assert not corrupt_archive.exists()
            assert kwargs["det_model_dir"] == str(det.resolve())
            assert kwargs["rec_model_dir"] == str(rec.resolve())
            assert kwargs["cls_model_dir"] == str(cls_dir.resolve())
            assert kwargs["use_gpu"] is False
            return engine

    monkeypatch.setitem(__import__("sys").modules, "torch", SimpleNamespace())
    monkeypatch.setitem(
        __import__("sys").modules,
        "paddleocr",
        SimpleNamespace(PaddleOCR=FakePaddleOCR),
    )

    assert service_with_paths(det, rec, cls_dir)._get_engine() is engine


def test_missing_model_directories_are_given_to_paddle_for_download(tmp_path):
    service = service_with_paths(tmp_path / "det", tmp_path / "rec", tmp_path / "cls")

    resolved = service._resolve_model_dir(str(tmp_path / "missing"), tmp_path / "fallback")

    assert resolved == str((tmp_path / "missing").resolve())


@pytest.mark.parametrize("detected,can_review", [([None], True), ([[[[1, 2]]]], False), (None, False)])
def test_empty_recognition_requires_a_successful_empty_detection_for_visual_review(detected, can_review):
    service = FileOCRService.__new__(FileOCRService)
    service._ocr_engine = SimpleNamespace(ocr=Mock(side_effect=[[None], detected]))
    if can_review:
        assert service.read_image("test.png", verify_empty=True) == ""
    else:
        with pytest.raises(ValueError):
            service.read_image("test.png", verify_empty=True)


@pytest.fixture()
def paddle(tmp_path, monkeypatch):
    # Exercise the real dispatch, caches, model loading and OCR result parsing,
    # replacing only the native libraries. No prior test's predictor is reused.
    settings = service_with_paths(tmp_path / "det", tmp_path / "rec", tmp_path / "cls").settings
    settings.local_model_device = settings.file_ocr_device = "cpu"
    monkeypatch.setattr(ocr, "get_settings", lambda: settings)
    factory = Mock()
    factory.return_value.ocr.return_value = [[[[], ("OCR 12345", 0.99)]]]
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "paddleocr", SimpleNamespace(PaddleOCR=factory))
    with ThreadPoolExecutor(max_workers=1, initializer=ocr._start_ocr_thread) as executor:
        monkeypatch.setattr(ocr, "_ocr_executor", executor)
        yield factory


def test_warmup_and_all_document_paths_reuse_one_predictor_on_its_own_thread(paddle, tmp_path):
    import fitz
    from docx import Document

    owners, inputs = [], []
    engine = paddle.return_value

    def create(**kwargs):
        owners.append(get_ident())
        assert kwargs["use_angle_cls"] is True
        return engine

    def recognize(path, *, cls):
        assert cls is True
        assert owners == [get_ident()]
        with Image.open(path) as image:
            assert image.convert("L").getextrema() == (0, 255)
        inputs.append(Path(path))
        return engine.ocr.return_value

    paddle.side_effect = create
    engine.ocr.side_effect = recognize
    assert ocr.warmup_ocr() is None
    assert owners[0] != get_ident() and not inputs[0].exists()
    png = tmp_path / "document.png"
    with Image.new("RGB", (64, 64), "white") as image:
        image.paste("black", (10, 10, 40, 40))
        image.save(png)
    pdf = tmp_path / "mixed.pdf"
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_text((30, 40), "Native text")
        page.insert_image(fitz.Rect(30, 50, 100, 120), filename=str(png))
        doc.save(pdf)
    office = tmp_path / "embedded.docx"
    document = Document()
    document.add_paragraph("Native text")
    document.add_picture(str(png))
    document.save(office)

    for path in (png, pdf, office):
        extracted = FileExtractionService().extract(path)
        assert extracted.coverage_complete
        assert [s.text for s in extracted.segments if s.source_kind == "image_ocr"] == ["OCR 12345"]
    assert len(inputs) == 4 and not any(path.exists() for path in inputs[2:])
    with ThreadPoolExecutor(max_workers=4) as callers:
        results = list(callers.map(lambda _: ocr.submit_ocr(png).result(timeout=5), range(8)))
    assert results == ["OCR 12345"] * 8
    assert paddle.call_count == 1 and len(inputs) == 12


def test_ocr_failed_load_retries_on_the_next_request_and_empty_warmup_fails(paddle):
    engine = paddle.return_value
    paddle.side_effect = [RuntimeError("load failed"), engine]
    with pytest.raises(RuntimeError, match="unavailable"):
        ocr.warmup_ocr()
    assert ocr.warmup_ocr() is None
    assert paddle.call_count == 2
    engine.ocr.return_value = [None]
    with pytest.raises(RuntimeError, match="warmup sample"):
        ocr.warmup_ocr()
    assert paddle.call_count == 2


def test_ocr_executor_rejects_recursive_submissions_without_waiting(paddle):
    paddle.return_value.ocr.side_effect = lambda path, **_: ocr.submit_ocr(path)
    with pytest.raises(RuntimeError, match="itself"):
        ocr.submit_ocr("recursive.png").result(timeout=5)


def test_document_ocr_failures_leave_coverage_incomplete_and_allow_injection(paddle, tmp_path):
    png = tmp_path / "test.png"
    Image.new("RGB", (32, 32), "white").save(png)
    paddle.return_value.ocr.side_effect = RuntimeError("unavailable")
    assert not FileExtractionService().extract(png).coverage_complete
    custom = Mock()
    custom.image_to_text.return_value = "Injected OCR"
    extracted = FileExtractionService(custom).extract(png)
    assert extracted.coverage_complete and "Injected OCR" in extracted.plain_text
    custom.image_to_text.assert_called_once_with(png)
    assert paddle.return_value.ocr.call_count == 1
