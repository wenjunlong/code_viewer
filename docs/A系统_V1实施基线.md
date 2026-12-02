# A 系统 V1 实施基线

状态：可进入开发  
版本：1.0  
适用范围：A 系统首个可用版本  
上位文档：`A系统完整设计报告_V6.1.docx`

## 1. 本文解决什么问题

完整设计报告定义了产品目标、事实与解释边界、版本更新原则和完整概念模型。本文只补齐开始编码必须确定的内容：首版范围、技术栈、进程边界、物理存储策略、API、失败处理、性能目标和交付顺序。

本基线遵守三个原则：

1. 首先保证事实正确、版本不混用和失败可恢复；不为未来能力预建复杂平台。
2. 优先组合成熟工具；A 只实现适配、校验、编排和呈现。
3. 默认由 3 至 5 人团队维护；基础设施种类、部署单元和自研框架数量保持最少。

## 2. V1 范围

### 2.1 必须交付

V1 只承诺下面这一组经过验收的能力：

| 项目 | V1 范围 |
|---|---|
| 使用方式 | 单组织内部部署；多个项目；管理员和只读用户两种角色 |
| 源码 | 服务端可访问的本地 Git 工作树；支持已提交内容和未提交内容快照 |
| 语言组合 | Java 17/21 + Spring Boot 3.x + MyBatis 3.x + Maven 3.9.x；Python 3.11/3.12 + FastAPI + SQLAlchemy 2.0；JavaScript、TypeScript、HTML、Bash 兼容 Shell、Go、常见配置格式和独立 PostgreSQL SQL 通用静态事实 |
| B 的数据库 | PostgreSQL 14 至 17；只读采集结构，不读取业务行 |
| 代码事实 | 文件、类型、函数/方法、路由、调用和可验证控制关系；独立 SQL及 Java/Python/JS/TS/Go/Shell 静态内嵌 SQL；JS/TS 模块；HTML 引用；Shell 命令；Go 声明；配置结构与静态引用 |
| 数据事实 | schema、表、视图、字段、主外键、唯一/检查约束、索引、可读取的触发器和函数定义 |
| 代码与数据连接 | 数据源到数据库连接的显式绑定；SQL 到表/字段；代码位置到读写操作 |
| 理解内容 | 系统总览、主要流程、核心表说明、步骤说明、输入输出、异常和证据 |
| 页面 | 项目总览、数据设计、表详情、流程详情、证据跳转、版本状态、变化摘要 |
| 更新 | 手工触发；同一项目任务合并到最新目标；增量失效；原子发布；旧任务不得覆盖新版 |
| 模型 | 一个 OpenAI 兼容的模型接口；模型只能使用 A 提供的只读工具 |

“支持”必须表示验收材料中对应能力已经通过，不表示对该技术组合的任意写法都能完整分析。无法确定的结果必须标成 `unknown` 或 `possible`，不能猜测补齐。

### 2.2 明确不进入 V1

- MySQL、MariaDB、SQL Server、Oracle，以及 PostgreSQL 以外的 B 数据库。
- Kotlin、Rust、C/C++ 等未注册源码语言，Gradle，以及 MyBatis/SQLAlchemy 2.0 以外的 ORM；React/Vue/Node 等框架专属语义不由通用 JS/TS 适配器承诺。
- Django、Flask 等其他 Python Web 框架；FastAPI `Depends` 依赖边和 `include_router` 组合前缀、SQLAlchemy ORM 字段级关系、运行时反射、动态导入、猴子补丁和无法静态确定表名的查询不作为 V1 确定事实。
- 自动运行 B、安装 B 的依赖、执行数据库存储过程或读取业务数据。
- 运行时链路追踪、生产流量采样和自动修改 B 的代码。
- 公有 SaaS、多租户计费、细粒度项目 ACL、多人编辑说明。
- Kubernetes、Kafka、Redis、Elasticsearch、独立向量数据库和微服务拆分。
- HA 自动故障转移。V1 通过备份和可重跑任务恢复。
- 动态插件加载、插件市场或通用插件 SDK。源码适配器使用仓库内稳定 `SourceAdapter` 接口和静态注册表。

新增上述能力前必须先有真实需求、独立验收样例和维护负责人。

## 3. 首版纵向闭环

第一个可演示且可验收的闭环固定为同一发布模型下的两条源码事实链：

