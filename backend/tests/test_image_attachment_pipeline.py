from io import BytesIO
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image, PngImagePlugin
from sqlalchemy.orm import sessionmaker

from app.core.config import get_settings
from app.models.review_checkpoint import ReviewCheckpoint
from app.schemas.file_review import FileReviewResult, FileStorageSettingsUpdateRequest
from app.schemas.guardrail import GuardrailScanResult
from app.schemas.image_recognition import IMAGE_CATEGORIES, ImageRecognitionConfig
from app.schemas.rule_policy import RulePolicySettings
from app.services.attachment_access_service import AttachmentAccessError, AttachmentAccessService
from app.services.file_ocr_service import FileOCRService, warmup_ocr
from app.services.file_review_service import FileReviewService, UploadedFilePayload
from app.services.image_attachment_review import review_image_attachment
from app.services.image_recognition import ImageObservation, ImageRecognitionService, OcrObservation
from test_file_review_permissions import create_user, db_session, pdf_bytes
from test_image_recognition_adapter import image_bytes
from test_review_checkpoints import store_for


def observation(*, text="Public sign", confidence="NONE"):
    confidences = dict.fromkeys(IMAGE_CATEGORIES, "NONE")
    confidences["BUSINESS"] = confidence
    return ImageObservation(visible_text=text, description="A diagram.", fully_readable=True, confidences=confidences)


def png_with_comment(comment):
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("Comment", comment)
    buffer = BytesIO()
    Image.new("RGB", (3, 2), "white").save(buffer, format="PNG", pnginfo=metadata)
    return buffer.getvalue()


@pytest.fixture
def service(db_session, tmp_path, monkeypatch):
    instance = FileReviewService(db_session)
    instance.update_storage_settings(FileStorageSettingsUpdateRequest(default_storage_path=str(tmp_path)))
    monkeypatch.setattr("app.services.file_review_service.SessionLocal", sessionmaker(bind=db_session.get_bind()))
    return instance


@pytest.fixture
def ocr(monkeypatch):
    reader = Mock(return_value="Public OCR text")
    monkeypatch.setattr(FileOCRService, "read_image", reader)
    return reader


@pytest.fixture
def recognize(monkeypatch):
    model = Mock(return_value=observation())
    monkeypatch.setattr(ImageRecognitionService, "recognize", model)
    return model


@pytest.fixture
def guard(monkeypatch):
    def scan(text, **kwargs):
        return GuardrailScanResult(
            original_text=text, sanitized_text=text, has_sensitive_data="PRIVATE_MARKER" in text, entities=[],
        )

    scan_text = Mock(side_effect=scan)
    monkeypatch.setattr("app.services.guardrails.llm_guard_service.get_guardrail_service",
                        lambda: SimpleNamespace(scan_text=scan_text))
    return scan_text


@pytest.fixture
def legacy(monkeypatch):
    scanner = Mock()
    scanner.supports_direct_file_review.return_value = False
    scanner.review.return_value = FileReviewResult(review_decision="allow", total_chunks=1, reviewed_chunks=1)
    monkeypatch.setattr("app.services.file_review_service.FileReviewScanner", lambda db: scanner)
    return scanner


@pytest.fixture
def review_file(service, db_session, ocr, recognize, guard, legacy):
    user = create_user(db_session, "alice")

    def upload_and_review(content=None, filename="diagram.png"):
        payload = UploadedFilePayload(filename=filename, content=image_bytes() if content is None else content)
        record = service.create_uploaded_file(payload, username=user.username)
        service.process_uploaded_file(record.id)
        db_session.expire_all()
        response = service.get_file(record.id, current_user=user)
        assert response.status == "completed", response.error_message
        assert response.review_result is not None
        return response

    return upload_and_review


def configure(service, mode, *, provider="ollama", strength="low"):
    thresholds = dict.fromkeys(IMAGE_CATEGORIES, "none")
    thresholds["BUSINESS"] = strength
    service.setting_service.set_image_recognition_config(ImageRecognitionConfig(
        mode=mode, provider=provider, model="test-model", thresholds=thresholds,
    ))


def test_no_saved_image_settings_uses_original_review(review_file, ocr, legacy, recognize):
    review = review_file().review_result
    assert review.review_decision == "allow"
    assert review.image_recognition is None
    ocr.assert_called_once()
    legacy.review.assert_called_once()
    recognize.assert_not_called()


