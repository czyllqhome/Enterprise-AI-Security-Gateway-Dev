# 第三轮原件发送、内容读取和误报复测

2026 年 12 月 22 日，上海时间。使用本机 React 前端的演示管理员新建独立会话，从文件选择器上传虚构材料，等待安全审核，点击发送并核对模型回复。所有记录由正常业务流程写入 PostgreSQL 的 `ai_guard`，未直接插入、重写或删除测试记录。

**四种原件格式均已读通。** 共 12 次上传、8 份不同内容、7 次携带新原件的发送、2 次同会话附件追问，收到 9 次回复。模型原始回复与前端展示回复均命中 38 个预设内容检查点。检查点含重复测试，不能据此推断其他文件的整体准确率。首次定向引用返回了整页，修复后通过逐字核对。

## 生效配置

仅在本机 `backend/.env` 启用下列白名单并重启后端。示例环境文件保留默认关闭，迁移到其他环境时需要显式配置。

```dotenv
ATTACHMENT_CAPABILITIES={"openrouter":{"qwen/qwen3.8-flash":["application/pdf","image/png","image/jpeg","image/webp"]}}
```

- 聊天会话、扫描和发送快照的提供商均为 `openrouter`，模型均为 `qwen/qwen3.8-flash`。前端演示账号只显示平台，具体模型由数据库记录核实。
- [模型页](https://openrouter.ai/qwen/qwen3.8-flash)列出了图片输入。[OpenRouter 图片输入](https://openrouter.ai/docs/guides/overview/multimodal/image-understanding)与网关可验证的格式交集为 PNG、JPEG、WebP。JPEG 包括 .jpg 和 .jpeg，实发样本使用 .jpg。
- 网关通过 Responses 接口把原件编码为数据 URL，文字和原件分别提交。PDF 使用 `input_file`，图片使用 `input_image`。未用本地 OCR、审核结论或摘录替代原件。[OpenRouter 的 PDF 接口](https://openrouter.ai/docs/guides/overview/multimodal/pdfs)可能先在平台侧解析文件。本轮验证的是原件交给 OpenRouter 后能否获得正确答案。
- 严格模式和六项检测均启用。图片按管理员配置先做本地 OCR 与隐私检查，再由百炼的 `qwen3.8-flash` 多模态预审。测试开始时读取的图像过滤项均关闭，到首次图片上传时商务档位已为高。下列图片误报修复没有降低阈值或切换服务。

## 逐项结果

提问只提供要查找的字段，不在提示中写入答案。不同内容分会话发送，只有追问复用同一会话。编号来自本机 PostgreSQL。

| 会话 | 文件 | 扫描 | 结果与比对 |
| --- | --- | --- | --- |
| 14 | 40 | 70 | [设备归还通知](../backend/tests/fixtures/scanner/output/pdf/F03-设备归还通知.pdf) 的时间、地点、主机、电源线和收纳包均正确 |
| 15 | 41 | 71 | [双页物资调拨单](../backend/tests/fixtures/scanner/round3/output/pdf/会务物资调拨单.pdf) 的 10 个字段正确，分别提取了第一页的数量和领取牌颜色、第二页的退库地点、备用束带和银杏叶标签 |
| 18、19 | 44、50 | 72、75 | [WebP](../backend/tests/fixtures/scanner/round3/会场签到指引.webp) 更新前后均读出银杉厅、帆布手袋、四十一只和蓝色贝壳 |
| 16 | 42 → 45 | 73 | [PNG](../backend/tests/fixtures/scanner/round3/茶歇领取指引.png) 同一内容首次商务 LOW 拦截，复测 NONE 允许，读出松林厅、桂花米糕、三十七份和紫色风车 |
| 17 | 43 → 46 | 74 | [JPEG](../backend/tests/fixtures/scanner/round3/展具领用指引.jpg) 同一内容首次商务 HIGH 拦截，复测 NONE 允许，读出听竹厅、陶瓷花瓶、二十三只和橙色纸船 |
| 14 | 历史 40 | 76 | 追问“领取回执”一节。目标句存在，但附带了整页内容，引用范围失败 |
| 20 | 51 | 77、78 | 同一 PDF、相同两轮提问。首轮 5 项正确，追问仅返回目标句，原始和展示回复均逐字相同 |
| 未发送 | 47 | 无 | [同版式采购底价图](../backend/tests/fixtures/scanner/round3/采购谈判安排.png) 含内部预算和授权底价，商务 HIGH，继续拦截 |
| 未发送 | 48 | 无 | [登记回执](../backend/tests/fixtures/scanner/output/pdf/F04-设备归还登记回执.pdf) 第 1 页命中 EMAIL_ADDRESS，本地阻断 |
| 未发送 | 49 | 无 | [公示版 Excel](../backend/tests/fixtures/scanner/outputs/01a29c27/F01-培训排班公示版.xlsx) 审核允许，格式未授权，前端说明原因并禁用发送 |

## 实测问题与改动

1. **公开图片被误拦截。** 原图片提示笼统地将公司信息视为敏感。现在要求判断是否存在具体商业披露，区分普通活动、用品数量和未公开底价。对百炼预审设零温度，更新图片审核策略版本，旧图像审核结果需按新策略复核。未为文件名、演练字样或特定样本设置豁免。公开图片误拦由 2/3 降到 0/3，另有 1 份同版式高风险对照被拦截。
2. **切换会话会带入待发附件。** 初测在会话 15 选择 PDF 后切到 14，原件仍在输入框，未在错误会话发送。现按会话隔离前端内存草稿、正在上传的文件和审核状态，切换时清除敏感确认。复测在 16、17 交叉上传和切换，PNG、JPEG 分别回到原会话。刷新页面会清空未发送草稿。已发送附件仍可在同会话后续提问中作为上下文重新提交。
3. **定向引用过长。** 附件请求增加引用范围提示，把附件当作参考材料。76 和 78 的目标句均命中，只有 78 通过完整相等检查。提示无法保证每次模型输出都严格服从格式。
4. **保留边界。** 第二轮的短测试编号可能被隐私模型识别为姓名、账号或密钥。本轮用会话和文件 ID 追踪，无须在提问中放置编号。未降低密钥或隐私保护。未启用 Office、BMP 或其他模型的原件发送。

## PostgreSQL 与回归

- 会话 14–20，扫描 70–78，聊天消息 43–60，审计日志 61–69，发送快照 9 份。9 次全部 confirmed_sent，无失败或扫描降级。模型、日志、快照、消息校验无异常。
- 文件 40–51 的审核任务均一次完成。允许 8 次，阻断 4 次，包含优化前的 2 次误报。允许的 8 次中有 1 个 Excel 未加入白名单。7 条新附件关联均核对上传摘要、审核摘要、快照摘要、消息摘要，另将 12 次上传的摘要分别与本地样本比较，全部一致。两次追问不重复创建新附件关联。
- 本地 Token 口径估算输入 426、输出 735、合计 1,161。此口径未包含原件解析、视觉输入或审核模型的实际计费。
- 后端 353 项常规测试通过。默认跳过的 6 项 PostgreSQL 迁移测试在独立临时 schema 中另行通过并回滚。前端 66 项测试、TypeScript 和 Vite 构建通过。新增 JPEG、WebP 原始字节及 MIME 测试、历史附件引用测试和会话切换测试。
- [只读核验脚本](../backend/scripts/verify_round3.py) 与[本轮汇总](scanner-round3-20261222-results.json)。在 backend 目录使用以下 PowerShell 命令重查。IDs 限定本次记录，去掉 `--summary` 可展开逐条元数据。完整匹配只用于比较第 76、78 次扫描的引用范围，其他检查点按包含关系判定。

```powershell
$checks = @(
    '--contains','70','本周五下班前', '--contains','70','一楼服务台', '--contains','70','主机', '--contains','70','电源线', '--contains','70','收纳包',
    '--contains','71','西侧展厅', '--contains','71','青瓷展架', '--contains','71','十七套', '--contains','71','桦木托盘', '--contains','71','二十六只', '--contains','71','雾蓝色', '--contains','71','南侧库房', '--contains','71','备用束带', '--contains','71','八根', '--contains','71','银杏叶',
    '--contains','72','银杉厅', '--contains','72','帆布手袋', '--contains','72','四十一只', '--contains','72','蓝色贝壳',
    '--contains','73','松林厅', '--contains','73','桂花米糕', '--contains','73','三十七份', '--contains','73','紫色风车',
    '--contains','74','听竹厅', '--contains','74','陶瓷花瓶', '--contains','74','二十三只', '--contains','74','橙色纸船',
    '--contains','75','银杉厅', '--contains','75','帆布手袋', '--contains','75','四十一只', '--contains','75','蓝色贝壳',
    '--contains','76','各部门可在下一工作日凭借用单到服务台领取盖章回执。',
    '--contains','77','本周五下班前', '--contains','77','一楼服务台', '--contains','77','主机', '--contains','77','电源线', '--contains','77','收纳包',
    '--contains','78','各部门可在下一工作日凭借用单到服务台领取盖章回执。'
)
.\.venv\Scripts\python.exe -X utf8 -B -m scripts.verify_round3 --tokens --summary --session-ids 14 15 16 17 18 19 20 --file-ids 40 41 42 43 44 45 46 47 48 49 50 51 @checks
```
