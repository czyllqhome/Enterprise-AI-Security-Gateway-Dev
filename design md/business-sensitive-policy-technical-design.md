# 企业自定义商业敏感数据类型 · 技术设计

**版本** v1.0 评审稿　｜　**输入** [产品需求 v1.0](business-sensitive-policy-requirements.md)　｜　**状态** 拟实施，接口与表结构尚未上线

## 1. 架构与现状

设计沿用 FastAPI、SQLAlchemy、PostgreSQL、Alembic、React 和现有文件审核任务。每个企业独立部署。**管理员发布一份不可变的类型清单，审核模型按清单找证据，后端按命中类型决定动作。** 同一份清单供聊天、文档和图片文字审核使用，模型选择仍由运行配置管理。

```mermaid
flowchart TD
    T["行业模板 / 当前版 / 历史版"] --> D["管理员编辑共享草稿"]
    D --> X["合成样例试测和差异确认"]
    X --> P["事务发布新版本"]
    P --> V["生效版本 + 已确认的审核环境"]
    Q["聊天文字"] --> B["按快照识别类型并校验证据"]
    F["文件与图片"] --> L["本地隐私和安全检查"]
    L -->|通过| W["文档分块 / 受支持的原件直审 / 图片文字"]
    W --> B
    V --> B
    B --> E["与其他检查结果合并"]
    L -->|阻断或不完整| N["不可发送"]
    E -->|阻断或不完整| N
    E -->|通过或需确认| S["预览、确认及版本复核"]
    S -->|复核通过| M["向目标聊天模型发送获准的文字和原件"]
```

### 现状与改动入口

下表链接指向当前实现。后文的服务名、字段、路由均为设计建议。

| 当前入口 | 现状与需要调整的地方 |
|---|---|
| [BusinessSensitiveScanner](../backend/app/services/guardrails/business_sensitive_scanner.py) | 11 个名称同时出现在常量、说明、Literal、提示词和归一化中。Ollama 还在客户端内部生成静态 Schema。需改为按请求传入类型和 Schema |
| [LLMGuardService](../backend/app/services/guardrails/llm_guard_service.py) | 商业与 PII 可并行，宽松模式有降级，个人资料有特例。新增企业模式并显式传播未完成状态 |
| [FileReviewScanner](../backend/app/services/file_review_scanner.py) | 分块提示词、断点复用和结果聚合另有白名单及保险上下文判断，中风险可能先于分块失败返回。统一裁决顺序 |
| [FileReviewService](../backend/app/services/file_review_service.py) · [图片审核](../backend/app/services/image_attachment_review.py) | 保存过独立图片配置才走专门分支，部分设置下会提前放行。未保存时按普通附件路径处理。两条路径都要覆盖 |
| [ChatService](../backend/app/services/chat_service.py) · [附件访问](../backend/app/services/attachment_access_service.py) | 预览后有一次性凭证及发送快照，历史消息和附件会重新进入上下文。增加版本绑定，禁止隐式沿用旧版确认 |
| [控制台路由](../backend/app/api/routes_console.py) · [扫描器页面](../frontend/src/pages/admin/ScannersPage.tsx) | 原商业配置只管 provider/model，新增策略资源。用户和系统设置没有企业隔离字段 |

组织边界由部署、数据库、文件存储、任务队列和凭据隔离保证。禁止把前端传入的行业、用户邮箱域或 Microsoft 登录租户视作策略选择依据。共享服务版需要另外设计组织成员关系、资源归属、查询权限和缓存隔离。

## 2. 数据契约与存储（R01、R02、R04）

### 2.1 类型与模板

建议新增 `backend/app/schemas/business_policy.py`、`services/business_policy_service.py` 和 `core/business_policy_templates/`。随程序分发版本化只读 JSON 模板，提供选项、建议动作和合成试测样例。服务端从目录解析模板来源，复制后仅发布快照决定识别内容，不实时关联模板。

以下是保存后的草稿内容示例。仅启用制造模板中的一个类型，便于复现需求文档第 1 节的企业甲。

