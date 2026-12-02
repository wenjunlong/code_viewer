# A 系统 V1 项目完成执行计划

版本：2.0  
日期：2026-12-01  
执行者：Codex（自行实施、验证并维护本计划）  
目标：把当前实现推进为满足 `A系统_V1验收标准.md` 的生产发布候选版，并如实记录尚未取得真实结果的门禁。

## 1. 执行原则

1. **简单可靠优先**：保留 FastAPI、SQLAlchemy、PostgreSQL、Vue 和 PostgreSQL 任务租约；不引入 Redis、Celery、Kafka、Kubernetes、微服务或第二套工作流引擎。
2. **成熟技术优先**：优先使用 PostgreSQL 事务和约束、Alembic、Tree-sitter、Python 标准库 `ast`、SQLGlot、Playwright 和 Docker Compose，不自行实现语法解析器或已有基础设施。
3. **小团队可维护**：一个 Web、一个 Worker、一个前端、一个 PostgreSQL；统一配置和验证入口，避免隐藏状态、多套部署和过早抽象。
4. **正确性优先**：不能确定的关系标记为 `possible`、`unknown` 或 `unsupported`；分析失败不改变当前发布。
5. **范围克制**：V1 支持 Java 17/21 + Spring Boot 3 + MyBatis 3、当前固定材料覆盖的 Python 3.11/3.12 + FastAPI + SQLAlchemy 2.0，以及 JavaScript、TypeScript、HTML、Bash 兼容 Shell、Go、JSON/YAML/TOML/INI/properties 配置和独立 PostgreSQL SQL 的通用静态事实；数据库支持 PostgreSQL 14–17。配置不复制 secret 值，SQL/代码动态目标不猜测。其他框架和数据库不在首版范围。
6. **场景验收优先**：不新增单元测试或过细测试；验证集中在 fixture、跨组件集成、浏览器旅程、故障注入和性能。
7. **我直接推进**：仓库内可完成的任务由我实现、验证、修复并更新报告；宿主的 Ollama/Qwen3、Docker 和标准性能硬件已有历史实测，但当前执行会话必须实际取得 Docker socket 与本地端口访问后才能重跑，G09/G11 在当前真实报告完成前保持未通过。

## 2. 关键设计决策

### 2.1 保留当前架构

```text
浏览器 -> FastAPI Web -> PostgreSQL <- Worker
                         |
                         +-> artifact 目录

Worker -> Git / Tree-sitter / MyBatis parser / Python ast / SQLGlot
       -> 可选的 OpenAI-compatible 模型服务
```

- PostgreSQL 保存配置、任务租约、不可变发布和读模型。
- Web 只读取完整发布；Worker 在短事务内领任务，在单一事务内切换当前版本。
- artifact 目录只保存大文件，数据库保存哈希、归属和引用。
- Docker Compose 是 V1 的生产参考部署，不增加集群编排层。

### 2.2 统一源码适配器

- 用一个仓库内 `SourceAdapter` 契约承载源码语言和框架差异；统一输出 `FactDraft`、`RelationDraft`、`FlowDraft`、`EvidenceRef` 和限制说明。
- Java/Spring/MyBatis、Python/FastAPI/SQLAlchemy、JavaScript/TypeScript、HTML、Shell、Go、配置与 SQL 是显式注册、随应用交付的内置适配器。注册表是后缀、worker 工具和能力声明的唯一来源。
- 通用 core 只负责草稿校验、Artifact/Evidence/Fact/Relation 持久化、数据库事实绑定和发布，不按 `.java`、`.py` 分支，也不包含语言专用连接函数。
- 新语言默认只增加内置适配器、注册项和 fixture/黄金结果；只有统一草稿无法表达真实需求时才修改 core 契约。
- 不建设动态插件加载、插件市场、通用插件 SDK 或独立插件进程；这些机制没有首版收益，只会增加兼容、安全和维护成本。

### 2.3 分析能力保守降级

