# A 系统设计文档

本目录包含 A 系统的产品设计与首版实施基线。

V1 源码分析范围是 Java 17/21（Spring Boot 3 + MyBatis 3）、当前已用固定材料验证的 Python 3.11/3.12（FastAPI + SQLAlchemy 2.0），以及 JavaScript、TypeScript、HTML、Bash 兼容 Shell、Go、JSON/YAML/TOML/INI/properties 配置和独立 PostgreSQL SQL；数据库范围是 PostgreSQL 14–17。JS/TS 提取模块与调用，HTML 提取页面与资源引用，Shell 提取命令和文件关系，Go 提取 package/type/function/method，配置适配器只记录结构、键名、值类型和静态引用，SQL 记录读写类型与表/字段引用；不执行仓库代码、不复制配置 secret 值、不把运行时动态行为冒充为已验证语义。系统输出带证据的 insight，人的角色是长期发现问题、推动整改和复验，不承担一次性审核或发布签核。

SQL 只在来源可证明时识别：Java 分析 MyBatis XML 以及来源明确的 `@Select/@Insert/@Update/@Delete` 静态字符串或字符串数组，Python 分析 SQLAlchemy `text()` 字面量；JS/TS 只接受从 `pg`/Prisma 导入并实例化的数据库 receiver 或受支持包导入的 `sql` tag，Go 只接受显式 `database/sql` 类型及 `Open`/`OpenDB` 派生的 receiver，Shell 只接受未被仓库内同名函数覆盖的外部 `psql -c/--command`。静态字符串交给 SQLGlot 并生成表字段关系；变量、拼接和模板插值只保留 dynamic/unknown 或 unsupported 边界且不猜测表关系。普通同名 `query()`、未知 receiver、本地 `psql()` 或自定义同名 Java 注解不作为 SQL。

源码分析采用一个仓库内 `SourceAdapter` 接口和注册表。Java/Spring/MyBatis、Python/FastAPI/SQLAlchemy、JavaScript/TypeScript、HTML、Shell、Go、配置和 SQL 是显式注册的内置适配器，统一产出带 `EvidenceRef` 的 `FactDraft`、`RelationDraft`、`FlowDraft` 和限制说明；通用 core 只负责校验、持久化、数据库事实绑定和发布。适配器注册表统一提供文件后缀、工具和能力声明，因此新增语言通常只需增加一个内置适配器、注册项及对应 fixture，不修改通用 core；若引入新的成熟解析器，还需更新依赖和锁文件。V1 不提供动态插件加载、插件市场或通用插件 SDK。

当前发布候选不在文档中硬编码：唯一权威身份是最终 `production-release-evidence` 中经过验证的 `source_revision`、镜像 `build_digest`、fixture/tool/model 配置哈希。全部发布门禁必须绑定同一候选，历史镜像和旧证据不继承。G09 使用冻结 Ollama/Qwen3 配置；G11a–G11j 只以同一候选的十项机器报告判定，不以模拟结果或文档描述替代。

- `A系统完整设计报告_V6.1.docx`：产品目标、分析原则和完整概念模型。
- `docs/A系统_V1实施基线.md`：首版范围、技术选型、系统边界、运行方式和开发顺序。
- `docs/A系统_V1数据库.sql`：首版可执行 PostgreSQL 物理模型草案。
- `docs/A系统_V1_OpenAPI.yaml`：首版核心 HTTP API 契约。
- `docs/A系统_V1验收标准.md`：测试材料、正确性红线和量化验收阈值。
- `docs/A系统_V1场景验收清单.md`：跨 API、Worker 和发布读模型的场景门禁及可观测通过标准。
- `docs/A系统_V1备份恢复运行说明.md`：PostgreSQL 与 artifact 一致备份、空目标恢复和防误覆盖流程。
- `docs/A系统_V1模型Rubric运行说明.md`：真实 Provider 连续三次模型解释门禁和脱敏报告。
- `docs/A系统_ReAct调查与精修层设计.md`：确定性事实层之上的受限 ReAct 调查、解释精修、安全边界和分阶段实施设计。
- `docs/A系统_V1项目完成执行计划.md`：由 Codex 执行的分阶段完成路径、并发工作流和退出条件。
- `docs/A系统_V1实现验收报告.md`：当前实现已通过项和仍需发布环境执行的门禁。