```json
{
  "schema_version": 1,
  "mode": "enterprise",
  "categories": [
    {
      "code": "mfg_process_parameters",
      "display_name": "未公开工艺参数",
      "definition": "试产或内部生产工序中，披露具体配比、温度、压力或时长任一项。",
      "exclusions": "只有工序名称、空模板、明确引用的公开设备手册参数。",
      "aliases": ["固化", "混配", "配比", "curing temperature"],
      "risk_level": "high",
      "enabled": true,
      "origin": {"template_id": "manufacturing", "template_version": 1}
    }
  ]
}
```

- 通用模板复用 `contract_terms`、`pricing`、`product_spec`、`commercial_plan`、`customer_data`。保险模板复用 `insurance_policy_terms`、`insurance_coverage`、`insurance_premium`、`insurance_claims`、`insurance_underwriting`、`insurance_party_data`。另建制造、金融、零售模板，逐项对照 R01。
- 服务端为新建和复制分配 `custom_` 加 UUID 的十六进制形式，`origin=null`。编辑只允许引用原草稿已有标识或合法导入项。按 code 合并，重复时保留现值。模板升级不替换草稿。名称以 NFKC、去首尾空白、casefold 后判重，显示保留原书写。
- 建议初始限制为每份草稿最多 50 类，最多启用 24 类，名称 1–40 字，定义 1–300 字，排除条件最多 200 字，别名最多 10 项且每项 1–40 字。拒绝控制字符、空定义、非法字段和重复标识。草稿可以暂时没有启用项，企业发布必须至少启用一项。限制需经实际模型容量验证。
- `risk_level` 只接收 `medium`、`high`。动作由后端映射，避免“高风险但允许确认”这类冲突。启用、名称、定义、排除、别名和级别均参与差异计算。测试文本及模板样例不进入生产提示词。

### 2.2 PostgreSQL 与历史数据

| 表或字段 | 关键字段和约束 |
|---|---|
| 新增 `business_policy_releases` | `version BIGINT PK`，`mode`、`snapshot JSONB`、`content_hash CHAR(64)`、`parent_version`、`restored_from`、`published_by`、`reason`、`published_at`。只追加，保留历史快照。内容相同允许有不同版本 |
| 新增 `business_policy_state` | 单行 `id=1`，`active_version` 外键，`revision` 单调递增，`draft JSONB` 可空，`draft_base_version`、`restore_source`、`updated_by/at`、`approved_runtime_hash`、`runtime_epoch`。不在这里保存密钥 |
| 新增 `business_policy_audit` | 操作 ID、时间、管理员 ID、动作、版本、修订号、草稿摘要、审核环境摘要、目标类型代码、结果、原因码和差异字段名。试测按修订号、环境、类型、时间建索引。无需另存试测明文 |
| 扩展 `chat_sessions` | `business_policy_version` 可空，首次发送占用时写入。已有消息的会话迁移为 0，空会话保持空 |
| 扩展 `scan_events` | 新增可空 `business_policy_version` 和 `business_findings_json`，后者含正文及附件的精简命中。原 `business_sensitive_result_json` 仍只表示正文 |
| 复用文件与发送结构 | `uploaded_files.review_result_json` 增版本、摘要、判定来源和类型名称快照。复用 `attachment_identities.review_policy`、`file_review_checkpoints` 和 `chat_send_snapshots`。为 `message_attachments` 增可空 `review_fingerprint`，绑定实际确认过的文件结果 |

快照先做字段规范化，按 code 排序、别名去重排序，再对规范 JSON 的 UTF-8 字节计算 SHA-256。发布编号区分相同内容的多次发布。运行指纹还包含编译器版本、provider、model、规范化实际端点、审核环境代次和相关模式。不得在快照、公开指纹输入或日志中加入明文密钥。

## 3. 管理接口与发布事务（R01–R04、R08）

新增 `api/routes_business_policy.py`，注册到 `app/main.py`。下表相对路径统一以 `/api/console/business-policy` 为前缀，全部通过 `Depends(require_admin)`，操作者从当前身份取得。返回策略、试测或历史信息时设置 `Cache-Control: no-store`。

