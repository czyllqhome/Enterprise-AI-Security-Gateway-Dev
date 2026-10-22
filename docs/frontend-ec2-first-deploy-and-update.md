# Frontend EC2 首次部署与后续更新 SOP

本文档记录 Enterprise AI Security Gateway 前端 EC2 的首次部署、后续版本更新，以及公网 IP HTTPS 证书的申请、自动续期和手动更新流程。

本文档只适用于以下固定拓扑：

| 项目 | 地址或值 |
| --- | --- |
| 公网访问地址 | `https://18.181.183.18` |
| 前端 EC2 私网 IP | `10.0.0.20` |
| 后端服务私网 IP | `10.0.0.40` |
| 后端服务端口 | `8002` |
| PostgreSQL 私网 IP | `10.0.0.60` |
| Git 仓库 | `https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev.git` |
| Git 分支 | `codex/original-attachment-security` |
| 源码目录 | `/opt/enterprise-ai-security-gateway` |
| 前端发布目录 | `/var/www/ai-gateway` |
| 操作系统 | Ubuntu Server 24.04 LTS |

公网只开放 TCP `443`。TCP `80`、`22`、`5173`、`8002` 和 `5432` 均不得向公网开放。服务器管理优先使用 AWS Systems Manager Session Manager。

> **重要：** 后续更新流程不会备份旧前端源码或旧静态文件。确认新版本能够构建后，将直接删除旧发布目录并部署新版本。证书、Nginx 配置、HAProxy 配置及 systemd 服务不会随前端版本更新而删除。

## 1. 部署架构

```text
Internet user
    |
    | HTTPS 18.181.183.18:443
    v
Frontend EC2 10.0.0.20
    |
    +-- HAProxy :443
          |
          +-- normal HTTPS ----------> Nginx 127.0.0.1:8444
          |                                |
          |                                +-- /         -> React static files
          |                                +-- /api/*    -> 10.0.0.40:8002
          |
          +-- ACME TLS-ALPN-01 ------> lego 127.0.0.1:8443

Backend 10.0.0.40:8002
    |
    +-- PostgreSQL 10.0.0.60:5432
```

HAProxy 不终止普通用户的 TLS，而是把普通 TLS 流量转发给 Nginx。申请或续期证书时，HAProxy 根据 ALPN `acme-tls/1` 把验证流量转发给 lego，因此不需要开放公网 TCP `80`。

## 2. AWS 上线前检查

### 2.1 固定 Elastic IP

确认 `18.181.183.18` 是 AWS 账号中已分配并关联到前端 EC2 主网卡、私网 IP `10.0.0.20` 的 Elastic IP。

不要在确认最终 Elastic IP 之前申请证书。普通 EC2 自动分配的公网 IP 可能在停止和重新启动实例后改变，而 IP 证书只对证书中的固定 IP 有效。

同时确认：

- 前端 EC2 位于公有子网。
- 公有子网路由表包含 `0.0.0.0/0 -> Internet Gateway`。
- 后端和数据库使用私网地址通信，不需要公网 IP。

### 2.2 Security Group

建议使用安全组 ID 互相引用：

| 安全组 | 入站规则 |
| --- | --- |
| 前端安全组 | TCP `443`，来源 `0.0.0.0/0` |
| 后端安全组 | TCP `8002`，来源为前端安全组 |
| 数据库安全组 | TCP `5432`，来源为后端安全组 |

前端安全组不得添加以下公网入站规则：

- TCP `80`
- TCP `22`
- TCP `5173`
- TCP `8002`
- TCP `5432`

如果需要严格限制前端 EC2 的出站流量，至少允许：

- TCP `8002` 到后端安全组。
- TCP `443` 到外部软件源、GitHub、Let's Encrypt 和 AWS Systems Manager 服务。
- 到 VPC DNS Resolver 的 DNS 流量。

### 2.3 Session Manager

给前端 EC2 绑定包含 `AmazonSSMManagedInstanceCore` 的 IAM Instance Profile，并确认 SSM Agent 正常运行。配置成功后不需要开放公网 SSH `22`。

## 3. 首次部署

### 3.1 检查系统

登录前端 EC2 后执行：