def test_warmup_legacy_ocr_and_visual_preflight_share_the_same_ocr_thread(service, review_file, ocr):
    calls = []

    def read(path, *, verify_empty=False):
        assert path.is_file()
        calls.append((get_ident(), verify_empty))
        return "Public OCR text"

    ocr.side_effect = read
    warmup_ocr()
    review_file()
    for mode in ("ocr", "both", "multimodal"):
        configure(service, mode, provider="qwen")
        assert review_file().review_result.review_decision == "allow"
    assert [verify for _, verify in calls] == [False, False, False, True, True]
    assert len({thread for thread, _ in calls}) == 1
    assert calls[0][0] != get_ident()


@pytest.mark.parametrize(("mode", "read_ocr", "send_pixels", "send_text"), [
    ("multimodal", False, True, False),
    ("ocr", True, False, True),
    ("both", True, True, True),
])
def test_model_receives_selected_inputs_for_uploaded_png(
    mode, read_ocr, send_pixels, send_text, service, review_file, ocr, recognize, legacy,
):
    configure(service, mode)
    original = image_bytes()
    review = review_file(original).review_result
    assert review.review_decision == "allow"
    assert review.image_recognition.mode == mode
    assert ocr.call_count == int(read_ocr)
    recognize.assert_called_once()
    kwargs = recognize.call_args.kwargs
    assert kwargs.get("image_bytes") == (original if send_pixels else None)
    assert kwargs.get("mime_type") == ("image/png" if send_pixels else None)
    if send_text:
        assert ocr.return_value in kwargs["text"]
    else:
        assert not kwargs.get("text")
    legacy.review.assert_not_called()


def test_ocr_with_all_filters_off_skips_classification(service, review_file, recognize, guard):
    configure(service, "ocr", strength="none")
    review = review_file().review_result
    assert review.review_decision == "allow"
    assert review.pii_result.status == "passed"
    assert review.image_recognition.findings == []
    assert any("Public OCR text" in call.args[0] for call in guard.call_args_list)
    recognize.assert_not_called()


def test_ocr_checkpoint_reuses_only_the_same_complete_text(
    db_session, tmp_path, ocr, guard, recognize,
):
    store, file_id = store_for(db_session)
    path = tmp_path / "quote.png"
    content = image_bytes()
    path.write_bytes(content)
    config = ImageRecognitionConfig(mode="ocr", provider="ollama", thresholds=dict.fromkeys(IMAGE_CATEGORIES, "high"))
    clean = dict.fromkeys(IMAGE_CATEGORIES, "NONE")
    recognize.side_effect = [
        OcrObservation(fully_readable=True, confidences=clean),
        OcrObservation(fully_readable=True, confidences={**clean, "BUSINESS": "HIGH"}),
    ]

    def review():
        document, verdict = review_image_attachment(
            path, content, "image/png", path.name, config, SimpleNamespace(scan_text=guard),
            ["pii"], None, db_session, store.policy_hash, checkpoints=store,
        )
        assert document.plain_text.startswith(ocr.return_value)
        return verdict.review_decision

    assert review() == review() == "allow"
    recognize.assert_called_once()
    checkpoint = db_session.query(ReviewCheckpoint).filter_by(file_id=file_id, kind="image_recognition").one()
    assert checkpoint.result_json == {"fully_readable": True, "confidences": clean}
    ocr.return_value += "\nConfidential price floor"
    assert review() == "block"
    assert recognize.call_count == 2


def test_ocr_overlaps_header_checks_but_cloud_waits_for_complete_preflight(
    service, review_file, ocr, guard, recognize,
):
    configure(service, "ocr", provider="qwen")
    reviewer = get_ident()
    started, headers_checked = Event(), Event()
    scanned = set()
    body = "First words " + "public " * 320 + "last words"
    scan = guard.side_effect

    def read(*args, **kwargs):
        assert get_ident() != reviewer
        started.set()
        assert headers_checked.wait(5)
        return body

    def local(text, **kwargs):
        assert get_ident() == reviewer
        assert started.wait(5)
        verdict = scan(text, **kwargs)
        for marker in ("diagram.png", "public metadata", "First words", "last words"):
            if marker in text:
                scanned.add(marker)
        if {"diagram.png", "public metadata"} <= scanned:
            headers_checked.set()
        return verdict

    def classify(config, **kwargs):
        assert scanned == {"diagram.png", "public metadata", "First words", "last words"}
        assert kwargs["text"] == body
        assert kwargs.get("image_bytes") is None and kwargs.get("mime_type") is None
        return OcrObservation(fully_readable=True, confidences=dict.fromkeys(IMAGE_CATEGORIES, "NONE"))

    ocr.side_effect = read
    guard.side_effect = local
    recognize.side_effect = classify
    review = review_file(png_with_comment("public metadata")).review_result
    assert review.review_decision == "allow"
    ocr.assert_called_once()
    recognize.assert_called_once()