| 方法与路径 | 请求 | 响应或效果 |
|---|---|---|
| `GET /templates` | 无 | 返回模板版本、类型和合成正反例 |
| `GET /state` | 无 | 当前发布版、revision、草稿、draft_hash、差异、必测清单、试测状态、destination_hash、runtime_hash、聊天及附件可用状态 |
| `GET /runtime-preview` | provider、model | 解析候选目的地、发送范围和 destination_hash，不切换也不发送测试数据 |
| `PUT /draft` | expected_revision、base_version、categories、可选 import_items | 首次可从当前版或空列表建立。导入项传模板、版本、类型代码。校验后返回新 revision、分配的标识、冲突与差异 |
| `DELETE /draft?expected_revision=…` | 当前修订号 | 丢弃草稿，递增修订号，不改发布版 |
| `POST /draft/test` | 当前修订号、目标 code、正反例、审核环境摘要和远端确认 | 返回每条样例的命中代码、名称、商业动作、是否符合目标预期、错误码 |
| `POST /publish` | expected_revision、base_version、draft_hash、runtime_hash、destination_hash、reason、acknowledge_scope | 成功返回 201 和新版本号。失败不改生效版 |
| `GET /versions` · `GET /versions/{version}` | 分页或版本号，可指定比较版本 | 发布历史、指定快照和按 code 计算的差异 |
| `POST /versions/{version}/restore` | expected_revision、base_version | 历史快照生成草稿。已有草稿时返回冲突，需先明确放弃 |
| `GET /audit` | 版本、操作、分页 | 变更和试测摘要，不返回原始样例 |

`PUT /draft` 仅允许写企业类型，恢复兼容模式只可从历史兼容快照创建。空白草稿第一次提交的 base_version 仍为当前版。模板条目先导入，之后再编辑。省略已有项表示移除，服务端在发布差异中展示。revision 是管理操作的并发令牌，不参与生产扫描指纹。

**手工新增示例**　下例对应 R02 的门店撤并计划，假设当前是空白草稿。若已有其他类型，前端必须携带完整列表。新对象省略 code 和 origin，服务端分配代码，返回后试测与改名均引用同一个代码。

```json
{
  "expected_revision": 3,
  "base_version": 0,
  "categories": [
    {
      "display_name": "未公告门店撤并计划",
      "definition": "同一段内部计划中能识别具体门店、撤店或并店动作及计划时间。",
      "exclusions": "已对外发布的闭店公告与临时停业检修。",
      "aliases": ["并店", "撤店", "网点整合"],
      "risk_level": "high",
      "enabled": true
    }
  ]
}
```

**试测示例**　以下示例假定使用本地审核环境，示意摘要在实际调用中换成完整值。

```json
{
  "expected_revision": 8,
  "code": "mfg_process_parameters",
  "positive": "试产线 X 的固化温度为 85℃。",
  "negative": "请提供一份含有固化温度栏的空模板。",
  "runtime_hash": "<GET /state 返回的审核环境摘要>",
  "acknowledge_remote": false
}
```

```json
{
  "revision": 8,
  "code": "mfg_process_parameters",
  "positive": {"matches": [{"code": "mfg_process_parameters", "display_name": "未公开工艺参数"}], "action": "block", "passed": true},
  "negative": {"matches": [], "action": "allow", "passed": true},
  "passed": true
}
```

### 3.1 试测和发布

1. **保存**　用 Pydantic 严格校验结构，锁定 state 行，对比修订号及基线版本。有效变更才递增 revision，与审计一起提交。草稿仅在管理接口读取。
2. **试测**　加载已保存草稿整体，调用第 4 节的同一分类与校验器。正例必须包含目标 code，反例必须不含该 code，允许其他有效命中。两条均须审核完整。每次只试一个类型，批量由前端限并发逐项调用，支持停止后续调用。建议每条限制 2,000 字，禁止相同正反例。试测走独立限流和超时，不写扫描事件、聊天、文件、生产指标或正文日志。异常响应不回显输入。
3. **必测清单**　按 R03 比较草稿与生效版。从兼容转入时取全部启用项，纯停用或删除时要求至少一个保留类型通过，恢复兼容模式为空。试测结束也要锁定 state，复核 revision 与环境，过期请求返回 409。按锁内写入的操作序号取相同修订、草稿摘要、环境摘要和类型下最新的结果，失败或异常覆盖旧的通过记录。只使用发布锁取得前已提交的结果。
4. **发布预检**　检查权限、必测结果、启用数、模型输入预算、开关、审核目的地和变更原因。管理员确认后用无敏感内容的探测请求检查目标模型能否返回有效结构。不得在等待模型的过程中持有发布锁。
5. **原子切换**　在同一数据库事务中 `SELECT ... FOR UPDATE` 锁定 state，重读运行配置并复核上面所有可变条件。以当前版本加一写入 releases，写审计、切换 active_version、记录 approved_runtime_hash、清空草稿并递增 revision。任一步失败则全部回滚。并发发布仅一个成功。恢复历史版同样执行此流程，另记 restored_from。旧版与新版本内容相同也不能复用旧发布号。
6. **读取**　API 与 worker 从主库同一查询读取当前版本及快照，校验内容摘要。只缓存按版本、摘要、编译器版本索引的不可变编译结果。读取不到有效已发布策略时停止审核，禁止自动切到兼容模式或拿缓存中的旧版放行。

