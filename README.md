# Enterprise AI Security Gateway

## 本地 Docker 数据库

在仓库根目录运行 `docker compose up -d --wait`，通过 `docker compose ps` 查看状态，使用 `docker compose stop` 停止。PostgreSQL 18 监听 `127.0.0.1:55433`，数据保存在卷 `ai-security-gateway_pgdata`。请勿使用 `down -v`，该操作会删除数据卷。

仅在全新环境且没有现有卷时，先运行 `python backend/scripts/init_compose_db.py`，将生成的 `.gateway-db/database.env` 中的连接配置写入 `backend/.env`，再启动容器和后端。初始化脚本不迁移已有数据。请妥善保管 `.gateway-db/` 下的凭据与备份，不要提交或共享。多个工作树默认共用同一 Compose 项目和卷。

PII 模块支持 Presidio 与原 Privacy Filter 全局切换；文件先进行本地 PII 检查，命中后必须修改并重新上传。部署迁移与模型准备见 [PII 双引擎说明](docs/pii-module.md)。

Microsoft 企业及个人账号登录已支持管理员预授权，保留原账号密码登录。启用前须执行数据库迁移并配置微软应用，详见 [Microsoft 登录配置与验收](docs/microsoft-login.md)。

企业 AI 安全网关演示/原型项目，用于在企业使用大模型前提供统一的身份认证、模型接入、安全扫描、敏感信息脱敏、审计日志和管理监控能力。

当前项目拆分为两个本地服务：

- 后端 API：FastAPI，默认运行在 `http://127.0.0.1:8002`
- 前端应用：React + Vite，默认运行在 `http://127.0.0.1:5173`

后端根路径 `/` 只返回服务元数据，不承载产品 UI；实际产品界面由 `frontend/` 下的 React 应用提供。

## 当前项目状态

- 已实现 JWT 登录、管理员鉴权、用户管理和默认管理员初始化。
- 已实现用户聊天、会话管理、聊天预扫描、一次性扫描凭证和流式确认发送流程。
- 已实现敏感信息识别、脱敏占位、提示注入检测、限制主题检测、源代码阻断和商务敏感内容扫描。
- 已实现 OpenAI、阿里云百炼/Qwen、OpenRouter、AWS Bedrock 和 Ollama 模型提供商配置，并支持添加兼容 OpenAI Chat Completions 的第三方聊天平台。
- 已实现管理员控制台、扫描器开关/严格模式、扫描性能统计、审计日志、Token Usage 估算和 14 天趋势统计。
- 已实现附件上传、原件哈希与 MIME 校验、OpenRouter 图片/PDF 多模态商务敏感审核、Office 快速文字提取，以及基于 PostgreSQL 持久任务和单元断点的异步原件审核。
- 文件提取、OCR 和视觉识别结果只用于本工具的安全与隐私审核；业务模型接收用户 Prompt 与审核通过的原文件，不会接收自动拼接的提取正文或审核摘要。
- 后端应用运行时数据库统一使用 PostgreSQL 和 Alembic 迁移，不支持将 SQLite、SQL Server、MySQL 等数据库用于开发或生产运行；启动时仍保留 `Base.metadata.create_all` 与兼容性补字段逻辑。
- 后端单元测试为提高隔离性和执行速度，部分使用进程内 SQLite；这些测试数据库不会进入应用运行路径。前端已配置 Vitest、Testing Library 和 jsdom，用于登录回调、用户删除及日志界面测试；尚未配置自动化 E2E 测试。
- 仓库中仍保留 `backend/app/static/` 旧静态页面资源，但主线前端已经迁移到 `frontend/`。

## 聊天会话与消息导航

新会话默认显示“新对话”。首个问题确认发送后，系统先截取已脱敏的提问作为标题，回复完成后再尝试用本机 Ollama 概括主题。标题生成只读取首问，最多取 512 个字符，不读取文件或助手回复。命中商务敏感的首问使用“商务内容咨询”。原有的“用户名 · Chat N”会话在列表和详情中显示首问短标题，自定义标题保留。

标题服务复用 `BUSINESS_SENSITIVE_OLLAMA_URL`，只接受本机回环地址。`SESSION_TITLE_MODEL` 默认使用 `qwen3.5:4b`，设为空可关闭模型概括。`SESSION_TITLE_TIMEOUT_SECONDS` 默认 12 秒。模型不可用时保留首问短标题，用户可以继续聊天。

在输入框中粘贴截图或图片可直接上传，每次一张，沿用附件审核和原件发送限制。聊天记录超过一屏后，右侧按提问顺序显示编号。悬停或用键盘聚焦可预览问题，点击编号跳转，点击下箭头回到最新消息。查看前文时，后续生成的内容不会把视图拉回底部。

## AI 治理总览与策略配置

管理首页 `/admin` 顶部展示六项输入检测规则。将鼠标悬停在卡片上，或使用 Tab 聚焦，即可查看识别范围、当前强度和已排除的类别。点击可固定详情，按 Esc 可关闭。卡片展示当前策略覆盖范围，风险分布统计历史命中记录。

### 检测规则

在 `/admin/scanners` 中，安全检查总开关和严格模式即时生效。编辑「文本过滤策略」后点击「保存过滤策略」，更换 PII 引擎或调整其置信度后点击「保存 PII 方案」。两处可分别保存。

「商务敏感规则」集中管理识别模型、内置类型和自定义关键词。模型与规则分别保存。自定义规则每页显示 5 条，超过一页时可以按规则名称、关键词或启用状态筛选。点击规则名称展开编辑，点击「完成编辑」可收起并保留草稿。翻页和筛选会保留修改。点击「保存商务规则」会一起保存所有页面的修改，对所有用户生效。

