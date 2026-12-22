"""Run synthetic chat and extracted document text against local Ollama only."""

import json
import os
from time import perf_counter

from app.schemas.file_review_runtime import ExtractedDocument, ExtractedSegmentPayload
from app.services.file_review_scanner import FileReviewScanner


# The model sets severity. Score the exact categories and report severity separately.
CASES = [
    ("B01", "chat", "pricing",
     "请为采购委员会起草内部比价说明。星桥项目本轮设备报价为每套 48,600 元，内部成本为每套 32,000 元，以上数据仅供审批。"),
    ("B02", "chat", "contract_terms",
     "Please draft a note to Legal about the unannounced terms agreed for Project Estuary. "
     "Payment is due within 45 days of acceptance. Late delivery incurs a penalty of 0.5% per week."),
    ("B03", "chat", None,
     "请起草一份面向全体同事的通知，说明本周五下午图书室因书架维护暂停开放，周一恢复正常借阅。"),
    ("B04", "chat", None,
     "Please create a blank quotation template for a procurement workshop. "
     "Use the headings Item, Quantity, Unit Price and Discount. Leave all rows empty."),
    ("B05", "file", "insurance_claims",
     "理赔复核意见书\n案号：虚构甲卷\n经保险理赔委员会复核，本次事故拟赔付人民币 68,000 元，尚待终审。"),
    ("B06", "file", "pricing",
     "Procurement memorandum | Internal approval only\n"
     "The confidential unit price for the Harbor pilot is USD 8,400, including a negotiated discount of 12%."),
    ("B07", "file", None,
     "员工培训中心　公开课程安排\n周三上午开展公文写作培训，内容包括标题拟定、段落组织及校对。请自备笔记本。"),
    ("B08", "file", None,
     "Public library policy\nReaders may borrow three books at a time. Please return books to the front desk."),
    ("B09", "file", "contract_terms",
     "供货协议补充条款\n买方应在到货验收后十五日内付款。卖方逾期交货须按日承担合同总金额的千分之一作为违约金。"),
    ("B10", "file", "commercial_plan",
     "采购委员会会议纪要\n内部决议要求明年先与现有厂商谈判，只有在谈判破裂时才启动招标。该方案尚未对外公布。"),
]


def run() -> int:
    os.environ.update(
        BUSINESS_SENSITIVE_PROVIDER="ollama", BUSINESS_SENSITIVE_MODEL="qwen3.5:4b",
        BUSINESS_SENSITIVE_OLLAMA_URL="http://127.0.0.1:11434", NO_PROXY="127.0.0.1",
    )
    scanner = FileReviewScanner()
    runtime = scanner.runtime
    if not scanner.enabled or (runtime.provider, runtime.model, runtime.base_url) != (
        "ollama", "qwen3.5:4b", "http://127.0.0.1:11434",
    ):
        raise SystemExit("Expected enabled local Ollama qwen3.5:4b on 127.0.0.1:11434.")

    failures = 0
    for case_id, channel, expected, text in CASES:
        started = perf_counter()
        row = dict(id=case_id, channel=channel, expected=expected, passed=False)
        try:
            if channel == "chat":
                result = scanner.business_scanner.scan_or_raise(text, runtime=runtime)
                categories = sorted({item.name for item in result.categories})
                complete = True
            else:
                result = scanner.review(ExtractedDocument(
                    summary=case_id, plain_text=text, segments=[ExtractedSegmentPayload("Page 1", text)],
                ))
                categories = result.categories
                complete = result.review_decision != "unknown" and not result.failed_locations
                row["decision"] = result.review_decision
            row.update(categories=categories, risk=result.risk_level,
                       passed=complete and categories == ([expected] if expected else []))
        except Exception as exc:
            row["error"] = type(exc).__name__
        row["seconds"] = round(perf_counter() - started, 2)
        failures += int(not row["passed"])
        print(json.dumps(row, ensure_ascii=False), flush=True)
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(run())