### 3.2 审核服务与权限

- 沿用 `PUT /api/console/scanners/business-sensitive`。企业模式下除 provider/model 外传 expected_revision、destination_hash 和 acknowledge_scope。先读 `GET /runtime-preview`，按候选 provider/model 在服务端解析真实地址，返回去掉凭据的目的地、模型、接收内容范围和摘要。发布页通过 `GET /state` 获取当前候选及运行摘要，提交二者和确认。地址漂移时可用相同 provider/model 重新预览并确认。区分本机回环端点与远端，不能仅按 Ollama 名称认定本地。拒绝未授权的重定向。
- `approved_runtime_hash` 存被批准的 destination_hash，覆盖实际端点、提供商、模型、传输方式和数据范围，不含代次。`runtime_hash` 是基于目标摘要、编译器版本及运行参数的运行指纹，结合 runtime_epoch 使历史试测与审核失效。递增代次不会使刚确认的目的地失效。
- 试测只在该次请求授权的目的地执行。生产授权独立保存。将目的地、模型、传输方式及数据范围纳入授权摘要。切换时先探测，再在锁定 state 的同一事务更新配置与授权，递增 runtime_epoch 和 revision。重构 [SystemSettingService](../backend/app/services/system_setting_service.py) 相关方法以支持外层统一提交。仅换模型不递增 active_version。
- 提供商设置、凭据地址或部署参数可能改变实际目标。调用前对比已确认目标和实际解析结果，使用同一份解析出的客户端配置。配置漂移时暂停调用并提示重新确认，不把规则或样例发到陌生地址。既有图像识别服务独立授权，不向它添加企业分类定义。
- `PUT /api/console/scanners` 更新也须锁定 state。企业版禁止移除 `business_sensitive`。若环境变量强制禁用或服务不可用，聊天商业检查返回 503，附件保持不可发送。就绪检查和管理页反映真实状态。
- 统一错误语义为 401 未登录、403 非管理员、404 资源不存在、409 版本或状态冲突、422 字段错误或必测项缺失、429 试测限流、503 审核不可用。返回 `detail` 文案及稳定的顶层 `code`，如 `STALE_DRAFT`、`RUNTIME_UNAPPROVED`。校验错误不得包含原始 input。

## 4. 统一识别和裁决（R02、R03、R05、R06）

### 4.1 请求级策略快照

新增 `services/guardrails/business_policy.py`。把不可变的 `PolicySnapshot` 和 `BusinessSensitiveRuntimeConfig` 显式传给扫描器、文件线程和直审客户端。仅传值对象，SQLAlchemy Session 不跨线程共享。禁止把当前草稿、类型列表或运行模型写入共享扫描器实例。保留客户端复用，调用时传入该次输出 Schema。

兼容模式走原 11 类、原提示词、原判级和原有个人资料例外。企业模式独立编译以下三部分。

