# A System

A System 是一个面向软件系统的**证据驱动理解与可视化平台**。它读取固定版本的源码和 PostgreSQL 元数据，把分散在代码、配置、SQL 与数据库结构中的信息组织成可浏览的系统总览、执行流程、数据血缘和 ER 图，帮助研发人员更快建立正确的系统认知。

系统的目标不是生成一份很长的分析报告，而是让人按照清晰的顺序理解系统，并且能够从每条结论继续追溯到源码或结构证据。

## 从全局到细节

A System 为所有接入项目使用同一套渐进式阅读方法，而不是为某个样例项目编写专用页面。

```mermaid
flowchart TB
    S["1. 系统范围<br/>这是什么系统，本次分析覆盖什么"]
    F["2. 关键流程<br/>请求、任务和事件如何运行"]
    D["3. 核心数据<br/>流程依赖哪些表、字段和约束"]
    E["4. 证据与边界<br/>结论来自哪里，哪些仍不确定"]

    S --> F --> D --> E

    classDef system fill:#dff3ea,stroke:#28745b,color:#163d31;
    classDef flow fill:#e4f0fb,stroke:#44799f,color:#19384e;
    classDef data fill:#edf2ef,stroke:#70847a,color:#24342d;
    classDef evidence fill:#fff1cf,stroke:#b78120,color:#50370b;
    class S system;
    class F flow;
    class D data;
    class E evidence;
```

总览负责建立心智模型，详情负责承载完整内容。折叠、筛选和代表对象选择只改变阅读顺序，不删除事实、证据或限制说明。

## 可以看到什么

| 视图 | 主要回答的问题 | 表达方式 |
|---|---|---|
| 系统关系总图 | 系统由哪些业务入口、模块和数据域组成 | 分层关系图：系统 → 领域 → 模块/Schema → 对象 |
| 执行流程 | 一个请求、任务或事件如何一步步运行 | 有向控制流图，区分条件、循环、异常和外部调用 |
| 数据血缘 | 数据对象被哪些流程读取、写入或转换 | 有方向的上下游关系网 |
| 数据库设计 | Schema、表、字段组和约束如何关联 | ER 图与结构树 |
| 变化记录 | 两次分析之间发生了什么变化 | 版本化差异与影响入口 |
| 调查与精修 | 固定分析无法直接回答的问题是什么 | 受限 ReAct 调查、分级结论和证据引用 |

所有图都使用统一的版本化语义契约。节点和边必须引用同一分析输入中的真实对象；没有足够证据时，系统展示限制说明，不补画猜测关系。

## 知识如何生成

```mermaid
flowchart LR
    A["Git 固定快照"] --> C["确定性源码适配器"]
    B["PostgreSQL 元数据"] --> D["只读结构采集"]
    C --> E["事实 / 关系 / 流程 / 证据"]
    D --> E
    E --> F["校验与不可变 Publication"]
    F --> G["系统总览与四类关系图"]
    F --> H["模型中文解释"]
    F --> I["受限 ReAct 调查"]
    H --> J["渐进式 Web 界面"]
    G --> J
    I --> J
```

生成链路分为四层：

1. **确定性事实层**：解析源码、配置和数据库目录，只记录工具能够证明的对象与关系。
2. **发布层**：校验对象归属、证据引用、图完整性和覆盖信息，原子生成不可变 Publication。
3. **解释与调查层**：模型生成中文说明；ReAct 只通过白名单只读工具补充调查和精修。
4. **展示层**：用金字塔导览、关系图、详情和证据抽屉安排阅读顺序。

ReAct 不参与基础事实的确定，不能执行 Shell、任意 SQL 或修改源码，也不能绕过发布门禁。调查结论必须标记为 `supported`、`possible` 或 `unknown`，其中确定结论必须引用本次实际观察到的证据。

## 支持范围

| 类型 | 当前支持 |
|---|---|
| Java | Java 17/21、Spring Boot 3、MyBatis 3、注解静态 SQL |
| Python | Python 3.11/3.12、FastAPI、SQLAlchemy 2、`text()` 字面量 SQL |
| Web | JavaScript、TypeScript、HTML 模块与资源关系 |
| 其他源码 | Go package/type/function/method，Bash 兼容 Shell 命令与文件关系 |
| 配置 | JSON、YAML、TOML、INI、properties 的结构、键类型和静态引用 |
| SQL | PostgreSQL SQL，使用 SQLGlot 提取可证明的表、字段和读写关系 |
| 数据库 | PostgreSQL 14–17 目录元数据，只读采集 Schema、表、列、约束和索引 |

动态表名、运行时反射、模板插值、未知 receiver 和无法证明来源的同名函数会保留为 `dynamic`、`unknown` 或限制项，不会被包装成确定关系。系统不执行被分析仓库的代码，也不采集业务表数据。

## 技术架构

- 后端：Python 3.12、FastAPI、SQLAlchemy 2、Alembic
- 分析器：Tree-sitter、Python AST、SQLGlot、PostgreSQL 系统目录
- 前端：Vue 3、TypeScript、Vite、Playwright
- 存储：PostgreSQL 17；开发模式可使用 SQLite
- 部署：Docker Compose，Web、Worker、Migration、PostgreSQL 分离
- 模型：OpenAI-compatible API；密钥通过文件挂载，不写入源码或环境输出

源码分析器通过统一 `SourceAdapter` 注册表接入。新增语言通常只需要新增适配器、注册项和验收 fixture，不需要修改通用事实与发布核心。

## 本地开发

### 环境要求

