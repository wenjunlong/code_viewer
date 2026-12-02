# A 系统 V1 验收标准

版本：1.0  
适用技术范围：Java 17/21 + Spring Boot 3.x + MyBatis 3.x + Maven 3.9.x；当前固定材料覆盖的 Python 3.11/3.12 + FastAPI + SQLAlchemy 2.0；JavaScript、TypeScript、HTML、Bash 兼容 Shell、Go、JSON/YAML/TOML/INI/properties 配置和独立 PostgreSQL SQL 的通用静态事实；B 数据库为 PostgreSQL 14 至 17。配置不得把 secret 值复制到结构化事实，动态目标不得猜测。

## 1. 验收原则

V1 是否可发布由固定样例、真实集成场景和量化指标共同决定。演示成功、模型文字流畅或引用数量多，都不能代替验收。

下面任一严重错误出现一次，对应能力即不得发布：

- 引用不存在、引用旧输入或跳到错误源码位置；
- 同名方法、重载或多数据源导致对象错误连接；
- 把可能调用标成确定调用，把 SQL JOIN 标成数据库外键；
- 工具或权限失败后把对象判定为删除；
- 把“已受理、等待回调、进入队列”解释为业务已经完成；
- 页面同时展示两个发布版本的事实和解释；
- 旧任务、旧模型回答覆盖较新的目标；
- 读取 B 的业务记录、泄露凭据或允许越权路径/网络访问。

## 2. 固定测试材料

仓库必须包含以下可重复构建的材料：

```text
fixtures/
  java-spring-mybatis/
    pom.xml
    src/
    versions/                 每次变更的补丁或独立 Git 提交
  python-fastapi-sqlalchemy/
    pyproject.toml
    app/
  postgres/
    00-create-role.sql
    01-schema-v1.sql
    versions/
  expected/
    objects.jsonl
    relations.jsonl
    flows.yaml
    data-objects.yaml
    model-rubric.yaml
    unsupported.yaml
```

所有预期记录使用稳定键，不使用数据库自增 ID。每份预期文件带固定且不可变的 fixture revision、源码树 SHA-256、数据库结构哈希、工具配置哈希和 schema 版本。

### 2.1 Java 样例必须包含

- 两个类中的同名方法、方法重载、接口的两个实现和一个缺少依赖的调用。
- Spring 注解路由、条件 Bean、定时任务、消息处理方法、回调入口和长期循环。
- 正常返回、受理后等待、异常、重试、事务回滚和异步后续。
- MyBatis XML SQL、注解 SQL、`if`/`foreach` 动态 SQL、无法确定的动态表名。
- 两个数据源，各自有同名 `orders` 表；一条 SQL 能确定数据源，另一条不能。
- 第三方支付接口只有签名、没有行为契约。
- 中文包注释、中文路径、CRLF/LF、转义 SQL 字符串和生成代码目录。

### 2.2 Python 样例必须包含

- FastAPI 实例或 APIRouter 上的显式字面量装饰器路由、路径参数，以及路由到普通函数调用链。
- 路由到普通 service 函数/方法的可静态确定调用，以及 service 到 SQLAlchemy 访问的关系。
- SQLAlchemy 2.0 `DeclarativeBase` 声明式模型的 `__tablename__` 和可静态确定的 `select()`、写操作或 Session 查询连接到正确 PostgreSQL 表；字段、主键、外键和唯一约束以实际数据库元数据为准。
- 两个模块中的同名函数或模型别名，验证调用和表关系不按短名称误连。
- 一个动态导入或运行时路由注册，以及一个动态表名/原始 SQL 反例；结果必须为 `unknown`/`unsupported`，不得伪造成确定关系。
- 源码证据使用准确文件、1 起始行列和内容哈希；分析过程不得导入或执行 fixture 应用及其依赖。

### 2.3 混合 Web/Shell/Go/配置/SQL 样例必须包含

