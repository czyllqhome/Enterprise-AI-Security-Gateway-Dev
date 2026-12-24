import hashlib
import io
import json
from pathlib import Path
import zipfile

from ..core.config import get_settings
from ..schemas.pii import PII_RULES_VERSION, PiiConfig
from ..schemas.rule_policy import MODERATION_RULES_VERSION, RulePolicy
from ..schemas.image_recognition import ImageRecognitionConfig
from .guardrails.presidio_scanner import model_versions


IMAGE_FORMATS = {"image/png": "PNG", "image/jpeg": "JPEG", "image/bmp": "BMP", "image/webp": "WEBP"}


def sha256(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def review_policy_hash(enabled_scanners: list[str], business_config: dict[str, str] | None = None,
                       pii_config: PiiConfig | None = None, image_config: ImageRecognitionConfig | None = None,
                       rule_policy: RulePolicy | None = None, *, mime_type: str = "") -> str:
    settings = get_settings()
    # Includes model/threshold/cache configuration; only the hash is persisted.
    config = settings.model_dump(mode="json")
    relevant = {k: v for k, v in config.items() if k.startswith((
        "file_review_", "file_ocr_", "privacy_filter_", "qwen3guard_", "business_sensitive_", "pii_",
    ))}
    if image_config is not None:
        # Version the visual classifier independently from PDF and Office review.
        # OCR-only checkpoints now store a classification without a transcription.
        # Do not reuse approvals or checkpoint payloads from the old response schema.
        key = "image_recognition_ocr_v3" if image_config.mode == "ocr" else "image_recognition_v2"
        relevant[key] = image_config.model_dump(mode="json")
        # Image OCR and transcriptions also run local custom business checks.
        custom = (rule_policy or RulePolicy()).model_dump(
            include={"custom_business_rules", "personal_business_rules", "business_revision"}, exclude_defaults=True,
        )
        if custom:
            relevant["image_business_policy"] = custom
    else:
        # Invalidate pre-batching Office approvals/checkpoints only. PDF and
        # image approvals do not depend on Office inventory semantics.
        if mime_type.startswith("application/vnd.openxmlformats-officedocument."):
            relevant["office_inventory_version"] = 2
        if "ban_topics" in enabled_scanners:
            relevant["moderation_rules_version"] = MODERATION_RULES_VERSION
        moderation = (rule_policy or RulePolicy()).for_original_file().model_dump(exclude_defaults=True)
        if moderation:
            relevant["rule_policy"] = moderation
    pii_config = pii_config or PiiConfig()
    return sha256(json.dumps({"version": 4, "scanners": sorted(set("pii" if s == "privacy_filter" else s for s in enabled_scanners)), "config": relevant,
                              "pii": pii_config.model_dump(), "pii_rules": PII_RULES_VERSION,
                              "pii_models": model_versions() if pii_config.engine == "presidio" else {},
                              "business_runtime": business_config or {}},
                             sort_keys=True, ensure_ascii=True).encode())


def current_file_review_policy(settings_service, mime_type: str, owner_id: int | None = None) -> str:
    image_config = settings_service.get_saved_image_recognition_config() if mime_type.startswith("image/") else None
    return review_policy_hash(settings_service.get_enabled_scanners(), settings_service.get_business_sensitive_config(),
                              settings_service.get_pii_config(), image_config, settings_service.get_rule_policy(owner_id),
                              mime_type=mime_type)


def verify_mime(filename: str, content: bytes) -> str:
    """Validate the original container, never convert or rewrite its bytes."""
    extension = Path(filename).suffix.lower()
    if extension == ".doc":
        raise ValueError("Legacy .doc files are not supported. Save the document as .docx or PDF and upload it again.")
    if extension == ".pdf":
        import fitz
        try:
            with fitz.open(stream=content, filetype="pdf") as document:
                if not content.startswith(b"%PDF-") or document.needs_pass or document.page_count == 0:
                    raise ValueError("Encrypted, empty or invalid PDF.")
        except Exception as exc:
            raise ValueError("Unreadable PDF file.") from exc
        return "application/pdf"
    office = {
        ".docx": ("word/document.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.document"),
        ".xlsx": ("xl/workbook.xml", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
        ".pptx": ("ppt/presentation.xml", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    }
    if extension in office:
        required, mime = office[extension]
        try:
            with zipfile.ZipFile(io.BytesIO(content)) as archive:
                names = set(archive.namelist())
                if required not in names or "[Content_Types].xml" not in names:
                    raise ValueError("Office content does not match the extension.")
                if sum(entry.file_size for entry in archive.infolist()) > 200 * 1024 * 1024:
                    raise ValueError("Office expanded content exceeds the review limit.")
        except zipfile.BadZipFile as exc:
            raise ValueError("Unreadable Office file.") from exc
        return mime
    image_mime = "image/" + ("jpeg" if extension == ".jpg" else extension[1:])
    if image_mime in IMAGE_FORMATS:
        from PIL import Image
        try:
            with Image.open(io.BytesIO(content)) as image:
                if image.format != IMAGE_FORMATS[image_mime]:
                    raise ValueError("Image content does not match the extension.")
                image.verify()
        except Exception as exc:
            raise ValueError("Unreadable image or mismatched extension.") from exc
        return image_mime
    raise ValueError("Original file type is not supported.")