```bash
cat /etc/os-release
uname -m
df -h
free -h
```

本文命令按 Ubuntu Server 24.04 LTS 编写。执行 lego 下载命令前必须确认 `uname -m`：

- `x86_64` 使用 `linux_amd64`。
- `aarch64` 使用 `linux_arm64`，并相应修改下载文件名。

### 3.2 安装系统软件

```bash
sudo apt update
sudo DEBIAN_FRONTEND=noninteractive apt upgrade -y
sudo DEBIAN_FRONTEND=noninteractive apt install -y \
  ca-certificates \
  curl \
  git \
  gnupg \
  haproxy \
  jq \
  nginx \
  openssl \
  rsync
```

通过 NodeSource 安装 Node.js 20：

```bash
curl -fsSL https://deb.nodesource.com/setup_20.x -o /tmp/nodesource_setup.sh
sudo -E bash /tmp/nodesource_setup.sh
rm /tmp/nodesource_setup.sh
sudo apt install -y nodejs

node --version
npm --version
```

Node.js 应显示 `v20.x`，或者项目已经验证过的更高兼容版本。

### 3.3 创建专用用户

```bash
sudo useradd \
  --system \
  --create-home \
  --home-dir /var/lib/ai-gateway \
  --shell /usr/sbin/nologin \
  ai-gateway

id ai-gateway
```

如果提示用户已经存在，使用 `id ai-gateway` 核实即可，不要重复创建。

准备源码目录：

```bash
sudo install \
  -d \
  -o ai-gateway \
  -g ai-gateway \
  -m 0755 \
  /opt/enterprise-ai-security-gateway
```

### 3.4 Clone 指定分支

目标目录必须为空。首次部署执行：

```bash
sudo -u ai-gateway -H git clone \
  --branch codex/original-attachment-security \
  --single-branch \
  https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev.git \
  /opt/enterprise-ai-security-gateway
```

验证：

```bash
sudo -u ai-gateway -H \
  git -C /opt/enterprise-ai-security-gateway status -sb

sudo -u ai-gateway -H \
  git -C /opt/enterprise-ai-security-gateway branch --show-current

sudo -u ai-gateway -H \
  git -C /opt/enterprise-ai-security-gateway log -1 --oneline
```

分支必须显示：

```text
codex/original-attachment-security
```

### 3.5 配置前端生产环境

项目仓库中的开发环境配置可能指向 `http://127.0.0.1:8002`。生产构建必须使用同源 `/api`，不能把后端私网 IP 或 HTTP 地址打包进浏览器代码。

```bash
printf 'VITE_API_BASE_URL=\n' | \
  sudo -u ai-gateway tee \
  /opt/enterprise-ai-security-gateway/frontend/.env.production \
  > /dev/null

sudo -u ai-gateway -H cat \
  /opt/enterprise-ai-security-gateway/frontend/.env.production
```

输出必须是 `VITE_API_BASE_URL=`，等号后没有地址。

### 3.6 构建前端

```bash
cd /opt/enterprise-ai-security-gateway/frontend
sudo -u ai-gateway -H npm ci
sudo -u ai-gateway -H npm run build

test -f /opt/enterprise-ai-security-gateway/frontend/dist/index.html
```

只有最后一条命令成功后才能继续发布。

### 3.7 发布前端静态文件

```bash
sudo install -d -m 0755 /var/www/ai-gateway
sudo rsync -a --delete \
  /opt/enterprise-ai-security-gateway/frontend/dist/ \
  /var/www/ai-gateway/
sudo chown -R root:root /var/www/ai-gateway

test -f /var/www/ai-gateway/index.html
```

### 3.8 安装 lego

IP 地址证书必须使用 Let's Encrypt 的 `shortlived` profile。证书有效期约 6 天，因此必须启用自动续期。

下面以 lego `v5.3.1`、Ubuntu x86_64 为例：