1. 管理员创建项目，配置一个本地 Git 仓库和一个 PostgreSQL 只读连接。
2. A 固定 Git 快照并采集数据库结构，形成唯一的 `analysis_input`。
3. Java 链识别一个 Spring 路由、绑定到 Java 方法、MyBatis Mapper 和 SQL；Python 链识别一个 FastAPI 路由、显式函数调用和 SQLAlchemy 声明式模型/可静态确定查询；混合仓库识别 JS/TS 模块与调用、HTML 引用、Shell 命令/文件关系、Go 声明/调用、配置结构/引用和独立 SQL 表字段关系。
4. SQLGlot 按 PostgreSQL 方言解析 SQL，并在显式数据源绑定下连接到真实表字段。
5. 事实和证据通过程序校验后，模型生成一个流程和一张表的说明。
6. 发布事务同时写入页面文档和当前发布指针。
7. 页面能够从流程跳到表、从表跳回流程，并打开准确源码或数据库定义。
8. 删除一个唯一约束后重新分析，旧解释过期，新页面不能继续声称该约束存在。

上述源码链和 PostgreSQL 闭环通过前，不再扩展其他语言、其他 Python 框架或第二种数据库。

## 4. 技术选型

### 4.1 固定技术栈

| 部分 | 选择 | 约束与理由 |
|---|---|---|
| 运行语言 | Python 3.12 | 成熟版本；分析编排、数据库采集和模型 SDK 生态完整 |
| Web API | FastAPI + Pydantic 2 | 类型化请求响应并自动生成 OpenAPI；不自研 Web 框架 |
| 数据访问 | SQLAlchemy 2.0 同步 API + psycopg 3 | 同步代码更易调试；V1 并发目标不需要异步 ORM |
| 迁移 | Alembic | 只允许迁移脚本变更正式数据库，不在启动时 `create_all` |
| A 的数据库 | PostgreSQL 17 | 同时承担正式数据、页面读模型和任务租约；不增加 Redis |
| 前端 | Vue 3 + TypeScript + Vite | 组件与类型能力成熟；首版不引入全局状态框架 |
| 图展示 | Cytoscape.js | 只负责流程和局部关系图；列表与详情使用普通 HTML |
| Java 环境 | Eclipse Temurin JDK 21 | 运行 JDT/Joern 和分析 Java 17/21 项目 |
| 代码分析 | Git CLI、Tree-sitter、Python 标准库 `ast`、Eclipse JDT、Joern | Python 语法与显式调用优先使用标准库 AST；各工具只承担已验证的事实能力 |
| SQL/数据库 | SQLGlot、SQLAlchemy Inspector、PostgreSQL 系统目录 | SQL 方言始终显式指定为 PostgreSQL |
| 测试 | pytest、Vitest、Playwright | 后端、前端和关键用户路径分别覆盖 |
| 本地部署 | Docker Compose | 启动 PostgreSQL、Web、Worker；不要求 Kubernetes |

依赖在锁文件和工具镜像中固定到具体补丁版本。升级依赖必须重跑能力样例。本文只固定兼容主线，避免把容易过期的补丁版本写进架构正文。

### 4.2 有意不采用的方案

| 不采用 | V1 替代方案 | 原因 |
|---|---|---|
| Celery + Redis | PostgreSQL `job` 表、租约和 `FOR UPDATE SKIP LOCKED` | 任务量低；少维护一种基础设施 |
| 多个网络微服务 | Web 与 Worker 两个进程、一个代码库 | 工具隔离用子进程即可，网络服务没有带来当前收益 |
| 每种事实一套完整历史表 | 稳定对象、内容版本、输入映射和通用关系表 | 保留可追溯性，同时控制迁移和查询数量 |
| 页面实时拼装几十张事实表 | 预生成 `read_ui.document` JSON 页面文档 | 页面读取稳定且容易保持同一发布版本 |
| 向量数据库/RAG 平台 | 结构化上下文文档和受控查询 | 首版问题以确定对象和关系为主，不需要语义全库搜索 |
| 自建账号密码 | OIDC；开发环境显式启用本地用户 | 减少凭据和找回密码维护责任 |

## 5. 运行架构

V1 只有三个长期组件：