- Java 继续使用已通过固定材料验证的 Tree-sitter、MyBatis 和 SQLGlot；Python 使用标准库 `ast`；JavaScript/TypeScript、HTML、Shell 和 Go 使用官方 Tree-sitter grammar；配置使用标准库与 PyYAML，独立及内嵌 SQL 复用 SQLGlot。内嵌 SQL 只由各语言 AST 中来源可证明的数据库 API/命令触发；普通同名函数和未知 receiver 不触发，动态内容不猜测表关系。
- 动态导入、猴子补丁、运行时生成路由/模型、无法静态确定的 SQL 或表名必须标为 `unknown`/`unsupported`，不得执行被分析项目或导入其依赖来猜测结果。
- JDT 符号绑定和 Joern 调用图保持明确 `unsupported`；只有固定验收或真实项目证明现有分析无法给出必要事实时，才接入受限定的成熟工具查询。
- 相同且完整的输入允许安全复用；源码、数据库、工具或配置有任何变化时先完整重算。
- 选择性增量不是默认建设项。完整重算若满足标准更新时间门槛就保持简单方案；只有实测超限时才实现最小依赖失效，不设计通用增量框架。
- 不支持能力由同一个 `unsupported.yaml` 在后端、fixture 和页面展示，不用推测结果补齐。

### 2.4 测试策略

本计划不以覆盖率和细粒度测试数量判断完成，只维护以下场景门禁：

- 固定 fixture 的确定性事实链、证据和禁止关系；
- API、Worker、租约、发布和读取的一致性；
- PostgreSQL 真实迁移、约束、采集权限和双 Worker；
- 十条 Playwright 用户旅程和一条真实生产拓扑浏览器冒烟；
- 模型引用、故障注入、安全、备份恢复和性能。

用户已明确要求不做单元测试或过细测试，因此 P0 首项是同步修改 `A系统_V1验收标准.md` 第 3.1 和 10.1 节：删除覆盖率与单元测试数量门槛，把其中高风险规则迁入少量跨组件场景。同步完成前，文档仍有冲突，发布门禁不得通过。

## 3. 当前基线

状态含义：`完成` 有本地可重复证据；`部分完成` 已实现但缺真实环境结果；`待执行` 尚未取得证据；`外部阻塞` 需要仓库外输入。

| 领域 | 状态 | 当前证据或缺口 |
|---|---|---|
| 后端闭环 | 完成 | 采集失败保护、租约 fencing、提交确认对账、跨项目归属、错误脱敏和结构化 OpenAPI 契约均通过场景验收 |
| 固定材料 | 完成 | V0–V8 Java/PostgreSQL、Python 与 JS/TS/HTML/Shell/Go/配置/SQL 混合 fixture 均通过 |
| 确定性事实 | 完成 | Java/Python 深层链、JS/TS/HTML/Shell/Go/配置/SQL 通用事实及跨语言内嵌 SQL 已在综合场景通过 |
| 更新一致性 | 完成 | 相同输入安全复用、100 次循环和 V0–V8 顺序端到端场景通过 |
| 运维故障 | 历史候选通过；当前候选待执行 | 入口和故障场景已有历史实测；当前源码仍须绑定最终镜像重跑 Compose、停机和恢复 |
| 前端 | 实现完成；当前候选待执行 | lock、类型检查和生产构建可离线复验；双视口旅程及真实 FastAPI/Worker 冒烟须绑定当前候选重跑 |
| PostgreSQL | 历史候选通过；当前候选待执行 | 14–17 入口已有真实容器证据；当前源码尚无四版本同候选机器报告 |
| 模型 | 历史候选通过；当前候选待执行 | 冻结 Ollama/Qwen3 配置曾真实三轮 3/3；当前候选仍须以同一模型配置哈希重跑 |
| 性能 | 机器报告判定 | 本机 10 CPU / 17.6 GiB Docker / SSD 满足基准，性能合同通过；G11a–G11j 只以固定工作区的十项五轮真实报告判定，缺失即不通过 |
| 备份恢复 | 历史候选通过；当前候选待执行 | PostgreSQL 17 真实恢复入口已验证；当前候选仍须重跑并绑定最终镜像 |
| 供应链 | 历史候选通过；当前候选待执行 | 审计、Trivy 和 SBOM 入口已验证；当前候选镜像必须重新扫描，历史摘要不可继承 |
| 上线后观察 | 已实现基础闭环 | 已认证用户可对具体 claim 报告/评论并保留来源快照；admin 解决/重开只管理整改状态，不批准或阻止发布 |

详细历史只记录在 `A系统_V1实现验收报告.md`，本计划不再累积执行流水账。上表中的“历史候选通过”只证明入口和环境曾可用；仓库目前没有绑定当前源码树的最终 `production-release-evidence/evidence-bundle.json`，因此不得解释为当前生产候选完成。

## 4. 唯一完成定义

只有以下条件全部满足，项目才标记为“生产发布候选完成”：