@pytest.mark.parametrize("source", ["filename", "metadata", "last_window"])
def test_private_ocr_input_never_reaches_provider(source, service, review_file, ocr, recognize):
    configure(service, "ocr", provider="qwen")
    filename = "PRIVATE_MARKER.png" if source == "filename" else "public.png"
    content = png_with_comment("PRIVATE_MARKER" if source == "metadata" else "public")
    if source == "last_window":
        ocr.return_value = "public " * 320 + "PRIVATE_MARKER"
    review = review_file(content, filename).review_result
    assert review.review_decision == "block"
    assert review.pii_result.status == "blocked"
    recognize.assert_not_called()


@pytest.mark.parametrize("degraded_text", ["diagram.png", "Public OCR text"])
def test_degraded_ocr_preflight_is_incomplete(degraded_text, service, review_file, guard, recognize):
    configure(service, "ocr", provider="qwen")
    scan = guard.side_effect

    def degraded(text, **kwargs):
        result = scan(text, **kwargs)
        if text == degraded_text:
            result.degraded_scanners = ["pii"]
        return result

    guard.side_effect = degraded
    review = review_file().review_result
    assert review.review_decision == "unknown"
    assert review.pii_result.status == "incomplete" and review.failed_locations
    recognize.assert_not_called()


@pytest.mark.parametrize("blank", ["", " \n\t "])
def test_ocr_only_requires_nonblank_text(blank, service, review_file, ocr, recognize):
    configure(service, "ocr", provider="qwen")
    ocr.return_value = blank
    review = review_file().review_result
    assert review.review_decision == "unknown"
    assert review.pii_result.status == "incomplete"
    recognize.assert_not_called()


@pytest.mark.parametrize("budget", [2, 3])
def test_ocr_body_and_headers_share_one_chunk_budget(budget, service, review_file, recognize, monkeypatch):
    configure(service, "ocr", provider="qwen")
    monkeypatch.setattr(get_settings(), "pii_file_max_chunks", budget)
    recognize.return_value = OcrObservation(fully_readable=True, confidences=dict.fromkeys(IMAGE_CATEGORIES, "NONE"))
    review = review_file(png_with_comment("public metadata")).review_result
    if budget == 2:
        assert review.review_decision == "unknown"
        assert review.pii_result.status == "incomplete" and review.failed_locations
        recognize.assert_not_called()
    else:
        assert review.review_decision == "allow"
        recognize.assert_called_once()


def test_remote_pixels_are_withheld_on_local_pii_detection(service, review_file, ocr, recognize):
    configure(service, "multimodal", provider="openai")
    ocr.return_value = "PRIVATE_MARKER"
    review = review_file().review_result
    assert review.review_decision == "block"
    assert review.pii_result.status == "blocked"
    ocr.assert_called_once()
    recognize.assert_not_called()


def test_newly_transcribed_visual_text_is_reviewed_for_pii(service, review_file, recognize, guard):
    configure(service, "both")
    recognize.return_value = observation(text="PRIVATE_MARKER")
    review = review_file().review_result
    assert review.review_decision == "block"
    assert review.pii_result.status == "blocked"
    recognize.assert_called_once()
    assert any("PRIVATE_MARKER" in call.args[0] for call in guard.call_args_list)


def test_textless_photo_reaches_remote_vision_after_empty_ocr_preflight(service, review_file, recognize, ocr):
    configure(service, "multimodal", provider="openai")
    ocr.return_value = ""
    recognize.return_value = observation(text="")
    response = review_file()
    assert ocr.call_args.kwargs["verify_empty"] is True
    assert recognize.call_args.kwargs["image_bytes"]
    assert response.review_result.review_decision == "allow"