```text
Browser
  |
  v
Web: Vue 静态资源 + FastAPI API
  |
  +--------------------+
  v                    v
PostgreSQL          受控文件目录
  ^                    ^
  |                    |
Worker ----------------+
  |
  +-- Git / Tree-sitter / JDT / Joern / SQLGlot 子进程
  +-- B PostgreSQL 只读连接
  +-- 模型 API
  +-- 固定 publication/input 上的受限 InvestigationAgent
```

- Web 只处理短请求，不在请求进程中执行分析。
- Worker 从 PostgreSQL 领取任务。默认全局同时运行 2 个任务，同一项目最多 1 个分析任务。
- 工具通过明确参数的子进程启动。每次运行使用独立工作目录、超时、内存上限和日志文件。
- Web 和 Worker 使用同一 Python 包，避免复制领域规则。
- Vue 构建产物由 Web 同源提供。生产环境 TLS 可由现有反向代理终止。
- 受控文件目录保存内容寻址的源码、原始数据库定义、工具输出和日志。PostgreSQL 只保存路径、哈希、大小和引用。

## 6. 后端模块边界

代码按业务模块组织，不按“controller/service/repository”横向切成大量目录。

```text
backend/a_system/
  api/                 HTTP 路由、鉴权、Problem Details
  projects/            项目、仓库、连接配置
  snapshots/           Git 快照和内容存储
  capture/             PostgreSQL 结构采集
  source_adapters/      统一契约、注册表和内置源码适配器
    java_spring_mybatis/
    python_fastapi_sqlalchemy/
  facts/               统一对象、关系、证据和校验
  understanding/       模型工具、输出校验、解释依赖
  jobs/                领取、租约、取消、重试
  publishing/          页面文档生成和原子发布
  reading/             当前版本读取与证据打开
  db/                  SQLAlchemy 映射和 Alembic
```

源码语言和框架分析必须实现同一个窄接口。Java/Spring/MyBatis、Python/FastAPI/SQLAlchemy、JavaScript/TypeScript、HTML、Shell、Go、配置与 SQL 是随应用发布、显式注册的内置 `SourceAdapter`：

```python
class SourceAdapter(Protocol):
    key: str
    suffixes: frozenset[str]
    capabilities: tuple[Capability, ...]
    tools: tuple[Tool, ...]

    def analyze(self, *, repository_name: str,
                files: tuple[tuple[str, bytes], ...]) -> AdapterResult: ...
```

`AdapterResult` 只包含 `FactDraft`、`RelationDraft`、`FlowDraft`、`EvidenceRef`、限制说明和最小统计信息。适配器负责识别自己声明的后缀和框架语义，但不能持有数据库会话，不能创建 Artifact/Evidence/Fact/Relation 正式记录，也不能发布或生成业务解释。通用 core 负责把草稿统一校验、转成内容寻址证据、绑定数据库事实、持久化并发布。

注册表是语言差异的唯一入口，统一提供适配器后缀、worker 工具清单和能力声明。通用 core 不允许按 `.java`、`.py` 等后缀分支，也不保留 `_link_java_*`、`_link_python_*` 一类语言专用连接函数。新增语言或框架的标准改动是“一个内置适配器 + 注册项 + fixture/黄金结果”；如果统一草稿确实无法表达新事实，才讨论扩展契约。V1 使用仓库内静态注册，不做入口点扫描、运行时下载、动态插件加载、插件市场或通用插件 SDK。Tree-sitter、JDT、Joern、Python `ast`、MyBatis 解析和 SQLGlot 是内置适配器可组合的成熟实现工具，不各自形成面向 core 的另一套领域接口。

## 7. 前端边界

V1 核心阅读路由包括：

| 路由 | 内容 |
|---|---|
| `/projects` | 项目列表和分析状态 |
| `/projects/:id/overview` | 系统总览、当前版本、主要流程和数据对象 |
| `/projects/:id/data` | 业务对象/表索引和筛选 |
| `/projects/:id/data/:objectId` | 表、字段、约束、SQL 使用和相关流程 |
| `/projects/:id/flows/:flowId` | 流程图、步骤、输入输出、异常和数据操作 |
| `/projects/:id/changes` | 最近发布变化和失效/重建结果 |
| `/projects/:id/investigations` | 固定发布上的只读调查、分级结论、工具步骤和解释精修入口 |
| `/projects/:id/issues` | 已发布 claim 的问题、评论与整改状态 |
| `/projects/:id/settings` | admin 项目输入配置 |