1. 从空环境可重复启动 PostgreSQL、迁移、Web、Worker 和前端。
2. PostgreSQL 17 的 `base -> head -> 前一版 -> head` 迁移往返通过。
3. PostgreSQL 14–17 结构采集通过，采集账号不能读取业务行。
4. Java、Python 和混合 JS/TS/HTML/Shell/Go/配置/SQL fixture 的必需事实 100% 出现、禁止关系为 0、证据定位有效；动态边界明确降级而非误连。
5. 更新路径与干净全量分析业务语义一致；不支持的选择性增量明确展示。
6. 十条浏览器旅程在 1280 和 390 视口通过，生产构建到真实 API 的冒烟通过。
7. 模型 rubric 使用冻结配置连续三次通过，越界引用和严重幻觉为 0。
8. 可靠性、安全、备份恢复、100 次更新循环和真实容器停机门禁通过。
9. 标准 8 vCPU、16 GiB、SSD、Web/Worker/PostgreSQL 同机环境达到全部性能门槛。
10. 发布状态清单中无 `failed`、`blocked`、`not-run` 或过期证据，验收报告完整。

任一能力未通过时只做两种处理：修复后重验，或关闭能力并在页面标为不支持。不得降级为普通警告后继续宣称支持。

## 5. 发布状态聚合

`./scripts/verify.sh all` 按顺序执行 `static`、`backend` 和 `e2e`，只作为日常仓库回归，不作为发布结论。仓库通过 `./scripts/verify.sh release <release-status.json>` 聚合 `docs/schemas/release-status.schema.json` 格式的机器可读清单，逐项记录：

```text
gate_id, requirement, command, environment, status,
source_revision, build_digest, fixture_hash, tool_config_hash, model_config_hash,
executed_at, valid_until, tool_versions, evidence_path, evidence_sha256,
owner, provide_by, input_or_secret, scope, blocked_by
```

状态只允许 `passed`、`failed`、`blocked`、`not-run`、`expired`。只有全部为 `passed` 时发布入口才返回 0；缺依赖、缺凭据和被跳过都必须非 0。`source_revision` 使用 Git commit；无 Git 元数据的交付包使用规范化源码树 SHA-256。所有通过证据必须关联同一 `source_revision/build_digest/fixture_hash/tool_config_hash`，模型相关证据还必须关联同一 `model_config_hash`；聚合器拒绝混用不同候选版本。证据超过 `valid_until` 后自动变为 `expired`。CI 配置存在不等于门禁通过。

`./scripts/verify.sh release-scenario` 验证全绿、缺门禁、过期证据、篡改证据、候选混用、外部阻塞、环境归属和工具版本八个完整聚合场景。
`production-release-gate` 必须使用与候选 commit 相同、已成功结束的同仓库 workflow run 证据；它会再次校验 manifest 候选绑定后实际执行 19 项聚合。人员只观察结果和处理告警，不审批发布。

每个候选先构建一次发布镜像，取得实际镜像 SHA-256 后执行 `./scripts/verify.sh release-init <release-status.json>`；初始化器不再用源码树哈希冒充构建摘要。精确镜像以归档和 descriptor 保存，descriptor 绑定候选 commit、镜像 ID、归档哈希、producer workflow/run 和固定 artifact 名。初始化清单生成全部 19 个 `not-run` 门禁并拒绝覆盖已有清单；随后各环境只把自己实际取得证据的条目改为 `passed`。`release-init-scenario` 验证缺实际构建摘要和初始未验收状态都必定 fail-closed。

`.github/workflows/acceptance.yml` 只是日常 `repository-acceptance`，不作发布结论。正式 `production-release-gate` 接收完整候选 commit、同仓库证据运行 ID、artifact 名和清单相对路径；它下载包含清单及所有引用证据的产物，核对 manifest `source_revision` 与检出 commit，再实际执行 `verify.sh release`。缺清单、候选不匹配或任一门禁未通过均非零退出，不增加人工核签步骤。

发布证据不手工逐项维护。GitHub 模式由 `release-evidence-producer` 接收同候选且已成功完成的 `repository-acceptance` 与 `runtime-evidence` run ID，验证来源后复用同一冻结镜像 artifact，自动生成 19 项 attestation、聚合清单并上传固定名 `production-release-evidence`。无 Git 工作区使用严格互斥的 `local-automated` 模式：薄执行器实际运行固定门禁，并把完整候选、退出码、环境、工具版本、日志、subject 和传递依赖纳入哈希闭包；本地镜像描述符还必须绑定实际构建/检查/归档清单。该模式只提供受控本地主机边界内的内容完整性，不冒充 GitHub Actions 身份，也不提供第三方主机认证。两种模式都不依赖人工 reviewer、逐门禁 seal 或连续 19 次 workflow dispatch，且禁止字段混用。G01–G08 进一步验证结构化 decision 及全部依赖文件，G03 必须包含 PostgreSQL 14–17 四个版本，G09 与 G11b 必须使用同一 `model_config_hash`，G11 复核机器报告和原始观测。任一缺失、错候选或篡改均 fail-closed。