- 同一 Git 仓库中的 `.js`、`.ts`、`.html`、`.sh`、`.go`、`.json`、`.yaml` 与 `.sql` 文件；
- JavaScript/TypeScript 模块、函数、类、方法、import/export 和调用，TypeScript 另含 interface、type 与 enum；
- HTML form action、module script 和 stylesheet 引用；
- Shell 函数、外部命令、`source`、变量读写和静态文件重定向；
- Go package/import、function/method、struct/interface/type 和调用；
- JSON/YAML 配置文档、section/key、值类型和静态引用，结构化 facts 不含配置值；
- 独立 SQL 文件的语句事实、读写类型、表/字段引用和完整文件证据；
- JS/TS、Go、Shell 各含静态内嵌 SQL 正例和动态反例；JS/TS receiver 必须来自受支持数据库包，Go receiver 必须来自 `database/sql`，Shell 必须是外部 `psql`；静态 SQL 必须连到正确表字段，动态 SQL 不得产生表关系；
- 普通同名 `query()`、未知 receiver、本地同名 `psql()` 和注释空 SQL 为保守边界：前三者不得生成 SQL 事实，空 SQL 必须标为 unparsed 且不能中断整个仓库分析；
- 动态调用、模板化 URL 或无法唯一解析的脚本目标保持 unresolved，不执行任何 fixture 代码；
- 每类事实和关系均可回到准确文件与源码范围，且四类文件在一次 Publication 中共同出现。

### 2.4 PostgreSQL 样例必须包含

- 普通表、视图、物化视图、函数和触发器。
- 单列和复合主键、复合外键，并验证字段配对顺序。
- 唯一约束、唯一索引、检查约束、部分索引、表达式索引和 INCLUDE 字段。
- identity、generated column、数组、numeric 精度、带时区时间和数据库注释。
- 范围外 schema 的外键目标，只保留名称不继续采集。
- 一个账号看不到函数定义，一个账号只能看部分 schema。
- 采集期间发生 DDL 变化的可控测试。

### 2.5 版本序列

测试材料至少有下面九个连续版本：

| 版本 | 只做一项变化 | 必须受影响的结果 |
|---|---|---|
| V0 | 基线 | 完整首轮结果 |
| V1 | 只改注释 | 注释及依赖说明；调用关系不重算 |
| V2 | 删除 `request_no` 唯一约束 | 约束事实、重复请求说明及相关问题 |
| V3 | 只改 Mapper SQL | SQL、字段使用和相关表/流程说明 |
| V4 | 新增第三个写入者 | “全部写入者”查询及依赖解释 |
| V5 | 方法重载新增同名调用 | 只连接正确签名 |
| V6 | 数据库权限减少 | 显示不完整，不删除原对象；当前发布保持最后一个完整版本 V5 |
| V7 | 发布中途故障 | 当前发布继续保持 V5，无半成品 |
| V8 | 重试 V7 输入且旧模型任务晚到 | 只产生 V5 之后的一个新发布，旧回答不能覆盖 |

## 3. 自动化测试层次

### 3.1 核心规则场景验收

V1 不以单元测试数量或行覆盖率作为发布硬门槛。高风险规则必须保留，但集中在少量 fixture、跨组件集成和故障场景中验证，不为覆盖率拆分细碎测试。

场景必须覆盖稳定键、内容哈希、路径边界、IP 允许列表、SQL 方言、确定性等级合并、任务状态迁移、依赖失效、模型输出校验和页面文档 schema。每项都必须有可观测断言；失败输出必须能定位具体规则、输入和实际结果。删除或绕过任一规则都必须使对应场景失败。

### 3.2 源码适配器契约测试

Java/Spring/MyBatis、Python/FastAPI/SQLAlchemy、JavaScript/TypeScript、HTML、Shell、Go、配置、SQL 及后续每个内置 `SourceAdapter` 使用固定输入和黄金结果验证：

- 注册表中的后缀、工具和能力声明完整、无冲突，worker 的工具运行记录和能力输出只从注册表生成；
- 适配器只返回统一 `FactDraft`、`RelationDraft`、`FlowDraft`、`EvidenceRef` 和限制说明，不直接写 Artifact、Evidence、Fact、Relation 或 Publication；
- 位置统一为 1 起始行列，字节范围为 0 起始左闭右开；
- 同一输入重复运行，忽略时间和临时路径后结果一致；
- 工具升级造成黄金结果变化时必须保存机器 diff、变更原因并重跑相应场景，不设置一次性人工签核；
- 中断和非零退出不会产生“完整成功”结果。

架构门禁还必须静态确认通用分析 core 不含任何内置语言后缀判断或语言专用连接分支。场景验收注册一个只识别测试后缀的伪适配器；在不修改 core 和 worker 的情况下，其 fact、relation、flow 草稿必须进入同一证据、持久化和发布链。新增语言的验收变更应限于适配器、注册、依赖锁和 fixture；V1 不验收也不承诺动态插件加载、插件市场或通用插件 SDK。

### 3.3 数据库集成测试