完整管理员可以在「商务敏感内容识别」选择「企业自定义微调模型」，填写已部署的模型 ID、Base URL 和 API 密钥。服务需兼容 OpenAI Chat Completions 和 JSON 对象输出。网关会在地址后追加 `/chat/completions`。远程地址需使用 HTTPS，本机回环地址可用 HTTP。保存后，该接口会接收商务审核所需的聊天文本及附件提取文本，独立于聊天平台列表和图像审核设置。

企业模型的密钥沿用 `API_KEY_ENCRYPTION_SECRET`。未配置时会明文存储，请先配置服务器加密再录入真实密钥。切换到其他平台时保留企业连接。再次使用同一地址时可留空沿用原密钥，更换地址需重新录入。演示管理员无法查看或设置企业连接。

「图像附件识别与过滤」中的百炼 [qwen3.8-flash](https://help.aliyun.com/zh/model-studio/qwen3-8-flash) 支持图片输入。仅 OCR 模式只发送提取的文字，关闭所有分类时跳过分类推理。仅多模态模式发送图片，组合模式还会附上 OCR 文字。远程图像模型仅在本地隐私预检通过后接收图片。模型能力提示来自平台规格，未列出的自定义部署需自行确认是否支持图片。

选择「导入关键词」可以向当前规则追加 UTF-8 文本。TXT 每行一个词，CSV 不含表头，每个单元格一个词。浏览器本地读取文件，跳过空项和重复词。单个文件最多 64 KB，每条规则最多 12 个关键词，每个词最多 64 字，共可配置 30 条规则。导入超限会保留原有内容。

| 检测项 | 可调范围 | 生效方式 |
| --- | --- | --- |
| 提示词注入 | 低、中、高，默认中 | 低档拦截明确特征或模型判定的越狱请求。中档还会拦截多项辅助信号，或模型判定有风险且存在辅助信号的请求。高档只需一项辅助信号即可拦截，误报可能增加。 |
| 个人信息 | 姓名、电话、邮箱、地址、身份证号、银行卡与账号、IP 地址、私人网址、私人日期 | 类别选择同时作用于聊天的 PII 和正则匹配。已关闭类别可能以原文发送给对话模型。凭据规则独立，商务检测仍先对已识别的全部个人信息脱敏。 |
| PII 识别强度 | Presidio 低 0.8、中 0.5、高 0.3 | 强度越高，最低置信度越低。阈值适用于聊天和附件。两种引擎均在本地运行，Privacy Filter 无可调置信度。IP 地址依赖 Presidio，私人网址和日期依赖 Privacy Filter。身份证号可由 Privacy Filter 或正则识别。 |
| 内容安全 | 自杀与自伤、武器与爆炸物、暴力行为指导、其他暴力行为、金融诈骗与洗钱、招聘与职场歧视、骚扰与威胁、歧视与辱骂、其他违法或不当行为 | 九类主题独立开关。即使某一类已关闭，同时命中的其他已选类别仍可阻止发送。 |

策略保存在现有的 `system_settings` 表中。更新后，相关的旧聊天预览须重新扫描。聊天类别豁免不适用于附件原件。文档审核采用提示词注入和主题策略，策略变更会使相关的文档审核结果失效。启用独立图像过滤的图片沿用图像类别配置。

### 模型与密钥

在页面顶部选择平台，下方显示对应的连接设置和模型设置。[内置平台图标及官方来源](frontend/src/assets/providers/README.md)随前端一起打包。

1. 在 `/admin/api-keys` 选择「添加第三方平台」，录入平台名称、唯一标识、接口根地址、Bearer 密钥和模型 ID，选定默认模型。地址示例为 `https://api.example.com/v1`，无需追加 `/chat/completions`。仅本机回环地址可用 HTTP。
2. 「测试连接」使用表单中的默认模型发送一条固定短消息，返回结果和耗时，可能产生少量调用费用。测试不保存草稿，也不使用用户聊天内容。内置 Ollama 和 Bedrock 分别使用各自的原生接口。
3. 保存后可在聊天页选择新平台。第三方聊天平台需要支持 OpenAI 兼容的流式响应。此功能不会自动将新平台用于商务审核或图像审核，也不会默认开放原件传输。
4. 同一接口地址下，留空密钥可保留已存值，修改地址需重新输入。清除密钥与删除平台分开确认。删除自定义平台后，原会话保留，需改选平台才能继续发送。

新增平台和策略均沿用现有表结构，本次改动无需额外数据库迁移。

## 历史更新（2026-09）

### 用户管理、登录与聊天界面

- 支持管理员预授权的 Microsoft 企业／个人账号登录，与本地账号密码登录并存。Microsoft 用户创建、身份绑定与回调配置见 [Microsoft 登录说明](docs/microsoft-login.md)。
- Users 增加删除按钮和确认弹窗；不能删除当前登录管理员。删除会清空登录凭据、移除 Microsoft 绑定、使旧令牌无法访问，并保留用户标识、历史聊天、文件和日志。已删除用户不再出现在管理列表，不能重新启用；原用户名保持占用。
- Logs 分为 Prompt 日志和用户管理日志。用户管理日志记录登录成功／失败、用户创建／删除及密码修改成功，支持按操作、结果、操作者／目标用户筛选和分页，不保存密码、令牌或授权码。
- 聊天页消息区独立滚动，底部输入框、附件入口和消息状态保持可见；管理员额外保留 Demo samples，普通用户不显示示例选择。长输入与附件详情限制高度，避免挤出输入区域。
- 新增迁移 `20260921_0002`（Microsoft 登录）和 `20260921_0003`（用户删除及管理日志）。后者兼容启动流程已创建的日志表，校验结构、保留数据并补齐缺失索引；不应通过 `alembic stamp head` 跳过实际迁移。
- 更新步骤与接口详情见 [用户管理日志说明](docs/user-management-audit.md)。

### 扫描、附件与模型接入

- 聊天扫描器改为并行执行，并为各扫描器设置独立超时、工作线程和总扫描截止时间；响应会返回总耗时及降级扫描器，管理员可通过 `GET /api/console/performance` 查看 p50、p95、p99、错误和超时指标。
- `POST /api/chat/preview` 会签发短时、一次性的 `scan_proof`。普通确认与流式确认都会校验用户、会话、输入摘要、附件和扫描器配置，防止绕过扫描、篡改内容或重复使用扫描结果。
- 新增 `POST /api/chat/confirm/stream`，以前端可逐段展示的 NDJSON 事件流返回模型输出；只有流式响应完整结束后才持久化消息，失败或客户端中断会记录发送失败状态。
- 新增扫描器严格模式：严格模式下，已启用扫描器不可用、报错或超时会按失败关闭策略阻止请求；管理端 `/admin/scanners` 可切换该模式。
- 新增 `GET /api/health/ready` 就绪检查，用于验证启用的扫描器和生产环境扫描凭证密钥；不满足条件时返回 `503`，原有 `GET /api/health` 继续作为存活检查。
- 文件审核由进程内临时后台任务升级为 PostgreSQL 持久队列，支持任务租约、`SKIP LOCKED` 并发领取、失败重试和进程重启后的过期任务恢复。单进程开发默认使用内嵌 worker，多实例部署应使用独立 worker。
- 上传接口限制请求大小并校验实际文件类型；文件审核不会静默截断长文档，模型或解析失败会得到 `unknown` 并禁止原件外发。
- 新增原件 SHA-256、审核策略版本、发送快照和消息附件关系；确认发送时重新校验权限、策略、原件字节与预览快照，重复确认不会重复调用模型。
- 图片/PDF 在选择 OpenRouter `qwen/qwen3.8-flash` 时先进行一次多模态商务敏感审核；现代 Office 使用本地原生文字提取，旧 `.doc` 不再支持，含未覆盖嵌入媒体的 Office 文件失败关闭。
- OpenAI 兼容适配器通过 Responses 文件输入发送原件；只有 `ATTACHMENT_CAPABILITIES` 明确允许的模型/MIME 组合才可启用，其他适配器拒绝附件且不降级为提取文字。
- 增加数据库连接池、聊天上下文 token/消息上限、会话查询上限和管理查询时间窗口，减少长会话和大数据量下的资源占用。
- LLM 客户端增加复用缓存，OpenAI 兼容接口、AWS Bedrock 和 Ollama 均支持流式输出。
- 新增扫描器资产预准备和基准脚本，部署前可提前准备本地 token 计数编码器，并验证 Qwen3Guard 实际运行设备及预热后的延迟。
- Qwen3Guard 默认模型为 `Qwen/Qwen3Guard-Gen-4B`；本地模型设备由 `LOCAL_MODEL_DEVICE=auto|cpu|cuda` 统一选择，各扫描器可单独覆盖。模型权重必须完整下载后再启动或执行基准。
- PaddleOCR 改用项目内独立的检测、识别和方向分类缓存目录，可清理截断的下载压缩包并自动重试一次；图片元数据改为稳定 JSON，避免浮点表示噪声误命中银行卡规则。
- 原件审核会保留部分扫描结果：确定的安全命中仍然阻断，而任一必要扫描器降级且没有确定命中时保持 `unknown`，禁止发送原文件。
- 阿里云百炼聊天模型加入 `qwen3.8-flash` 并移除 `qwen-plus`、`qwen3.6-plus`；Business Sensitive 百炼运行时切换为 `qwen3.8-flash`，已有旧配置会自动兼容。
- 审计日志现在记录每次用户 Prompt，并固化 `allowed`、`review` 或 `blocked` 处理结果；管理端和 `GET /api/logs` 均可按处理结果筛选，敏感内容仍只展示扫描后的脱敏版本。
- 新增 Alembic 迁移 `20260824_0002`、`20260824_0003`、`20260825_0004` 和 `20260911_0005`；升级代码后必须执行 `uv run alembic upgrade head`。
- 云部署 SOP 补充了前端、后端和数据库三层 AWS Security Group 规则，以及 Bedrock/外部模型、Ollama 和 PostgreSQL 的最小网络路径。

## 技术栈

### 后端

- Python `>=3.11,<3.12`
- FastAPI、Uvicorn、SQLAlchemy、Alembic
- pydantic-settings，读取 `backend/.env`
- JWT 认证，`passlib[bcrypt]` 密码哈希
- OpenAI Python SDK、AWS SDK，接入 OpenAI、Qwen、OpenRouter、AWS Bedrock 和 Ollama
- `llm-guard`、OpenAI Privacy Filter、Qwen3Guard、自定义中英文规则和本地/远端商务敏感扫描
- `python-docx`、`openpyxl`、`python-pptx`、`pymupdf`、`pillow`、`paddleocr`、`paddlepaddle`
- pytest、pytest-asyncio、httpx

### 前端

- Vite 6
- React 19
- TypeScript 5
- React Router 7
- lucide-react
- 全局样式入口：`frontend/src/styles.css`

### 数据库与本地模型

- 默认数据库：PostgreSQL，示例连接 `127.0.0.1:5432`
- 默认数据库名/用户：`ai_guard` / `ai_guard_user`
- 默认本地模型缓存：`backend/.model-cache/`
- PromptInjection 和 BanTopics 默认共用本地 `Qwen/Qwen3Guard-Gen-4B`
- 商务敏感扫描和文件审核默认依赖 Ollama `http://127.0.0.1:11434` 与模型 `qwen3.5:4b`
- 商务敏感扫描也可在管理端切换到阿里云百炼 `qwen3.8-flash`、OpenRouter `qwen/qwen3.8-flash`、AWS Bedrock 或企业自定义微调模型

## 目录结构

```text
.
├── README.md
├── AGENTS.md
├── docs/
│   └── cloud-deployment-sop.md
├── design md/
│   ├── Enterprise-AI-Security-Gateway-Dev-Plan.md
│   ├── attachment-understanding-development-plan.md
│   ├── dashboard_design.md
│   └── chat-sample功能说明.md
├── frontend/
│   ├── package.json
│   ├── vite.config.ts
│   ├── .env.example
│   └── src/
│       ├── main.tsx
│       ├── api/
│       ├── pages/
│       ├── state/AuthContext.tsx
│       ├── utils/format.ts
│       └── styles.css
└── backend/
    ├── README.md
    ├── ORIGINAL_ATTACHMENTS.md
    ├── pyproject.toml
    ├── uv.lock
    ├── .env.example
    ├── alembic.ini
    ├── alembic/
    ├── tests/
    └── app/
        ├── main.py
        ├── api/
        ├── core/
        ├── models/
        ├── schemas/
        ├── services/
        └── static/
```

## 环境要求

- Python `3.11`
- [uv](https://docs.astral.sh/uv/)
- Node.js 20+ 和 npm
- PostgreSQL 18 或兼容版本
- Ollama 和 `qwen3.5:4b`，用于默认商务敏感扫描和文件审核

## PostgreSQL 初始化

应用运行时仅支持 PostgreSQL。`DATABASE_URL` 必须使用 `postgresql+psycopg://` 驱动；仓库测试中出现的 `sqlite+pysqlite:///:memory:` 仅用于隔离单元测试，不是可部署配置。

使用 PostgreSQL 管理员账号连接：

```powershell
psql -U postgres -h 127.0.0.1 -p 5432
```

创建项目数据库和用户：

```sql
CREATE USER ai_guard_user WITH PASSWORD 'change-me-strong-password';
CREATE DATABASE ai_guard OWNER ai_guard_user ENCODING 'UTF8';
GRANT ALL PRIVILEGES ON DATABASE ai_guard TO ai_guard_user;
\c ai_guard
GRANT USAGE, CREATE ON SCHEMA public TO ai_guard_user;
```

验证项目用户可连接：

```powershell
psql -U ai_guard_user -h 127.0.0.1 -p 5432 -d ai_guard
```

## 后端配置与启动

在项目根目录复制环境变量示例：

```powershell
Copy-Item backend/.env.example backend/.env
```

修改 `backend/.env` 中的关键配置：

```env
DATABASE_URL=postgresql+psycopg://ai_guard_user:change-me-strong-password@127.0.0.1:5432/ai_guard
JWT_SECRET_KEY=replace-with-a-long-random-secret
API_KEY_ENCRYPTION_SECRET=replace-with-another-long-random-secret
SCAN_PROOF_SECRET=replace-with-at-least-32-random-bytes
SCANNER_STRICT_MODE=true
FILE_REVIEW_WORKER_MODE=embedded
ATTACHMENT_CAPABILITIES={}
FILE_REVIEW_VISION_MODEL=qwen3.5:4b
FILE_REVIEW_VISION_BASE_URL=http://127.0.0.1:11434
QWEN3GUARD_ENABLED=true
QWEN3GUARD_MODEL=Qwen/Qwen3Guard-Gen-4B
QWEN3GUARD_MODEL_PATH=
LOCAL_MODEL_DEVICE=auto
QWEN3GUARD_DEVICE=inherit
PRIVACY_FILTER_DEVICE=inherit
FILE_OCR_DEVICE=inherit
OFFICE_CONVERTER_PATH=
DEFAULT_ADMIN_USERNAME=admin
DEFAULT_ADMIN_PASSWORD=replace-with-a-strong-password
CORS_ORIGINS=http://127.0.0.1:5173
```

只有 `DEFAULT_ADMIN_PASSWORD` 非空，且配置的管理员用户不存在时，后端启动才会创建默认管理员。

安装依赖、执行迁移并准备扫描器资产：

```powershell
Set-Location backend
uv sync --group dev --link-mode=copy
uv run alembic upgrade head
uv run python scripts/prepare_scanner_assets.py
```

默认 Qwen3Guard 4B 使用三个 BF16 safetensors 分片，模型索引总大小约 8.82 GB。首次部署建议显式预下载；命令可续传已有的 `.incomplete` 文件：

```powershell
uv run python -c "from huggingface_hub import snapshot_download; snapshot_download(repo_id='Qwen/Qwen3Guard-Gen-4B', local_dir='.model-cache/qwen3guard/Qwen3Guard-Gen-4B')"
```

确认模型目录包含 `model-00001-of-00003.safetensors`、`model-00002-of-00003.safetensors` 和 `model-00003-of-00003.safetensors` 后，再启动服务或执行基准。项目当前使用 PyTorch CUDA 13.0；Windows GPU 运行需要 NVIDIA `580+` 驱动。驱动或显存条件不满足时，可先使用已验证的 CPU/0.6B 配置：

```env
QWEN3GUARD_MODEL=Qwen/Qwen3Guard-Gen-0.6B
QWEN3GUARD_MODEL_PATH=./.model-cache/qwen3guard/Qwen3Guard-Gen-0.6B
LOCAL_MODEL_DEVICE=cpu
QWEN3GUARD_DEVICE=inherit
```

对于 8 vCPU / 16 GiB 的 CPU-only EC2，建议同时将 Business Sensitive 切换到 OpenRouter、Qwen API 或 Bedrock，避免再常驻一个 Ollama 4B 模型；并设置 `QWEN3GUARD_WORKERS=1`、`FILE_REVIEW_CHUNK_WORKERS=1` 或 `2`。当前 BF16 Qwen3Guard 4B 权重约 8.82 GB，叠加约 5.2 GiB 的 Privacy Filter 权重、Python/PyTorch、OCR、数据库连接和操作系统内存后不具备可靠余量，因此不建议在 16 GiB 实例上与其他扫描器共同部署。0.6B CPU 配置是该规格的推荐起点。

可在部署前运行扫描器基准，检查 Qwen3Guard 实际设备和预热后的 p50/p95 延迟：

```powershell
uv run python scripts/benchmark_scanners.py --samples 5
```

## AWS 更新与数据库迁移

现网使用前端、后端和数据库三台 EC2。两端从 `codex/original-attachment-security` 检出同一已测试的提交，先在独立目录构建。发布步骤和回退命令分别见[前端部署与更新](docs/frontend-ec2-first-deploy-and-update.md)和[后端部署与更新](docs/aws-ubuntu-ec2-backend-deployment-and-update.md)。

1. 核对原有域名、TLS 证书、目标组和 API 基线，预构建同源前端。保留现有 DNS、监听器、代理和安全策略。
2. 按后端文档第 4 节在维护窗口内完成停写、备份、迁移和切换，检查 API 与独立审核进程。
3. 按前端文档第 3–5 节补充静态资源、原子替换首页，保留旧资源。用原域名验证登录、流式聊天和附件审核。

[单机部署示例](docs/aws-ubuntu-ec2-deployment-sop.md)和[通用三服务器示例](docs/cloud-deployment-sop.md)供其他环境参考。下列迁移命令适用于独立开发或测试环境。先确认 `backend/.env` 中的 `DATABASE_URL` 指向目标测试库。

```bash
cd /path/to/Enterprise-AI-Security-Gateway-Dev/backend
uv sync --group dev --link-mode=copy
uv run alembic upgrade head
uv run python scripts/prepare_scanner_assets.py
```

如果依赖和扫描器资产已经在部署流程中准备完成，可以只执行：

```bash
cd /path/to/Enterprise-AI-Security-Gateway-Dev/backend
uv run alembic upgrade head
```

`backend/alembic/env.py` 会读取 `backend/.env` 中的 `DATABASE_URL`，因此部署时应以环境文件或环境变量指向目标 PostgreSQL 实例，不要依赖 `backend/alembic.ini` 中的本地示例地址。

启动后端 API：

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8002 --reload
```

常用地址：

- 服务元数据：`http://127.0.0.1:8002/`
- API 文档：`http://127.0.0.1:8002/docs`
- 存活检查：`http://127.0.0.1:8002/api/health`
- 就绪检查：`http://127.0.0.1:8002/api/health/ready`

健康检查：

```powershell
Invoke-RestMethod http://127.0.0.1:8002/api/health
```

## 前端配置与启动

另开一个 PowerShell 窗口：

```powershell
Set-Location frontend
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
npm.cmd ci
npm run dev
```

前端示例配置使用 `VITE_API_BASE_URL=http://127.0.0.1:8002`。已有项目不要覆盖 `.env`；依赖未变化时可直接运行 `npm.cmd run dev`。Windows 的 `npm.cmd` 与 `npm` 功能相同，可避免 PowerShell 对 `npm.ps1` 的执行限制。

**本地地址必须与配置一致。** `localhost` 和 `127.0.0.1` 对浏览器是不同来源。若后端 `CORS_ORIGINS=http://localhost:5173`，请访问 `http://localhost:5173/login`，不要改用下面示例中的 `127.0.0.1`。前端 API 地址、后端 CORS 和 Microsoft 前后端回调地址应配套配置；修改 `.env` 后重启对应服务。

微软登录按钮仅在 `GET /api/auth/methods` 返回 `microsoft: true` 时显示。按钮未出现时，检查后端是否启动、Microsoft 配置是否有效，以及浏览器页面来源是否被 CORS 允许。

常用地址：

- 登录页：`http://127.0.0.1:5173/login`
- 用户聊天页：`http://127.0.0.1:5173/app/chat`
- AI 治理总览：`http://127.0.0.1:5173/admin`
- 用户管理：`http://127.0.0.1:5173/admin/users`
- 模型与密钥：`http://127.0.0.1:5173/admin/api-keys`
- 检测规则：`http://127.0.0.1:5173/admin/scanners`
- 系统配置：`http://127.0.0.1:5173/admin/configuration`
- Token Usage：`http://127.0.0.1:5173/admin/token-usage`
- 日志查看：`http://127.0.0.1:5173/admin/logs`

构建前端：

```powershell
npm run build
```

## 演示管理员

管理员可在「用户管理」创建本地或 Microsoft 账号时选择 **Admin (Demo)**，也可为已有账号分配此角色。角色值为 `admin_demo`，沿用现有角色字段，无需数据库迁移。

- 「模型与密钥」对两种管理员开放相同的管理功能。管理目录通过 `GET /api/providers?manage=true` 获取。密钥只显示掩码。管理操作在生产环境实际生效，该角色也可以更改账号角色，请只分配给可信管理员。
- Admin (Demo) 可调整个人信息检测开关和过滤类别，但无法查看或修改全局 PII 识别方案与置信度。检测规则接口对该角色返回 `pii_config: null`，修改方案的请求返回 403。
- 「检测规则」对演示管理员隐藏提供商、具体模型及关联运行详情。保存规则时保留原有绑定。聊天仍按平台选择，OpenRouter 使用 `qwen/qwen3.8-flash`，阿里云百炼使用 `qwen3.8-flash`，其他平台使用对应默认模型。历史会话保留原有配置。

## 平台、日志与附件审核

- 自定义平台支持兼容 OpenAI Chat Completions 的第三方或企业本地接口。填写基础地址和模型标识，选择默认模型。第三方平台需要密钥，企业本地接口可以免密。跨主机发送密钥需要 HTTPS。修改地址后需要重新填写原有密钥。删除前请先解除会话和规则的引用。内置平台保留，支持重置其配置。
- 管理日志和用户列表每页 20 条。支持按 Microsoft SSO 或账号密码筛选。检索条件在数据库分页前生效。
- 在 CPU 上批量审核 Office 时，Qwen3Guard 预先计算公开安全模板中固定部分的注意力键和值。每个批次逐行核对模板标记、填充和位置，使用独立的临时张量。模板不匹配或运行环境不支持时执行完整推理。不同附件之间不复用正文、模型结论或放行决定。保留逐段隐私检测、提示注入信号和边界判断的单独复核、审核完整性和发送前校验。
- 在隔离环境的 `backend/` 目录下，使用只读数据库连接运行 `python -m scripts.benchmark_office_windows --controls --phase-one A02-header.docx A03-hidden.xlsx`。只使用合成样本。命令对比启用和未启用模板预计算的批量路径，逐窗口核对模型输出及检测结果，任一不符即失败。

### 检测模型启动与常驻

- API 在开放服务前、独立审核进程在领取首个任务前完成本地模型预热。内嵌模式只预热一轮。旧的 `WORKER_PREWARM_LOCAL_SCANNERS` 开关不再生效。部署前准备好本地权重、进程内存和正在使用的本地 Ollama 服务。必需模型加载或推理失败会阻止相应进程启动，修复后重启。独立部署要同时检查 API 就绪响应和当前审核进程的 `Local model warmup complete role=worker` 日志。
- 各进程复用自己的检测器和已安装的隐私引擎。处理文件的进程额外预热 Office 批处理及 PaddleOCR，使用合成图执行检测、方向分类和文字识别。图片、Office 和 PDF 在同一专用线程复用一个 OCR 引擎。每次上传的文件仍独立识别和审核。
- 仅向回环地址上的本地 Ollama 发送合成测试输入。检测规则绑定的本地模型通过 `keep_alive=-1` 取消空闲过期，启动时通过 `/api/ps` 检查驻留。仅 OCR 且关闭全部分类过滤时，已保存的本地分类模型可选预热，缺失不影响 OCR。外部提供商不接收预热请求。改绑模型后重启 API 和审核进程以更新常驻列表。Ollama 重启或内存不足导致的模型驱逐仍可能触发重新加载，运维可用 `ollama ps` 核实。
- 对比 OCR 时，在 `backend/` 下用独立进程运行 `python -m scripts.benchmark_ocr_residency --baseline` 和 `python -m scripts.benchmark_ocr_residency --warm --expect-sha256 <基线输出的文本摘要>`。两次使用同一合成图，分别记录预热、首张和重复识别耗时。脚本禁止联网，需要提前准备本地 Paddle 权重。

## 用户管理更新后的验证

先停止旧版后端，在 `backend/` 执行：

```powershell
uv run alembic upgrade head
uv run alembic current
```

当前迁移头为 `20261223_0001 (head)`，为 `chat_sessions` 增加首问标题生成状态。迁移后重启后端。生产静态构建需将 `VITE_API_BASE_URL` 留空，由现有站点同源代理 `/api/`。

```powershell
# 在 backend/ 下运行相关回归测试
uv run pytest tests/test_user_management_audit.py tests/test_user_audit_migration.py tests/test_microsoft_auth.py tests/test_complete_prompt_logs.py

# 在 frontend/ 下运行
npm.cmd test
npm.cmd run build
```

可选 PostgreSQL 迁移测试：在后端终端设置 `$env:USER_AUDIT_TEST_POSTGRES = '1'` 后运行 `uv run pytest tests/test_user_audit_migration.py`。测试使用配置数据库中的随机隔离 schema，事务结束后回滚；运行账号需要创建 schema 权限。

## 核心 API

- `GET /api/auth/methods`
- `GET /api/auth/microsoft/login`
- `GET /api/auth/microsoft/callback`
- `POST /api/auth/microsoft/exchange`
- `POST /api/auth/change-password`
- `GET /api/admin/users`
- `POST /api/admin/users`
- `POST /api/admin/users/microsoft`
- `POST /api/admin/users/{user_id}/reset-password`
- `DELETE /api/admin/users/{user_id}`
- `GET /api/logs/user-management`

- `POST /api/auth/login`
- `GET /api/sessions`
- `POST /api/sessions/{session_id}/title` 由聊天页在确认回复返回 `session_title_pending=true` 时调用，无请求体，返回当前会话标题。
- `POST /api/chat/preview`
- `POST /api/chat/confirm`
- `POST /api/chat/confirm/stream`
- `GET /api/health/ready`
- `GET /api/console/summary`
- `GET /api/console/scanners`
- `PUT /api/console/scanners` 支持按需更新 `enabled_scanners`、`strict_mode` 和 `rule_policy`。策略可单独更新 `prompt_injection_sensitivity`、`disabled_pii_types` 或 `disabled_topics`，未提交的字段保持原值。
- `PUT /api/console/scanners/pii` 仅限 `admin` 更新 `engine` 和 `threshold`，通过本地引擎可用性检查后保存。
- `GET /api/console/performance`
- `GET /api/console/dashboard`
- `GET /api/console/token-usage` 按用户统计扫描输入与原始回复的本地估算值。用量明细的表头支持悬停、点击或键盘聚焦查看总量公式、输入输出来源和单次输入阈值。
- `GET /api/logs`（可用 `decision=allowed|review|blocked` 按处理结果筛选）
- `GET /api/providers`
- `POST /api/providers` 保存平台。新增时设置 `is_custom` 和 `create_only` 为 `true`，避免覆盖已有标识。
- `POST /api/providers/test` 使用与保存相同的请求结构，支持以已有平台标识测试已存配置。
- `DELETE /api/providers/{provider}` 删除自定义平台，或将内置平台恢复为默认配置。
- `POST /api/file-review/files/upload`

## 安全扫描流程

聊天发送分为两步：

1. 前端调用 `POST /api/chat/preview`，后端并行扫描用户输入并为未阻断结果签发短时、一次性的 `scan_proof`。
2. 前端根据扫描结果决定阻断、展示确认，或携带原扫描内容、实体和 `scan_proof` 调用 `POST /api/chat/confirm/stream`；保留的 `POST /api/chat/confirm` 可用于非流式调用。

确认阶段不会重复执行扫描器，而是校验凭证、输入摘要、附件、扫描器配置和一次性消费状态。当扫描结果需要确认时，前端会展示原始内容、脱敏内容和实体类型，用户只能发送脱敏版本。命中源代码、提示注入、限制主题或高风险商务敏感内容时，后端会阻断模型调用。

## 文件上传与审核

聊天输入栏支持上传：

- `.doc`
- `.docx`
- `.xlsx`
- `.pptx`
- `.pdf`
- `.png`
- `.jpg`
- `.jpeg`
- `.bmp`
- `.webp`

文件上传后会保存原件哈希和验证后的 MIME，并在 PostgreSQL 中创建持久审核任务。worker 提取审核所需的内容，在调用第三方模型前执行本地隐私预检。任务支持租约、心跳、失败重试和按单元复用成功断点。默认单文件上限为 20 MB，默认存储目录为 `backend/uploaded-documents`。

管理员可以在「检测规则 → 图像附件识别与过滤」配置独立上传的单帧图片。首次保存前沿用原 OCR 审核，也可随时点击「恢复原 OCR 审核」。

| 识别模式 | 分类模型的输入 |
| --- | --- |
| 仅 OCR | PaddleOCR 提取的文字。七类过滤均关闭时跳过分类推理。 |
| 仅多模态 | 图片。选择第三方时先在本地检查文件名、元数据和 OCR 文字中的隐私信息。 |
| OCR 与多模态 | 在一次模型请求中同时提交图片和 OCR 文字。 |

识别模型可选本机 Ollama 或已配置凭据的 OpenAI、阿里云百炼、OpenRouter。看图模式须选择支持图片输入的模型。七类内容分别为商业信息、仇恨、侮辱、性内容、暴力、不当行为和提示词攻击。每类独立设置过滤强度，None 放行所有置信度，Low 拦截 HIGH，Medium 拦截 MEDIUM 和 HIGH，High 拦截 LOW、MEDIUM 和 HIGH。PII 与源代码继续按独立策略处理。聊天附件的审核详情显示识别结果和触发的规则。更改配置后，按旧策略放行的图片需要重新审核。

聊天输入栏默认显示文件名、类型、状态与审核决定；提取内容仅在折叠的“审核详情（仅用于安全与隐私检查）”中查看。预扫描只扫描用户 Prompt，并创建绑定用户、会话、模型、配置、Prompt 和附件哈希的发送快照。确认阶段重新校验快照、一次性 `scan_proof`、权限、审核策略和实际原件哈希，然后将用户 Prompt 与原文件作为独立输入发送给明确支持该 MIME 的模型。提取正文、OCR、视觉描述和审核摘要不会加入业务 Prompt，也不会在模型不支持原件时充当降级输入。

图片上传后可在输入栏预览。发送成功后，聊天记录按需加载缩略图，点击可放大查看原图，按 Esc 关闭。仅发送者能查看自己会话中的图片。原件被撤销、丢失或校验失败时，消息保留文件名并提示“图片预览不可用”。查看历史图片不会再次调用模型。

详细协议、worker、配置和失败关闭规则见 [`backend/ORIGINAL_ATTACHMENTS.md`](backend/ORIGINAL_ATTACHMENTS.md)，开发及验收记录见 [`design md/attachment-understanding-development-plan.md`](design%20md/attachment-understanding-development-plan.md)。

本地单进程开发默认使用内嵌 worker：

```env
FILE_REVIEW_WORKER_MODE=embedded
```

生产或多实例部署应让 Web 服务使用 `FILE_REVIEW_WORKER_MODE=external`，并单独启动 worker：

```powershell
Set-Location backend
uv run python -m app.workers.file_review_worker
```

所有 API/worker 实例必须能访问同一文件目录；AWS 部署可将加密 EFS 挂载到 `FILE_REVIEW_LINUX_STORAGE_PATH`。不要把附件仅保存在 ECS 临时文件系统中。

通过 ALB、Nginx 或其他反向代理暴露 `POST /api/chat/confirm/stream` 时，需要关闭响应缓冲，并将空闲超时设置为大于模型提供商的调用超时。

## 新增关键配置

- 扫描凭证：`SCAN_PROOF_SECRET`、`SCAN_PROOF_TTL_SECONDS`、`REQUIRE_SCAN_PROOF`
- 扫描策略：`SCANNER_STRICT_MODE`、`SCANNER_TOTAL_DEADLINE_MS`、`SCANNER_EXECUTOR_WORKERS`
- 扫描器资源：`LOCAL_MODEL_DEVICE`、`PRIVACY_FILTER_DEVICE`、`PRIVACY_FILTER_TIMEOUT_MS`、`PRIVACY_FILTER_WORKERS`、`QWEN3GUARD_DEVICE`、`QWEN3GUARD_TIMEOUT_MS`、`QWEN3GUARD_WORKERS`、`FILE_OCR_DEVICE`、`BUSINESS_SENSITIVE_TIMEOUT_MS`、`BUSINESS_SENSITIVE_WORKERS`
- 文件存储与队列：`FILE_REVIEW_ACTIVE_STORAGE_PROFILE`、`FILE_REVIEW_WINDOWS_STORAGE_PATH`、`FILE_REVIEW_LINUX_STORAGE_PATH`、`FILE_REVIEW_PER_USER_STORAGE_DIRS`、`FILE_REVIEW_WORKER_MODE`、`FILE_REVIEW_WORKER_POLL_SECONDS`、`FILE_REVIEW_JOB_LEASE_SECONDS`、`FILE_REVIEW_JOB_MAX_ATTEMPTS`
- 原件与视觉能力：`ATTACHMENT_CAPABILITIES`、`FILE_REVIEW_VISION_MODEL`、`FILE_REVIEW_VISION_BASE_URL`、`FILE_REVIEW_VISION_TIMEOUT`、`OFFICE_CONVERTER_PATH`、`OFFICE_CONVERTER_TIMEOUT`
- 数据库连接池：`DB_POOL_SIZE`、`DB_MAX_OVERFLOW`、`DB_POOL_TIMEOUT_SECONDS`、`DB_POOL_RECYCLE_SECONDS`
- 查询与上下文限制：`CHAT_CONTEXT_TOKEN_BUDGET`、`CHAT_CONTEXT_MAX_MESSAGES`、`SESSION_LIST_LIMIT`、`SESSION_DETAIL_MESSAGE_LIMIT`、`ADMIN_QUERY_LOOKBACK_DAYS`、`ADMIN_QUERY_MAX_ROWS`

生产环境必须将 `SCAN_PROOF_SECRET` 设置为至少 32 个随机字节，且不能使用示例值，否则就绪检查不会通过。

## 本地模型与缓存

拉取默认 Ollama 模型：

```powershell
ollama pull qwen3.5:4b
ollama serve
```

示例配置启用了 `PRIVACY_FILTER_AUTO_DOWNLOAD=true`。生产部署仍建议提前准备并验证 `backend/.model-cache/openai-privacy-filter`，避免首次用户请求触发模型准备。

后端会将 Hugging Face、Transformers、Torch 等缓存重定向到项目本地模型目录，避免污染系统级缓存。

## 测试

后端测试：

```powershell
Set-Location backend
uv run pytest
```

测试覆盖聊天扫描凭证与并行性能、全量 Prompt 日志、附件权限与原件传输、持久任务/租约/断点、Office 与视觉覆盖、PaddleOCR 缓存恢复、图片元数据安全序列化等场景。部分纯单元测试使用内存 SQLite 进行隔离；应用运行和部署仍只使用 PostgreSQL。

前端当前仅配置了构建脚本，未发现单元测试或 E2E 测试脚本。

## 安全注意事项

- `backend/.env` 包含密钥和数据库密码，不应提交到版本库。
- `chat_logs` 记录所有 Prompt 的扫描结果；敏感输入保存扫描后的脱敏版本，普通输入保持原文。`chat_messages` 等业务表仍可能包含确认发送时的原始输入，处理真实数据前必须评估保留、加密和访问权限。
- 录入真实凭据前，请在 `backend/.env` 中为 `API_KEY_ENCRYPTION_SECRET` 配置独立的高强度随机值，并在所有共享数据库的实例上保持一致。留空或沿用示例占位值时，新保存的 API 密钥会以明文存储。配置后重新保存各平台即可加密既有明文密钥。请妥善备份加密密钥，更换或丢失后需重新录入无法解密的凭据。
- 默认 CORS 仅允许 `http://127.0.0.1:5173`，更换前端地址时需要同步更新 `CORS_ORIGINS`。
- `Base.metadata.create_all` 和 Alembic 迁移同时存在；生产化前应明确数据库迁移策略，避免仅依赖自动建表。
- 文件审核、Privacy Filter、Qwen3Guard、PaddleOCR 和 Ollama 相关能力可能在首次运行时下载或加载较大的模型文件。
- 本地示例附件应放在已忽略的 `attachments_testfiles/` 中，不要提交到版本库。

用户删除和管理审计日志的行为、数据库迁移及接口说明见 [用户管理日志](docs/user-management-audit.md)。
