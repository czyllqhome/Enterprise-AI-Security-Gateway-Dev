"""Local privacy/safety gate must finish before any remote file review."""
import logging
import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from itertools import chain

from ..schemas.file_review import FileReviewHit, FileReviewResult
from ..schemas.file_review_runtime import ExtractedSegmentPayload
from ..schemas.guardrail import GuardrailScanResult
from ..schemas.pii import PiiConfig, FilePiiResult, PiiFinding
from ..schemas.rule_policy import RulePolicy
from .guardrails.presidio_scanner import text_windows, model_versions
from .guardrails.business_sensitive_scanner import match_custom_business
from .attachment_integrity import review_policy_hash
from ..core.config import get_settings

logger = logging.getLogger(__name__)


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
    pii_config: PiiConfig | None = None, business_review=None, rule_policy: RulePolicy | None = None,
    *, batch_office: bool = False,
):
    result = review_local_segments(document, guardrails, enabled_scanners, db, pii_config, checkpoints,
                                   rule_policy, batch_office=batch_office)
    if result.review_decision == "block" or result.pii_result.status != "passed":
        return result
    if checkpoints and business_reviewer is not None:
        business_reviewer.checkpoint_store = checkpoints
    business = business_review() if business_review else (business_result or business_reviewer.review(document))
    business.pii_result = result.pii_result
    return business


@dataclass
class _ScanGroup:
    rows: list[ExtractedSegmentPayload] = field(default_factory=list)
    content: str = ""
    # Each span in the inference input points back to an original row and column offset.
    spans: list[tuple[int, int, ExtractedSegmentPayload, int]] = field(default_factory=list)

    def append(self, row, length, shared_start=None):
        if self.rows:
            self.content += "\n"
        start = len(self.content)
        self.content += row.text[:length]
        self.spans.append((start, start + length, row, 0))
        if shared_start is not None:
            self.spans.append((shared_start, shared_start + len(row.text) - length, row, length))
        self.rows.append(row)

    def project(self, start, end):
        for base, stop, row, offset in self.spans:
            left, right = max(start, base), min(end, stop)
            if left < right:
                yield row, left - base + offset, right - base + offset, left != start or right != end


def _numbered_body(row: ExtractedSegmentPayload) -> str:
    number, sep, body = row.text.partition(" | ")
    if (sep and re.fullmatch(r"[1-9][0-9]{0,5}", number)
            and row.location == f"{row.sheet_name}!Row {int(number) + 1}"):
        return body
    return ""


def _scan_groups(segments: Iterable[ExtractedSegmentPayload]):
    """Bound each inference, without truncating rows or joining different worksheets."""
    group = _ScanGroup()
    numbered_sheet = None
    previous_body = ""
    body_start = None
    for row in segments:
        spreadsheet = row.source_kind == "table" and row.sheet_name is not None
        if not spreadsheet or (group.rows and group.rows[0].sheet_name != row.sheet_name):
            if group.rows:
                yield group
            group = _ScanGroup()
            previous_body = ""
            numbered_sheet = None
        if not spreadsheet:
            single = _ScanGroup()
            single.append(row, len(row.text))
            yield single
            continue
        if row.location == f"{row.sheet_name}!Row 1":
            header = row.text.partition(" | ")[0].strip().casefold()
            numbered_sheet = row.sheet_name if header in {"序号", "行号", "no.", "no", "#"} else None

        # Only reuse an exact, adjacent duplicate after an explicitly numbered
        # first column. Include every ordinal and keep checking whole original
        # rows for keywords. Never substitute the compact form for model input.
        body = _numbered_body(row) if row.sheet_name == numbered_sheet else ""
        shared = body_start if body and body == previous_body else None
        length = len(row.text) if shared is None else len(row.text) - len(body)
        if group.rows and (len(group.rows) >= 128 or len(group.content) + 1 + length > 800
                           or (len(group.rows) >= 16 and shared is None)):
            yield group
            group = _ScanGroup()
            shared = None
            length = len(row.text)
        group.append(row, length, shared)
        previous_body = body
        if shared is None:
            body_start = len(group.content) - len(body)
    if group.rows:
        yield group


def _inference_groups(groups, batch_office):
    """Look ahead only for short, single-window Office groups. Never join their contents."""
    if not batch_office:
        for group in groups:
            yield [group]
        return
    pending = []
    for group in groups:
        if len(group.content) > 256 or not group.content.strip():
            if pending:
                yield pending
                pending = []
            yield [group]
            continue
        pending.append(group)
        if len(pending) == 4:
            yield pending
            pending = []
    if pending:
        yield pending


