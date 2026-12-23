# AWS Ubuntu EC2 后端部署与更新

**已有用户的环境从第 4 节开始。** 本次只更换后端代码和虚拟环境，按需升级数据库，并与[前端发布](frontend-ec2-first-deploy-and-update.md)使用同一份已测试的 40 位 Git 提交号 `RELEASE_SHA`。保留现有域名、证书、DNS、WAF、负载均衡器、Nginx、端口、CORS、登录回调和密钥。单机后端切换期间会短暂中断 API，先约定维护窗口，避免用户提交中的对话和上传任务受影响。

## 1. 核对部署目标

2026-12-23 在东京区域 `ap-northeast-1` 的 AWS 控制台只读核对了三台 EC2 的角色、私网地址和运行状态，三台均通过 3/3 项实例检查。每次更新前重新核对实际目标。表中端口、目录、库名和 systemd 单元来自部署记录，须在主机上复核。本文仅适用于在 Ubuntu EC2 上用 systemd 管理 API 和文件审核进程的部署。

本次通过测试的应用提交为 [`bdcbcf5d379ec9d06038f17e0895019289a4857d`](https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev/commit/bdcbcf5d379ec9d06038f17e0895019289a4857d)。后续更新使用当次已验证的提交。

| 项目 | 部署基线 |
| --- | --- |
| 入口 | 保留已绑定域名证书的 ALB HTTPS 443 监听器，原目标组通过 HTTPS 443 转发到前端。健康检查为 HTTPS `/` 返回 200 |
| 前端 | Nginx `10.0.0.20`，同源转发 `/api/` |
| 后端 | Ubuntu x86_64，`10.0.0.40:8002`，Python 3.11 |
| 数据库 | PostgreSQL `10.0.0.60:5432`，库 `ai_guard` |
| 仓库 | `https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev.git` |
| 部署分支 | `codex/original-attachment-security` |
| 服务 | `ai-gateway-api.service` 和 `ai-gateway-worker.service`，运行用户 `ai-gateway` |
| systemd 入口 | `/opt/enterprise-ai-security-gateway/backend` |
| 独立版本目录 | `/opt/ai-gateway-releases/<提交号>-<发布时间>/backend`，每版各有 `.venv` 和 `.env` |
| 持久目录 | `/var/lib/ai-gateway/model-cache` 和 `/var/lib/ai-gateway/uploads` |

升级时保留旧目录和原有 systemd 入口路径。第一次切换将实体目录移到同级回退路径，随后通过符号链接指向新版本。不要移动新建的虚拟环境，脚本中的解释器路径指向它的安装位置。

## 2. 网络条件

- 首次部署时，前端的 HTTPS 端口只允许现有负载均衡器安全组访问。后端 `8002` 只接收来自前端安全组的请求，数据库 `5432` 只接受后端和经授权的运维连接。无须将这两个端口暴露到公网。
- 使用已有的受控运维通道。安装依赖和下载模型需要相应的软件源、GitHub、PyTorch、Hugging Face、分词器与 OCR 下载源。运行时沿用已批准的模型服务出站策略，保留 DNS 和时间同步。
- 使用旧环境时只读核对。文中地址不一致时以现网为准，先调整命令中的目标值，勿据此更改网络或回调地址。

## 3. 首次部署

以下命令在后端 EC2 的同一 Bash 会话执行。遇到报错、比对不一致或未通过检查时停止，按第 7 节处理。部署账号需有 sudo 权限，服务用户仅需读取指定仓库。私有仓库使用已有凭据助手或在 Git 提示时交互认证，不把令牌写入 URL、命令、脚本或 Git 配置。

### 3.1 检查系统

```bash
cat /etc/os-release
uname -m
df -h /opt /var
free -h
```

使用 Ubuntu x86_64。磁盘须容纳两版代码、虚拟环境、下载缓存和备份。`uv.lock` 使用 PyTorch 的 cu130 源，即使指定 CPU 推理，安装仍可能下载较大的依赖包。内存需容纳 API 与独立审核进程各自加载的模型。

### 3.2 安装系统依赖

```bash
sudo apt update
sudo apt install -y ca-certificates curl git jq openssl build-essential \
  postgresql-client libgl1 libglib2.0-0 libgomp1 libmagic1 libreoffice
pg_dump --version
```

数据库客户端的 `pg_dump` 主版本不得低于服务器。若缺少相应版本，请先由数据库管理员提供匹配的备份工具。

### 3.3 创建服务用户和持久目录

```bash
id ai-gateway >/dev/null 2>&1 || sudo useradd --system --create-home \
  --home-dir /var/lib/ai-gateway --shell /usr/sbin/nologin ai-gateway
sudo install -d -m 0750 -o ai-gateway -g ai-gateway \
  /var/lib/ai-gateway/model-cache /var/lib/ai-gateway/uploads \
  /var/lib/ai-gateway/.cache/uv
```

### 3.4 在独立目录检出指定提交

首次部署与更新共用本节。由发布负责人提供前后端一致、已推送且测试通过的完整提交号。先用 `git ls-remote` 核对远端分支，若分支已前进，仍检出已批准的提交。某一步失败后不要继续粘贴后续步骤。