页面只读取 `read_ui.document`。事实详情和源码片段通过证据接口按需读取。前端不自行合并两个发布版本：第一次响应返回发布序号，后续展开请求带该序号；服务器发现版本变化时返回 `409 publication_changed`，前端提示并整体刷新。

首版不引入 Pinia。登录用户、当前项目和发布序号使用 Vue composable；服务端数据由各页面加载并按键缓存。只有出现跨页面复杂编辑状态后才重新评估全局状态库。

## 8. 数据存储策略

`A系统_V1数据库.sql` 保留完整设计的关系模型上界；实际部署 schema 以 Alembic 迁移为唯一权威。为遵守小团队和简单可靠原则，V1 不为尚未出现的独立查询需求复制同一份材料：OIDC 身份不再落 `user_account`；能力配置使用版本化 `unsupported.yaml`；源码位置使用内容寻址 Artifact + Evidence；工具运行结果保存在终态 Job progress，并复制到不可变发布文档；发布前检查由发布事务直接执行；模型上下文从同一 input 的不可变页面和 Evidence 构造，ModelRun 记录 input、target、配置和结果 Artifact。只有出现独立审计查询或保留策略需求时，才把这些 JSON/Artifact 映射拆成 `capability_profile`、`source_file`、`tool_run`、`result_check`、`staging.llm_context` 或 `read_llm.context` 表。

与完整报告相比，V1 做以下收敛：

1. `meta` 保存项目、连接、输入、任务、能力和发布记录。
2. `core` 保存内容寻址材料、稳定事实对象、事实版本、输入映射、关系、证据和解释。
3. `staging` 只保存发布前已经生成好的页面文档，不复制全部事实表。
4. `read_ui` 每行保存一个可直接返回的页面 JSON 文档；每个 publication 持有一套完整页面文档。
5. `read_llm` 每行保存一个模型目标所需的结构化上下文。
6. `meta.insight_issue` 保存用户针对具体已发布 claim 的整改状态；`meta.insight_issue_event` 以追加事件保存报告、评论、解决和重开。issue 冻结来源发布序号、目标稳定键、claim 哈希以及 claim/证据摘要，后续 publication 不覆盖这份来源快照。
7. `meta.investigation` 固定 publication/input、预算和停止原因；`core.investigation_step`、`core.investigation_claim` 及证据连接表保存可审计动作、观察哈希和分级结论，完整 observation/result 仍使用内容寻址 Artifact。

大文本和工具原始输出不放 JSONB，放受控文件目录并以 SHA-256 寻址。JSONB 只保存边界清楚、会整体读取的属性或页面文档。用于连接、过滤、排序和一致性检查的字段必须是普通列。

事实采用“稳定身份 + 内容版本 + 输入映射”：对象身份不因标题改变；内容相同的版本可复用；一个分析输入明确映射到当时使用的版本。关系首版按输入保存，依靠保留期清理，避免过早实现复杂的关系版本区间。

按需生成某个详情时，分析输入不变，但会产生一个新的页面 publication。发布程序先从基线 publication 复制未变化的页面文档，再用 staging 中的变化覆盖。页面文档数量远小于事实数量；V1 接受这部分复制，以换取不可变发布、按主键读取和简单回滚。正式事实和大文件不复制。

默认保留当前发布、最近 20 个发布和所有被手工固定的发布。清理任务先删无引用页面文档和关系，再删无引用事实版本及文件；不得删除运行中任务和保留发布引用的内容。

## 9. 任务和发布

### 9.1 状态机

```text
queued -> running -> succeeded
                  -> failed
                  -> cancelled
```

分析任务内部阶段记录在 `progress` JSON 中，但不再建立第二套阶段状态机。阶段固定为：

```text
snapshot -> capture -> analyze -> validate -> explain -> prepare_read -> publish
```

Worker 在一个短事务中用 `FOR UPDATE SKIP LOCKED` 领取任务，写入 `lease_owner` 和 `lease_until`。执行期间每 30 秒续租。Worker 退出后，租约过期任务可以重领；每个阶段必须通过输入哈希和唯一键做到重复执行安全。

失败重试规则：