发生冲突时，产品语义和事实边界以完整设计报告为准；首版工程实现、技术栈和交付范围以实施基线为准。数据库和 API 文件是实施基线的组成部分，修改其中任何一项时应同步更新另外两份文件及验收用例。

## 验证状态

统一入口是 `./scripts/verify.sh <mode>`：

- `static`：Python 导入/编译、OpenAPI 和 Ruff 静态检查；`unit` 仅作为兼容别名。
- `integration`：项目配置、Git 快照、Worker、发布读取、失败恢复和 OIDC 综合验收。
- `backend`：执行 OpenAPI、fixture 自洽和全部后端综合场景，作为不依赖前端环境的 G01 门禁。
- `postgres`：要求 `A_SYSTEM_TEST_DATABASE_URL`，执行 Alembic 往返和真实 PostgreSQL 双 Worker 场景验收。
- `fixtures`：先检查 fixture 自洽，再严格运行 SQL→表、双向流程导航、约束移除和变化摘要发布门禁。
- `e2e`：要求已安装前端依赖和 Playwright 套件；缺少时返回状态码 3，明确表示未执行。
- `performance`：以进程内 ASGI 运行完整 fixture 的发布与 10 并发页面读取，作为开发期退化门禁。
- `performance-external`：对真实部署的页面、证据和发布可观测样本执行生产门槛验收并写出 JSON 报告；未配置外部部署时退出 3。
- `performance-contract` / `performance-acceptance`：验证 G11a–G11j 十项合同，并在标准环境调用外部 runner，每项至少五次；缺 runner/元数据时返回 3。
- `reliability`：执行 Worker 租约/新目标、安全边界和更新循环门禁；设置 `A_SYSTEM_UPDATE_CYCLES=100` 运行正式 100 次循环。
- `operational`：执行迁移升级/降级/再升级、健康端点、发布事务回滚、SIGTERM 生命周期和敏感日志哨兵场景。
- `compose-operational`：在真实生产 Compose 中验证迁移、live/ready、PostgreSQL 中断和 Web SIGTERM；缺 Docker、配置或网络时返回 3。
- `postgres-matrix`：顺序执行 PostgreSQL 14–17 Compose 场景；测试库用原生 statement 日志按采集角色和 `application_name` 审计元数据采集 SQL，每版生成独立 JSON 并拒绝任何针对 `business.*` 业务关系的 SELECT。场景或 SQL 审计失败返回 1，缺 Docker 或镜像网络时返回 3。
- `backup`：执行备份脚本静态和防误覆盖检查；配置专用 PostgreSQL URL 后执行完整备份恢复场景。
- `model`：使用固定 OpenAI-compatible 配置连续三次执行模型 rubric；缺少凭据时返回状态码 3。
- `supply-chain`：使用 pip-audit、npm audit 和 Trivy 检查 Python、前端锁文件及发布镜像，并生成容器 SBOM；缺工具、镜像或网络时返回 3。
- `release-scenario`：验证发布聚合器在缺门禁、过期、篡改、版本混用和外部阻塞时全部 fail-closed。
- `release-entrypoints`：用受控命令替身验收供应链、PostgreSQL 矩阵和 Compose 运维入口的 0/1/3 分支。
- `release <manifest>`：按固定 JSON Schema 聚合 G01–G09 与 G11a–G11j；只有 19 个同源、未过期的自动门禁全部通过才返回 0。
- `release-init <manifest>`：计算当前候选的源码、构建、fixture 和工具哈希，生成包含全部 19 个门禁的 fail-closed 初始清单；拒绝覆盖已有清单。
- `all`：日常回归，包含 OpenAPI、fixture、后端综合验收和前端构建；前端 lock、固定工具链或依赖不可用时返回 3，不记为通过。

