# AWS 前端 EC2 部署与更新

> **已有用户在线时，只执行第 1–5 节。** 保留现有域名、证书、Nginx 站点、监听端口和站点根目录。先补齐新版静态资源，再原子替换 `index.html`。不停止或重载 Nginx、HAProxy，不变更 DNS、ALB、WAF、安全组或证书续期任务。第 6 节仅在需要回退时使用。附录仅供全新主机使用。

| 项目 | 本次操作的依据 |
| --- | --- |
| 生产入口 | 使用现有域名和 ALB 监听器已绑定的默认证书。下文的 `DOMAIN` 从现网读取，不含协议、端口或路径 |
| 入口拓扑 | 东京 `ap-northeast-1`，ALB HTTPS 443 → 前端目标 HTTPS 443 → 现有站点与同源 API 代理 |
| 已核对的 EC2 私网地址 | 前端 `10.0.0.20`，后端 `10.0.0.40`。API 端口 `8002` 和生效的代理配置在主机上复核 |
| 现有站点根目录 | 以生效的 Nginx `root` 为准。本文命令适用于 `/var/www/ai-gateway` 实体目录 |
| 部署分支 | [codex/original-attachment-security](https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev/tree/codex/original-attachment-security) |
| 固定发布版本 | 前端和[后端](aws-ubuntu-ec2-backend-deployment-and-update.md)使用同一个已测试的 40 位 Git 提交 SHA |
| 适用范围 | 通过现有运维通道登录 Ubuntu 前端 EC2，在 Bash 中操作。不要在后端、数据库或容器任务内执行这些命令 |

2026-12-23 在 AWS 控制台只读核对时，HTTPS 443 监听器将全部流量转发至一个目标组，组内唯一的前端目标为 `Healthy`。健康检查在流量端口请求 HTTPS `/`，期望返回 200。每次发布前重新核对这些条件。若证书或转发与预期不符，先查明原因，不通过本流程调整入口。

本次通过测试的应用提交为 [`bdcbcf5d379ec9d06038f17e0895019289a4857d`](https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev/commit/bdcbcf5d379ec9d06038f17e0895019289a4857d)。后续更新使用当次已验证的提交。

**顺序**　先核对现网并构建候选版本，等同一提交的后端迁移完成、API 和附件 Worker 就绪，再切换前端。保持旧客户端可调用后端，特别是聊天流、附件进度和确认接口。若新后端不兼容已打开的旧页面，应安排维护窗口。前端静态文件切换不保证后端更新期间的请求连续性。

## 1. 记录线上基线

在有权访问生产入口的网络上检查域名、证书与当前页面，记录 UTC 时间及旧版脚本名称。`curl` 使用系统信任链，不加 `-k`。以下网络检查可在运维工作站上单独执行。

```bash
set -euo pipefail
read -r -p '输入已绑定证书的现有前端域名 ' DOMAIN </dev/tty
[[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+$ && "$DOMAIN" == *.* ]]
SITE="https://$DOMAIN"
date -u
openssl s_client -connect "$DOMAIN:443" -servername "$DOMAIN" \
  -verify_hostname "$DOMAIN" -verify_return_error </dev/null \
  | openssl x509 -noout -issuer -dates -ext subjectAltName -fingerprint -sha256
curl -fsS --max-time 20 "$SITE/login" | grep -E '/assets/.*\.(js|css)'
curl -fsS --max-time 20 "$SITE/api/health" | jq -e '.status == "ok"'
```

在前端 EC2 查看当前配置和目录，不修改任何文件。若已有旧版 HAProxy 监听 443、转给本机 Nginx，保留现有转发和证书链路。若 ALB 注册了多个前端目标，先为每台准备相同构建产物，确保所有节点都能提供新旧资源，再逐台切换入口。