本地底层入口仍保留 `release-update`、`release-package` 和 `release-package-verify`，供自动组装器复用；操作人员不需要逐项调用。最终包的 `evidence-bundle.json` 覆盖清单、全部传递证据和冻结镜像 descriptor/archive，删除、增加或修改任一文件均拒绝发布。`release-producer-scenario` 覆盖一次性 19 项自动组装、底层原子更新/打包、极简伪报告、错候选、降级、越界及镜像篡改拒绝。性能 acceptance 要求 raw evidence 的 `normalized_result` 与 runner 输出逐字段一致。

部署只消费上述完整发布包：`./scripts/deploy_release_candidate.sh <production-release-evidence>` 验真并加载归档镜像，通过 `A_SYSTEM_APP_IMAGE` 注入生产 Compose，以 `--no-build` 启动迁移、Web 和 Worker，随后逐服务核对镜像 ID。部署机不得重新构建候选。

最低映射如下：

| 门禁 | 验收范围 | 执行入口 | 必需证据 |
|---|---|---|---|
| G01 | OpenAPI、fixture、严格 lint、后端场景 | `verify.sh static && verify.sh backend` | 测试结果、fixture 哈希、lint 报告 |
| G02 | 锁定构建、十条旅程、真实 API 冒烟 | `verify.sh e2e`、`verify_frontend_real_api.sh` | lock 哈希、HTML/冒烟报告、生产拓扑日志 |
| G03 | PostgreSQL 14–17、双 Worker | `verify_postgres_matrix.sh` | 四版本容器日志、`postgres-<version>-sql-audit.json` 与汇总产物；采集会话对 `business.*` 执行 SELECT 或任一版本失败即非 0 |
| G04 | 故障、安全、100 次循环 | `A_SYSTEM_UPDATE_CYCLES=100 ./scripts/verify.sh reliability` | JSON 摘要、测试报告 |
| G05 | 真实容器迁移、健康和 SIGTERM | `verify_compose_operational.sh` | Compose 运维报告、容器日志 |
| G06 | 真实备份恢复 | `verify.sh backup` | manifest、恢复校验报告 |
| G07 | Python/npm/镜像依赖审计 | `verify_supply_chain.sh` | SBOM、audit 报告；V1 不接受 high/critical 例外 |
| G08 | 模型可控故障与晚到结果 | `./scripts/verify.sh reliability` | 超时/429/JSON/预算/晚到结果报告 |
| G09 | 模型真实三轮 rubric | `verify.sh model` | 三轮评分、响应哈希 |
| G11a–G11j | 标准性能与容量的十个指标 | `verify.sh performance-acceptance --scenario ...` | 硬件、原始样本、各场景报告 |

## 6. 执行任务台账

### P0：仓库内闭环和基线冻结

状态：`仓库内闭环完成；生产发布门禁继续执行`