```bash
cd /tmp
curl -fLO https://github.com/go-acme/lego/releases/download/v5.3.1/lego_v5.3.1_linux_amd64.tar.gz
curl -fLO https://github.com/go-acme/lego/releases/download/v5.3.1/lego_5.3.1_checksums.txt

grep 'lego_v5.3.1_linux_amd64.tar.gz' lego_5.3.1_checksums.txt | sha256sum -c -
tar -xzf lego_v5.3.1_linux_amd64.tar.gz lego
sudo install -o root -g root -m 0755 lego /usr/local/bin/lego

/usr/local/bin/lego --version
```

如果服务器是 ARM64，下载并校验 `lego_v5.3.1_linux_arm64.tar.gz`。未来如果升级 lego，应从官方 release 页面选择最新稳定版本并校验官方 checksum。

### 3.9 首次申请 HTTPS IP 证书

确认前端安全组已经允许公网 TCP `443`，并停止可能占用该端口的服务：

```bash
sudo systemctl stop haproxy nginx
sudo install -d -o root -g root -m 0700 /var/lib/lego
sudo install -d -o root -g root -m 0700 /var/lib/lego-staging
```

先申请不受信任的 staging 证书，验证网络和 TLS-ALPN-01 流程：

```bash
sudo /usr/local/bin/lego run \
  --server letsencrypt-staging \
  --email <YOUR_REAL_EMAIL> \
  --accept-tos \
  --path /var/lib/lego-staging \
  --domains 18.181.183.18 \
  --profile shortlived \
  --tls
```

将 `<YOUR_REAL_EMAIL>` 替换为真实运维邮箱。staging 成功后申请正式证书：

```bash
sudo /usr/local/bin/lego run \
  --server letsencrypt \
  --email <YOUR_REAL_EMAIL> \
  --accept-tos \
  --path /var/lib/lego \
  --domains 18.181.183.18 \
  --profile shortlived \
  --tls
```

验证证书文件：

```bash
sudo test -s /var/lib/lego/certificates/18.181.183.18.crt
sudo test -s /var/lib/lego/certificates/18.181.183.18.key

sudo openssl x509 \
  -in /var/lib/lego/certificates/18.181.183.18.crt \
  -noout -dates -ext subjectAltName
```

`subjectAltName` 必须包含：

```text
IP Address:18.181.183.18
```

### 3.10 配置 Nginx

创建 `/etc/nginx/sites-available/ai-gateway`：

```nginx
server {
    listen 127.0.0.1:8444 ssl http2 proxy_protocol;
    server_name 18.181.183.18;

    set_real_ip_from 127.0.0.1;
    real_ip_header proxy_protocol;

    ssl_certificate     /var/lib/lego/certificates/18.181.183.18.crt;
    ssl_certificate_key /var/lib/lego/certificates/18.181.183.18.key;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;

    client_max_body_size 25m;

    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options DENY always;
    add_header Referrer-Policy same-origin always;

    root /var/www/ai-gateway;
    index index.html;

    location /api/ {
        proxy_pass http://10.0.0.40:8002;
        proxy_http_version 1.1;

        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;

        proxy_connect_timeout 30s;
        proxy_send_timeout 600s;
        proxy_read_timeout 600s;

        # 聊天接口使用 NDJSON 流式输出，不能由 Nginx 聚合缓冲。
        proxy_buffering off;
        proxy_cache off;
        add_header X-Accel-Buffering no;
    }

    location = /docs {
        proxy_pass http://10.0.0.40:8002/docs;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }

    location = /openapi.json {
        proxy_pass http://10.0.0.40:8002/openapi.json;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
    }

    location /assets/ {
        try_files $uri =404;
        expires 1y;
        add_header Cache-Control "public, immutable";
    }

    location / {
        try_files $uri $uri/ /index.html;
    }
}
```

启用配置：

```bash
sudo rm -f /etc/nginx/sites-enabled/default
sudo ln -sfn \
  /etc/nginx/sites-available/ai-gateway \
  /etc/nginx/sites-enabled/ai-gateway

sudo nginx -t
```

### 3.11 配置 HAProxy

编辑 `/etc/haproxy/haproxy.cfg`：

