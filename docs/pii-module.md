# PII 双引擎更新与部署说明

## 实现范围

- 管理员在扫描器页面全局切换 Presidio / Privacy Filter，默认 Presidio。保存前预热目标模型，失败时保留当前配置。
- Presidio 使用本地 `en_core_web_sm` 和 `zh_core_web_sm`，结合结构化实体识别器；原 Privacy Filter 保留。两种方案均复用公共正则、实体归一化和脱敏逻辑。
- 聊天继续使用脱敏预览与确认发送。扫描记录及日志记录实际引擎，历史空字段保持兼容。
- 文件与图片先完成本地 PII 检查，再执行商务敏感审核。命中后展示脱敏后的实体和位置，必须修改本地文件并重新上传，不能确认或重试绕过。
- 文件名、正文、可提取元数据、Office 隐藏内容及嵌入图像、PDF 和图片 OCR 均纳入检查。提取不完整、OCR 失败、超出处理上限时不放行。
- 每次保存引擎配置生成新版本，旧聊天预览、附件审核凭证及断点失效，即使切换回原引擎也需要重新检查。

## 部署步骤

在 `backend/` 执行：

```powershell
uv sync --group dev --link-mode=copy
uv run alembic upgrade head
uv run python -m scripts.prepare_scanner_assets --pii-engine all
```

资产准备命令用于部署阶段，可能下载模型。Presidio 请求处理阶段只加载已安装模型，不自动下载；Privacy Filter 保持 `PRIVACY_FILTER_AUTO_DOWNLOAD=false`，提前准备本地权重和 tokenizer 缓存。

新迁移 `20261022_0001_pii_engines` 增加扫描记录的 PII 计数和元数据字段，将旧扫描器 ID `privacy_filter` 转为逻辑 ID `pii`，保留启停状态。代码兼容旧 ID 入参。已有数据库必须先迁移，再启动新服务。

文件检查默认最多处理 512 个本地文本分块，可通过 `PII_FILE_MAX_CHUNKS` 调整；超过限制视为检查不完整。准备完整的本地 PaddleOCR 资源；需要版面渲染的 Office 文件还需配置 `OFFICE_CONVERTER_PATH`。缺少这些资源时相关文件会被阻止发送。

在 `frontend/` 执行 `npm install` 和 `npm run build`，随后按现有方式启动或发布前后端。管理员进入扫描器页确认实际引擎、模型及可用状态。

## 验证

```powershell
# backend/
uv run pytest
uv run python -m scripts.benchmark_pii --engine presidio
uv run python -m scripts.benchmark_pii --engine privacy_filter

# frontend/
npm test
npm run build
```

自动化覆盖引擎切换失败、管理员权限、旧配置兼容、实体偏移、队列上限、策略版本失效、附件先本地后外部审核、命中和不完整结果阻断、迁移及前端交互。

本地已验证 Presidio 2.2.358、spaCy 3.8.14，以及两个 3.8.0 小模型；原 Privacy Filter 真实权重也完成验证。仓库自带六条合成样本仅用于冒烟测试，不能代表生产识别率。生产上线前需使用业务脱敏样本评估误报和漏报，并验证部署机器上的真实 OCR / Office 渲染链路。

本次代码开发未对运行中的 PostgreSQL 执行迁移，也未更新已部署服务。