| ID | 我执行的任务 | 状态 | 退出证据 |
|---|---|---|---|
| P0-1 | 按用户约束把验收标准改为场景验收，删除单元测试和覆盖率硬门槛 | 完成 | 第 3.1、10.1 节与发布门禁一致 |
| P0-2 | 固定 V0–V8 fixture、黄金结果和输入哈希 | 完成 | `verify_fixture.py` 通过 |
| P0-3 | 完成稳定键、禁止误连、缺失依赖和多数据源边界 | 完成 | fixture 场景通过 |
| P0-4 | 完成安全复用、变化输入回退和 100 次循环 | 完成 | reliability 报告通过 |
| P0-5 | 冻结初始迁移，不再从当前 ORM metadata 动态创建历史 schema | 完成 | 冻结 metadata；本地完成 `0001→0002→0003→0004→0003→0004→base→0004` |
| P0-6 | 用最小统一结果记录工具版本、输入哈希、完成/失败范围；复用现有 JSON/artifact | 完成 | Git、PostgreSQL、Tree-sitter、MyBatis、SQLGlot 均记录运行结果，失败保留范围和原因 |
| P0-7 | 数据库采集 `unavailable/partial/changed` 一律阻断发布，任务结果显示不完整，当前发布及旧对象不变 | 完成 | 连接中断、权限减少、采集中 DDL 变化场景通过 |
| P0-8 | 增加 attempt/owner/lease fencing；发布和模型落库前再次校验 | 完成 | 旧 Worker 和晚到模型均被丢弃，不能覆盖 current |
| P0-9 | 发布提交确认丢失后按 job 对账，已发布任务恢复为 succeeded | 完成 | commit-ack 丢失后对账成功且只有一个 Publication |
| P0-10 | 发布入口集中校验 project/input/document/evidence 归属 | 完成 | 跨项目材料被事务拒绝且 current 不变 |
| P0-11 | 补 Git 持续变化、prepare/staging 后崩溃、清理与读取并发、模型超时/429/JSON/预算场景 | 完成 | 12 条可靠性场景和 100 次循环通过，清理期间 50 次读取稳定 |
| P0-12 | 按 `versions.yaml` 顺序执行 V0–V8，而不只检查材料存在 | 完成 | `./scripts/verify.sh fixtures` 顺序验证每版 diff、V7 回滚和 V8 晚到丢弃 |
| P0-13 | 补发布聚合、供应链、PG 矩阵、Compose 运维和前端真实 API 脚本入口 | 完成 | 所有入口 fail-closed；运行输入不足返回 3 |
| P0-14 | 跑最终本地回归并更新验收报告 | 完成 | `verify.sh all`、19 条后端场景、20 条浏览器旅程及发布入口通过 |
| P0-15 | 增加已验证 Python 3.11/3.12 + FastAPI + SQLAlchemy 2.0 确定性事实链 | 完成 | 同一无版本硬分支适配器从真实 fixture 产出路由到函数、ORM 模型/查询和 PostgreSQL 表双向闭环；动态边界降级且禁止误连为 0 |
| P0-16 | 收敛为统一 `SourceAdapter`、注册表和语言中立草稿 | 完成 | core 无语言后缀分支/专用 linker；worker 工具和能力来自注册表；伪适配器仅注册即可进入统一持久化链 |
| P0-17 | 增加 JavaScript、TypeScript、HTML、Shell、Go、配置和独立 SQL 混合仓库支持 | 完成 | 六个新增适配器承载七类能力，成熟解析器、registry 与混合 fixture 已落地；综合场景覆盖静态/动态内嵌 SQL 和禁止误报边界 |

本地回归命令：

```bash
.venv/bin/ruff check backend migrations scripts
.venv/bin/python scripts/verify_fixture.py
./scripts/verify.sh all
A_SYSTEM_UPDATE_CYCLES=100 ./scripts/verify.sh reliability
./scripts/verify.sh operational
./scripts/verify.sh performance
./scripts/verify.sh release-scenario
./scripts/verify.sh release-entrypoints
```

候选身份只从最终机器发布包读取，不在计划中复制易过期的镜像摘要。G01–G09 与 G11a–G11j 必须由绑定同一源码修订、镜像摘要、fixture 和工具配置的机器报告证明；历史候选仅保留为回归基线。G09 固定使用模型配置哈希 `e38b03d5615226af3c72e0c7d9760904768604e4e1bab49067510b82a97b1bd2`。P5 最终状态只读取该候选的 G11a–G11j 十项机器报告；任一报告缺失或未通过均不能关闭门禁。

### P1：可重复前端构建和真实浏览器

状态：`实现与历史候选完成；当前候选待重跑`  
环境：本机 Node 20.19.6、npm 10.8.2 和系统 Chrome。

CI 已配置为无论成败都保留 Playwright HTML、截图和 trace；本地运行仍只在失败时保留重证据，避免日常调试产生不必要文件。

项目详情刷新发现新发布时不再覆盖页面已绑定的发布序号，而是保持旧序号并提示整体刷新；后续数据和证据请求继续携带同一序号。弹窗和证据抽屉限制 Tab 焦点在对话框内，关闭后恢复到触发控件；390px 流程列表保留生成/失败状态，不再为节省宽度隐藏用户可见状态。

已执行：

1. 用 `npm@10.8.2` 安装固定版本并提交 `package-lock.json`。
2. CI 和镜像只运行 `npm ci`，不在 CI 中临时解析锁文件；固定 Node 20.19.x。
3. 执行类型检查、生产构建和 10 条用户旅程，每条覆盖 1280 与 390 视口。
4. 在现有旅程内检查关键弹窗、任务提示、证据抽屉和版本提示的移动端溢出、Tab 顺序、焦点和键盘激活，不增加碎片化用例。
5. 增加一条生产构建 -> FastAPI 真实 API 的浏览器冒烟，覆盖静态托管、真实序列化和 CSRF 衔接。
6. 保存 HTML、截图和 trace；任何跳过均为未完成。

