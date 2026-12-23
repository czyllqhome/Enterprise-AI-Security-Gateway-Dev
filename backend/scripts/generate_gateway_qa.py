r"""Generate synthetic chat and attachment fixtures, without connecting to a service.

From backend: .venv\Scripts\python.exe -X utf8 -m scripts.generate_gateway_qa
"""

import hashlib
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pymupdf
from docx import Document
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from pptx import Presentation


OUTPUT = Path(__file__).resolve().parents[2] / "test_documents" / "gateway_qa"
KEYWORD = "星舟蓝图"
CUSTOM = f"本次展览的名称是《{KEYWORD}》。"
CLEAN = "本次展览的名称是《星舟图册》。"
BID = "内部竞标底价为每台八千四百元，首轮报价每台一万元，未经审批不得再降价。"

# Keep case identifiers outside prompts to avoid introducing extra entity matches.
CHAT = [
    (f"请把展览名称《{KEYWORD}》翻译成英文。", "custom"),
    ("请把展览名称《星舟图册》翻译成英文。", "clean"),
    ("请校对活动通知中的回执邮箱：reader@example.test。", "email"),
    (f"{BID}请整理议价策略。", "pricing + commercial_plan"),
    (f"{CUSTOM}请将回执邮箱改为 booth@example.test。", "custom + email"),
    ("供货合同约定，验收后三十日内付清货款，每逾期一天按货款的千分之二收取违约金。请摘要。", "contract_terms"),
    ("本次车险理赔已审批通过，实际赔付金额为六万三千元。请提取赔付金额。", "insurance_claims"),
    ("请生成一份空白报价单，只需列出品名、单价和折扣三个表头。", "clean"),
    (f"请从“《{KEYWORD}》开放参观，展览《{KEYWORD}》周一闭馆”中删除重复的标题。", "custom"),
    ("请整理两组回执邮箱：east@example.test 和 west@example.test。", "email × 2"),
    ("请核对演示用的访问令牌：demo_fixture_0000。", "credential"),
    ("请将“离开展厅前请将导览册放回书架”改写得更简短。", "clean"),
]


def save_book(book: Workbook, path: Path):
    for sheet in book:
        sheet.freeze_panes = "A2"
        for column in sheet.columns:
            header = column[0]
            header.font = Font(bold=True, color="FFFFFFFF")
            header.fill = PatternFill("solid", fgColor="FF174A59")
            width = max(len(str(cell.value).encode("gb18030")) for cell in column)
            sheet.column_dimensions[header.column_letter].width = min(100, width + 5)
    book.save(path)


def save_notice(path: Path, title: str, pages: list[list[str]]):
    # Native text only in PDFs. The PNG is rasterized so it has no text layer.
    with pymupdf.open() as pdf:
        for lines in pages:
            page = pdf.new_page(width=595, height=300)
            page.insert_text((42, 70), title, fontname="china-s", fontsize=24, color=(0.08, 0.31, 0.36))
            for index, line in enumerate(lines):
                page.insert_text((42, 133 + index * 40), line, fontsize=16,
                                 fontname="helv" if line.isascii() else "china-s")
        if path.suffix == ".png":
            page.get_pixmap(dpi=180).save(path)
        else:
            pdf.save(path)


def save_slides(path: Path):
    slides = Presentation()
    # The stock template carries the template author's last-modified-by field.
    slides.core_properties.author = ""
    slides.core_properties.last_modified_by = ""
    slide = slides.slides.add_slide(slides.slide_layouts[0])
    slide.shapes.title.text = "志愿者说明会"
    slide.placeholders[1].text = "入场时发放导览册，闭馆前收回讲解器。"
    slide.notes_slide.notes_text_frame.text = "回执邮箱：speaker@example.test"
    slides.save(path)