```bash
set -euo pipefail
WEB_ROOT=/var/www/ai-gateway
UPSTREAM=http://10.0.0.40:8002
sudo nginx -t
sudo nginx -T 2>&1 | grep -E '^[[:space:]]*(listen|server_name|root|location|proxy_pass|client_max_body_size|proxy_buffering)[[:space:]]'
sudo ss -lntp | grep -E ':(443|8444)\b'
sudo systemctl is-active nginx
id ai-gateway
sudo stat "$WEB_ROOT" "$WEB_ROOT/index.html" "$WEB_ROOT/assets"
sudo test "$(sudo realpath -e "$WEB_ROOT")" = "$WEB_ROOT"
sudo test -s "$WEB_ROOT/index.html"
sudo test -d "$WEB_ROOT/assets"
sudo test ! -L "$WEB_ROOT/index.html"
sudo test ! -L "$WEB_ROOT/assets"
df -h /var/lib/ai-gateway "$WEB_ROOT"
curl -fsS --max-time 20 "$UPSTREAM/api/health" | jq -e '.status == "ok"'
```

- 确认站点 `root`、`/api/` 的 `proxy_pass` 与变量一致。若线上使用软链接、容器或其他目录，先按实际发布方式核对，不能直接套用下文的实体目录命令。只在受控终端查看配置，避免把内网地址或凭据复制到工单。
- [目标组健康检查](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/target-group-health-checks.html)只覆盖已配置的探测路径。仍需检查 API、登录和附件审核。
- 遇到公网 403，记录时间、请求路径和状态码，与 ALB 访问日志、WAF 终止规则和目标返回码核对。先恢复可验证的访问基线，不能据此认定后端故障，也不要为发布临时关闭 WAF。参见 [AWS 的 ALB 故障排查说明](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-troubleshooting.html)。

## 2. 固定提交并独立构建

以下命令在前端 EC2 的同一 Bash 会话中依次执行。准备好 `git`、`curl`、`jq`、`rsync`、`flock`、Node.js 及 npm。用与测试环境一致的 Node.js 版本，当前示例使用 24.x。若现网不具备构建条件，可在受控构建机完成本节，将校验后的 `dist` 与提交号一并交给前端，避免在在线主机改动系统软件。

使用 GitHub 只读凭据管理器或预先配置的只读访问方式。不要在 URL、命令行、仓库或 `VITE_*` 变量中存放访问令牌、API Key 或其他密钥。

```bash
set -euo pipefail
REPO=https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev.git
BRANCH=codex/original-attachment-security
read -r -p '输入与后端相同的 40 位发布提交 SHA ' RELEASE_SHA </dev/tty
[[ "$RELEASE_SHA" =~ ^[0-9a-f]{40}$ ]]
BUILD=$(sudo -u ai-gateway -H mktemp -d /var/lib/ai-gateway/frontend-build.XXXXXXXX)
echo "BUILD=$BUILD"
sudo -u ai-gateway -H git clone --single-branch --branch "$BRANCH" \
  --no-checkout "$REPO" "$BUILD/repo"
sudo -u ai-gateway -H git -C "$BUILD/repo" merge-base --is-ancestor \
  "$RELEASE_SHA" "origin/$BRANCH"
sudo -u ai-gateway -H git -C "$BUILD/repo" checkout --detach "$RELEASE_SHA"
test "$(sudo -u ai-gateway -H git -C "$BUILD/repo" rev-parse HEAD)" = "$RELEASE_SHA"
sudo -u ai-gateway -H git -C "$BUILD/repo" log -1 --format='%H %s'
FRONTEND="$BUILD/repo/frontend"
DIST="$FRONTEND/dist"
```

每次在新目录构建，原源码和站点继续工作。以上任一步失败就停止，核对分支、SHA 和仓库读取权限。禁止直接拉取变动中的分支最新版本替代已测试提交。