当前仓库已提交 npm 10.8.2 原生生成的 lock，并通过全新 `npm ci`、`vue-tsc`、Vite 6.4.6 生产构建和 npm audit。Playwright 1.65.1 使用系统 Chrome 在正式单 Worker 证据配置下完成 1280/390 两组 10 条旅程，共 20/20；真实 API 冒烟 1/1。冒烟不增加测试专用接口：它复制正式 Java fixture 到临时 Git 仓库，启动正式 FastAPI 和 Worker，经真实 API 完成两次分析发布，校验 overview、流程详情和证据的 publication/input/sequence 绑定，并确认旧序列返回 `409 publication_changed` 后页面提示刷新。项目、总览、变化、数据对象、流程和证据读取均以请求代次隔离路由复用和慢响应；列表保留不透明 cursor，搜索后续页固定已提交条件，分页失败保留已有内容。

```bash
cd frontend
npm ci
npm run typecheck
npm run build
npm run test:e2e:ci
cd ..
./scripts/verify_frontend_real_api.sh
```

退出条件：全部为 0、无跳过、锁文件可复现、真实 API 冒烟通过。

### P2：真实 PostgreSQL 与生产容器

状态：`实现与历史候选完成；当前候选待重跑`  
环境：本机 OrbStack/Docker 和 PostgreSQL 14、15、16、17 官方镜像。

生产与备份恢复拓扑固定使用 `postgres:17.7-bookworm`；14–17 验收矩阵仍按大版本分别运行，用于证明兼容范围而不用于生产镜像重现。

已执行：

1. PostgreSQL 17 从空库升级到 head，降级最近一版，再重新升级。
2. 验证真实外键、唯一键、检查约束、跨项目发布拒绝和事务回滚。
3. 启动两个 Worker 验证 `FOR UPDATE SKIP LOCKED`、续租、过期接管、幂等和旧目标禁止覆盖新目标。
4. PostgreSQL 14、15、16、17 使用最小权限账号采集目录并审计 SQL，确认不读取业务行。
5. 构建生产 Compose，验证 ready/live、迁移容器、真实 Web SIGTERM 和 Worker 恢复。

```bash
./scripts/verify_postgres_matrix.sh
./scripts/verify_compose_operational.sh
```

退出条件：四个版本全部通过，不用 SQLite 代替结论，容器停机和恢复有日志证据。

### P3：备份恢复、安全和依赖门禁

状态：`实现与历史候选完成；当前候选待重跑`  
环境：P2 的真实 PostgreSQL/容器环境，pip-audit、npm audit 和 Trivy 0.76.2。

所有 GitHub Actions 已按官方仓库 tag ref 校验后固定到 40 位 commit SHA，并保留主版本注释；供应链入口会拒绝重新出现的浮动 Action tag。运行层使用 Python 3.12.12 slim-trixie，Maven 3.9.12/Temurin 21 固定 digest；Guava 33.7.2 和 Plexus Utils 3.6.1 使用 Maven Central 官方 SHA-256 校验后替换。镜像扫描把 OS 包按 Debian 安全团队严重度、语言包按 GHSA/NVD 分层检查，避免把发行版未定级项误报为通过或高危，同时仍拒绝任一已定级 high/critical。

已执行：

1. 一致备份 PostgreSQL 和 artifact，校验 manifest 与哈希。
2. 恢复到空目标，验证当前/历史发布、证据和 artifact；验证非空目标、损坏备份和失败恢复保护。
3. 重跑 SSRF、DNS rebinding、云元数据、路径越界、符号链接、角色、CSRF 和敏感日志场景。
4. 扫描 Python、npm 和容器依赖；critical 必须为 0。
5. V1 不接受 high/critical 漏洞例外；Python、npm 或镜像扫描出现任一 high/critical 即失败。以后确有业务必要时再单独设计带到期日的例外机制。

当前仓库实现状态：manifest 在副作用前严格校验，artifact 目标以独占目录创建，发布期间出现的外部目标会保留且不会触发数据库恢复；数据库单事务恢复失败只在 inode 仍属于本次操作时清理 artifact。历史 PostgreSQL 17 场景已核对两版 Publication、current、页面、Evidence、Artifact 引用和文件内容，数据库与 artifact 均一致；历史 G07 也完成过 Python/npm/OS/语言依赖审计和 CycloneDX SBOM。这些结果证明入口可行但不能继承给当前候选。Docker 构建上下文及无 Git 发布哈希都排除整个 `deploy/secrets` 内容。