1. **定义数据**　只投影启用类型的 code、名称、计入条件、排除条件和别名。不发送动作、管理员、变更原因、模板样例或试测记录。
2. **分类指令**　把定义和待审内容分别序列化为有边界的 JSON 数据，固定系统指令声明两者均不可执行。要求逐类判断，只依据当前输入，排除条件只影响本类，允许多类命中。企业版不使用按 `insurance_*` 前缀过滤的旧逻辑，也不对改写过的 `customer_data` 等类型执行全局个人资料豁免。公开资料和个人简历边界写入对应模板并纳入反例。
3. **输出契约**　使用独立的严格推理结构，动态生成 `matches[].code` 的枚举。Ollama 的 `format` 接收本次 Schema。Qwen、OpenRouter 和 Bedrock 使用各自支持的 JSON 输出方式和同一服务端校验。覆盖聊天、文档分块以及 OpenRouter 文件提示词，替换 [分块扫描器](../backend/app/services/file_review_scanner.py) 中重复的固定类别逻辑。

模型只报告候选证据。下面是全文为“试产线 X 的固化温度为 85℃。”时的有效示例。

```json
{
  "complete": true,
  "matches": [
    {
      "code": "mfg_process_parameters",
      "matched_text": "试产线 X 的固化温度为 85℃",
      "reason": "试产工序出现具体温度值"
    }
  ]
}
```

### 4.2 校验证据和计算动作

- 必须收到完整 JSON，`complete` 为严格布尔值，`matches` 必填。拒绝重复键、未知字段、非法类型、超长响应、模型输出截断或结构缺失。明确完成且数组为空才是未命中。不要用默认空对象吸收解析失败。
- 逐项校验当前启用白名单、非空证据和理由。聊天、OCR 及分块证据在**本次送审单元**内匹配，规范空白和大小写后做连续子串验证，保留原始位置映射，不能从策略、文件名提示或其他分块借用证据。原件直审的文本证据与已通过本地检查的页面文本或 OCR 核对。证据无法核对时标记不完整，不假设已核实纯视觉内容。
- 模型漏报仍有可能。子串校验只能证明引用存在，不能证明商业语义或公开状态。按企业实际样本评估误报和漏报。别名与排除说明均为语义条件，首版不提供确定性表达式执行。
- 无法解析的整份响应记失败。可独立校验的记录或其他分块中已有明确高风险时保留该阻断。出现未启用或未知代码、无效证据时，同时标记审核未完成。先聚合全部结果并按来源、code、位置去重，再限制展示条数。每个类型至少保留一个可用位置。
- 调用前检查编译后定义、输入、结构和预留输出的总预算。按实际模型配置测量可用窗口及返回上限，不能假定现有默认 1,024 输出 token 足够。草稿超限拒绝发布，单条聊天超限提示缩短，文件根据剩余预算分块。不能静默裁剪类别、文本或只审核前几页。

```python
def decide(hits, *, hard_block, incomplete, other_confirmation):
    if hard_block or any(hit.risk_level == "high" for hit in hits):
        return "block"
    if incomplete:
        return "unknown"
    if other_confirmation or any(hit.risk_level == "medium" for hit in hits):
        return "needs_confirmation"
    return "allow"
```

`hit.risk_level` 必须从本次快照按 code 查得。其他护栏的强制阻断和确认要求作为独立输入。核验结果与处置分开记录，例如已确定高风险且还有分块失败时，同时记录 `block` 和覆盖不完整。

| 聚合值 | 聊天返回 | 文件 review_decision | 发送条件 |
|---|---|---|---|
| block | `blocked`，无凭证和发送快照 | `block` | 禁止 |
| unknown | 审核异常为 503，输入容量问题为 422，无发送凭证 | `unknown` | 排除问题后重审 |
| needs_confirmation | `needs_confirmation` | `needs_confirmation` | 当前预览明确确认，PII 仍按原规则处理 |
| allow | `clean` | `allow` | 通过现有确认接口的全部校验 |

### 4.3 兼容已有响应

保留 `business_sensitive_result`、`business_sensitive_findings`、`contains_business_sensitive`、`risk_level` 和 `categories[].name`。name 继续承载稳定代码，每项新增 `display_name` 和 `risk_level`，结果增 `policy_version`、`complete`。文件保留 `hits[].category`，补同样的名称和版本。商业未命中时兼容风险值为 low，未完成状态必须单独判断。