@pytest.mark.parametrize("mode", ["multimodal", "ocr"])
def test_unreadable_model_result_cannot_approve_an_image(mode, service, review_file, recognize):
    configure(service, mode)
    if mode == "ocr":
        recognize.return_value = OcrObservation(fully_readable=False, confidences=dict.fromkeys(IMAGE_CATEGORIES, "NONE"))
    else:
        recognize.return_value = observation().model_copy(update={"fully_readable": False})
    review = review_file().review_result
    assert review.review_decision == "unknown"
    assert review.failed_locations


@pytest.mark.parametrize("mode", ["multimodal", "ocr"])
def test_failed_local_preflight_never_calls_external_provider(mode, service, db_session, guard, ocr, recognize):
    user = create_user(db_session, "alice")
    configure(service, mode, provider="openai")
    ocr.side_effect = RuntimeError("OCR unavailable")
    record = service.create_uploaded_file(UploadedFilePayload(filename="photo.png", content=image_bytes()),
                                          username=user.username)
    service.process_uploaded_file(record.id)
    db_session.expire_all()
    status = service.get_status(record.id, current_user=user)
    assert status["status"] == "failed" and status["review_decision"] == "unknown"
    recognize.assert_not_called()


def test_switching_to_local_during_preflight_prevents_outdated_cloud_request(service, db_session, guard, ocr, recognize):
    user = create_user(db_session, "alice")
    configure(service, "both", provider="openai")
    def change_provider(*args, **kwargs):
        configure(service, "both", provider="ollama")
        return "Public OCR text"
    ocr.side_effect = change_provider
    record = service.create_uploaded_file(UploadedFilePayload(filename="photo.png", content=image_bytes()),
                                          username=user.username)
    service.process_uploaded_file(record.id)
    db_session.expire_all()
    assert service.get_status(record.id, current_user=user)["review_decision"] == "unknown"
    recognize.assert_not_called()


@pytest.mark.parametrize(("confidence", "decision"), [("MEDIUM", "allow"), ("HIGH", "block")])
def test_low_filter_strength_only_blocks_high_confidence(confidence, decision, service, review_file, recognize):
    configure(service, "multimodal", strength="low")
    recognize.return_value = observation(confidence=confidence)
    review = review_file().review_result
    assert review.review_decision == decision
    business = next(item for item in review.image_recognition.findings if item.type == "BUSINESS")
    assert business.confidence == confidence
    assert business.blocked is (decision == "block")


def test_updating_filter_invalidates_approved_image(service, review_file, db_session):
    configure(service, "ocr", strength="none")
    original = image_bytes()
    response = review_file(original)
    access = AttachmentAccessService(db_session)
    assert access.read_approved(response.id, "alice").content == original
    configure(service, "ocr", strength="medium")
    with pytest.raises(AttachmentAccessError):
        access.read_approved(response.id, "alice")


def test_saved_image_settings_leave_pdf_on_existing_review_path(service, review_file, legacy, recognize):
    configure(service, "both", provider="openai")
    review = review_file(pdf_bytes(), "public.pdf").review_result
    assert review.review_decision == "allow"
    assert review.image_recognition is None
    legacy.review.assert_called_once()
    recognize.assert_not_called()


@pytest.mark.parametrize("mode", ["both", "ocr"])
def test_keyword_change_invalidates_image_and_blocks_before_remote_review(
    mode, service, review_file, db_session, ocr, recognize,
):
    configure(service, mode, provider="openai")
    approved = review_file()
    access = AttachmentAccessService(db_session)
    assert access.read_approved(approved.id, "alice")
    service.setting_service.update_scanners(rule_policy=RulePolicySettings(custom_business_rules=[
        {"name": "内部代号", "keywords": ["星舟蓝图"]},
    ]))
    with pytest.raises(AttachmentAccessError):
        access.read_approved(approved.id, "alice")
    recognize.reset_mock()
    ocr.return_value = "星舟蓝图"
    result = review_file().review_result
    assert result.review_decision == "block"
    assert result.hits[0].location == "Image OCR" and result.hits[0].masked_text == "星***图"
    assert result.duration_ms is not None
    recognize.assert_not_called()