```bash
./scripts/verify.sh operational
./scripts/verify.sh backup
A_SYSTEM_UPDATE_CYCLES=100 ./scripts/verify.sh reliability
./scripts/verify_supply_chain.sh
```

退出条件：真实恢复成功，安全红线为 0，100 次循环无重复发布、版本混用、永久 `running` 或无法解释的数据丢失。

### P4：真实模型解释门禁

状态：`历史候选冻结配置真实三轮 3/3；当前候选待重跑`  
依赖：已冻结的本机 Ollama/Qwen3 模型配置。

已执行内容：

1. 固定模型名、版本、参数、预算、超时和最多两次重试。
2. 验证证据白名单、结构 schema、完成状态和确定性等级。
3. 同一配置连续运行三次，保存脱敏配置、评分和响应哈希；三轮均为 4/4 ModelRun 成功、must-include 4/4、useful detail 5/5、禁止声明违规 0。
4. 超时、429、无效 JSON、预算耗尽和旧结果晚到已在 P0 使用可控 Provider 验证，不依赖真实凭据。

模型 insight 必须携带证据并保留 `unknown/possible/unsupported` 边界，不承诺一次性达到 100% 业务正确。上线后用户持续发现问题、记录证据和影响范围，团队整改后由后续版本重新运行相应自动门禁；这些反馈不构成发布审批或一次性核签。

```bash
./scripts/verify.sh model
```

退出条件：三次 `must_include=100%`、`must_not_claim=0`、`useful_detail>=80%`，结构化引用全部合法。

### P5：生产拓扑性能和容量

状态：`性能合同通过；G11a–G11j 由固定工作区的十项五轮真实报告判定`  
执行约束：九项非模型场景和 `initial-model` 必须复用同一候选、源码修订和工作区；十项报告未全部通过时 P5 保持未完成。

仓库已为验收标准第 7.2 节每个指标建立同一报告：场景、输入规模、运行次数、原始样本、分位数/最大值、资源、门槛、候选版本、证据哈希和结论。本机 Docker 实测 10 CPU、18,894,061,568 bytes 可用内存，宿主为内置 SSD，已超过严格的 8 CPU / 16 GiB / SSD 下限。`performance_benchmark.py` 确定性生成并重新解析验证 100000 行 Java、30000 个代码符号、150000 条调用关系、300 表/5000 字段/1500 约束索引、20 条流程和 50 个核心对象，并把负载内容哈希绑定到候选；`performance_environment.py` 从 Docker、磁盘和运行中 Compose 采集不可手写替代的环境证明；`local_performance_workspace.py` 自动准备 36 个项目角色、更新对照和 20 个保留发布，再让九项非模型探针各运行五次。`production_performance_runner.py` 保存原始观测并归一化十项指标；`initial-model` 只有在本机真实 Provider 五轮报告齐全后才通过。十项统一入口及探针契约见 `A系统_V1性能验收运行说明.md`。

必须补齐并执行以下场景，每项至少运行 5 次：

| 门禁 | scenario | 报告核心字段 |
|---|---|---|
| G11a | `initial-deterministic` | duration、CPU、memory、errors |
| G11b | `initial-model` | duration、budget、provider latency |
| G11c | `small-update` | changed_files、duration、semantic_match |
| G11d | `constraint-update` | changed_constraints、duration、semantic_match |
| G11e | `page-read` | concurrency、p95、p99、error_rate |
| G11f | `evidence-read` | p95、response_bytes、error_rate |
| G11g | `publication` | p95、max、rollback_count |
| G11h | `worker-takeover` | recovery_seconds、duplicate_publications |
| G11i | `background-availability` | requests、error_rate、version_mixes |
| G11j | `retained-capacity` | publications、database_bytes、artifact_bytes |

统一入口为 `./scripts/verify.sh performance-acceptance --scenario <scenario|all> --report-dir <dir> --runner <path> --metadata-file <path>`。`./scripts/verify.sh performance-contract` 已验证十项通过、阈值失败和外部未运行三种完整语义；缺 runner/元数据时生成逐项 `not-run` 报告并返回 3。任一真实场景未运行时，G11 保持 `not-run`。

优化顺序固定为 SQL/索引 -> 批量写入 -> 工具调度。只有完整重算超过更新时间门槛时才实现最小选择性失效。