- 数据库瞬时连接错误和模型 429/5xx：指数退避，最多 2 次自动重试。
- 解析错误、权限不足、输出校验失败：不自动重复；保存明确失败范围。
- 工具超时：终止整个子进程组，任务失败或按能力降级，不能留下孤立进程。
- 用户取消：设置 `cancel_requested`；Worker 在阶段边界和外部调用等待中检查并停止。

### 9.2 原子发布

耗时工作全部在发布事务之前完成。发布事务只做：

1. 锁定 `meta.project_state`。
2. 核对目标输入仍是最新目标，基线发布未改变。
3. 校验必需能力和文档已完成，且没有严重检查错误。
4. 创建发布记录；从基线复制未变化的页面文档，用 staging 文档覆盖变化，并更新 `read_llm`。
5. 更新项目当前发布指针、输入和任务状态。
6. 提交后发送进程内通知；通知丢失不影响正确性。

任何一步失败都回滚。重试先按 `job_id` 查询现有发布，保证每个任务最多发布一次。同一 `analysis_input` 可以因按需生成详情产生多个页面 publication。

## 10. API 约定

完整草案见 `A系统_V1_OpenAPI.yaml`。所有接口遵守：

- 路径前缀 `/api/v1`，JSON 字段使用 `snake_case`。
- 时间为 UTC RFC 3339，数据库使用 `timestamptz`。
- 列表使用不透明 cursor；V1 不提供任意字段排序。
- 错误采用 `application/problem+json`，稳定错误码放在 `code` 字段。
- OpenAPI 门禁逐项比较契约中明确声明的非 2xx 状态与运行时 schema；字段校验错误声明为 `422`，缺少配置修改前置版本声明为 `428`，两者都使用统一 Problem schema。
- 创建分析接受 `Idempotency-Key`；同一键返回原任务。
- 页面响应包含 `publication_id` 和 `publication_sequence`。
- 依赖固定版本的读取通过 `X-Publication-Sequence` 传入版本；不匹配返回 409。
- 配置修改使用 `If-Match` 携带 `config_revision`，避免两人覆盖。
- 反馈创建只接受当前 publication 中 flow 或 data object 的具体 claim 索引；服务器从已发布文档生成快照，不接受客户端自报 claim 或证据正文。相同项目、稳定目标和 claim 哈希只能报告一次。
- 已认证用户可以列出、读取、报告和评论 insight issue。只有 `admin` 可以用 `If-Match` 修改 `open/resolved` 状态；解决和重开只是整改状态，不是发布审批。
- 反馈事件只追加，不提供删除接口。V1 不提供 assignee、SLA、优先级或独立工作流状态机。
- 密码、令牌和私钥永不出现在请求回显、任务正文或日志中，只传 `credential_ref`。

## 11. 模型接入

V1 使用一个 OpenAI 兼容的 HTTP Provider，但在代码中保留窄的 `ModelClient` 接口。确定性分析后的调查使用固定状态机、固定预算和白名单工具的 `InvestigationAgent`；不实现用户可编排的通用工作流引擎或多 Agent 平台。

模型可调用且只可调用：

- `get_flow_context`
- `get_data_context`
- `get_object_definition`
- `read_source`
- `find_usage`
- `query_analysis`
- `compare_publications`

每次调用必须带 `analysis_input_id`，服务端校验对象属于该输入并记录返回哈希。模型不能获得数据库连接串、文件系统任意路径或通用 shell。

ReAct 调查还必须绑定不可变 `publication_id`。服务端注入 project/input/publication，模型不能覆盖；每轮只允许返回一个结构化 action 或 final。系统保存工具名、规范化参数哈希、观察 Artifact/hash、Token 和停止原因，但不要求或保存隐藏思维链。默认最多 8 个工具步骤，重复动作、时间、Token 或观察字节超限时以 partial/exhausted 有界终止。

调查 claim 使用 `supported/possible/unknown/contradicted` 分级。调查默认独立保存，不修改 Fact/Relation 或 current Publication；只有 admin 明确应用 refinement，且复用现有 ExplanationResult、证据白名单和危险语义校验通过后，才通过原子发布事务产生新的不可变解释版本。

主分析期间，模型通过服务读取当前任务的 `staging.llm_context`；发布后，按需详情任务读取相同输入的 `read_llm.context`。两者使用同一响应 schema 和权限检查，不能退回读取当前页面拼凑上下文。

模型输出使用 Pydantic 定义的结构化 schema，至少包含标题、摘要、输入、输出、条件、异常、状态变化、问题和逐项证据引用。程序执行以下硬校验：