```bash
set -euo pipefail
APP=/opt/enterprise-ai-security-gateway
REPO=https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev.git
BRANCH=codex/original-attachment-security
read -r -p '输入已批准的 40 位提交号 ' RELEASE_SHA </dev/tty
[[ "$RELEASE_SHA" =~ ^[0-9a-f]{40}$ ]]
RUN=$(date -u +%Y%m%dT%H%M%SZ)
NEW="/opt/ai-gateway-releases/$RELEASE_SHA-$RUN"
PREV="$APP.previous-$RUN"
BACKUP="/var/backups/ai-gateway/$RUN"
printf '%s\n' "$NEW" "$PREV" "$BACKUP"
sudo -u ai-gateway -H git ls-remote --exit-code "$REPO" "refs/heads/$BRANCH"
sudo install -d -o root -g root -m 0755 /opt/ai-gateway-releases
sudo mkdir -m 0755 "$NEW"
sudo chown ai-gateway:ai-gateway "$NEW"
sudo -u ai-gateway -H git clone --no-checkout --single-branch --branch "$BRANCH" "$REPO" "$NEW"
sudo -u ai-gateway -H git -C "$NEW" merge-base --is-ancestor "$RELEASE_SHA" "origin/$BRANCH"
sudo -u ai-gateway -H git -C "$NEW" checkout --detach "$RELEASE_SHA"
test "$(sudo -u ai-gateway -H git -C "$NEW" rev-parse HEAD)" = "$RELEASE_SHA"
cd "$NEW/backend"
```

记录打印的三个绝对路径，直至验收通过。`HEAD` 处于分离状态符合预期。重新连接或子 Bash 退出时，按记录恢复变量，勿重新生成时间戳。

### 3.5 安装 Python 3.11 并同步依赖

仅在新机器缺少 uv 时安装。下载后检查安装脚本，确认来源和内容再执行。

```bash
UV_SETUP=$(mktemp)
curl -fsSL https://astral.sh/uv/install.sh -o "$UV_SETUP"
less "$UV_SETUP"
sh "$UV_SETUP"
sudo install -m 0755 "$HOME/.local/bin/uv" /usr/local/bin/uv
```

首次部署和更新都在新目录安装锁定的生产依赖。

```bash
cd "$NEW/backend"
/usr/local/bin/uv --version
sudo -u ai-gateway -H /usr/local/bin/uv python install 3.11
sudo -u ai-gateway -H env UV_CACHE_DIR=/var/lib/ai-gateway/.cache/uv \
  /usr/local/bin/uv sync --python 3.11 --frozen --no-dev --link-mode=copy
sudo -u ai-gateway -H .venv/bin/python -c \
  'import sys; assert sys.version_info[:2] == (3, 11); print(sys.version)'
sudo -u ai-gateway -H .venv/bin/alembic heads
```

当前版本应只有一个迁移头 `20261223_0001`。执行 `heads` 仅查看随代码提供的迁移。

### 3.6 创建生产配置，仅限新环境

每个环境单独管理配置。生成三个不同的随机值，分别用于 JWT、模型密钥加密和扫描凭证。可在无终端录制的安全环境中分别运行 `openssl rand -hex 32`，将值存入受控的密钥管理系统。已有环境务必沿用原值。

```bash
cd "$NEW/backend"
sudo test ! -e .env
sudo install -m 0600 -o ai-gateway -g ai-gateway .env.example .env
sudoedit "$NEW/backend/.env"
sudo stat -c '%U %G %a %n' .env
```

逐项修改已有键，避免重复定义。将示例中的 `gateway.example.com` 换成已绑定证书的实际前端域名，并填写各占位符。启用 Microsoft 登录时使用已注册的 HTTPS 回调和应用凭据，保持安全 Cookie。仅首次初始化管理员时设置初始密码，确认可正常登录并完成改密后清空初始化密码。