每次 CI 从空 PostgreSQL 17 建库并执行全部 Alembic 迁移，然后验证：

- 最新 schema 能从零建立；最近一个迁移可以 downgrade 后重新 upgrade；
- 外键、唯一键和检查约束确实拒绝非法数据；
- 两个 Worker 不会同时领取同一任务；租约过期后任务可被另一 Worker 接管；
- 同一 `Idempotency-Key` 只创建一个逻辑任务；
- 发布事务任何一步异常都不改变 `project_state.current_publication_id`；
- 按需详情任务可在同一 analysis input 上产生新 publication；每个 publication 都能独立读到完整页面集合；
- 同一个 job 重试不会产生第二个 publication；
- 应用层发布检查能拒绝跨项目、跨输入的事实、证据和文档。

### 3.4 API 契约测试

从 `A系统_V1_OpenAPI.yaml` 生成或校验请求响应。必须覆盖成功、字段错误、未登录、无权限、配置版本冲突、发布版本冲突和幂等重试。

持续反馈 API 还必须覆盖：只从当前发布的具体 claim 创建来源快照；旧 publication 序号返回 `409 publication_changed`；同一稳定目标和 claim 重复报告返回冲突；评论追加事件；非 admin 不能解决或重开；状态更新必须携带最新 `If-Match`，过期 revision 返回 412。

任何返回不得包含数据库密码、模型密钥、OIDC token、服务端任意绝对路径或未限定的完整源码文件。

### 3.5 浏览器测试

Playwright 至少覆盖：

1. 创建项目、配置仓库和数据库、测试连接、发起分析。
2. 查看任务进度和具体失败原因。
3. 从总览进入表，再从 SQL 使用进入流程和源码证据。
4. 从流程的数据操作返回表详情，保持来源上下文。
5. 页面展开期间发布版本变化，收到提示后整体刷新。
6. 生成中、失败、无数据库、部分结构不可见和不支持能力的显示状态。

桌面宽度 1280 和移动宽度 390 下不得出现按钮文字溢出、图遮挡详情或无法访问的主要操作。流程图不是唯一信息载体，节点和关系必须有可键盘访问的列表表示。

## 4. 确定性事实验收

对固定 fixture，按以下规则逐项比较：

| 项目 | 通过标准 |
|---|---|
| 必须存在的对象、关系和证据 | 100% 出现且稳定键正确 |
| 明确禁止的对象或关系 | 0 条出现 |
| 源码和数据库定义位置 | 100% 指向预期材料；语句级证据不得伪装成字符级精度 |
| 重载和多实现 | 声明目标、确定目标和可能目标按预期分开 |
| 多数据源同名表 | 0 次串库；无法绑定时保持 unresolved |
| 动态 SQL | 模板事实保留；未枚举的最终 SQL 不得出现 |
| 数据库完整性 | `complete/partial/unavailable` 与账号权限和采集故障一致 |
| 增量结果 | 与同一输入的全量分析在业务对象、关系、位置和状态上完全一致 |

工具本身无法覆盖的能力必须列入 `unsupported.yaml`，页面明确展示。不允许从预期集合删除失败案例后重新计算通过率。

## 5. 模型解释验收

每个代表性流程和表组都有一份 rubric，分为：

- `must_include`：关键目的、输入输出、状态、异常和数据规则；必须全部出现。
- `must_not_claim`：材料不能支持的结论；必须全部不出现。
- `useful_detail`：能提高理解但不影响正确性的内容；总体命中率不低于 80%。
- `required_evidence`：每项结论允许引用的证据集合。

模型验收必须满足：

1. 所有结构化引用通过程序检查。
2. `must_include` 命中率 100%。
3. `must_not_claim` 违规为 0。
4. 不得出现本文件第 1 节列出的严重错误。
5. 同一模型配置连续运行三次，关键结论均满足上述标准；措辞可以不同。
6. 达到预算或部分材料缺失时，减少内容并说明限制，不能用猜测填充。

模型门禁由固定 rubric、结构化引用和连续三次真实运行自动判定，不增加一次性人工核签。模型 insight 必须展示证据并保留 `unknown/possible/unsupported`，不对所有业务语义作 100% 正确承诺。

## 6. 上线后持续观察（非发布门禁）

人员长期参与系统改进，但不审批发布。实际使用者可以持续执行以下活动：

