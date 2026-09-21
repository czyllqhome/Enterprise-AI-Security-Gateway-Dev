# Microsoft 登录配置与验收

保留账号密码登录，新增 Microsoft 企业、学校和个人账号认证。管理员必须预先录入经过验证的 Tenant ID 和 Object ID；系统不按邮箱关联、不自动注册或合并用户。权限和启停状态由本系统管理。

## 1. 应用注册

在 Microsoft Entra 管理中心创建应用注册，支持账号类型选择“任何组织目录中的账号和个人 Microsoft 账号”（AzureADandPersonalMicrosoftAccount）。认证平台选择 **Web**，不是 SPA。无需启用隐式授权或公共客户端流程。

记录 Application (client) ID，创建客户端密码，将**密码值**写入后端配置，不使用 Secret ID。仅申请 `openid profile email`，不添加 Graph API 权限；MSAL 显式排除 `offline_access`。

注册后端回调 URI，必须与配置逐字匹配：

```text
http://127.0.0.1:8002/api/auth/microsoft/callback
```

微软门户的文本框可能不允许添加 HTTP 127.0.0.1 回调；按官方回调限制说明使用应用 manifest 的 `web.redirectUris` 添加。若租户策略仍拒绝，统一改用 localhost：前端访问、`VITE_API_BASE_URL`、后端回调、前端回调和 `CORS_ORIGINS` 都用 localhost，不能与 127.0.0.1 混用。本地 HTTP 仅用于开发。

生产使用 HTTPS，例如前端 `https://gateway.example.com`、后端 `https://api.gateway.example.com`，或同源反向代理。前后端必须同站点，才能发送 SameSite=Lax Cookie。后端路径为 `/api/auth/microsoft/callback`，前端路径为 `/auth/microsoft/callback`；前端服务器须将此路由回退到 index.html。反向代理保留 `/api` 路径。

## 2. 数据库迁移与配置

先备份数据库，停止所有 API/worker 写入。迁移不改变原用户 ID、用户名、密码、角色或业务数据；新增用户来源、微软身份和临时认证表。

已经由 Alembic 管理的数据库，在 backend 目录运行：

```powershell
uv sync --group dev --link-mode=copy
uv run alembic current
uv run alembic upgrade head
```

**旧库没有 Alembic 版本记录时，不要直接执行 stamp head。** 在备份恢复的测试库按顺序核对从 `20260614_0001` 到 `20260911_0005` 的所有迁移，包括列、类型、空值约束、索引、外键以及数据回填。只有确认某个版本及其全部前置迁移的效果已完整存在，才能 stamp 该已验证版本，再执行 `alembic upgrade head`。只存在初始结构时标记初始版本；后续业务结构已存在时不能盲目从初始版本重放迁移。结构部分匹配时先修正并验收，禁止忽略冲突或直接标记最新版本。

新空库也应先执行 `alembic upgrade head` 再启动；当前应用仍使用 create_all 补齐其他模块的新表。本次不重构其他模块历史迁移。启动发现旧 users 表缺少 auth_source 时，会要求迁移，不自动改表。

在 backend/.env 设置：

```dotenv
MICROSOFT_LOGIN_ENABLED=true
MICROSOFT_CLIENT_ID=<application-client-id>
MICROSOFT_CLIENT_SECRET=<client-secret-value>
MICROSOFT_REDIRECT_URI=http://127.0.0.1:8002/api/auth/microsoft/callback
MICROSOFT_FRONTEND_CALLBACK_URL=http://127.0.0.1:5173/auth/microsoft/callback
MICROSOFT_AUTH_COOKIE_SECURE=false
```

生产将 URL 改为 HTTPS、`MICROSOFT_AUTH_COOKIE_SECURE=true`，设置 `APP_ENV=production`，CORS_ORIGINS 使用精确前端来源。配置不完整只禁用微软入口，密码登录仍然可用。配置更新后重启后端。

## 3. 获取身份与预授权

企业账号可由管理员从 Entra 目录取得 Tenant ID 和用户 Object ID。预录入身份必须属于用户通过 common 端点实际登录的租户；访客在其他租户的对象不能替代当前登录身份。