```env
APP_ENV=production
APP_HOST=0.0.0.0
APP_PORT=8002
CORS_ORIGINS=https://gateway.example.com
MICROSOFT_LOGIN_ENABLED=false
MICROSOFT_AUTH_COOKIE_SECURE=true
MICROSOFT_REDIRECT_URI=https://gateway.example.com/api/auth/microsoft/callback
MICROSOFT_FRONTEND_CALLBACK_URL=https://gateway.example.com/auth/microsoft/callback

DATABASE_URL=postgresql+psycopg://ai_guard_user:<URL_ENCODED_DB_PASSWORD>@10.0.0.60:5432/ai_guard
DB_POOL_SIZE=10
DB_MAX_OVERFLOW=10
DB_POOL_TIMEOUT_SECONDS=30
DB_POOL_RECYCLE_SECONDS=1800

JWT_SECRET_KEY=<RANDOM_64_HEX_CHARS>
API_KEY_ENCRYPTION_SECRET=<DIFFERENT_RANDOM_64_HEX_CHARS>
SCAN_PROOF_SECRET=<DIFFERENT_RANDOM_64_HEX_CHARS>
SCAN_PROOF_TTL_SECONDS=300
REQUIRE_SCAN_PROOF=true

DEFAULT_ADMIN_USERNAME=admin
DEFAULT_ADMIN_PASSWORD=<STRONG_INITIAL_ADMIN_PASSWORD>
DEFAULT_ADMIN_DISPLAY_NAME=Administrator

SCANNER_STRICT_MODE=true
SCANNER_TOTAL_DEADLINE_MS=60000
SCANNER_EXECUTOR_WORKERS=8

LOCAL_MODEL_CACHE_DIR=/var/lib/ai-gateway/model-cache
LOCAL_MODEL_DEVICE=cpu

PRIVACY_FILTER_ENABLED=true
PRIVACY_FILTER_MODEL_PATH=/var/lib/ai-gateway/model-cache/openai-privacy-filter
PRIVACY_FILTER_AUTO_DOWNLOAD=false
PRIVACY_FILTER_DEVICE=inherit
PRIVACY_FILTER_WORKERS=2

QWEN3GUARD_ENABLED=true
QWEN3GUARD_MODEL=Qwen/Qwen3Guard-Gen-4B
QWEN3GUARD_MODEL_PATH=/var/lib/ai-gateway/model-cache/qwen3guard/Qwen3Guard-Gen-4B
QWEN3GUARD_DEVICE=inherit
QWEN3GUARD_MAX_NEW_TOKENS=128
QWEN3GUARD_TIMEOUT_MS=1200
QWEN3GUARD_WORKERS=1

FILE_REVIEW_ENABLED=true
FILE_REVIEW_MAX_UPLOAD_MB=20
FILE_REVIEW_WORKER_MODE=external
FILE_REVIEW_ACTIVE_STORAGE_PROFILE=linux
FILE_REVIEW_LINUX_STORAGE_PATH=/var/lib/ai-gateway/uploads
FILE_REVIEW_PER_USER_STORAGE_DIRS=true
FILE_OCR_DEVICE=cpu
FILE_OCR_DET_MODEL_DIR=/var/lib/ai-gateway/model-cache/paddleocr/det
FILE_OCR_REC_MODEL_DIR=/var/lib/ai-gateway/model-cache/paddleocr/rec
FILE_OCR_CLS_MODEL_DIR=/var/lib/ai-gateway/model-cache/paddleocr/cls
OFFICE_CONVERTER_PATH=/usr/bin/soffice

ATTACHMENT_CAPABILITIES={}
```

- `SCAN_PROOF_SECRET` 使用至少 32 字节随机值，切勿沿用 `replace-` 前缀的示例。无效配置会使生产就绪检查失败。`SCANNER_TOTAL_DEADLINE_MS` 是整体扫描的等待上限。
- 保留稳定的 `API_KEY_ENCRYPTION_SECRET`。如果未配置有效值，应用可能明文存储新密钥。更改原有值可能导致既有凭据无法解密。启用加密后需要对原先明文保存的凭据逐一重新保存、验证。
- `FILE_REVIEW_WORKER_MODE=external` 使用独立审核进程。管理端“文件配置”中已保存的路径优先于环境变量。确认生效的是 Linux 路径，API 和审核进程有权读写同一个持久目录。
- `LOCAL_MODEL_CACHE_DIR` 不会自动设置 PaddleOCR 的三个目录。明确设置上面的 `FILE_OCR_*_MODEL_DIR`，避免模型留在旧代码目录。

### 3.7 核对商务审核和图片审核

管理员先在“模型与密钥”配置实际使用的平台，再到“检测规则”核对商务审核和图像审核。生产数据库中的选择优先于环境默认值。Git 不携带本地数据库保存的策略、阈值和密钥。首次启动时应先提供可用的商务审核服务，否则严格模式可能返回未就绪。沿用 OpenRouter 时保留已有的平台密钥和获准的具体模型，按需设置 `BUSINESS_SENSITIVE_PROVIDER=openrouter`。

首次使用阿里云百炼时，可通过以下配置初始化商务审核。

```env
BUSINESS_SENSITIVE_ENABLED=true
BUSINESS_SENSITIVE_PROVIDER=qwen
BUSINESS_SENSITIVE_QWEN_MODEL=qwen3.8-flash
BUSINESS_SENSITIVE_QWEN_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
BUSINESS_SENSITIVE_QWEN_API_KEY=<DASHSCOPE_API_KEY>
```

使用 Ollama 时，必须确保服务只监听本机地址，不要开放公网 `11434`。

```env
BUSINESS_SENSITIVE_ENABLED=true
BUSINESS_SENSITIVE_PROVIDER=ollama
BUSINESS_SENSITIVE_MODEL=qwen3.5:4b
BUSINESS_SENSITIVE_OLLAMA_URL=http://127.0.0.1:11434
```

文档商务审核与聊天原件发送分开控制。文档审核读取商务敏感检测的运行配置。通过本地检查后，商务审核可向审核服务提交提取文本，某些平台也支持直接审核 PDF 原件。图片识别另按图像配置执行。上线前按企业的数据外发要求确认这两类审核服务。

`ATTACHMENT_CAPABILITIES={}` 允许上传审核，默认不向聊天模型发送原件。验证提供商、精确模型 ID 和文件类型后，才在该配置中逐项开启。前端选择模型时会展示可发格式，历史和本次原件共用每次请求 20 MiB 的额度，后端发送前仍校验原件和当前策略。旧版 Office 审核结果需要重新审核，之前因个人信息被拦截的原件须重新上传。

由正式管理员在受控的验收阶段检查以下项目。更新已有环境时保留已批准的策略，切勿直接用示例覆盖。