```haproxy
global
    log /dev/log local0
    user haproxy
    group haproxy
    daemon

defaults
    log global
    mode tcp
    option tcplog
    timeout connect 5s
    timeout client 10m
    timeout server 10m

frontend public_https
    bind *:443

    tcp-request inspect-delay 5s
    tcp-request content accept if { req.ssl_hello_type 1 }

    acl acme_validation req.ssl_alpn -m sub acme-tls/1
    use_backend lego_acme if acme_validation
    default_backend nginx_https

backend lego_acme
    server lego 127.0.0.1:8443

backend nginx_https
    server nginx 127.0.0.1:8444 send-proxy-v2
```

检查配置并启动：

```bash
sudo nginx -t
sudo haproxy -c -f /etc/haproxy/haproxy.cfg

sudo systemctl enable nginx haproxy
sudo systemctl restart nginx
sudo systemctl restart haproxy

sudo systemctl status nginx haproxy --no-pager
sudo ss -lntp
```

预期监听关系：

- HAProxy：`0.0.0.0:443`
- Nginx：`127.0.0.1:8444`
- lego：只在证书申请或续期期间临时监听 `127.0.0.1:8443`

### 3.12 配置 HTTPS 证书自动续期

创建 `/etc/systemd/system/lego-renew.service`，将邮箱替换为真实值：

```ini
[Unit]
Description=Renew Let's Encrypt IP certificate for 18.181.183.18
After=network-online.target haproxy.service nginx.service
Wants=network-online.target
Requires=haproxy.service nginx.service

[Service]
Type=oneshot
ExecStart=/usr/local/bin/lego run --server letsencrypt --email <YOUR_REAL_EMAIL> --accept-tos --path /var/lib/lego --domains 18.181.183.18 --profile shortlived --tls --tls.address 127.0.0.1:8443
ExecStartPost=/bin/systemctl reload nginx
```

创建 `/etc/systemd/system/lego-renew.timer`：

```ini
[Unit]
Description=Check Let's Encrypt IP certificate twice daily

[Timer]
OnCalendar=*-*-* 03,15:17:00
RandomizedDelaySec=30m
Persistent=true

[Install]
WantedBy=timers.target
```

加载并启用：

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now lego-renew.timer
sudo systemctl list-timers lego-renew.timer
```

手动运行一次服务，确认命令和权限没有错误。证书未进入续期窗口时，lego 会正常结束而不会签发新证书：

```bash
sudo systemctl start lego-renew.service
sudo systemctl status lego-renew.service --no-pager
sudo journalctl -u lego-renew.service -n 100 --no-pager
```

### 3.13 后端连通性要求

前端 EC2 必须能够访问：

```bash
curl --fail http://10.0.0.40:8002/api/health
```

后端必须监听 `10.0.0.40:8002` 或 `0.0.0.0:8002`，不能只监听 `127.0.0.1`。

后端 `backend/.env` 建议包含：

```dotenv
APP_ENV=production
APP_HOST=0.0.0.0
APP_PORT=8002
CORS_ORIGINS=https://18.181.183.18
DATABASE_URL=postgresql+psycopg://ai_guard_user:<STRONG_PASSWORD>@10.0.0.60:5432/ai_guard
```

浏览器实际使用同源 `/api`，不会直接访问 `10.0.0.40:8002`。

## 4. 首次部署验收

### 4.1 本机检查

```bash
sudo nginx -t
sudo haproxy -c -f /etc/haproxy/haproxy.cfg
sudo systemctl is-active nginx haproxy
sudo systemctl list-timers lego-renew.timer
sudo ss -lntp
curl --fail http://10.0.0.40:8002/api/health
```

### 4.2 公网检查

从前端 EC2 以外的电脑执行：

```bash
curl --fail --show-error https://18.181.183.18/api/health
curl -I https://18.181.183.18/login
```

检查 TLS 信任链：

```bash
openssl s_client \
  -connect 18.181.183.18:443 \
  -verify_return_error \
  </dev/null
```

检查证书 IP SAN 和有效期：

```bash
openssl s_client \
  -connect 18.181.183.18:443 \
  </dev/null 2>/dev/null |