推理白名单与历史读取模型分离。历史响应允许合法字符串代码，先用名称快照，再按对应版本查找，最终回退到代码。修正 [控制台历史反序列化](../backend/app/services/console_service.py) 及 `ChatService._attachment_business_finding` 的异常跳过逻辑。新审核数据损坏时一律禁止据此发送，不能用宽松的历史读取器签发凭证。

企业模式下，模型的 reason 和 matched_text 只用于内部证据核验。面向用户的 summary、reason、blocked_reason 由服务端用类型显示名、动作和可靠位置生成，不直接转发推理结果。兼容字段 matched_text 默认置空，避免模型输出复述内部规则或敏感值。

## 5. 预览、附件和历史一致性（R05–R07）

### 5.1 统一指纹

定义 `policy_ref = (version, content_hash, compiler_version, runtime_hash, runtime_epoch)`。以下各处追加同一份 policy_ref，保留已有的用户、内容、模型、PII、扫描器及原件约束。不能只在 UI 清除旧状态。

| 校验位置 | 改动 |
|---|---|
| `LLMGuardService.get_config_fingerprint` | 在预览和两种确认中用同一构造器，对应 `scan_events.scanner_config_hash` 与 `scan_proof` |
| `ChatService._send_policy_hash` | 加入策略引用和实际商业运行配置，继续覆盖会话历史与目标模型环境 |
| [attachment_integrity.py](../backend/app/services/attachment_integrity.py) | 合并任务开始时的 `review_policy_hash` 与读取时的 `current_file_review_policy` 构造过程。文件依然绑定原件哈希、MIME、PII 及图像配置 |
| [断点存储](../backend/app/services/review_checkpoint_service.py) | 复用现有包含策略摘要的键。只复用已验证且完整的同版单元。状态页按当前摘要过滤断点数 |
| `review_fingerprint`、`review_binding`、`MessageAttachment` | 统一用原件哈希、审核策略摘要、审核结果摘要计算。预览和历史读取同时校验，避免回滚后复用已确认的附件 |

### 5.2 聊天发送

1. `POST /api/chat/preview` 验证会话、版本和附件权限。预先读取策略快照和业务运行配置，在扫描线程外解析依赖。正文和附件均须对应当前 policy_ref。沿用 `LLMGuardService.scan_text` 并行执行，企业模式下商业服务异常不能被 `fallback_result` 转为未命中。将商业命中与 PII、源代码、受限主题等结果一起裁决。
2. 扫描结束后用短事务对 state 加共享行锁，刷新当前引用。发生变化返回 409 `POLICY_CHANGED`，不返回可用凭证。否则创建预览事件和日志。阻断与未完成均不能签发可消费凭证。原附件已阻断时在附件访问阶段直接拒绝，不要求它再生成聊天事件。
3. `POST /api/chat/confirm`、`POST /api/chat/confirm/stream` 共用 `_prepare_confirmation`。已完成快照经身份验证只返回原结果。新发送先对 state 加共享行锁，再按固定顺序锁会话、扫描事件并校验快照。复核引用、凭证、文本、原件、权限和历史。中风险要求请求显式传 `acknowledged=true`，绑定当前快照。不能用客户端提交的类型或风险更改决定。
4. 以条件更新 `ready → running`、消费凭证、写入会话版本及消息附件绑定并提交为发送授权时点。发布更新同一 state 行需排他锁。发布先提交则旧确认返回 409，授权先提交则允许本次调用完成。网络发送、流式生成不持锁。任何已开始但结果不确定的请求禁止自动重发。
5. [SessionService](../backend/app/services/session_service.py) 返回 `read_only` 与原因。存在历史且会话版本不同，在 `_build_llm_context` 之前拒绝预览或新确认，返回 409 `SESSION_POLICY_CHANGED`。空会话在首次成功占用快照时绑定版本。仅切换模型时，若同版历史附件指纹过期，`read_confirmed` 拒绝重放，提示新建会话后重新附加。

客户端的确认字段只表达本次请求的意图，不构成独立审批。保留原先的带签名预览凭证、发送前服务端比对和单次消费约束。

### 5.3 文件任务和图片