| 管理页面 | 操作与核验 |
| --- | --- |
| 检测规则 → PII 识别方案 | 未保存引擎时使用 Presidio 和中英文 spaCy 模型。继续使用 OpenAI Privacy Filter 时，先预热权重，再显式选择并保存。使用正式管理员账号核对，演示管理员看不到此项。 |
| 检测规则 → 商务敏感内容识别 | 使用“企业自定义微调模型”时填写 HTTPS 的 OpenAI 兼容 Base URL、模型 ID 和 API 密钥。地址末尾去掉 `/chat/completions`，修改地址后重新输入密钥。此配置仅用于商务审核，不会加入聊天平台列表。 |
| 检测规则 → 图像附件识别与过滤 | 若批准百炼审核，先在“模型与密钥”核对百炼平台凭据，再选“OCR 与多模态图像识别”、阿里云百炼和 `qwen3.8-flash`，按需将商务敏感设为“高 · 拦截所有命中”并保存。未保存图像配置时沿用旧的 OCR 审核。 |
| 检测规则 → 自定义商务规则 | 逐项检查已启用的规则和关键词，导入后确认保存。生产验收使用虚构数据，避免在现网引入测试拦截规则。 |

组合模式会在本地隐私预检通过后向审核提供商提交图片和 OCR 文字。审核模型和聊天模型的权限相互独立，平台的“测试连接”只验证对话请求，图片输入和附件拦截还需要实际上传验证。

### 3.8 验证数据库和敏感配置

以下命令在 `"$NEW/backend"` 下运行。它检查服务实际读取的配置，不输出密钥和数据库连接串。连接主机、端口、库名和用户均应与后续备份使用的目标一致。

```bash
cd "$NEW/backend"
sudo -u ai-gateway -H .venv/bin/python - <<'PY'
from sqlalchemy import text
from app.core.config import get_settings
from app.core.db import configure_database
from app.services.provider_secrets import key_encryption_enabled

s = get_settings()
assert s.app_env == "production" and s.jwt_secret_key not in ("", "replace-me")
assert key_encryption_enabled(), "请核对原有密钥加密配置"
assert len(s.scan_proof_secret.encode()) >= 32 and not s.scan_proof_secret.startswith("replace-")
assert s.file_review_worker_mode == "external"
db = configure_database()
assert db.url.drivername == "postgresql+psycopg"
print(db.url.host, db.url.port, db.url.database, db.url.username)
with db.connect() as conn:
    print(conn.execute(text("select current_database(), current_user, current_setting('server_version')")).one())
PY
sudo -u ai-gateway -H .venv/bin/alembic current
```

如果失败，先检查地址、凭据、数据库安全组、`listen_addresses` 与 `pg_hba.conf`。已有数据的库若缺少迁移版本、存在未知版本或指向了另一套库，停止发布，先由数据库管理员确认。不要通过 `alembic stamp` 跳过迁移。

### 3.9 准备本地扫描模型和 OCR

在新版本目录操作。首次部署先预留下载和预热时间。更新时复用已验证的缓存，对有变更的权重和 OCR 使用独立目录，在新版本 `.env` 指定路径，避免覆盖正在使用的模型。主机无额外内存时先在同规格测试机验证，现网停服后再运行预热。

首先检查 PII 引擎和分词器。`prepare_scanner_assets.py` 默认预热 Presidio 和 `o200k_base`，另外准备 Token 用量统计使用的 `cl100k_base`。

```bash
cd "$NEW/backend"
sudo -u ai-gateway -H .venv/bin/python -m scripts.prepare_scanner_assets --pii-engine presidio
sudo -u ai-gateway -H .venv/bin/python - <<'PY'
from app.core.model_cache import configure_local_model_cache
configure_local_model_cache()
import tiktoken
assert tiktoken.get_encoding("cl100k_base").encode("probe")
PY
```

使用 OpenAI Privacy Filter 时，先把已验证的 `openai/privacy-filter` 仓库 `original/` 内的配置和权重放到 `PRIVACY_FILTER_MODEL_PATH` 直属目录。首次允许联网下载时可在一次性预热进程中开启下载，之后再以禁止下载的方式验证。默认 Presidio 部署可跳过本段。

```bash
sudo -u ai-gateway -H env PRIVACY_FILTER_AUTO_DOWNLOAD=true .venv/bin/python - <<'PY'
from app.core.model_cache import configure_local_model_cache
configure_local_model_cache()
from app.services.guardrails.privacy_filter_scanner import PrivacyFilterScanner
PrivacyFilterScanner().warmup()
PY
sudo -u ai-gateway -H .venv/bin/python -m scripts.prepare_scanner_assets --pii-engine privacy_filter
```

单独预热 Qwen3Guard 和 PaddleOCR。下方第一个命令在缺少模型时会尝试下载 `Qwen/Qwen3Guard-Gen-4B`，加载权重并执行一次推理。第二个命令生成临时的无敏感信息样本，验证检测、方向识别和文字识别。离线环境须预先提供模型、分词器和依赖缓存。

```bash
sudo -u ai-gateway -H .venv/bin/python - <<'PY'
from app.services.guardrails.qwen3guard_scanner import Qwen3GuardScanner
scanner = Qwen3GuardScanner()
scanner.warmup()
print(scanner.model_reference, scanner.runtime_device)
PY

sudo -u ai-gateway -H .venv/bin/python - <<'PY'
from pathlib import Path
from tempfile import TemporaryDirectory
from PIL import Image, ImageDraw, ImageFont
from app.services.file_ocr_service import FileOCRService
with TemporaryDirectory() as work:
    path = Path(work) / "ocr-test.png"
    img = Image.new("RGB", (640, 140), "white")
    ImageDraw.Draw(img).text((35, 25), "GATEWAY 2468", fill="black",
                             font=ImageFont.load_default(size=65))
    img.save(path)
    text = FileOCRService().read_image(path, verify_empty=True)
    assert "2468" in text.replace(" ", ""), text
    print("OCR 验证通过")
PY
```

