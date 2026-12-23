# 用户删除与用户管理日志

Users 中的删除按钮会要求确认。删除后清除本地密码、Microsoft 身份绑定和待使用的登录交换记录，禁用登录并隐藏该用户；历史聊天、上传文件、扫描及日志保留。既有访问令牌无法继续访问。不能删除当前登录管理员，也不能恢复或修改已删除用户。

原用户名保持占用。Microsoft 身份可以重新添加为新的独立用户，不继承旧账号的数据。服务重启不会恢复已删除的默认管理员。

Logs 的“用户管理日志”标签记录本地及 Microsoft 登录成功／失败、用户创建与删除成功、管理员重置密码及用户自行改密成功。支持按操作、结果、操作者／目标用户关键词筛选和分页。日志保存身份快照，不保存密码、令牌或授权码。没有补造上线前历史记录。

## 更新数据库

先停止旧版 API，在 backend 目录执行 `uv run alembic upgrade head`，然后启动新版 API。新迁移版本为 `20260921_0003`，衔接 Microsoft 登录迁移。已有数据库缺少 deleted_at 时启动会明确提示先迁移；新数据库自动建表包含完整结构。

迁移保留现有用户，新增 users.deleted_at 和 user_management_logs，调整密码约束。存在已删除用户时拒绝降级，避免丢失删除状态；降级会移除用户管理日志表，应先备份。

## 接口

- `DELETE /api/admin/users/{user_id}`：管理员调用，成功 204，删除自己 400，用户不存在或已删除 404。
- `GET /api/logs/user-management`：仅管理员，返回 `{items, total}`。参数：action（login、user_created、user_deleted、password_reset、password_changed）、result（success、failure）、keyword、limit（默认 25，最大 500）、offset（默认 0）。按时间和 ID 倒序排列。
- 原有 Prompt 日志接口保持兼容。

## 验证

后端：`uv run pytest tests/test_user_management_audit.py tests/test_microsoft_auth.py tests/test_complete_prompt_logs.py`。
前端：`npm test`、`npm run build`。

## 已有日志表时的迁移

如果旧启动流程已自动创建 `user_management_logs`，迁移会检查其列、主键和索引，复用兼容结构并保留已有日志，补齐缺失索引。`users.deleted_at` 已存在时也可继续；密码约束仍会更新。结构不兼容时会明确报错，不删除已有表，也不跳过版本直接标记成功。

遇到 `DuplicateTable: user_management_logs` 时，先按[后端更新流程](aws-ubuntu-ec2-backend-deployment-and-update.md)核对备份和现有表结构。用户审计迁移版本为 `20260921_0003`。使用修复后的迁移脚本执行 `uv run alembic upgrade head`，再用 `uv run alembic current --check-heads` 确认数据库已达到所部署代码的迁移头。