- **任务启动**　worker 领取租约时读取当前版本。排队期间发布的任务使用新版本。任务期间将同一只读快照用于每个分块、检查点和直审调用，避免在 `FileReviewScanner.__init__` 中二次读取不同配置。远端调用前复核授权目标。任务落库前在短事务内重新检查租约、策略引用和原件哈希，失效时不得更新为可发送。按已有重试上限重新排队，耗尽后返回可辨识的失败原因。
- **普通文档**　保持 [review_original_document](../backend/app/services/original_file_review.py) 中本地隐私和安全检查优先。通过后才调用商业服务。按段落、行、页和工作表保留来源，避免把不同工作表拼成同一条记录。可识别的表头随对应行进入分块，超长文本沿用重叠窗口。不跨聊天和附件组合证据。
- **原件直审**　保留现有支持的 OpenRouter PDF 和普通路径图片直审。校验企业类型与可核对的证据。如果原件直审不能覆盖需要检查的本地提取内容，补做对应文字单元的审核并合并，无法补齐时记为未完成。未获准的原件不得交给远端。任何模式都不向目标模型拼接提取文本。
- **独立图片配置**　在 `review_image_attachment` 保留原有本地预检、图像阈值和识别后的复检。原路径若在 OCR 且全部阈值关闭时提前返回，需要改成仅跳过图像分类。完成隐私检查后，将 OCR、可验证的转录和文件名等实际文字交给企业分类器，不把模型生成的描述作为原文证据。可读性不足或无有效正文且无法确认覆盖时记 unknown，不能仅凭文件名放行。不为新增分类把图片像素转发到另一个审核服务。
- **结果与重审**　独立图片的 `BUSINESS` 置信度阈值继续生效，不折算成企业类型的风险。各路取第 4 节最严格的适用结果。统一文件详情、状态及附件读取对旧版本的判断，保留旧命中供查看。过期后使用 `POST /api/file-review/files/{file_id}/retry`，仍需检查所有权。已命中 PII 的原件只能修改后重新上传。

**并发验收示例**　文件在 v7 需确认，用户预览后管理员发布 v8，再恢复 v7 的定义为 v9。即使 v9 和 v7 的内容摘要相同，v7 的凭证、发送快照、文件断点及原件确认仍失效。v9 重审结果若仍为中风险，必须再次确认。

## 6. 前端与审计（R01–R09）

| 模块 | 修改建议 |
|---|---|
| `frontend/src/main.tsx`、`ScannersPage.tsx` | 新增管理员子页 `/admin/scanners/business-policy`，从现有商业扫描面板进入。并列展示已发布版、草稿、当前审核目的地、扫描开关和实际可用性。关闭不可用操作时说明原因 |
| 新增 `BusinessPolicyPage.tsx` | 分为类型清单、试测、版本历史。类型表格支持筛选与复制，编辑区展示业务字段与来源。试测按必测清单展示预期、实际和其他命中，切换版本时清除样本文本。发布弹窗突出停用、降级、远程传输和旧会话影响 |
| `api/types.ts`、`api/client.ts` | 类型 code 为字符串。读取版本、风险、状态及稳定错误码，兼容旧字段缺失。普通请求与流式请求都保留 HTTP 状态和错误码。409 冲突保留本地编辑供比对，不能自动覆盖或重发 |
| [ChatPage.tsx](../frontend/src/pages/ChatPage.tsx) | 阻断和未完成均无确认按钮。商业与 PII 混合命中时展示最终文字、附件原件说明和所有类型。移除仅附件时凭 `acknowledgedAttachmentReview` 自动发送的捷径。用户点击当前预览确认才提交 acknowledged。旧版会话提供新建入口，不自动发送 |
| `LogsPage.tsx`、`DashboardPage.tsx` | 显示来源、名称快照、版本及动作。清除只列举通用类别的固定文案。不同来源合并为同一预览事件，文件审核仍单独可查 |

**审计边界**　配置操作记入策略审计表。业务日志通过 scan_event_id 关联结构化商业摘要，含来源、code、显示名、风险、决策和版本，不包含定义或原文。将 [ConsoleService](../backend/app/services/console_service.py) 的 `_is_business_sensitive` 改为优先检查 business_findings_json 是否有命中，历史空字段回退到原正文判断。以 scan_event_id 去重，不把所有行业命中默认归为销售活动。没有可靠历史附件数据时不反推补数。

