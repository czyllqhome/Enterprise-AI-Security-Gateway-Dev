"""Local privacy/safety gate must finish before any remote file review."""
import re

from ..schemas.file_review import FileReviewResult
from ..schemas.pii import PiiConfig, FilePiiResult, PiiFinding
from .guardrails.presidio_scanner import text_windows, model_versions
from .attachment_integrity import review_policy_hash
from ..core.config import get_settings


# Short series codes on administrative documents can be tagged as an
# account (prefix) or date (entire filename) by the local privacy model.
_SERIES_DOCUMENT = re.compile(
    r"(?P<code>[A-Z]{1,4}[0-9]?[A-Z]{1,4}[-_][A-Z]{1,3}[0-9]{1,3})[-_]"
    r"[\u4e00-\u9fff]{2,24}(?:通知|回执|公示|排班表|授权书|通告|议程|纪要)\.(?i:pdf|docx|xlsx|pptx)"
)


def _is_series_label(filename, entity):
    if entity.source != "privacy_filter" or set(entity.sources) - {"privacy_filter"}:
        return False
    match = _SERIES_DOCUMENT.fullmatch(filename)
    if not match or re.search(r"账号|账户|卡号|工号|学号|密码|证件|生日|出生|[〇零一二三四五六七八九十]+[年月日]", filename):
        return False
    span = (entity.start, entity.end)
    return (
        (entity.type == "ACCOUNT_NUMBER" and span == match.span("code"))
        or (entity.type == "PRIVATE_DATE" and span == match.span())
    )


def review_original_document(
    document, business_reviewer, guardrails, enabled_scanners, db, visual_reviewer=None,
    checkpoints=None, business_result: FileReviewResult | None = None,
    pii_config: PiiConfig | None = None, business_review=None,
):
    result = review_local_segments(document, guardrails, enabled_scanners, db, pii_config, checkpoints)
    if result.pii_result.status != "passed":
        return result
    if checkpoints and business_reviewer is not None:
        business_reviewer.checkpoint_store = checkpoints
    business = business_review() if business_review else (business_result or business_reviewer.review(document))
    business.pii_result = result.pii_result
    return business


def review_local_segments(document, guardrails, enabled_scanners, db, pii_config, checkpoints):
    config = pii_config or PiiConfig()
    scanners = list(dict.fromkeys("pii" if name == "privacy_filter" else name
                                  for name in enabled_scanners if name not in {"business_sensitive", "deanonymize"}))
    pii = FilePiiResult(engine=config.engine,
                        models=model_versions() if config.engine == "presidio" else {"model": "openai/privacy-filter"},
                        config_fingerprint=review_policy_hash(scanners, pii_config=config))
    result = FileReviewResult(pii_result=pii)
    if "pii" not in scanners:
        result.summary = "PII scanning must be enabled before an original file can be sent."
        pii.failed_locations.append("PII scanner disabled")
        return result
    safety_blocked = False
    count = 0
    chunk_limit = get_settings().pii_file_max_chunks
    for segment in document.segments:
        if count >= chunk_limit:
            pii.failed_locations.append("Local PII scan chunk limit exceeded.")
            break
        for offset, text in text_windows(segment.text):
            if not text.strip():
                continue
            if count >= chunk_limit:
                pii.failed_locations.append("Local PII scan chunk limit exceeded.")
                break
            count += 1
            location = segment.location

            def evaluate():
                scan = guardrails.scan_text(text, enabled_scanners=scanners, db=db,
                                            strict_mode=False, pii_config=config)
                entities = scan.entities
                if location == "Original filename" and text == segment.text and entities:
                    entities = [e for e in entities if not _is_series_label(text, e)]
                return {
                    "private": bool(entities) or (scan.has_sensitive_data and not scan.entities),
                    "blocked": scan.bancode_triggered or scan.prompt_injection_triggered or scan.ban_topics_triggered,
                    "degraded": scan.degraded_scanners,
                    "findings": [PiiFinding(type=e.type, masked=e.masked, location=location,
                                             start=e.start + offset, end=e.end + offset, source=e.source).model_dump()
                                 for e in entities],
                }

            try:
                value = checkpoints.run(
                    "privacy", f"{location}:{offset}", text.encode(), evaluate,
                    lambda value: value, lambda value: value,
                    lambda value: bool(value["private"] or value["blocked"] or not value["degraded"]),
                ) if checkpoints else evaluate()
                pii.findings.extend(PiiFinding.model_validate(item) for item in value["findings"])
                if value["private"]:
                    pii.status = "blocked"
                safety_blocked = safety_blocked or value["blocked"]
                if value["degraded"]:
                    pii.failed_locations.append(location)
            except Exception:
                pii.failed_locations.append(location)
    unique = {(f.location, f.start, f.end, f.type): f for f in pii.findings}
    pii.findings = list(unique.values())
    pii.hit_count = len(pii.findings)
    if not document.coverage_complete or not document.segments:
        pii.failed_locations.extend(document.coverage_issues or ["Original content coverage is not verified."])
    pii.failed_locations = list(dict.fromkeys(pii.failed_locations))
    result.failed_locations = pii.failed_locations.copy()
    if pii.status == "blocked" or safety_blocked:
        result.review_decision = "block"
        result.summary = ("文件含有个人身份信息或敏感凭据，请修改后重新上传；当前文件不能发送。"
                          if pii.status == "blocked" else "Original file contains blocked safety findings.")
        return result
    if pii.failed_locations:
        result.summary = "Original-file privacy/safety review is incomplete; no original file may be transmitted."
        return result
    pii.status = "passed"
    return result