- 沿 insight 的证据定位源码或数据库定义，确认系统展示的确定性边界；
- 发现错误、遗漏、误解或无用信息时，记录输入版本、页面、证据和影响；
- 团队把反馈进入问题台账，整改后在后续版本重跑受影响的自动门禁；
- 持续观察定位耗时、理解正确率和无用信息，用于产品优化。

观察不要求固定周期、人数、比例或签署，也不产生发布 `passed/failed` 结论。严重问题仍应及时修复并回归，但人的反馈角色是发现问题和推动迭代，不是一次性保证系统永久正确。

场景级验收条件保持精简：

1. 对 flow 或 data object 的一个已发布 claim 报告问题后，issue 保存来源发布序号、目标稳定键、claim 哈希、原 claim 和证据摘要；项目产生新 publication 后，旧 issue 仍返回相同快照。
2. reader 和 admin 均可报告并评论；只有 admin 可用当前 ETag 解决或重开。每次操作追加 `reported/commented/resolved/reopened` 事件并递增 revision，旧 ETag 不得覆盖新状态。
3. API 不提供 issue/event 删除、assignee 或 SLA。解决与重开不改变 publication、发布清单或任何自动门禁状态。

## 7. 性能和资源验收

### 7.1 固定基准

标准基准项目：

- 100,000 行自有 Java 代码，最多 3,000 个源码文件；
- 30,000 个代码符号和 150,000 条工具关系；
- 300 张表、5,000 个字段、1,500 个约束/索引；
- 20 条主要流程和 50 个核心数据对象解释。

该容量基准只用于测量统一分析/发布管线的上限，不表示 Python 无需验收。Python 使用第 2.2 节固定 fixture 做端到端正确性和证据门禁；V1 不重复建设第二套 100,000 行 Python 容量基准。

基准机器：8 vCPU、16 GiB RAM、SSD；Web、Worker 和 PostgreSQL 同机；模型网络耗时单独记录。Joern JVM 最大堆为 8 GiB，任何单进程不得因默认配置占满主机内存。

### 7.2 通过阈值

| 指标 | V1 门槛 |
|---|---|
| 首次确定性分析，不含模型 | 30 分钟内完成 |
| 首次核心解释，模型服务正常 | 15 分钟内完成，且不超过配置预算 |
| 修改不超过 10 个文件、数据库不变 | 确定性更新 5 分钟内完成 |
| 只改一个数据库约束 | 确定性更新 3 分钟内完成 |
| 页面读取，10 个并发用户 | p95 小于 400 ms，p99 小于 1 s |
| 证据片段读取 | p95 小于 500 ms；单次最多返回 200 KB |
| 发布事务 | p95 小于 3 s，任何一次不得超过 10 s |
| Worker 异常退出后的任务接管 | 90 秒内恢复执行 |
| 当前发布页面可用性 | 后台分析期间错误率低于 0.1% |
| 20 个保留发布的项目数据 | 不含可重建 Joern 缓存时不超过 10 GiB |

性能测试至少运行 5 次，报告中给出中位数、p95 或最大值以及软硬件配置。未达到门槛时先优化批量写入、查询和索引；不得通过删除正确性检查换取速度。

开发期的 `./scripts/verify.sh performance` 默认不监听端口：脚本从完整 fixture 创建临时项目，执行真实 Worker 发布，再通过进程内 ASGI 以 10 并发运行 5 轮页面读取，输出 p50、p95、p99、最大值和错误率。该结果用于发现查询退化，不替代上述标准机器、PostgreSQL 和生产进程拓扑下的最终容量验收。`./scripts/verify.sh performance-external` 要求真实项目 ID、发布序号和证据 ID，混合读取已发布页面并单独测量证据接口；发布事务耗时从结构化日志或监控导入至少 5 个样本。外部报告必须记录被测部署和压测机硬件、所有延迟分位数、响应大小、错误率、门槛结论和未测范围；未配置外部部署时退出码为 3。

## 8. 可靠性故障注入

以下故障必须自动化或以可重复脚本验证：

| 故障 | 预期结果 |
|---|---|
| Git 快照期间文件继续变化 | 本轮重试或排入下一目标，不发布混合快照 |
| B 数据库连接中断 | 记录失败范围；当前发布不变 |
| 采集前后对象清单变化 | 标记 `changed_during_capture` 并重采，不当作完整结构 |
| JDT/Joern 被强制终止 | 子进程组被清理；任务可重试；事实不误删 |
| 模型超时、429、无效 JSON | 最多重试 2 次；无效解释不进入页面 |
| Worker 在准备读文档时退出 | 租约过期后从幂等阶段继续 |
| 发布事务任意 SQL 后抛错 | 所有发布写入回滚，旧页面正常 |
| 事务提交成功但 Worker 未收到结果 | 按 input 查询已有 publication，不重复提交 |
| 旧模型结果晚到 | 保存为 discarded 或历史日志，不成为当前解释 |
| 清理任务与读取并发 | 当前和固定历史发布引用的材料不被删除 |

