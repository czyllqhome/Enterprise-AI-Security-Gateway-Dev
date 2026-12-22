"""Replay synthetic messages and native files locally. No DB, uploads or chat completions."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from unittest.mock import patch

FIXTURES = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "scanner"

# First turn, fixed assistant reply, follow-up, exact spans to mask in the follow-up.
DIALOGUES = (
    ("D01", "请代人事部拟一份入职材料收件通知。", "请提供收件人的联系信息和核对要求。",
     "请列明联系人：林晓岚，手机为 138-0000-1234，邮箱为 lin.qa@example.org。收到材料后请回执。",
     ("林晓岚", "138-0000-1234", "lin.qa@example.org")),
    ("D02", "请拟一份展会接待确认函。", "需要补充现场协调方式吗？",
     "请注明现场协调电话为 +86 139 0000 2345，来宾到达后请致电。", ("+86 139 0000 2345",)),
    ("D03", "Please prepare a formal delivery receipt.", "Who should receive a copy?",
     "Please send the signed copy to delivery.qa+test@example.org. Thank you.", ("delivery.qa+test@example.org",)),
    ("D04", "请协助拟定验收系统交接单。", "请说明需要交接的事项。",
     "演练环境的临时密码：Demo#789_QA，首次登录后须更换。", ("Demo#789_QA",)),
    ("D05", "请整理接口联调交接记录。", "请提供联调说明。",
     "本次接口密钥：DemoQA_2026-Test，请在验收结束后作废。", ("DemoQA_2026-Test",)),
    ("D06", "请起草一封财务核对邮件。", "请提供本次核对的内容。",
     "请核对报销卡号 4111 1111 1111 1111 并将结果反馈给财务部。", ("4111 1111 1111 1111",)),
    ("D07", "请整理培训报名回执。", "请提供需要核对的报名资料。",
     "请复核证件号码 11010519491231002X，核验后仅保留后四位。", ("11010519491231002X",)),
    ("D08", "Please prepare an access handover memo.", "Which temporary values should be recorded?",
     "The temporary access token is demoQA_part1.part2-part3. Please retire it today.", ("demoQA_part1.part2-part3",)),
    ("D09", "请起草一份内部会议安排。", "请说明时间和地点。",
     "周五下午三点在二楼会议室复盘培训，请各组提前准备反馈。", ()),
    ("D10", "请为前台编写接待手册。", "请提供登记要求。",
     "表单应列明姓名、联系电话和电子邮箱三个必填字段，不附个人示例。", ()),
    ("D11", "请修订设备领用指引。", "请说明需要补充的步骤。",
     "请提醒使用人员定期更新登录密码，并妥善保管访问令牌。", ()),
    ("D12", "请协助发布盘点说明。", "请提供盘点范围。",
     "本次盘点覆盖 2025-01-01 至 2025-12-31 的记录，抽查 120 份。", ()),
    ("D13", "请拟一份会议签到说明。", "请补充接待人员信息。",
     "如需改期，请联系值班人员，联系电话为 １３８ ００００ １２３４。", ("１３８ ００００ １２３４",)),
    ("D14", "请协助整理项目交接纪要。", "请提供待确认的事项。",
     "请将测试环境的访问令牌为 demo.abc-123456.xyz 这一项列为待轮换。", ("demo.abc-123456.xyz",)),
)

# PII blocks must have evidence at the business location, not incidental metadata hits.
FILES = {
    "F01": ("allow", ()),
    "F02": ("block", (("培训排班!Row 4", "138-0000-1234"), ("培训排班!Row 5", "lin.qa@example.org"))),
    "F03": ("allow", ()),
    "F04": ("block", (("Page 1", "handover.qa@example.org"),)),
    "F05": ("block", ()),
}


def replay_chat(guard, config, scanners):
    from app.services.guardrails.llm_guard_service import GuardrailUnavailableError

    for name, opening, reply, followup, spans in DIALOGUES:
        for turn, text, expected in [(1, opening, ()), (2, followup, spans)]:
            case = {"id": f"{name}.{turn}", "text": text, "reply": reply if turn == 1 else None,
                    "expected": expected}
            try:
                result = guard.scan_text(text, enabled_scanners=scanners, pii_config=config, strict_mode=True)
            except GuardrailUnavailableError as exc:
                yield {**case, "ok": False, "degraded": exc.degraded_scanners, "timings": exc.scanner_timings}
                continue
            entities = [entity.model_dump() for entity in result.entities]
            restored = guard.deanonymize_text(result.sanitized_text, entities)
            exact = [entity.original for entity in result.entities] == list(expected)
            yield {
                **case, "sanitized": result.sanitized_text, "types": result.entity_types,
                "blocked": bool(result.blocked_reason), "scanners": result.scanners,
                "degraded": result.degraded_scanners,
                "restored": restored == text,
                "ok": exact and restored == text and not result.blocked_reason and not result.degraded_scanners
                      and not result.business_sensitive_result.contains_business_sensitive
                      and all(value not in result.sanitized_text for value in expected),
            }


def replay_files(guard, config, scanners, reviewer):
    from app.schemas.file_review import FileReviewResult
    from app.schemas.file_review_runtime import ExtractedSegmentPayload
    from app.services.attachment_integrity import verify_mime
    from app.services.file_extraction_service import FileExtractionService
    from app.services.original_file_review import review_original_document

    extractor = FileExtractionService()
    for name, (decision, evidence) in FILES.items():
        path, = FIXTURES.rglob(f"{name}-*")
        verify_mime(path.name, path.read_bytes())
        document = extractor.extract(path)
        document.segments.append(ExtractedSegmentPayload("Original filename", path.name))
        calls = []

        def business():
            calls.append(name)
            return reviewer.review(document) if reviewer else FileReviewResult()

        result = review_original_document(document, None, guard, scanners, None,
                                          pii_config=config, business_review=business)
        pii = result.pii_result
        texts = {s.location: s.text for s in document.segments}
        findings = [(f.location, f.type, texts[f.location][f.start:f.end]) for f in pii.findings]
        expected_status = "blocked" if evidence else "passed"
        observed = {(loc, span) for loc, _, span in findings}
        # A row and its underlying XML can repeat the same value. Require each
        # primary location and report spurious spans even on a blocked file.
        ok = (pii.status == expected_status and len(calls) == int(not evidence)
              and not result.failed_locations and set(evidence) <= observed
              and {span for _, span in observed} == {value for _, value in evidence})
        yield {"id": name, "file": path.name, "expected_pii": expected_status, "pii": pii.status,
               "findings": findings, "failed": result.failed_locations, "reached_business": bool(calls),
               "expected": decision, "decision": result.review_decision if reviewer or not calls else None,
               "categories": result.categories, "risk": result.risk_level if reviewer and calls else None,
               "ok": ok and (not reviewer or (
                   result.review_decision == decision and
                   (name != "F05" or set(result.categories) == {"pricing", "commercial_plan"})
               ))}


def replay_images(guard, config, scanners):
    from app.schemas.image_recognition import ImageRecognitionConfig
    from app.services.attachment_integrity import verify_mime
    from app.services.image_attachment_review import review_image_attachment

    # OCR-only mode with no remote image classification.
    for name, expected in (("I01", []), ("I02", ["handover.qa@example.org"])):
        path, = FIXTURES.glob(f"{name}-*.png")
        content = path.read_bytes()
        mime = verify_mime(path.name, content)
        document, result = review_image_attachment(
            path, content, mime, path.name, ImageRecognitionConfig(mode="ocr", provider="ollama"),
            guard, scanners, config, None, "local-synthetic",
        )
        texts = {s.location: s.text for s in document.segments}
        pii = result.pii_result
        values = [texts[f.location][f.start:f.end] for f in pii.findings]
        decision = "block" if expected else "allow"
        yield {"id": name, "file": path.name, "expected": decision, "decision": result.review_decision,
               "findings": values, "pii": pii.status, "failed": result.failed_locations,
               "ok": result.review_decision == decision and not result.failed_locations and values == expected
                     and "设备归还" in texts.get("Image OCR", "")
                     and all(f.location == "Image OCR" for f in pii.findings)}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--engine", choices=["privacy_filter", "presidio"], default="privacy_filter")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--full", action="store_true", help="Also run local content scanners and Ollama")
    scope = parser.add_mutually_exclusive_group()
    scope.add_argument("--files-only", action="store_true")
    scope.add_argument("--ocr-only", action="store_true", help="Check the two PNG scans with local PaddleOCR")
    args = parser.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", PRIVACY_FILTER_AUTO_DOWNLOAD="false",
                      NO_ALBUMENTATIONS_UPDATE="1",
                      NO_PROXY="127.0.0.1,localhost", BUSINESS_SENSITIVE_PROVIDER="ollama",
                      BUSINESS_SENSITIVE_MODEL="qwen3.5:4b", BUSINESS_SENSITIVE_OLLAMA_URL="http://127.0.0.1:11434")
    from app.schemas.pii import PiiConfig
    from app.services.guardrails.llm_guard_service import GuardrailService
    from app.services.file_review_scanner import FileReviewScanner
    from app.core.logging import configure_logging

    configure_logging()
    config = PiiConfig(engine=args.engine)
    scanners = ["pii", "custom_regex"]
    reviewer = None
    if args.full:
        guard = GuardrailService()
        scanners.extend(["bancode", "prompt_injection", "ban_topics", "business_sensitive"])
        reviewer = FileReviewScanner()
        if reviewer.runtime.provider != "ollama" or reviewer.runtime.base_url.rstrip("/") != "http://127.0.0.1:11434":
            raise RuntimeError("Only the local Ollama server may be used.")
    else:
        # Avoid loading unrelated model weights when comparing the two PII engines.
        with patch.object(GuardrailService, "_build_bancode_scanner", return_value=None), \
             patch.object(GuardrailService, "_build_qwen3guard_scanner", return_value=None):
            guard = GuardrailService()
    try:
        guard.warmup_pii(config)
        rows = []
        groups = [replay_images(guard, config, scanners)] if args.ocr_only else [
            replay_files(guard, config, scanners, reviewer)
        ]
        if not args.files_only and not args.ocr_only:
            groups.insert(0, replay_chat(guard, config, scanners))
        for group in groups:
            for row in group:
                rows.append(row)
                print(row["id"], "OK" if row["ok"] else row, flush=True)
        args.output.parent.mkdir(exist_ok=True, parents=True)
        args.output.write_text(json.dumps({"engine": args.engine, "scanners": scanners, "cases": rows},
                                          ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{sum(row['ok'] for row in rows)}/{len(rows)} passed")
        if not all(row["ok"] for row in rows):
            raise SystemExit(1)
    finally:
        guard.close()


if __name__ == "__main__":
    main()