### 3.10 执行数据库迁移

**旧库先完成第 4 节的停写、备份和核验。** 在新版本目录、启动新 API 和审核进程前执行。

```bash
cd "$NEW/backend"
sudo -u ai-gateway -H .venv/bin/alembic current
sudo -u ai-gateway -H .venv/bin/alembic upgrade head
sudo -u ai-gateway -H .venv/bin/alembic current --check-heads
```

在本版中，`20260921_0003` 的下一版为 `20261022_0001`。迁移给 `scan_events` 增加 `pii_hit_count`、`presidio_hit_count` 和 `pii_metadata_json` 三列，并将旧扫描器开关 `privacy_filter` 转成 `pii`。历史扫描记录不会重新分类。迁移不会替管理员选定 PII 引擎。缺少这些列时 API 会拒绝启动。

`20261223_0001` 给 `chat_sessions` 增加 `title_pending`，保留已有标题。若部署环境无需本机 Ollama 概括首问，可在后端设置 `SESSION_TITLE_MODEL=`，聊天页会保留脱敏后的首问短标题。

### 3.11 创建 API 系统服务，仅限新环境

```bash
sudo tee /etc/systemd/system/ai-gateway-api.service \
  >/dev/null <<'EOF'
[Unit]
Description=Enterprise AI Security Gateway API
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ai-gateway
Group=ai-gateway
WorkingDirectory=/opt/enterprise-ai-security-gateway/backend
Environment=HOME=/var/lib/ai-gateway
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/enterprise-ai-security-gateway/backend/.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port 8002 --workers 1
Restart=on-failure
RestartSec=5
UMask=0027
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true
ReadWritePaths=/var/lib/ai-gateway

[Install]
WantedBy=multi-user.target
EOF
```

这里只配置一个 Uvicorn worker。每增加一个进程都可能重复加载本地模型，不能直接用增加 worker 数量的方式扩容。

数据库在独立主机上，服务单元无需依赖本机的 `postgresql.service`。

### 3.12 创建独立文件审核服务，仅限新环境

使用 `FILE_REVIEW_WORKER_MODE=external` 时，审核进程与 API 共用工作目录和配置。

```bash
sudo tee /etc/systemd/system/ai-gateway-worker.service \
  >/dev/null <<'EOF'
[Unit]
Description=Enterprise AI Security Gateway File Review Worker
After=network-online.target ai-gateway-api.service
Wants=network-online.target

[Service]
Type=simple
User=ai-gateway
Group=ai-gateway
WorkingDirectory=/opt/enterprise-ai-security-gateway/backend
Environment=HOME=/var/lib/ai-gateway
Environment=PYTHONUNBUFFERED=1
Environment=PYTHONDONTWRITEBYTECODE=1
ExecStart=/opt/enterprise-ai-security-gateway/backend/.venv/bin/python -m app.workers.file_review_worker
Restart=on-failure
RestartSec=5
UMask=0027
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=full
ProtectHome=true
ReadWritePaths=/var/lib/ai-gateway

[Install]
WantedBy=multi-user.target
EOF
```

先创建固定入口，再加载服务单元。这里使用无覆盖的链接命令，目标已存在时请停止并转第 4 节。

```bash
sudo ln -sT "$NEW" "$APP"
sudo systemctl daemon-reload
sudo systemctl enable ai-gateway-api ai-gateway-worker
```

### 3.13 启动并检查就绪状态

首次部署和后续更新都先启动 API。模型冷启动可能耗时，检查日志后再判断。若以下检查失败，保留维护窗口，勿跳过检查启动审核进程或向用户宣告完成。

```bash
sudo systemctl start ai-gateway-api
sudo systemctl is-active ai-gateway-api
curl -fsS --retry 12 --retry-delay 5 --retry-connrefused --max-time 30 \
  http://127.0.0.1:8002/api/health | jq -e '.status == "ok"'
curl -fsS --max-time 180 http://127.0.0.1:8002/api/health/ready | \
  jq -e '.status == "ready" and .ready and .strict_mode and (.missing_scanners == [])'
sudo systemctl start ai-gateway-worker
sudo systemctl is-active ai-gateway-worker
sudo journalctl -u ai-gateway-worker -n 40 --no-pager
```

`/api/health/ready` 只检查已启用的扫描器和部分运行条件。检查已批准启用的 PII、提示注入、限制主题和商务审核策略，继续第 4.5 节。远端模型凭据是否有效、图片输入是否可用、独立进程是否实际领取任务，均需要端到端验收。

## 4. 更新正在使用的后端

### 4.1 确认现状并准备新代码

先安排维护时段、回退负责人和允许中断的时长。前端按[前端更新说明](frontend-ec2-first-deploy-and-update.md)预构建同一提交，暂不切换。后端只读核查以下项目。

```bash
APP=/opt/enterprise-ai-security-gateway
sudo systemctl show ai-gateway-api ai-gateway-worker -p FragmentPath -p WorkingDirectory -p User
sudo systemctl is-active ai-gateway-api ai-gateway-worker
sudo realpath -e "$APP"
sudo -u ai-gateway -H git -C "$APP" rev-parse HEAD
sudo -u ai-gateway -H git -C "$APP" status --short
sudo test -s "$APP/backend/.env"
curl -fsS --max-time 180 http://127.0.0.1:8002/api/health/ready | jq
df -h /opt /var
free -h
```