- Python 3.12
- Node.js 20.19.6
- npm 10.8.2
- Git
- Chromium 或 Google Chrome（运行浏览器测试时需要）
- Docker 与 Docker Compose（运行 PostgreSQL 或完整部署时需要）

### 安装依赖

```bash
python3.12 -m venv .venv
.venv/bin/pip install -r backend/requirements.lock
.venv/bin/pip install -r backend/acceptance-requirements.lock
.venv/bin/pip install --no-deps -e backend

cd frontend
npm ci
cd ..
```

### 启动开发环境

终端一，启动 API：

```bash
PYTHONPATH=backend .venv/bin/uvicorn a_system.main:app --reload
```

终端二，启动后台分析 Worker：

```bash
PYTHONPATH=backend .venv/bin/a-system-worker
```

终端三，启动前端：

```bash
cd frontend
npm run dev
```

前端开发服务器会把 `/api` 和 `/health` 转发到 `http://127.0.0.1:8000`。默认开发配置使用 SQLite 和开发身份认证，只适合本机开发。

## Docker 部署

仓库包含两种部署方式：

- `deploy/compose.yaml`：生产拓扑，要求 PostgreSQL、OIDC、模型 Provider、网络白名单和文件型 secrets。
- `deploy/compose.self-analysis.yaml`：内部单管理员评估拓扑，用 A System 分析自身代码库。

自分析部署的 secret 创建、模型接入和验收命令见 [deploy/self-analysis/README.md](deploy/self-analysis/README.md)。生产环境应使用经过完整门禁冻结的镜像，具体流程见 [V1 实施基线](docs/A系统_V1实施基线.md) 和 [实现验收报告](docs/A系统_V1实现验收报告.md)。

不要提交 `.env`、`*.secret`、数据库连接文件或模型 API Key。仓库中的部署目录只保存模板、Compose 定义和操作说明。

## 验证

统一验证入口为：

```bash
./scripts/verify.sh <mode>
```

日常开发最常用的模式：

| 命令 | 用途 |
|---|---|
| `./scripts/verify.sh static` | Python 编译、OpenAPI 和 Ruff 静态检查 |
| `./scripts/verify.sh backend` | OpenAPI、fixture 和全部后端场景 |
| `./scripts/verify.sh fixtures` | 多语言事实、关系和版本材料一致性 |
| `./scripts/verify.sh e2e` | 前端类型检查、构建与 Playwright 双视口场景 |
| `./scripts/verify.sh postgres` | Alembic 和真实 PostgreSQL 双 Worker 场景 |
| `./scripts/verify.sh model` | 真实模型 Provider 的连续 rubric 门禁 |
| `./scripts/verify.sh all` | 静态、后端和前端日常回归 |

脚本以退出码区分结果：`0` 表示通过，`1` 表示失败，`3` 表示所需外部工具、凭据或环境未配置，因此没有执行。完整的运维、性能、供应链、备份、PostgreSQL 版本矩阵和发布候选门禁可查看 [`scripts/verify.sh`](scripts/verify.sh) 及对应运行说明。

## 仓库结构

```text
backend/a_system/     FastAPI、Worker、分析适配器、发布与 ReAct 调查
backend/tests/        后端单元、契约和场景测试
frontend/src/         Vue 界面、关系图组件和 API 客户端
frontend/tests/       Playwright 桌面端、移动端和真实 API 测试
migrations/           Alembic 数据库迁移
fixtures/             多语言与 PostgreSQL 验收材料
deploy/               生产、自分析和测试 Compose 拓扑
scripts/              验证、性能、备份、发布与供应链工具
docs/                 设计基线、方法、验收标准和运行说明
```

## 关键文档

- [通用理解与可视化生成方法](docs/A系统_通用理解与可视化生成方法.md)：所有后续项目共用的内容生成与展示方法。
- [关系图可视化整改方案](docs/A系统_关系图可视化彻底整改方案与实施计划.md)：统一图契约、正确性门禁和交互设计。
- [ReAct 调查与精修层设计](docs/A系统_ReAct调查与精修层设计.md)：Agent 的职责、工具、预算、安全和验收边界。
- [V1 实施基线](docs/A系统_V1实施基线.md)：范围、技术选型、模块边界和生产配置。
- [OpenAPI 契约](docs/A系统_V1_OpenAPI.yaml)：核心 HTTP API。
- [数据库设计](docs/A系统_V1数据库.sql)：PostgreSQL 物理模型。
- [验收标准](docs/A系统_V1验收标准.md)：正确性红线和量化门槛。
- [备份恢复说明](docs/A系统_V1备份恢复运行说明.md)：一致备份、空目标恢复和防误覆盖流程。

发生冲突时，产品语义和事实边界以 `A系统完整设计报告_V6.1.docx` 为准；V1 工程范围与技术栈以 [V1 实施基线](docs/A系统_V1实施基线.md) 为准。数据库、OpenAPI、实现和验收用例应保持同步。

## 安全与事实边界

- 被分析仓库只读挂载，分析过程不执行仓库代码。
- 数据库采集账号只需要目标库 `CONNECT` 与 Schema `USAGE`，不读取业务表行。
- 配置分析只记录结构、键名、值类型和静态引用，不复制 secret 值。
- 模型和 ReAct 只能读取经过范围限制、脱敏和大小限制的上下文。
- 所有发布读取都绑定不可变 input 和 publication，运行中的新分析不会污染当前结果。
- 无证据、越界引用、悬空图边或不一致覆盖信息会被拒绝或明确标记为限制。

A System 的判断原则是：**先保证内容有证据，再用合适的文字和图形降低理解成本；两者缺一不可。**