def review_local_segments(
    document, guardrails, enabled_scanners, db, pii_config, checkpoints, rule_policy=None,
    *, deferred_segments: Iterable[ExtractedSegmentPayload] = (), batch_office: bool = False,
):
    config = pii_config or PiiConfig()
    file_policy = (rule_policy or RulePolicy()).for_original_file()
    scanners = list(dict.fromkeys("pii" if name == "privacy_filter" else name
                                  for name in enabled_scanners if name not in {"business_sensitive", "deanonymize"}))
    pii = FilePiiResult(engine=config.engine,
                        models=model_versions() if config.engine == "presidio" else {"model": "openai/privacy-filter"},
                        config_fingerprint=review_policy_hash(scanners, pii_config=config, rule_policy=file_policy))
    result = FileReviewResult(pii_result=pii)
    if "pii" not in scanners:
        result.summary = "PII scanning must be enabled before an original file can be sent."
        pii.failed_locations.append("PII scanner disabled")
        return result
    # A repeated row or table cell needs its own coordinates, but the same
    # detector inputs only need to be evaluated once within this review.
    cache = {}
    seen_hits = set()
    # Office exposes the same text through document objects and raw package
    # XML. Still scan both, but don't count the same exact value twice.
    visible = Counter()
    seen_spans = set()
    # Personal keywords are already matched against the entire segment.
    safety_policy = file_policy.model_copy(update={"personal_business_rules": ()})

    def duplicate(segment, kind, value):
        key = (kind, value)
        if segment.source_kind != "package_xml":
            visible[key] += 1
        elif visible[key] and re.fullmatch(
            r"word/(?:document|header\d+|footer\d+)\.xml|xl/(?:worksheets/sheet\d+|sharedStrings)\.xml|ppt/slides/slide\d+\.xml",
            segment.location,
        ):
            visible[key] -= 1
            return True
        return False

    def add_hit(hit):
        key = (hit.location, hit.category)
        if key not in seen_hits and len(result.hits) < 30:
            result.hits.append(hit)
            seen_hits.add(key)

    def check_keywords(segment):
        location = segment.location
        # Run local terms before model access, even alongside PII. Matching the
        # entire segment also covers keywords straddling a tokenizer boundary.
        custom = match_custom_business(segment.text, file_policy)
        if custom:
            result.contains_business_sensitive = True
            result.risk_level = "high"
            result.confidence = 1
            for category in custom.categories:
                if category.name not in result.categories:
                    result.categories.append(category.name)
                if duplicate(segment, category.name, category.matched_text):
                    continue
                add_hit(FileReviewHit(category=category.name, risk_level="high",
                                      masked_text=mask_excerpt(category.matched_text), location=location))

    safety_blocked = False
    count = 0
    chunk_limit = get_settings().pii_file_max_chunks
    # The regular cache holds post-processed hits. Prefetch only the underlying
    # independent model outputs, keeping file-name exemptions and offsets local.
    batch_office = batch_office and bool({"prompt_injection", "ban_topics"}.intersection(scanners))
    prefetched: dict[str, GuardrailScanResult] = {}

    def ordered_groups():
        nonlocal batch_office
        groups = _scan_groups(chain(document.segments, deferred_segments))
        for batch in _inference_groups(groups, batch_office):
            prefetched.clear()
            if batch_office and len(batch) > 1 and count + len(batch) <= chunk_limit:
                texts = list(dict.fromkeys(g.content for g in batch
                    if (g.rows[0].location == "Original filename", g.content) not in cache))
                if len(texts) > 1:
                    try:
                        scans = guardrails.scan_file_batch(
                            texts, enabled_scanners=scanners, pii_config=config, rule_policy=safety_policy,
                        )
                        if len(scans) != len(texts) or any(
                            scan.original_text != text or scan.degraded_scanners
                            for scan, text in zip(scans, texts)
                        ):
                            raise ValueError("Unexpected local batch results.")
                        prefetched.update(zip(texts, scans))
                    except Exception:
                        # Retry every window independently. Normal fail-closed
                        # handling below still applies to unavailable scanners.
                        logger.warning("Office batch unavailable. Retrying individual windows.")
                        batch_office = False
            yield from batch

    for group in ordered_groups():
        rows = group.rows
        if count >= chunk_limit:
            pii.failed_locations.append("Local PII scan chunk limit exceeded.")
            break
        for row in rows:
            check_keywords(row)
        content = group.content
        location = rows[0].location
        if len(rows) > 1:
            # A safety classifier has no offsets. Report the range, not a fictitious exact row.
            location += "–" + rows[-1].location.rsplit("!Row ", 1)[-1]
        for offset, text in text_windows(content):
            if not text.strip():
                continue
            if count >= chunk_limit:
                pii.failed_locations.append("Local PII scan chunk limit exceeded.")
                break
            count += 1
            key = (location == "Original filename" and text == content, text)

            def evaluate():
                scan = prefetched.get(text)
                if scan is None:
                    scan = guardrails.scan_text(text, enabled_scanners=scanners, db=db,
                                                strict_mode=False, pii_config=config, rule_policy=safety_policy)
                entities = scan.entities
                if key[0] and entities:
                    entities = [e for e in entities if not _is_series_label(text, e)]
                safety = [name for name, triggered in (
                    ("bancode", scan.bancode_triggered),
                    ("prompt_injection", scan.prompt_injection_triggered),
                    ("ban_topics", scan.ban_topics_triggered),
                ) if triggered]
                return {
                    "private": bool(entities) or (scan.has_sensitive_data and not scan.entities),
                    "blocked": bool(safety),
                    "safety": safety,
                    "degraded": scan.degraded_scanners,
                    "findings": [dict(type=e.type, masked=e.masked, start=e.start, end=e.end, source=e.source)
                                 for e in entities],
                }

            try:
                value = cache.get(key)
                if value is None:
                    # v2 stores offsets relative to the window and no locations.
                    value = checkpoints.run(
                        "privacy_v2", f"{location}:{offset}", text.encode(), evaluate,
                        lambda value: value, lambda value: value,
                        lambda value: bool(value["private"] or value["blocked"] or not value["degraded"]),
                    ) if checkpoints else evaluate()
                    if not value["degraded"]:
                        cache[key] = value
                for item in value["findings"]:
                    start, end = item["start"] + offset, item["end"] + offset
                    for row, left, right, partial in group.project(start, end):
                        span = (row.location, left, right, item["type"])
                        if span in seen_spans:
                            continue
                        seen_spans.add(span)
                        if duplicate(row, item["type"], row.text[left:right]):
                            continue
                        pii.findings.append(PiiFinding(
                            type=item["type"], masked="***" if partial else item["masked"], source=item["source"],
                            location=row.location, start=left, end=right,
                        ))
                for scanner in value["safety"]:
                    add_hit(FileReviewHit(category=f"safety:{scanner}", risk_level="high", location=location))
                if value["private"]:
                    pii.status = "blocked"
                safety_blocked = safety_blocked or value["blocked"]
                if value["degraded"]:
                    pii.failed_locations.extend(row.location for row in rows)
            except Exception:
                pii.failed_locations.extend(row.location for row in rows)
    pii.hit_count = len(pii.findings)
    if not document.coverage_complete or not document.segments:
        pii.failed_locations.extend(document.coverage_issues or ["Original content coverage is not verified."])
    pii.failed_locations = list(dict.fromkeys(pii.failed_locations))
    result.failed_locations = pii.failed_locations.copy()
    if pii.status != "blocked" and not pii.failed_locations and not safety_blocked:
        pii.status = "passed"
    if pii.status == "blocked" or safety_blocked or result.contains_business_sensitive:
        result.review_decision = "block"
        result.risk_level = "high"
        result.summary = ("文件含有个人身份信息或敏感凭据，请修改后重新上传；当前文件不能发送。"
                          if pii.status == "blocked" else "命中自定义商务规则，请修改原文件后重新上传。"
                          if result.contains_business_sensitive else "文件命中安全规则，请修改后重新上传。")
        return result
    if pii.failed_locations:
        result.summary = "Original-file privacy/safety review is incomplete; no original file may be transmitted."
        return result
    return result


def mask_excerpt(text: str) -> str:
    """Show a short identifying fragment without exposing whole terms or numbers."""
    value = "".join(text.split())
    if not value:
        return ""
    if len(value) <= 2:
        return "***"
    def visible(part):
        return re.sub(r"[^a-zA-Z\u3400-\u9fff]", "*", part)
    width = 2 if len(value) >= 8 else 1
    return visible(value[:width]) + "***" + visible(value[-width:])