记录旧提交、旧目录、当前可用性和生效配置。核对现有两个单元实际使用固定入口 `/opt/enterprise-ai-security-gateway/backend` 下的虚拟环境。若有本机代码改动、单元覆盖、外部配置文件、额外挂载、上传目录在代码树内或审核进程不是独立服务，先按现场情况处理。禁止直接覆盖或将挂载点改名。

执行第 3.4 节和第 3.5 节的依赖同步命令。此时旧服务继续运行。新目录和生产入口应指向不同位置，保留同一 Bash 会话中的变量。现有服务不执行第 3.6 节创建配置的命令，也不执行第 3.11、3.12 节首次创建服务的命令。

### 4.2 复制配置并预检

```bash
sudo test -d "$APP/backend/.venv"
test "$(sudo realpath -e "$APP")" != "$NEW"
sudo test ! -e "$PREV"
sudo test ! -L "$PREV"
sudo install -d -m 0700 -o root -g root /var/backups/ai-gateway
sudo mkdir -m 0700 "$BACKUP"
sudo install -m 0600 -o root -g root "$APP/backend/.env" "$BACKUP/backend.env"
sudo install -m 0600 -o ai-gateway -g ai-gateway "$BACKUP/backend.env" "$NEW/backend/.env"
sudo cmp "$APP/backend/.env" "$NEW/backend/.env"
sudo -u ai-gateway -H git -C "$APP" rev-parse HEAD | sudo tee "$BACKUP/previous-sha"
printf '%s\n' "$APP" "$PREV" "$NEW" | sudo tee "$BACKUP/paths"
```

- 保留原有 `.env` 和数据库设置。只在候选版本中补充必要的新项，避免复制 `.env.example` 覆盖生产配置。不得输出整个配置或把密钥带入发布日志。
- 按第 3.6 至 3.8 节核对配置、密钥状态、数据库目标和当前版本。确认生产上传目录、`FILE_REVIEW_WORKER_MODE=external`、OCR 持久路径和私网访问。若现网依赖其他配置来源，须先保证候选版本的检查也加载相同配置。
- 按第 3.9 节准备资源。内存不足时把模型预热延迟到第 4.3 节停服后。预先确认已有可恢复的数据库备份方案，保留原始上传文件及数据库一致的恢复点。

### 4.3 暂停写入并备份

进入维护窗口后通知用户暂停操作，确认没有其他服务写入同一数据库。以下连接参数仅为示例，逐个与第 3.8 节输出核对。保留现有 TLS 参数和认证方式。命令通过终端提示输入密码，避免写入命令行。第一次执行队列检查时确认旧库已有 `file_review_jobs` 表，否则按原版本的审核机制核对在途任务。

```bash
DB_HOST=10.0.0.60
DB_PORT=5432
DB_NAME=ai_guard
DB_USER=ai_guard_user
DB_ARGS=(--host="$DB_HOST" --port="$DB_PORT" --username="$DB_USER" --dbname="$DB_NAME" --password)
psql "${DB_ARGS[@]}" -X -v ON_ERROR_STOP=1 \
  -c "SELECT current_database(), current_user, current_setting('server_version')"
pg_dump --version
sudo systemctl stop ai-gateway-api
psql "${DB_ARGS[@]}" -X -v ON_ERROR_STOP=1 \
  -c "SELECT state, count(*) FROM file_review_jobs WHERE state IN ('queued','running') GROUP BY state"
```

等待独立审核进程处理完已排队和执行中的任务，重复最后一条查询，确认返回零行。若队列无法排空，查明原因或取消本次切换。等待过程中保持审核进程运行，勿清空任务表。

```bash
sudo systemctl stop ai-gateway-worker
test "$(sudo systemctl show -p ActiveState --value ai-gateway-api)" = inactive
test "$(sudo systemctl show -p ActiveState --value ai-gateway-worker)" = inactive
cd "$NEW/backend"
sudo -u ai-gateway -H .venv/bin/alembic current | sudo tee "$BACKUP/previous-revision"
sudo pg_dump "${DB_ARGS[@]}" --format=custom --file="$BACKUP/ai_guard.dump"
sudo chmod 0600 "$BACKUP/ai_guard.dump"
sudo pg_restore --list "$BACKUP/ai_guard.dump" >/dev/null
sudo pg_restore --file=/dev/null "$BACKUP/ai_guard.dump"
sudo sha256sum "$BACKUP/ai_guard.dump" | sudo tee "$BACKUP/ai_guard.sha256"
```

数据库备份可能包含提示原文和凭据，应按生产数据要求加密、限制访问并保存到受控的异机备份位置。上面两条 `pg_restore` 只检查归档可读取性。由数据库管理员在隔离库演练恢复，核对旧版本号和关键记录数量。上传文件另做一致性备份。若已有覆盖上述要求的托管备份流程，可使用已核实的恢复点并记录编号。未确认可恢复前不执行迁移。

### 4.4 迁移、切换和启动

完成推迟的模型预热后，执行第 3.10 节迁移。若升级未成功，直接按第 7 节处理。确认结果后，在原 Bash 中切换。旧目录若为符号链接，先保存其绝对目标。首次从实体目录升级时保留原始目录。切换命令只替换固定入口。