`frontend/src/api/client.ts` 已给每个请求提供以 `/api/` 开头的路径。**`VITE_API_BASE_URL` 必须是空字符串**，填 `/api` 会重复拼接路径。把空值传入构建进程，避免开发机的环境变量覆盖文件。[Vite 环境变量优先级](https://vite.dev/guide/env-and-mode.html)

```bash
sudo -u ai-gateway -H bash -s -- "$FRONTEND" <<'BUILD_SCRIPT'
set -euo pipefail
cd "$1"
node --version
npm --version
printf 'VITE_API_BASE_URL=\n' > .env.production
export VITE_API_BASE_URL=''
npm ci --include=dev
npm test
npm run build
test -s dist/index.html
test -d dist/assets
grep -E '/assets/.*\.(js|css)' dist/index.html
if grep -rEnl 'https?://(localhost|127\.0\.0\.1|10\.0\.0\.40):8002|/api/api/' dist; then
  echo '发现开发地址或重复 API 前缀，停止发布。' >&2
  exit 1
fi
BUILD_SCRIPT
```

构建包含 TypeScript 检查和 Vite 打包。隔离数据库联测由发布前测试环境执行，不要把测试账号或联测参数接到线上。记录 `BUILD` 和 `RELEASE_SHA`，不要把本机开发构建的 `dist` 或整份仓库复制进站点。

## 3. 确认后端已就绪，备份入口并补齐资源

核实后端发布记录的 SHA、数据库版本、API 和独立附件审核 Worker 状态。下面的检查还要求 `missing_scanners` 为空，避免宽松模式下带着缺失的扫描器上线。

```bash
curl -fsS --max-time 60 "$UPSTREAM/api/health/ready" \
  | jq -e '.status == "ready" and .ready == true and .missing_scanners == []'
sudo test -s "$DIST/index.html"
test "$(sudo -u ai-gateway -H git -C "$BUILD/repo" rev-parse HEAD)" = "$RELEASE_SHA"
echo "$RELEASE_SHA"
```

下列命令仅处理当前 Vite 生成的 `index.html` 与 `assets/`。不覆盖同名不同内容的文件，不清理旧资源。将打印的 `BACKUP` 路径与发布 SHA 记录在变更单中。**检查命令失败时不要继续切换。**

```bash
BACKUP=$(sudo mktemp -d /var/backups/ai-gateway-frontend.XXXXXXXX)
echo "BACKUP=$BACKUP"
sudo bash -s -- "$WEB_ROOT" "$DIST" "$BACKUP" "$RELEASE_SHA" <<'PREPARE'
set -euo pipefail
web=$1 dist=$2 backup=$3 sha=$4
test "$web" = /var/www/ai-gateway
test "$(realpath -e "$web")" = "$web"
test -d "$web/assets" && test ! -L "$web/assets" || exit 1
test -s "$web/index.html" && test ! -L "$web/index.html" || exit 1
test -s "$dist/index.html"
test -d "$dist/assets"
test -z "$(find "$dist" -mindepth 1 -maxdepth 1 ! -name assets ! -name index.html -print -quit)"
test -z "$(find "$dist" ! -type d ! -type f -print -quit)"
test -z "$(find "$web/assets" -type l -print -quit)"
exec 9>/run/lock/ai-gateway-frontend.lock
flock -n 9
cp -p "$web/index.html" "$backup/index.html"
cp "$dist/index.html" "$backup/candidate.html"
printf '%s\n' "$sha" > "$backup/release-sha"
umask 022
rsync -r --chmod=D755,F644 --ignore-existing \
  "$dist/assets/" "$web/assets/"
while IFS= read -r -d '' file; do
  cmp "$file" "$web/assets/${file#"$dist/assets/"}"
done < <(find "$dist/assets" -type f -print0)
grep -E '/assets/.*\.(js|css)' "$backup/candidate.html"
PREPARE
```

旧页面仍可按旧文件名获取资源。即使更新失败，也不要执行 `rsync --delete`、递归删除或替换整个站点目录。保留旧版哈希文件直至回退期和存量会话结束，再单独评估清理。

## 4. 原子切换首页

确认所有目标节点已具备相同的新旧资源。用站点内的临时文件和同目录重命名切换，避免用户读到不完整的 HTML。命令会检查备份后首页是否被其他发布改动。若已改变，重新核对线上版本，不要跳过检查。

```bash
sudo bash -s -- "$WEB_ROOT" "$BACKUP" "$RELEASE_SHA" <<'SWITCH'
set -euo pipefail
web=$1 backup=$2 sha=$3
test "$web" = /var/www/ai-gateway
test "$(realpath -e "$web")" = "$web"
test ! -L "$web/index.html"
test "$(cat "$backup/release-sha")" = "$sha"
exec 9>/run/lock/ai-gateway-frontend.lock
flock -n 9
cmp "$web/index.html" "$backup/index.html"
tmp=$(mktemp "$web/.index.XXXXXXXX")
install -o root -g root -m 0644 "$backup/candidate.html" "$tmp"
mv -Tf "$tmp" "$web/index.html"
cmp "$web/index.html" "$backup/candidate.html"
sha256sum "$web/index.html"
SWITCH
```

这一步无需重载或重启服务。不修改已登录用户的浏览器存储，也不要要求所有用户清理缓存。若原站点配置了 HTML 缓存，按既有缓存策略验证新页面是否可见。

## 5. 验收

### 5.1 域名、静态资源与同源 API

从获准的网络运行，重复第 1 节的证书检查，对照上线前记录。确认页面摘要与第 4 节一致。若有多个目标，逐台核对本机文件摘要，并确认目标组中的各目标仍正常。

```bash
set -euo pipefail
SITE="https://${DOMAIN:?先在本终端执行第 1 节域名和证书检查}"
curl -fsS --max-time 20 "$SITE/login" | sha256sum
curl -fsS --max-time 20 "$SITE/admin/scanners" | sha256sum
curl -fsS --max-time 20 "$SITE/login" \
  | grep -oE '/assets/[a-zA-Z0-9_./-]+\.(js|css)' \
  | while read -r asset; do
      curl -fsS --max-time 30 -o /dev/null -w '%{http_code} %{content_type} %{url_effective}\n' "$SITE$asset"
    done
curl -fsS --max-time 20 "$SITE/api/health" | jq -e '.status == "ok"'
curl -fsS --max-time 60 "$SITE/api/health/ready" \
  | jq -e '.status == "ready" and .ready == true and .missing_scanners == []'
```

确认 JS、CSS 返回 200 和对应类型，不能是回退的 HTML。使用第 1 节记录的旧脚本路径验证旧链接仍可访问。若公网策略限制就绪接口，按第 3 节在内网验证就绪状态，并按批准的策略核对入口响应。无需开放新的公网路径。

### 5.2 浏览器与实际附件

1. 保留一个更新前已登录的测试标签页，确认会话、历史和旧资源可用。另开新窗口访问 `/login`，验证既有登录方式。使用 Microsoft 登录时，确认现有 `/auth/microsoft/callback` 正常。直接刷新 `/app/chat`、`/admin/scanners` 不应返回 404。
2. 用测试账号发一条无敏感内容的消息。开发者工具中登录、预检和 `/api/chat/confirm/stream` 都应使用浏览器地址栏中的 HTTPS 域名及 `/api/` 路径。检查流式回复逐步显示，不能直连后端内网、`localhost` 或开发端口。
3. 管理员只读核对「模型与密钥」「检测规则」中已批准的配置。检查企业微调模型、规则分页与搜索、Demo 管理员可见范围。不要为验收更改正式用户的规则、模型或密钥。
4. 上传一张不含个人信息的普通测试图，观察 `POST /api/file-review/files/upload?compact=true`、进度和最终详情。确认 Worker 能读到文件并完成审核。上传响应成功只表示已接收。
5. 若已批准的图像策略采用「OCR 与多模态图像识别」、百炼 `qwen3.8-flash` 和商务敏感「高 · 拦截所有命中」，再上传一张**全虚构的内部报价单**。在审核详情及审计记录核对模型、`BUSINESS` 类别、置信度与拦截结果，并确认无法发送到聊天模型。若仅命中本地关键词或 PII，单独记录，不能算作多模态识别通过。如果线上仍沿用旧 OCR 策略，在隔离环境验证多模态，不直接切换线上策略。

保存测试时间、版本、附件编号和结论。测试可能产生模型调用费用与审计记录，禁止使用真实客户报价、个人信息或真实密钥作为样本。

### 5.3 故障定位

| 现象 | 优先核对 |
| --- | --- |
| 首页或接口 403 | 先区分 WAF 拒绝、ALB 固定响应和目标返回码。记录是否到达 Nginx，不要修改域名或证书 |
| 资源 404、页面空白、旧标签失效 | 确认各节点的 `index.html` 指向已存在的哈希文件，旧资源仍保留，静态文件未落入 SPA 回退 |
| 请求指向本机或出现 `/api/api/` | 按第 2 节留空 `VITE_API_BASE_URL` 后重建。修改构建后的环境变量不会更新 JS |
| 502、503、流式卡住 | 核对代理上游、`/api/health/ready` 和缺失扫描器，确认流式接口缓冲与各层空闲超时。单独安排配置变更 |
| 413、上传后一直等待 | 核对当前 Nginx 请求体限制、WAF 记录、后端 `FILE_REVIEW_MAX_UPLOAD_MB`、Worker 状态与共享上传目录。区分请求被拒与已入队未处理 |

## 6. 必要时回退前端

仅当确认上一版兼容现有后端时，恢复保存的旧入口。若发现后端不兼容或迁移问题，与后端值班人员按[后端更新文档](aws-ubuntu-ec2-backend-deployment-and-update.md)协调。前端回退不会恢复数据库、模型配置或已经提交的审核任务。

从变更单取得本次 `BACKUP` 路径。命令核对当前页面仍是本次发布版本，防止覆盖后续发布。每个已切换的节点使用各自的备份。

```bash
set -euo pipefail
read -r -p '输入本次发布记录的 BACKUP 路径 ' BACKUP </dev/tty
[[ "$BACKUP" =~ ^/var/backups/ai-gateway-frontend\.[a-zA-Z0-9]{8}$ ]]
sudo bash -s -- "$BACKUP" <<'ROLLBACK'
set -euo pipefail
web=/var/www/ai-gateway
backup=$1
test "$(realpath -e "$web")" = "$web"
test "$(realpath -e "$backup")" = "$backup"
test ! -L "$web/index.html"
test -s "$backup/index.html"
exec 9>/run/lock/ai-gateway-frontend.lock
flock -n 9
cmp "$web/index.html" "$backup/candidate.html"
tmp=$(mktemp "$web/.index.XXXXXXXX")
install -o root -g root -m 0644 "$backup/index.html" "$tmp"
mv -Tf "$tmp" "$web/index.html"
cmp "$web/index.html" "$backup/index.html"
sha256sum "$web/index.html"
ROLLBACK
```

保留新旧两套哈希资源。按第 5 节重新检查旧页面摘要、已登录会话、同源 API、聊天和上传。

---

## 附录　全新前端 EC2 首次部署

**已有站点完全跳过本附录。** 本节仅适用于新建、尚未承载用户流量的 Ubuntu 24.04 主机，示例为 ALB HTTPS 443 直接连接新机的 Nginx HTTPS 443。已有 IP 证书、HAProxy、反向代理或托管站点的机器不得覆盖配置。ALB 的域名证书和目标机的 TLS 凭据分别由现有运维流程管理。

### A. 准备主机

核对目标组、私网地址、健康探测、会话管理与软件源。只允许前端目标接收来自 ALB 安全组的业务和探测流量，后端 8002 仅向前端安全组开放。前端无需访问 PostgreSQL 或对公网开放 Vite。参见 [AWS ALB 安全组配置](https://docs.aws.amazon.com/elasticloadbalancing/latest/application/load-balancer-update-security-groups.html)。

```bash
set -euo pipefail
cat /etc/os-release
uname -m
df -h
free -h
sudo apt-get update
sudo apt-get install -y ca-certificates curl git jq nginx openssl rsync util-linux
if ! id ai-gateway >/dev/null 2>&1; then
  sudo useradd --system --create-home --home-dir /var/lib/ai-gateway \
    --shell /usr/sbin/nologin ai-gateway
fi
sudo -u ai-gateway -H test -w /var/lib/ai-gateway
```

从组织批准的软件源安装与测试环境相同的 Node.js 和 npm，确认 `sudo -u ai-gateway -H node --version` 与 `sudo -u ai-gateway -H npm --version` 可用。按第 2 节在同一会话克隆及构建。仅在下面检查确认站点目录完全不存在时初始化。

```bash
WEB_ROOT=/var/www/ai-gateway
UPSTREAM=http://10.0.0.40:8002
sudo test ! -e "$WEB_ROOT"
sudo test ! -L "$WEB_ROOT"
sudo test -s "$DIST/index.html"
sudo install -d -o root -g root -m 0755 "$WEB_ROOT"
sudo rsync -a --chown=root:root --chmod=D755,F644 "$DIST/assets/" "$WEB_ROOT/assets/"
sudo install -o root -g root -m 0644 "$DIST/index.html" "$WEB_ROOT/index.html"
sha256sum "$WEB_ROOT/index.html"
```

### B. 新主机的 Nginx 示例

仅为全新主机创建 `/etc/nginx/sites-available/ai-gateway`。先按受控流程为目标机提供 TLS 证书及私钥，将示例路径、域名和私网地址替换为已核实值。不要将私钥放在仓库或站点目录。若另有默认 443 站点，停止并按实际拓扑审核配置。

```nginx
server {
    listen 443 ssl default_server;
    server_name gateway.example.com;
    ssl_certificate     /etc/nginx/tls/target-fullchain.pem;
    ssl_certificate_key /etc/nginx/tls/target-key.pem;
    ssl_protocols TLSv1.2 TLSv1.3;

    root /var/www/ai-gateway;
    index index.html;
    client_max_body_size 25m;

    location /api/ {
        proxy_pass http://10.0.0.40:8002;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_connect_timeout 30s;
        proxy_send_timeout 600s;
        proxy_read_timeout 600s;
        proxy_buffering off;
        proxy_cache off;
    }

    location /assets/ {
        try_files $uri =404;
        add_header Cache-Control "public, max-age=31536000, immutable";
    }

    location = /index.html {
        add_header Cache-Control "no-cache";
    }

    location / {
        try_files $uri $uri/ /index.html;
    }
}
```

`proxy_pass` 不带末尾斜杠，保留 `/api/`。`25m` 为后端默认 20 MB 单文件加上 multipart 余量的示例值。根据已批准的请求大小核对各层限制。`default_server` 用于接收以目标私网地址作为 Host 的根路径探测。启用前再次确认这是未上线的新机。

```bash
sudo test ! -e /etc/nginx/sites-enabled/ai-gateway
sudo ln -s /etc/nginx/sites-available/ai-gateway /etc/nginx/sites-enabled/ai-gateway
sudo nginx -t
sudo systemctl enable --now nginx
sudo systemctl reload nginx
sudo systemctl is-active nginx
curl -fsS --max-time 20 "$UPSTREAM/api/health" | jq -e '.status == "ok"'
curl -fsS --max-time 60 "$UPSTREAM/api/health/ready" \
  | jq -e '.ready == true and .missing_scanners == []'
```

核对新机实际证书与续期责任人，确认目标 HTTPS 根路径返回 200、后端已就绪。由负责入口的运维人员按批准的上线流程接入新主机，再按第 5 节完成验收。新增节点时，应先同步现网仍在使用的旧版静态资源，避免旧页面请求落到新节点时返回 404。