退出条件：第 7.2 节全部阈值通过，报告带硬件、拓扑、原始样本和证据哈希。

### P6：上线后持续观察和改进（非发布门禁）

状态：`可选持续活动，不阻止发布`  
依赖：实际使用反馈；不要求固定周期、人数或签核。

上线后持续执行：

1. insight 同时展示证据和不确定性；用户针对当前发布中的具体 claim 报告问题，服务器冻结来源发布、目标稳定键、claim 和证据摘要。
2. 已认证用户可持续追加评论；新 publication 不覆盖旧 issue 的来源快照，便于按原结论整改。
3. admin 用 revision 防并发覆盖地标记 `resolved` 或重新打开；这只是整改状态权限，不批准或否决发布。
4. 团队根据事件历史整改；修复进入后续版本时重跑受影响的 fixture、模型、可靠性或性能门禁，并保留回归证据。
5. V1 不增加删除、assignee、SLA 或独立工作流引擎；正确率、定位耗时和无用信息只用于产品优化。

操作建议见 `A系统_V1上线后持续观察说明.md`。发布候选冻结只取决于 G01–G09 与 G11a–G11j 共 19 项自动门禁。

## 7. 并发执行方式

最多并行四条工作流，但同一数据库迁移、发布切换和共享契约变更保持串行：

| 工作流 | 范围 | 并发边界 |
|---|---|---|
| A：后端与数据库 | 迁移、租约、发布、采集、备份 | 可与 B/C 并发；schema 变更后统一回归 |
| B：分析与模型 | fixture、事实链、更新对照、rubric | 依赖固定输入契约，可与 A/C 并发 |
| C：前端与浏览器 | 状态、导航、可访问性、Playwright | 先用固定 API 并发开发，最终接真实后端 |
| D：发布质量 | CI、故障、安全、性能、报告 | 持续验证 A/B/C，不绕过失败项 |

合并顺序：定向场景 -> 共享契约 -> 日常回归 -> 更新发布状态。任何工作流都不能自行改变验收红线或黄金结果。

## 8. 运行门禁输入契约

运行门禁使用第 5 节同一 schema，必须填写 `owner`、`provide_by`、`input_or_secret`、`scope`、`command`、`evidence_path`、`valid_until`。输入未提供时为 `blocked`，证据过期时为 `expired`，均不能绿色通过。本次本地门禁使用下列冻结输入；输入可用本身不代表门禁通过，G09/G11 仍只接受同候选真实报告。

| 运行输入 | 当前状态 | 我执行的门禁 |
|---|---|---|
| 模型 Provider | Ollama/Qwen3、文件型 key、base URL、模型名和预算已有历史候选实测；当前执行会话仍须取得本地端口访问并重跑 | 三轮真实 rubric 与 G11b |
| 标准性能环境 | 宿主历史实测 10 CPU、18,894,061,568 bytes 可用内存和内置 SSD，满足下限；当前执行会话仍须取得 Docker socket 和本地端口访问 | G11a–G11j 全指标性能场景 |

真实门禁未取得通过报告时，我继续完成可并行工作；不会用 mock、SQLite 或静态检查冒充真实通过。

## 9. 每轮执行规则

1. 从未通过门禁中选择最靠前且无阻塞的一项。
2. 先复现或运行场景，再做最小实现修改。
3. 定向验收失败就继续修复，不转移为文档说明。
4. 运行共享回归，检查版本混用、能力误报和敏感信息。
5. 更新验收报告和发布状态，记录环境、命令、结果、版本、证据路径与哈希。
6. 只有运行输入确实缺失时标记 `blocked`，写清恢复输入和命令。

## 10. 立即执行顺序

1. 保持已完成的多语言事实链、fixture、可靠性、运维合同、前端类型检查/生产构建和发布 fail-closed 综合场景绿色。
2. 取得当前执行会话的 Docker socket 与本地端口权限，冻结当前源码树并只构建一次候选镜像；本地模式由实际构建清单和 64 位源码树哈希绑定，CI 模式由 workflow/run 绑定。
3. 对该同一镜像执行 G02、G03、G05、G06、G07、G09 以及 G11a–G11j；性能容量仍用固定 10 万行 Java 基准，其他语言 fixture 验证正确性，不重复建设等规模容量基准。
4. 把 G01、G04、G08 的当前仓库结果与上述运行证据组装为同一候选的 19 项 attestation，验证最终包并以 `--no-build` 加载精确镜像复验。
5. 19 项自动门禁全部绿色后冻结发布候选；上线后进入 P6 持续观察和迭代。