```bash
cd /opt
test "$(sudo -u ai-gateway -H git -C "$NEW" rev-parse HEAD)" = "$RELEASE_SHA"
sudo test ! -e "$PREV"
sudo test ! -L "$PREV"
sudo ln -sT "$NEW" "$APP.next-$RUN"
if sudo test -L "$APP"; then
  OLD=$(sudo realpath -e "$APP")
  sudo ln -sT "$OLD" "$PREV"
else
  sudo mv -T "$APP" "$PREV"
fi
sudo mv -Tf "$APP.next-$RUN" "$APP"
test "$(sudo realpath -e "$APP")" = "$NEW"
sudo -u ai-gateway -H git -C "$APP" rev-parse HEAD
```

执行第 3.13 节，依次启动 API、验证就绪、启动独立审核进程。单元文件未改变时不用重建 systemd 服务。API 开始监听后，用户可能立即恢复写入。发布负责人须记录切换时间，回退时核对新增聊天、配置和附件。

### 4.5 联合验收

先在前端主机检查到后端的私网连接，再切换已准备好的同一提交的前端静态文件。最后在允许的客户端检查现有域名。以下地址按现网核对。

```bash
# 前端主机
curl -fsS --max-time 180 http://10.0.0.40:8002/api/health/ready
# 获准的客户端，使用现有证书覆盖的前端域名
read -r -p '输入现有前端域名，不含协议和路径 ' DOMAIN </dev/tty
[[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+$ && "$DOMAIN" == *.* ]] || exit 1
curl -fsS --max-time 30 "https://$DOMAIN/api/health" | jq -e '.status == "ok"'
# 仅当现有公网策略允许时检查就绪接口，否则沿用内网验证
curl -fsS --max-time 180 "https://$DOMAIN/api/health/ready" | jq -e '.ready and .missing_scanners == []'
```

1. 验证原有域名和登录流程，分别检查普通用户、管理员及演示管理员权限。启用 Microsoft 登录时复测现有回调。
2. 使用测试账号发起普通对话，验证提示注入被拦截，检查审计日志筛选和 Token 用量。核对 PII 引擎、模型与密钥状态，不更换生产密钥。
3. 用虚构数据上传普通图片和内部报价单。确认审核进程实际领取并完成任务。启用百炼组合审核和商务拦截时，在审核详情核对 `qwen3.8-flash`、`BUSINESS` 命中及拦截状态，确保原件无法转发至聊天模型。若只出现 PII 或自定义规则拦截，另测一张无个人信息的样本，单独确认图像模型路径。
4. 使用虚构的长表和普通文档，核对排队和审核时延。若有 A07、A12 测试集，确认 A07 第 162 行邮箱被拦截，A12 不因标准创建时间被误拦。
5. 核验原件发送权限与历史附件合计上限。仅在隔离环境模拟扫描器失效，验证请求被拒绝且日志可追踪。
6. 记录前后端提交号、迁移版本、测试结果和回退路径。验收通过后通知用户。保留上一版本、配置和备份至回退窗口结束，按既有保留策略清理。

## 5. Qwen3Guard 运行检查

Qwen3Guard 运行在 Uvicorn Python 进程内部，不会显示为独立的 `qwen3guard` 进程。

### 5.1 检查有效配置

```bash
cd /opt/enterprise-ai-security-gateway/backend

sudo grep -E \
'^(LOCAL_MODEL_CACHE_DIR|LOCAL_MODEL_DEVICE|QWEN3GUARD_ENABLED|QWEN3GUARD_MODEL|QWEN3GUARD_MODEL_PATH|QWEN3GUARD_DEVICE|QWEN3GUARD_MAX_NEW_TOKENS|QWEN3GUARD_WORKERS|SCANNER_STRICT_MODE|SCANNER_TOTAL_DEADLINE_MS)=' \
.env
```

### 5.2 检查服务和 OOM

```bash
sudo systemctl status ai-gateway-api --no-pager -l

sudo journalctl \
  -u ai-gateway-api \
  -b \
  -n 1000 \
  --no-pager | \
grep -Ei \
'qwen3guard|scanner execution failed|initialization failed|disabled|timeout|safetensor|cuda|out of memory|killed'

sudo journalctl -k -b --no-pager | \
grep -Ei 'out of memory|oom|killed process' | \
tail -n 50

free -h
swapon --show
```

### 5.3 检查最近扫描是否降级

该命令只读取 PostgreSQL，不显示 Prompt 内容：

```bash
cd /opt/enterprise-ai-security-gateway/backend

sudo -u ai-gateway -H .venv/bin/python - <<'PY'
from sqlalchemy import select
from app.core.db import configure_database, SessionLocal
from app.models.scan_event import ScanEvent

configure_database()

with SessionLocal() as db:
    events = db.scalars(
        select(ScanEvent)
        .order_by(ScanEvent.id.desc())
        .limit(20)
    ).all()

    for event in events:
        timings = event.scanner_timings_json or {}
        print({
            "id": event.id,
            "created_at": str(event.created_at),
            "status": event.status,
            "triggered_scanners": event.scanners_json,
            "qwen3guard": timings.get("qwen3guard"),
            "degraded": event.degraded_scanners_json,
        })
PY
```

判断：