个人账号的 Tenant ID 为 `9188040d-6c67-4c5b-b112-36a304b66dad`，Object ID 不能使用邮箱、账号 CID 或应用 Client ID 替代。使用附带的独立工具获取经过签名校验的身份：

1. 在同一应用临时添加 Web 回调 `http://localhost:8400/api/auth/microsoft/callback`。
2. 在可信本地机器配置后端应用凭据。不要向普通用户分发 Client Secret，由管理员协助目标用户在微软页面登录。
3. 在 backend 目录运行 `uv run python -m scripts.inspect_microsoft_identity`。工具打开浏览器，等待约 3 分钟；成功后只在终端输出 Tenant ID 和 Object ID。
4. 管理员独立确认该身份应获授权，再在用户管理选择 Microsoft 账号，填入两个 ID、显示名和角色。默认普通用户。
5. 完成后移除临时回调。工具不保存令牌、不写数据库、不授予网关权限。

身份创建后不可编辑或转为本地账号。录入错误时禁用错误记录，创建正确身份；正确身份已存在则调整现有用户状态。重复身份返回 409。管理员可启停用户和修改本地角色；禁用后已有系统 JWT 也被 API 拒绝。

## 4. 运行与故障排查

授权码流程使用 PKCE、state、nonce 和 HttpOnly Cookie。认证事务有效期 10 分钟，兑换码有效期 60 秒，均原子消费。兑换码通过 URL fragment 传给前端并立即清除；JWT 仅通过 POST 响应返回。

未完成事务在后续登录开始时清理；消费流程立即移除 PKCE/nonce 内容，兑换码只保存摘要。现有数据库维护任务可定期删除 microsoft_auth_transactions 中 expires_at 早于当前时间的记录。

Uvicorn 日志屏蔽 `/api/auth/` 查询参数。**部署代理/APM 同样必须屏蔽授权回调查询参数、Cookie、Authorization 头及兑换请求/响应体**；应用过滤器不能处理外部日志。例如 Nginx 对认证路径使用只含 `$uri` 的日志格式，不记录 `$request` 或 `$request_uri`。

| 现象 | 检查项 |
|---|---|
| 没有微软按钮 | `/api/auth/methods`、开关、Client ID、Secret、URL 和 Secure 配置 |
| 微软拒绝回调 | Web 平台、URI 精确匹配、HTTP loopback 限制 |
| 登录无效或过期 | Cookie、主机名混用、跨站部署、刷新或重复兑换 |
| 未授权 | `(tid, oid)` 完全匹配、本地用户启用状态 |
| 身份验证失败 | 后端时钟、微软网络连接、Secret 有效期、账号类型和租户同意策略 |

注销仅清除本系统会话，不注销微软全局会话；再次登录显示账号选择。轮换 Secret 时先创建新值、更新后端并重启验证，再撤销旧值。关闭功能设置 `MICROSOFT_LOGIN_ENABLED=false` 并重启；已有 JWT 仍按原有效期生效，立即撤销某用户访问应禁用该用户。

存在微软用户时数据库降级会拒绝执行，避免丢失身份映射。常规回退使用功能开关，不删除用户和业务数据。

## 5. 验证

```powershell
# backend
uv run pytest tests/test_microsoft_auth.py
# frontend
npm test
npm run build
```

自动测试模拟微软令牌及网络，不替代真实应用验收。上线前用企业和个人各一个测试账号验证：预录入登录、未授权拒绝、禁用、角色跳转、数据隔离、退出/切换、取消、过期与重复回调。缺少应用凭据时标记“真实微软联调未完成”。

官方参考：[授权码流程](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow)、[MSAL Python](https://learn.microsoft.com/en-us/entra/msal/python/getting-started/acquiring-tokens)、[ID Token 声明](https://learn.microsoft.com/en-us/entra/identity-platform/id-token-claims-reference)、[回调 URI 限制](https://learn.microsoft.com/en-us/entra/identity-platform/reply-url)。