无 Git 工作区通过 `scripts/local_release_image.py` 构建、检查并归档一次最终镜像，再用其实际 image ID 初始化发布清单；`scripts/local_release_runner.py` 从该清单读取完整候选并执行固定门禁。最终包会同时复核镜像 build manifest、门禁 run manifest、日志、subject 和传递依赖。此模式只保证受控本地主机内的执行记录与内容完整性，不冒充 GitHub Actions 身份；40 位 Git 来源仍使用 workflow/run 模式，两套字段不能混用。

正式发布包验真后，用同一个冻结镜像启动生产 Compose，不在部署机重新构建：

```bash
./scripts/deploy_release_candidate.sh /path/to/production-release-evidence
```

该入口先复核完整 evidence bundle，加载并标记归档镜像，再以
`A_SYSTEM_APP_IMAGE=<冻结候选>` 和 `docker compose up --no-build` 启动 migrate、Web、Worker，
最后逐服务核对实际镜像 ID。常规开发仍可使用 `docker compose up --build` 构建 `a-system:local`。

发布前仍需单独运行 `e2e` 和 `performance`。`e2e` 缺少浏览器依赖时返回状态码 3；`performance` 不依赖监听端口，默认即可执行。

无需本机安装 PostgreSQL 时，可通过 Compose 运行同一数据库门禁：

```bash
docker compose -f deploy/compose.postgres-test.yaml up \
  --build --abort-on-container-exit --exit-code-from acceptance
docker compose -f deploy/compose.postgres-test.yaml down --volumes
```

设置 `POSTGRES_IMAGE=postgres:14`（或 `15`、`16`、`17`）可运行对应版本；默认使用 PostgreSQL 17。场景会创建仅有目标库 `CONNECT` 和目标 schema `USAGE` 的采集账号，并验证该账号不能读取业务表行。

历史材料清理由显式命令执行，不占用发布事务：

```bash
a-system-cleanup-history --project-id 123
# 或在源码环境中：PYTHONPATH=backend python -m a_system.cleanup --project-id 123
```

清理会保留当前发布、最近历史和固定发布引用的输入；项目存在排队或运行任务时整项目跳过。数据库引用提交成功后才删除无引用 artifact 文件，共享证据或模型溯源无法安全拆除时保守保留对应 input。

真实基准项目发布完成后，可运行外部性能验收：

```bash
export A_SYSTEM_PERFORMANCE_BASE_URL=https://a-system.example.com
export A_SYSTEM_PERFORMANCE_PROJECT_ID=123
export A_SYSTEM_PERFORMANCE_PUBLICATION_SEQUENCE=7
export A_SYSTEM_PERFORMANCE_EVIDENCE_ID=456
export A_SYSTEM_PERFORMANCE_AUTHORIZATION_FILE=/run/secrets/performance_authorization
export A_SYSTEM_PERFORMANCE_TARGET_METADATA_FILE=target-hardware.json
export A_SYSTEM_PERFORMANCE_PUBLICATION_SAMPLES_FILE=publication-samples.json
export A_SYSTEM_PERFORMANCE_REPORT=performance-report.json
./scripts/verify.sh performance-external
```

`target-hardware.json` 描述被测部署：

```json
{"cpu_count": 8, "memory_gib": 16, "disk_type": "SSD", "topology": "web+worker+postgres same host"}
```

`publication-samples.json` 从结构化日志或监控导出至少 5 次完整发布事务：

```json
{"source": "production structured logs", "window": "2026-12-01T00:00Z/01:00Z", "samples_ms": [820, 910, 870, 940, 890], "errors": 0, "total": 5}
```

报告记录压测机和目标硬件，以及页面、证据、发布的 p50/p95/p99/max、错误率、响应大小与门槛结论。缺目标硬件或发布样本时仍输出报告，但状态为 `incomplete` 并退出 3；已测门槛失败时退出 1。报告会明确列出首次分析、增量、Worker 接管、后台分析期间读取和存储容量等未覆盖门槛，不把局部测量冒充完整 G11 验收。