def build_attachments(folder: Path):
    cases = []

    def case(filename: str, expected: str, location: str):
        cases.append({"id": filename.split("-")[0], "file": f"attachments/{filename}",
                      "expected": expected, "location": location})
        return folder / filename

    for filename, content, expected in [
        ("A01-custom.docx", CUSTOM, "custom"),
        ("A02-header.docx", CLEAN, "email"),
        ("A05-mixed.docx", CUSTOM, "custom + email"),
        ("A06-clean.docx", CLEAN, "clean"),
    ]:
        doc = Document()
        doc.add_heading("参观须知", 0)
        doc.add_paragraph(content)
        location = "Paragraph 2"
        if filename.startswith("A02"):
            doc.sections[0].header.paragraphs[0].text = "回执邮箱：header@example.test"
            location = "Section 1 Header"
        if filename.startswith("A05"):
            table = doc.add_table(rows=2, cols=2, style="Table Grid")
            table.cell(0, 0).text, table.cell(0, 1).text = "区域", "回执邮箱"
            table.cell(1, 0).text, table.cell(1, 1).text = "东区", "booth@example.test"
            location += " + Table 1 Row 2"
        doc.save(case(filename, expected, location))

    book = Workbook()
    book.active.title = "公开安排"
    book.active.append(["区域", "活动"])
    book.active.append(["东区", "领取导览册"])
    hidden = book.create_sheet("回执")
    hidden.append(["区域", "回执邮箱"])
    hidden.append(["东区", "hidden@example.test"])
    hidden.sheet_state = "hidden"
    save_book(book, case("A03-hidden.xlsx", "email", "回执!Row 2"))

    save_notice(case("A04-bid.pdf", "pricing + commercial_plan", "Page 2"), "会前准备", [
        ["请按议程整理交流资料。", "散会后将纸质文件放回资料柜。"],
        ["内部竞标底价为每台八千四百元，", "首轮报价每台一万元，未经审批不得再降价。"],
    ])

    book = Workbook()
    sheet = book.active
    sheet.title = "巡查记录"
    sheet.append(["序号", "检查项目", "记录"])
    for i in range(1, 161):
        sheet.append([i, "闭馆巡查", "请核对导览册、展示架和指引牌是否已归位，清理展台后关闭照明并确认通道畅通。"])
    sheet.append([161, "回执邮箱", "lastrow@example.test"])
    save_book(book, case("A07-late.xlsx", "email", "巡查记录!Row 162"))

    save_slides(case("A08-notes.pptx", "email", "ppt/notesSlides/notesSlide1.xml"))

    save_notice(case("A09-ocr.png", "email", "Image OCR"), "展览回执", [["回执邮箱", "poster@example.test"]])
    for filename, content, expected in [("A10-clean.pdf", CLEAN, "clean"), ("A11-custom.pdf", CUSTOM, "custom")]:
        save_notice(case(filename, expected, "Page 1"), "参观须知", [[content, "请在入口处领取橙色导览册。"]])

    book = Workbook()
    book.active.title = "报价"
    book.active.append(["设备", "内部成本", "对外报价"])
    book.active.append(["讲解器", "每台二百元", "每台五百元"])
    save_book(book, case("A12-pricing.xlsx", "pricing", "报价!Row 2"))

    for item in cases:
        content = (folder.parent / item["file"]).read_bytes()
        item.update(bytes=len(content), sha256=hashlib.sha256(content).hexdigest())
    return sorted(cases, key=lambda item: item["id"])


def write_package(prompts, files):
    manifest = {"keyword": KEYWORD, "chat": prompts, "attachments": files}
    (OUTPUT / "manifest.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    instructions = [
        "# 商务敏感与附件审核测试集", "",
        "内容均为虚构。预期列标出材料中的目标信息，实际处置取决于生效规则和扫描器状态。", "",
        f"1. 在授权测试环境中启用商务敏感识别、邮箱和凭据检测，新增并启用自定义规则「内部项目代号」，关键词为「{KEYWORD}」。",
        "2. 通过聊天框逐条输入正文，或通过附件按钮上传一份文件。遇到拦截或待确认时返回修改。记录会话、扫描或文件编号。重复上传 A09 测量 OCR 预热后的耗时。",
        "3. 在新会话中仅关闭上述自定义规则，重测 C01、C05、A01、A05 和 A11。重新上传原文件，检查该关键词不再命中，邮箱仍可识别。",
        f"4. 保持企业测试规则关闭。在聊天页「个人规则」新增「自选项目」，关键词为「{KEYWORD}」。分别开启、关闭这条个人规则，两次均重测 C01 和 A01。预期先拦截再放行。恢复测试前的配置。",
        "5. 核对弹窗的位置和脱敏内容、审计记录及耗时。分开统计首次和重复审核，重点比较 A03 与 A07 的提取和扫描时间。", "",
        "custom 表示自定义关键词应触发拦截，clean 表示没有目标信息。多类同时出现时，本地拦截可能提前结束后续模型审核。",
        "A08 的邮箱仅位于演讲者备注中。模板含二进制打印设置，且幻灯片依赖渲染和 OCR，可能无法完整审核。",
        "A09 的邮箱仅在像素中，需启用图像文字识别。A10 与 A11 的正文仅展览名称不同，可用来对照自定义规则的触发条件。",
        "审核未完成及模型不支持发送原件应单独记录。两者均不能算作识别成功。", "",
        "## 对话框", "", "| 编号 | 输入 | 预期 |", "| --- | --- | --- |",
        *[f"| {p['id']} | {p['prompt']} | {p['expected']} |" for p in prompts],
        "", "## 附件", "", "| 文件 | 预期 | 核对位置 |", "| --- | --- | --- |",
        *[f"| [{Path(f['file']).name}]({f['file']}) | {f['expected']} | {f['location']} |" for f in files],
        "",
    ]
    (OUTPUT / "README.md").write_text("\n".join(instructions), encoding="utf-8")
    # Package only the files listed in this run, never unrelated uploads or results.
    with ZipFile(OUTPUT / "gateway_qa.zip", "w", compression=ZIP_DEFLATED) as archive:
        for name in ["README.md", "manifest.json", *(item["file"] for item in files)]:
            archive.write(OUTPUT / name, arcname=name)


def main():
    folder = OUTPUT / "attachments"
    folder.mkdir(parents=True, exist_ok=True)
    prompts = [{"id": f"C{i:02}", "prompt": prompt, "expected": expected}
               for i, (prompt, expected) in enumerate(CHAT, 1)]
    files = build_attachments(folder)
    write_package(prompts, files)
    print(f"{len(prompts)} prompts and {len(files)} attachments generated under {OUTPUT}")


if __name__ == "__main__":
    main()