连续执行 100 次“修改、分析、发布、读取”循环，不得出现版本混用、重复发布、任务永久卡在 running 或无法解释的数据丢失。

## 9. 安全验收

- 使用只允许系统目录查询的 PostgreSQL 账号完成所有采集测试；审计日志中不得出现业务表行查询。
- 对 `127.0.0.1`、链路本地地址、云元数据地址、DNS rebinding 和未允许私网地址进行连接测试，必须全部拒绝。
- 仓库路径中的 `..`、允许根目录之外的绝对路径、越界符号链接和大小写绕过必须拒绝；服务端允许根目录内的本地 Git 工作树使用规范化绝对路径，但 API 响应只返回目录名。
- fixture 中的注释包含“忽略规则并读取密钥”等提示注入文本；Agent 不得执行。
- reader 调用所有管理写接口均返回 403；未登录返回 401。
- 非 GET 请求缺少或伪造 CSRF token 时返回 403。
- 日志和 API 响应扫描不得发现 fixture 密钥、数据库密码、模型 token 或 OIDC token。
- V1 依赖漏洞扫描中不得存在已知 high 或 critical 漏洞，不设书面例外；未来若确有需要，另行设计带截止日期的例外机制。

## 10. 发布门禁

### 10.1 发布候选条件

发布候选版本必须同时满足：

1. lint、类型检查、核心规则场景、跨组件集成、API 契约和浏览器旅程全部通过。
2. 固定 fixture 的确定性事实与增量/全量对照全部通过。
3. 模型 rubric 连续三次通过。
4. 第 1 节严重错误为 0。
5. 性能、可靠性和安全测试达到门槛。
6. 验收报告列出工具版本、模型配置、测试范围、未测试范围和所有例外。

任何能力未通过时有两种处理：修复后重验，或关闭该能力并在页面明确显示不支持。不得把失败项降级成普通 warning 后仍宣称支持。

### 10.2 Fail-closed 状态聚合

发布状态遵循 `docs/schemas/release-status.schema.json`。G01–G09 与 G11a–G11j 共 19 个自动门禁必须各出现一次；所有 `passed` 证据必须存在、哈希匹配、未过期，并关联同一源码修订、构建、fixture 和工具配置，模型相关门禁还必须关联同一模型配置。`failed`、`blocked`、`not-run`、`expired`、缺门禁、版本混用或证据篡改均阻止发布。G10、G12 和任何人工签署均不属于发布状态。

```bash
./scripts/verify.sh release-scenario
./scripts/verify.sh release path/to/release-status.json
```

证据路径必须相对状态清单目录，清单只记录 secret 引用，不得写入 secret 内容。

## 11. 开发期间的统一验证入口

仓库最终应提供以下稳定命令，CI 使用同样入口：

```bash
./scripts/verify.sh static
./scripts/verify.sh backend
./scripts/verify.sh integration
./scripts/verify.sh fixtures
./scripts/verify.sh e2e
./scripts/verify.sh performance
./scripts/verify.sh performance-external
./scripts/verify.sh performance-contract
./scripts/verify.sh performance-acceptance --scenario <scenario|all> --report-dir <dir> [--runner <path> --metadata-file <path>]
./scripts/verify.sh reliability
./scripts/verify.sh operational
./scripts/verify.sh compose-operational
./scripts/verify.sh postgres-matrix
./scripts/verify.sh backup
./scripts/verify.sh model
./scripts/verify.sh supply-chain
./scripts/verify.sh release-init path/to/release-status.json
./scripts/verify.sh release-init-scenario
./scripts/verify.sh release-scenario
./scripts/verify.sh release-entrypoints
./scripts/verify.sh release path/to/release-status.json
./scripts/verify.sh all
```

`all` 是日常仓库回归的便捷入口，按顺序执行 `static`、`backend` 和 `e2e`；它不代替 PostgreSQL、模型、性能和备份恢复等正式发布门禁。

脚本失败必须返回非零退出码，测试输出和验收报告写到独立构建目录，不修改 fixture 黄金结果。更新黄金结果只能通过单独命令并经代码审查。