openssl x509 -noout -dates -ext subjectAltName
```

浏览器依次检查：

```text
https://18.181.183.18/login
https://18.181.183.18/app/chat
https://18.181.183.18/admin
```

验收要求：

1. 浏览器不显示证书警告。
2. `/login` 可以加载。
3. 刷新 React 子路由不会返回 Nginx 404。
4. 登录请求访问 `https://18.181.183.18/api/...`。
5. 浏览器中不得出现对 `127.0.0.1:8002` 或 `10.0.0.40:8002` 的直接请求。
6. 聊天流式响应可以持续输出。
7. 公网端口扫描只能看到 TCP `443`。

## 5. 后续版本更新流程（不备份旧前端）

本节用于未来更新前端。该流程具有以下行为：

- 不执行旧源码备份。
- 不执行旧 `dist` 备份。
- 删除并重新 Clone `/opt/enterprise-ai-security-gateway`。
- 新版本构建成功后，删除并重新部署 `/var/www/ai-gateway`。
- 不删除 `/var/lib/lego`、`/etc/nginx`、`/etc/haproxy` 或 systemd 服务文件。
- Nginx 在下载和构建期间继续提供旧版本；替换发布目录时会有很短的切换窗口。

### 5.1 更新前检查

```bash
sudo systemctl is-active nginx haproxy
curl --fail http://10.0.0.40:8002/api/health
curl --fail https://18.181.183.18/api/health
```

确认固定目标路径，避免误删：

```bash
sudo test -d /opt/enterprise-ai-security-gateway/frontend
sudo test -f /var/www/ai-gateway/index.html
```

如果任一检查失败，先人工核对实际目录，不要修改删除命令中的路径，也不要对 `/opt`、`/var/www` 或根目录执行递归删除。

### 5.2 删除旧源码并重新 Clone

以下删除不可恢复，并且不会创建备份：

```bash
sudo rm -rf -- /opt/enterprise-ai-security-gateway

sudo install \
  -d \
  -o ai-gateway \
  -g ai-gateway \
  -m 0755 \
  /opt/enterprise-ai-security-gateway

sudo -u ai-gateway -H git clone \
  --branch codex/original-attachment-security \
  --single-branch \
  https://github.com/czyllqhome/Enterprise-AI-Security-Gateway-Dev.git \
  /opt/enterprise-ai-security-gateway
```

验证分支和新提交：

```bash
sudo -u ai-gateway -H \
  git -C /opt/enterprise-ai-security-gateway status -sb

sudo -u ai-gateway -H \
  git -C /opt/enterprise-ai-security-gateway branch --show-current

sudo -u ai-gateway -H \
  git -C /opt/enterprise-ai-security-gateway log -1 --oneline
```

分支必须显示：

```text
codex/original-attachment-security
```

建议把 `git log -1 --oneline` 的输出记录到变更单，以便确认实际上线的提交。

### 5.3 重新创建生产环境配置

重新 Clone 后，`.env.production` 需要重新创建：

```bash
printf 'VITE_API_BASE_URL=\n' | \
  sudo -u ai-gateway tee \
  /opt/enterprise-ai-security-gateway/frontend/.env.production \
  > /dev/null
```

确认没有打包本地开发地址：

```bash
grep '^VITE_API_BASE_URL=' \
  /opt/enterprise-ai-security-gateway/frontend/.env.production
```

### 5.4 安装依赖并构建新版本

```bash
cd /opt/enterprise-ai-security-gateway/frontend
sudo -u ai-gateway -H npm ci
sudo -u ai-gateway -H npm run build

test -f /opt/enterprise-ai-security-gateway/frontend/dist/index.html
```

如果构建失败，停止更新。此时旧发布目录仍然存在，Nginx 仍可以继续提供旧前端。

### 5.5 删除旧发布目录并部署新版本

只有新版本构建成功后才执行本节。以下操作不会备份旧前端：

```bash
sudo rm -rf -- /var/www/ai-gateway
sudo install -d -m 0755 /var/www/ai-gateway

sudo rsync -a --delete \
  /opt/enterprise-ai-security-gateway/frontend/dist/ \
  /var/www/ai-gateway/

sudo chown -R root:root /var/www/ai-gateway
test -f /var/www/ai-gateway/index.html
```

静态文件本身不要求重载 Nginx，但仍应检查配置并执行平滑重载：

```bash
sudo nginx -t
sudo systemctl reload nginx
```

### 5.6 更新后验证