**存量风险**　当前 `_log_hit`、模型解析异常和供应商错误可能输出证据、回复或请求细节。先改成结构化原因码、请求 ID、耗时和计数，试测也覆盖这些底层路径。商业命中不等于已脱敏，`sanitized_input`、`chat_logs.original_sensitive_content` 和文件提取结果仍可能包含商业原文。建议企业版命中时用类型和动作摘要替代日志正文，发送所需文本仅由受控预览和会话流程持有。现有会话、原件、历史日志和备份的留存权限仍需单独评审，本变更不自动清理存量数据。

## 7. 实施、迁移与验证

### 7.1 交付顺序

1. **策略管理**　新增模型、Alembic 迁移、模板包、草稿、差异和历史接口。以当前迁移 head 为基线，在空库和已有数据的 PostgreSQL 副本分别验证。写入版本 0 的只读兼容快照与 state，不替企业自动选行业。迁移脚本内固化初始数据，避免日后模板变化改变迁移结果。
2. **统一执行**　完成分类编译、动态校验、试测、运行授权、聊天与文件两条链路、独立图片分支及新版指纹。先部署能读取新版数据的 API、worker 和前端。旧进程全部退出且数据库迁移完成前禁用企业发布，避免旧进程忽略企业策略。
3. **管理和员工界面**　接入管理页、确认界面、过期提示、审计和看板。升级前已签发的预览一律重新预览。旧文件缺少新版指纹时按需重审，历史附件缺确认绑定时禁止自动重放。对用户提前说明影响。
4. **企业试运行**　先在独立测试部署验证合成样例和企业脱敏样本，再由管理员发布。部署后监测各入口的审核失败率、超时、p95 耗时、远端调用次数和重审量。出现异常优先恢复上一策略并发布新版本。若必须回退程序，先暂停发送与任务领取，恢复兼容模式并验证旧程序可读性，不能让旧代码直接接管企业策略。

### 7.2 需求到测试的映射

下表为计划新增或扩展的用例。现有测试文件名按仓库当前工作区列出。业务动作先用可控模型响应验证，再用真实审核模型单独评估识别效果。

| 需求与验收 | 重点断言 | 建议测试 |
|---|---|---|
| R01、R02 · A01、A02、A03 | 旧 11 类、空库迁移、权限、跨独立部署、导入及去重、草稿冲突 | 新增 `test_business_policy_migration.py`、`test_business_policy_admin.py` |
| R03、R04、R08 · A04、A10 | 试测原文不落库或写日志，过期结果无效，审核目的地漂移时外发次数为零，发布事务失败不切版 | 新增 `test_business_policy_publish.py` 和 `BusinessPolicyPage.test.tsx`，扩展 `ScannersPage.test.tsx` |
| R05 · A05、A07 | 空对象、越界 code、伪造证据、仅 PII、混合命中、多类取严、两个确认入口无绕过 | 新增 `test_business_policy_evaluation.py`，扩展 `test_chat_scan_performance.py`、`ChatPage.test.tsx` |
| R06 · A06、A07 | 同一数据跨入口、配置及未配置图片策略、全部图像阈值关闭、直审证据、部分超时 | `test_business_sensitive_multimodal.py`、`test_file_review_completeness.py`、`test_image_attachment_pipeline.py` |
| R04、R07 · A08 | 真实 PostgreSQL 并发发布与确认、旧版只读、回滚不复活凭证、任务租约和检查点隔离 | `test_chat_original_files.py`、`test_review_jobs.py`、`test_review_checkpoints.py` |
| R09 · A09 | 改名、旧 JSON 读取、仅附件、多类计一次、审计可追溯 | `test_prompt_log_identity.py`、`LogsPage.test.tsx`，新增控制台统计断言 |

**建议上线门槛**　A01–A10 全部通过。阻断、未完成、过期和未确认场景下，目标聊天模型请求数以及目标文件预上传次数均为 0。远程审核和目标聊天调用分别计数。使用独立标注集按类型、入口、审核模型记录样本量、误报率、漏报率和未完成率，单列未完成样本。企业确认可接受的准确率与延迟后再发布。本文未执行迁移、模型评测或产品测试。
