from concurrent.futures import ThreadPoolExecutor, wait
from pathlib import Path

from ..schemas.file_review import FileReviewResult
from ..schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from ..schemas.image_recognition import ImageRecognitionConfig, ImageRecognitionResult, apply_thresholds
from .attachment_integrity import current_file_review_policy
from .file_extraction_service import image_metadata_document
from .file_ocr_service import worker_ocr
from .image_recognition import ImageObservation, ImageRecognitionService, OcrObservation
from .original_file_review import review_local_segments
from .system_setting_service import SystemSettingService


# Only the extraction thread owns its Paddle predictor. Do not pass a database
# session, the checkpoint store or any privacy scanner into this executor.
_ocr_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="image-ocr")


def _read_local_ocr(path: Path, verify_empty: bool) -> str:
    try:
        return worker_ocr().read_image(path, verify_empty=verify_empty)
    except Exception as exc:
        raise RuntimeError("本地 OCR 检查未完成，请检查 OCR 引擎或图片清晰度。") from exc


def review_image_attachment(
    path: Path, content: bytes, mime: str, filename: str, config: ImageRecognitionConfig,
    guardrails, enabled_scanners, pii_config, db, policy_hash: str, checkpoints=None, rule_policy=None, owner_id=None,
) -> tuple[ExtractedDocument, FileReviewResult]:
    document = image_metadata_document(path)
    document.segments.append(ExtractedSegmentPayload("Original filename", filename))
    has_vision = config.mode != "ocr"
    # A third party may receive pixels only after the local privacy preflight.
    ocr_text = ""
    pending_ocr = None
    if not has_vision and document.coverage_complete:
        pending_ocr = _ocr_executor.submit(_read_local_ocr, path, False)
    elif document.coverage_complete and (config.mode == "both" or config.provider != "ollama"):
        ocr_text = _read_local_ocr(path, True)
        if ocr_text:
            kind = "privacy_ocr" if config.mode == "multimodal" else "image_ocr"
            document.segments.insert(0, ExtractedSegmentPayload("Image OCR", ocr_text, source_kind=kind))

    def finish_ocr():
        nonlocal ocr_text
        # Metadata and the filename have already been scanned on the calling
        # thread. The complete OCR text now goes through the very same gate.
        ocr_text = pending_ocr.result()
        if not ocr_text.strip():
            document.coverage_complete = False
            document.coverage_issues.append("Local OCR found no readable image text.")
            return
        segment = ExtractedSegmentPayload("Image OCR", ocr_text, source_kind="image_ocr")
        document.segments.insert(0, segment)
        yield segment

    document.summary = {"ocr": "OCR 文字识别", "multimodal": "多模态图像识别", "both": "OCR 与多模态图像识别"}[config.mode]

    # These overlapping categories are governed by the explicit image policy.
    # Independent PII, credential and source-code checks still run locally.
    scanners = [s for s in enabled_scanners if s not in {"prompt_injection", "ban_topics"}]

    def local_checks(deferred_segments=()):
        return review_local_segments(document, guardrails, scanners, db, pii_config, checkpoints, rule_policy,
                                     deferred_segments=deferred_segments)

    try:
        result = local_checks(finish_ocr() if pending_ocr is not None else ())
    finally:
        # An early local failure must not leave a reader using a temporary file.
        if pending_ocr is not None and not pending_ocr.done():
            wait([pending_ocr])
    document.plain_text = "\n".join(s.text for s in document.segments)
    recognition = ImageRecognitionResult(mode=config.mode, provider=config.provider, model=config.model, findings=[])
    result.image_recognition = recognition
    if result.review_decision == "block" or result.pii_result.status != "passed":
        return document, result

    if not has_vision and all(level == "none" for level in config.thresholds.values()):
        result.review_decision = "allow"
        result.summary = "本地 OCR 及隐私检查通过，图像分类过滤已关闭。"
        return document, result

    def recognize():
        if config.provider != "ollama" and current_file_review_policy(SystemSettingService(db), mime, owner_id) != policy_hash:
            raise ValueError("图像审核配置已变更，请按当前配置重新审核。")
        return ImageRecognitionService(db).recognize(
            config, image_bytes=content if has_vision else None, mime_type=mime if has_vision else None,
            text=ocr_text if config.mode != "multimodal" else None,
        )

    observation_type = ImageObservation if has_vision else OcrObservation
    observation = checkpoints.run(
        # The store already binds the original file and policy. Also bind
        # OCR-only verdicts to the exact text the classifier received.
        "image_recognition", "Image", content if has_vision else ocr_text.encode(), recognize,
        lambda value: value.model_dump(mode="json"), observation_type.model_validate,
        lambda value: value.fully_readable,
    ) if checkpoints else recognize()
    recognition.findings = apply_thresholds(observation.confidences, config)
    if has_vision:
        if observation.visible_text.strip():
            document.segments.append(ExtractedSegmentPayload("Image transcription", observation.visible_text,
                                                             source_kind="vision_text"))
        document.segments.append(ExtractedSegmentPayload("Image description", observation.description,
                                                         source_kind="vision_description"))
        document.plain_text = "\n".join(s.text for s in document.segments)
    if not observation.fully_readable:
        document.coverage_complete = False
        document.coverage_issues.append("识别模型未能完整读取图片或文字。")
    if has_vision or not document.coverage_complete:
        result = local_checks()
        result.image_recognition = recognition
    result.total_visual_units = int(has_vision)
    result.reviewed_visual_units = int(has_vision and observation.fully_readable)
    if result.review_decision == "block":
        return document, result
    blocked = [finding.type for finding in recognition.findings if finding.blocked]
    if blocked:
        result.review_decision = "block"
        result.summary = "图像过滤规则拦截：" + "、".join(blocked)
    elif result.pii_result.status == "passed":
        result.review_decision = "allow"
        result.summary = "图片识别及隐私检查通过，未触发已配置的拦截强度。"
    return document, result