```bash
sudo -u ai-gateway -H \
  git -C /opt/enterprise-ai-security-gateway log -1 --oneline

curl --fail https://18.181.183.18/api/health
curl -I https://18.181.183.18/login

sudo systemctl is-active nginx haproxy
sudo journalctl -u nginx -n 50 --no-pager
sudo journalctl -u haproxy -n 50 --no-pager
```

在浏览器中进行强制刷新，并至少检查登录、管理员页面、聊天和文件上传。

因为没有旧版本备份，本流程不能通过本机目录恢复旧版本。如果必须回退，应从 GitHub 重新 Clone 已知正常的提交或标签，再重新构建和部署。

## 6. HTTPS 证书日常更新

### 6.1 自动续期检查

IP 地址证书有效期约 6 天。至少每天检查一次 timer 和最近续期日志：

```bash
sudo systemctl list-timers lego-renew.timer
sudo systemctl status lego-renew.timer --no-pager
sudo journalctl -u lego-renew.service -n 100 --no-pager
```

检查当前证书到期时间：

```bash
sudo openssl x509 \
  -in /var/lib/lego/certificates/18.181.183.18.crt \
  -noout -dates -ext subjectAltName
```

同时建议配置外部 HTTPS 监控或 CloudWatch 告警。证书只剩 48 小时仍未续期时，应立即人工处理。

### 6.2 手动执行正常续期

HAProxy 和 Nginx 保持运行，执行：

```bash
sudo /usr/local/bin/lego run \
  --server letsencrypt \
  --email <YOUR_REAL_EMAIL> \
  --accept-tos \
  --path /var/lib/lego \
  --domains 18.181.183.18 \
  --profile shortlived \
  --tls \
  --tls.address 127.0.0.1:8443

sudo nginx -t
sudo systemctl reload nginx
```

普通续期只会在 lego 判断证书进入续期窗口后签发新证书。

续期后检查：

```bash
sudo openssl x509 \
  -in /var/lib/lego/certificates/18.181.183.18.crt \
  -noout -dates -ext subjectAltName

openssl s_client \
  -connect 18.181.183.18:443 \
  -verify_return_error \
  </dev/null
```

### 6.3 自动续期失败排查

按顺序检查：

```bash
sudo journalctl -u lego-renew.service -n 200 --no-pager
sudo systemctl status haproxy nginx --no-pager
sudo haproxy -c -f /etc/haproxy/haproxy.cfg
sudo nginx -t
sudo ss -lntp | grep -E ':443|:8443|:8444'
```

重点确认：

1. Elastic IP 仍然是 `18.181.183.18`。
2. 公网 TCP `443` 能够到达 HAProxy。
3. HAProxy 的 `acme-tls/1` 流量仍转发到 `127.0.0.1:8443`。
4. 续期过程中没有其他程序占用 `127.0.0.1:8443`。
5. 前端 EC2 可以通过 TCP `443` 访问 Let's Encrypt API。
6. `/var/lib/lego` 未被删除，lego 账号和证书状态仍存在。

### 6.4 紧急直接续期

只有 HAProxy 分流续期持续失败、且证书即将过期时才使用本节。操作期间公网 HTTPS 会短暂中断。

先检查 443 的准确占用者：

```bash
sudo ss -lntp | grep ':443'
sudo systemctl status haproxy --no-pager
```

停止 HAProxy，让 lego 直接监听公网 443 并强制进入续期范围：

```bash
sudo systemctl stop haproxy

sudo /usr/local/bin/lego run \
  --server letsencrypt \
  --email <YOUR_REAL_EMAIL> \
  --accept-tos \
  --path /var/lib/lego \
  --domains 18.181.183.18 \
  --profile shortlived \
  --tls \
  --tls.address :443 \
  --renew-days 7

sudo systemctl start haproxy
sudo nginx -t
sudo systemctl reload nginx
```

无论续期成功还是失败，都必须立即确认 HAProxy 已恢复：

```bash
sudo systemctl is-active haproxy
curl --fail https://18.181.183.18/api/health
```

如果 lego 命令失败，应先执行 `sudo systemctl start haproxy` 恢复网站，再查看错误日志，不要让 HAProxy长期保持停止状态。