- 引用存在且属于当前输入；
- `certain` 关系不能引用 `possible` 事实作为唯一依据；
- SQL 连接不能被写成数据库外键；
- 未完成、等待和回调不能被写成最终完成；
- 关键候选步骤没有被无说明遗漏；
- 每个问题包含触发条件、影响对象和证据。

默认每次分析最多 50 个模型任务、累计 100 万输入 token；单请求 120 秒超时，最多重试 2 次。达到预算后停止生成非核心详情，保留已经通过检查的结果，并在项目状态中说明限制。预算可由管理员降低或提高。

## 12. 安全基线

- 生产环境使用 OIDC。A 只保存 Provider subject、显示名和角色，不保存密码。
- 登录、回调和退出由 `/auth/login`、`/auth/callback`、`/auth/logout` 三个同源 Web 端点完成；API 通过 HttpOnly、Secure、SameSite=Lax 的签名会话 cookie 识别用户，不把 OIDC token 交给前端 JavaScript。
- `admin` 可以配置项目、连接和发起分析；`reader` 不能执行管理写操作，但可以对已发布 insight 报告问题和追加评论。项目详情为保持前端读取流程稳定仍返回配置数组字段，但 reader 响应中的 `repositories` 和 `database_connections` 固定为空，服务端不为 reader 查询或序列化管理配置。解决或重开反馈仍限 `admin`，且不代表批准发布。
- 本地开发认证必须显式设置 `AUTH_MODE=dev`，且 Web 只能监听 loopback；生产配置拒绝此模式启动。
- B 数据库账号必须只读。采集器使用允许列表中的固定元数据查询，不提供任意 SQL 接口。
- PostgreSQL 14–17 发布矩阵为测试库启用原生 statement 日志；日志前缀包含角色和 `application_name`。矩阵只审计 `a_system_catalog_reader` 的 `a-system-metadata-capture` 会话，屏蔽 SQL 字符串字面量后拒绝 `FROM/JOIN/TABLE business.*` 和 `COPY business.* TO` 等业务行读取，权限探针使用独立应用名，避免把测试自身的拒绝查询计入采集器审计。
- 数据库目标地址通过管理员配置的 CIDR/主机允许列表校验；解析 DNS 后再次校验 IP，阻止访问云元数据和内部未授权地址。
- Git 仓库根目录在管理员允许的路径下。所有实际文件路径 `resolve()` 后必须仍位于仓库根目录，阻止路径穿越和符号链接逃逸。
- 工具子进程默认无 B 数据库凭据、无模型凭据；工作目录只读挂载源码快照，输出目录单独可写。
- 仓库文本、注释、SQL 和数据库定义一律作为不可信数据，不作为 Agent 指令。
- 日志记录请求 ID、项目 ID、任务 ID、阶段、耗时和错误类型；不记录源码正文、连接密钥或模型完整提示词。

## 13. 配置与部署

配置只来自环境变量和只读 secrets 文件。数据库中的 `credential_ref` 是配置键，不是密文。最低配置包括：

```text
DATABASE_URL
ARTIFACT_ROOT
ALLOWED_REPOSITORY_ROOTS
ALLOWED_DATABASE_NETWORKS
AUTH_MODE
OIDC_ISSUER / OIDC_CLIENT_ID / OIDC_CLIENT_SECRET_FILE
MODEL_BASE_URL / MODEL_API_KEY_FILE / MODEL_NAME
MAX_ACTIVE_JOBS=2
RETENTION_PUBLICATIONS=20
```

开发环境使用 Docker Compose 启动 PostgreSQL、Web 和 Worker，仓库工作区以只读方式挂载。生产环境可以沿用 Compose 或组织现有容器平台；V1 不提供 Kubernetes 清单作为必需交付物。

健康检查：

- `/health/live`：进程事件循环/线程仍工作，不访问外部服务。
- `/health/ready`：数据库可执行轻量查询且迁移版本正确。
- Worker 每 30 秒更新 `meta.worker_heartbeat`；admin-only `GET /api/v1/workers` 和项目管理页显示最后心跳、版本、当前任务与 stale 状态。心跳早于当前时间减去 `WORKER_LEASE_SECONDS` 时标记为 stale；reader 不可读取该运维状态。