- `qwen3guard.status=ok`：模型完成了该次扫描。
- `qwen3guard.status=timeout`：超过 `SCANNER_TOTAL_DEADLINE_MS`。
- `qwen3guard.status=error`：运行时异常。
- `degraded` 包含 `qwen3guard`：该次请求没有获得有效模型结论。
- `triggered_scanners` 包含 `PromptInjection`：注入策略已触发。

## 6. 常用运维命令

查看服务：

```bash
sudo systemctl status ai-gateway-api ai-gateway-worker --no-pager -l
```

查看最近日志：

```bash
sudo journalctl -u ai-gateway-api -n 300 --no-pager
sudo journalctl -u ai-gateway-worker -n 300 --no-pager
```

持续跟踪日志：

```bash
sudo journalctl -u ai-gateway-api -f
```

重启：

```bash
sudo systemctl stop ai-gateway-worker
sudo systemctl restart ai-gateway-api
# 通过第 3.13 节的就绪检查后再执行
sudo systemctl start ai-gateway-worker
```

检查当前部署版本：

```bash
sudo -u ai-gateway -H git \
  -C /opt/enterprise-ai-security-gateway \
  log -1 --oneline
```

检查磁盘和内存：

```bash
df -h
sudo du -sh /var/lib/ai-gateway/model-cache
sudo du -sh /var/lib/ai-gateway/uploads
free -h
```

## 7. 故障处理与回退

### 7.1 确定故障发生在哪一步

| 现象 | 处理 |
| --- | --- |
| 克隆、安装或预检失败 | 保持旧入口和旧服务。检查 GitHub 授权、DNS、依赖源、磁盘及模型权限。 |
| 已停服务，尚未迁移 | 确认旧入口和旧数据库仍然匹配，按第 3.13 节恢复旧服务。 |
| 迁移失败或 API 无法启动 | 保持审核进程停止。核对 `alembic current`、`heads`、API 日志和数据库日志。不要反复运行迁移、手工改表或盲目降级。 |
| 就绪检查为 503 | 在后端用 `curl -sS http://127.0.0.1:8002/api/health/ready` 查看 `detail.missing_scanners`，检查扫描凭证、模型目录、内存和商务模型配置。勿关闭严格模式绕过检查。 |
| 只有公网访问出现 403 | 分别检查本机和前端私网请求，按请求时间核对现有 ALB、WAF 和 Nginx 日志。根路径探测成功无法证明 API 就绪，单次 403 也无法确定拦截来源。不要修改已有证书、安全规则或转发链路。 |
| 图片上传一直排队或审核失败 | 检查审核进程日志、队列、Linux 存储路径、目录权限、OCR 预热、图像配置和模型授权。检查远端调用前确认样本已通过本地预检。 |

### 7.2 已切换后恢复旧版本

重新进入维护窗口，停止新增请求，核对在途审核和切换后新增写入。使用第 4.2 节记录的路径和时间戳，确认 `APP`、`NEW`、`PREV`、`RUN`、`BACKUP` 均属于本次操作。恢复前先保全故障版本、数据库和对应附件，避免丢失发布后的记录。

```bash
sudo systemctl stop ai-gateway-api
# 确认第 4.3 节的队列已排空，或由负责人确认故障任务的处置方式。
sudo systemctl stop ai-gateway-worker
sudo cat "$BACKUP/paths" "$BACKUP/previous-sha" "$BACKUP/previous-revision"
sudo sha256sum --check "$BACKUP/ai_guard.sha256"
sudo -u ai-gateway -H git -C "$PREV" rev-parse HEAD
cd "$NEW/backend"
sudo -u ai-gateway -H .venv/bin/alembic current
```

- 若数据库版本和策略仍兼容旧代码，保留当前数据库。若升级改变了表结构或扫描器标识，先由数据库管理员评估回退。`20261022_0001` 的降级会删除三列 PII 数据并改写开关，不能用它代替恢复备份。
- 若需恢复，由数据库管理员从已验证的备份恢复到**独立数据库**，核对版本和记录，处理切换后新增数据与附件。确认恢复方案后再调整旧版配置的数据库目标，保留原有加密密钥及其他配置。禁止直接覆盖仍有新数据的生产库。
- 仅当 `APP` 当前指向候选版本、`PREV` 是已核验的旧版本时执行下方命令。若第一次切换中断在实体目录改名之后，确认 `APP` 不存在且 `PREV` 指向正确旧版本后，只需移回旧目录。若 `APP` 仍指向旧版，跳过切换。

```bash
cd /opt
sudo test -L "$APP"
test "$(sudo realpath -e "$APP")" = "$NEW"
test "$(sudo -u ai-gateway -H git -C "$PREV" rev-parse HEAD)" = "$(sudo cat "$BACKUP/previous-sha")"
sudo test -s "$PREV/backend/.env"
sudo test ! -e "$APP.failed-$RUN"
sudo test ! -L "$APP.failed-$RUN"
sudo mv -T "$APP" "$APP.failed-$RUN"
sudo mv -T "$PREV" "$APP"
sudo -u ai-gateway -H git -C "$APP" rev-parse HEAD
```

确认旧版数据库、配置、上传路径和前端版本匹配后，再按第 3.13 节启动并复测。通知前端同步恢复旧静态文件，执行第 4.5 节中适用于旧版本的验收项。恢复过程中保留原有域名、证书、DNS、代理和安全策略。