### 6.5 公网 IP 变化时

如果公网 IP 不再是 `18.181.183.18`：

1. 先把新的固定 Elastic IP 关联到 `10.0.0.20`。
2. 使用新 IP 重新申请证书，不能继续使用旧 IP 证书。
3. 修改 Nginx `server_name` 和证书路径。
4. 修改 `lego-renew.service` 中的 IP 和证书目录。
5. 修改后端 `CORS_ORIGINS`。
6. 修改本文档中的访问和验证命令。
7. 执行 `systemctl daemon-reload`，再重启 Nginx、HAProxy 和证书 timer。

## 7. 常用运维命令

查看服务：

```bash
sudo systemctl status nginx haproxy lego-renew.timer --no-pager
```

查看日志：

```bash
sudo journalctl -u nginx -f
sudo journalctl -u haproxy -f
sudo journalctl -u lego-renew.service -n 200 --no-pager
sudo tail -f /var/log/nginx/access.log /var/log/nginx/error.log
```

检查配置：

```bash
sudo nginx -t
sudo haproxy -c -f /etc/haproxy/haproxy.cfg
```

检查端口：

```bash
sudo ss -lntp
```

验证后端：

```bash
curl --fail http://10.0.0.40:8002/api/health
```

验证公网入口：

```bash
curl --fail https://18.181.183.18/api/health
curl -I https://18.181.183.18/login
```

## 8. 常见故障

### 8.1 `/login` 或 `/admin` 刷新后返回 404

确认 Nginx 包含 React fallback：

```nginx
location / {
    try_files $uri $uri/ /index.html;
}
```

### 8.2 前端显示无法连接 API

打开浏览器开发者工具检查请求地址。正确地址应类似：

```text
https://18.181.183.18/api/auth/login
```

如果请求指向 `http://127.0.0.1:8002`，说明构建时未正确创建空的 `.env.production`，需要重新构建并发布前端。

### 8.3 Nginx 返回 502

从前端 EC2 检查：

```bash
curl --fail http://10.0.0.40:8002/api/health
```

如果失败，检查：

- 后端服务是否运行。
- 后端是否监听 `0.0.0.0:8002` 或 `10.0.0.40:8002`。
- 后端安全组是否允许来自前端安全组的 TCP `8002`。
- VPC 路由和主机防火墙是否允许 `10.0.0.20 -> 10.0.0.40:8002`。

### 8.4 浏览器显示证书错误

确认访问的是证书中的同一个 IP：

```text
https://18.181.183.18
```

然后检查：

```bash
sudo openssl x509 \
  -in /var/lib/lego/certificates/18.181.183.18.crt \
  -noout -issuer -subject -dates -ext subjectAltName
```

不要把 staging 证书配置给 Nginx；staging 证书不会被浏览器信任。

## 9. 安全注意事项

- 不要把任何密钥、证书私钥、管理员密码或 API Key 提交到 Git。
- `/var/lib/lego` 必须仅允许 root 访问，不要把证书私钥复制到源码目录。
- 前端只保存构建后的静态资源，不应包含后端 `.env`。
- 数据库 TCP `5432` 只能由后端安全组访问。
- 后端 TCP `8002` 只能由前端安全组访问。
- 当前应用的部分高风险审计日志可能保存原始敏感 Prompt。正式处理真实业务数据前，应启用 EBS/RDS 加密、限制日志访问权限并配置合适的日志保留期限。
- IP 地址证书寿命很短，自动续期和证书到期监控属于上线必备项，不是可选项。

## 10. 官方参考资料

- Let's Encrypt IP 地址证书：<https://letsencrypt.org/2026/01/15/6day-and-ip-general-availability>
- Let's Encrypt 验证方式：<https://letsencrypt.org/docs/challenge-types/>
- lego 官方文档：<https://go-acme.github.io/lego/>
- lego 官方 releases：<https://github.com/go-acme/lego/releases>
- AWS Elastic IP：<https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/working-with-eips.html>
- AWS Session Manager：<https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager.html>
- AWS Security Group 引用：<https://docs.aws.amazon.com/vpc/latest/userguide/security-group-rules.html>