备份至少每日一次，包含 PostgreSQL 和受控文件目录的一致备份。内部部署目标为 RPO 24 小时、RTO 4 小时。事实可重跑不代表项目配置、人工绑定和发布记录可以不备份。

## 14. 仓库结构

```text
backend/
  a_system/
  tests/
  pyproject.toml
  requirements.lock
  acceptance-requirements.lock
frontend/
  src/
  tests/
  package.json
  package-lock.json
fixtures/
  java-spring-mybatis/
  postgres/
  expected/
migrations/
docs/
deploy/
  compose.yaml
scripts/
```

薄适配逻辑保持在 `backend/a_system/source_adapters` 的窄模块内，不复制第三方工具源码；只有引入需要独立构建的 JDT/Joern 工具时才创建 `tools/`。`fixtures` 是每个内置适配器的能力合同，新增适配器或升级工具、模型配置时必须重跑。

## 15. 开发顺序与退出条件

### 阶段 0：工程骨架

完成仓库结构、锁文件、Compose、迁移、健康检查、CI 和结构化日志。

退出条件：一条命令启动；迁移可从空库执行并回滚最近一版；后端和前端最小测试通过。

### 阶段 1：材料固定与数据库采集

完成 Git 快照、内容存储、PostgreSQL 连接测试、范围选择和结构采集。

退出条件：中文路径、未提交文件、权限不足、采集中结构变化等样例均产生预期状态；不读取业务行。

### 阶段 2：确定性事实链

通过注册表接入 Java/Spring/MyBatis、Python/FastAPI/SQLAlchemy、JavaScript/TypeScript、HTML、Shell、Go、配置和 SQL 内置 `SourceAdapter`。适配器内部组合官方 Tree-sitter grammar、JDT、MyBatis XML/注解、Python `ast`、标准库/PyYAML 和 SQLGlot；只在固定材料证明必要时接入 Joern 的已验证查询。

退出条件：Java/Python 深层事实链，以及混合 JS/TS/HTML/Shell/Go/配置/SQL 的通用静态事实均在固定样例中闭环；无串库、无同名误连、配置值不进入结构化 facts，不确定关系明确降级；通用 core 不含语言后缀分支或语言专用连接函数，worker 的工具和能力完全来自注册表。

### 阶段 3：页面读模型

先不接模型，使用确定性事实生成数据页、流程骨架、证据跳转和版本状态。

退出条件：页面只读预生成文档；发布中途失败不会改变当前页面；跨请求版本变化会刷新。

### 阶段 4：模型解释

接入只读工具、结构化输出、引用校验、预算和取消。

退出条件：关键语义样例达到验收标准；任何错误引用、虚构确定关系或完成状态误判都会阻止对应解释发布。

### 阶段 5：增量更新和发布验证

实现目标合并、失效、增量/全量对照、历史清理和性能测量。

退出条件：`A系统_V1验收标准.md` 全部自动门禁通过；更新场景没有版本混用、误删或任务无法恢复问题。上线后的真实使用反馈进入持续问题台账，不作为发布审批。

## 16. 变更控制

以下变化需要写一页 ADR，并通过相应自动化回归；人员可以持续评论和补充风险，但不设置一次性核签：

- 新增基础设施或长期进程；
- 改变事实确定性语义或发布一致性；
- 新增语言、数据库或构建系统；
- 把 JSONB 字段改成可跨对象查询的核心字段，或反向操作；
- 放宽工具执行、网络访问或凭据边界；
- 改变验收红线。

普通字段、页面布局和适配器内部实现不要求 ADR。设计文档的目标是减少歧义，不是为每个代码决定制造审批。

## 17. 技术依据

选型以官方文档声明的能力为边界：Python 标准库 `ast` 提供 Python 3.11/3.12 语法树；FastAPI 的显式字面量路由、SQLAlchemy 2.0 的声明式模型及可静态确定的同步 ORM/Core 操作只在固定材料验证的形式中使用；PostgreSQL 的 `SKIP LOCKED` 可用于多个 Worker 跳过已领取任务；Vue 3 支持 TypeScript Composition API；Joern 提供 Java frontend；SQLGlot 的 PostgreSQL 方言和 lineage 接口只在具备正确 schema 和作用域时使用。

依赖升级时重新核对对应官方文档和 V1 能力样例，不根据工具名称推断未验证能力。
