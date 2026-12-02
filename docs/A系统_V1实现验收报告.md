# A 系统 V1 实现验收报告

日期：2026-12-02  
范围：当前仓库实现和正式自动发布门禁；上线后持续观察另行记录，不作为发布审批

## 1. 已通过的自动验收

实现包含 Java/Spring/MyBatis、Python/FastAPI/SQLAlchemy、JavaScript/TypeScript、HTML、Shell、Go、配置和 SQL 八个内置适配器、`0006` 证据查找索引迁移及 `0007` ReAct 调查持久化迁移。核心持久化和 Worker 能力、工具、指纹均由统一注册表驱动；25 种后缀完全来自 registry，通用 core 无语言/配置后缀白名单。候选镜像摘要不在报告中复制；最终 `production-release-evidence` 的候选字段和镜像 descriptor 是唯一权威身份，历史候选只用于回归比较。

Python 3.11/3.12 是当前固定材料已验证的源码范围，不是适配器中的版本硬限制。其他 Python 版本仍复用同一适配器，但必须先增加对应语法 fixture 并通过现有场景验收；本报告不把尚未验证的 3.13 新语法声明为已支持。

本地已通过命令：

```bash
.venv/bin/ruff check backend migrations scripts
./scripts/verify.sh backend
./scripts/verify.sh integration
./scripts/verify.sh fixtures
./scripts/verify.sh performance
./scripts/verify.sh performance-contract
A_SYSTEM_UPDATE_CYCLES=100 ./scripts/verify.sh reliability
./scripts/verify.sh operational
./scripts/verify.sh release-scenario
./scripts/verify.sh release-init-scenario
./scripts/verify.sh release-producer-scenario
./scripts/verify.sh release-entrypoints
```

当前工作树结果：Ruff 通过；OpenAPI 33 个操作与设计契约一致；原有综合场景之外，新增两条 ReAct 跨组件场景通过。新增场景覆盖调查与精修发布主旅程、未观察证据拒绝、非法工具参数脱敏、Provider 晚到取消、过期租约接管、历史 Publication 保留和调查容量预留。前端类型检查和生产构建通过；当前沙箱禁止监听本地端口，新增 Playwright 调查旅程未在本次会话执行。真实 PostgreSQL、真实 Provider、30 问三轮 rubric 及同候选发布门禁仍须取得机器证据，不能由本地脚本化决策场景继承。

无 Git 工作区现在使用与 GitHub Actions 严格互斥的 `local-automated` 来源模式。`local_release_image.py` 固定以仓库根为 context、`backend/Dockerfile --target final` 实际执行 Docker build/inspect/save，并把完整命令、退出码、Docker 版本、六份日志、镜像 ID、归档哈希和执行时间写入 build manifest；执行前后持续重算 64 位源码树哈希，源码变化立即失败。`local_release_runner.py` 从冻结发布清单读取五项完整候选，实际执行固定门禁并绑定日志、subject 与传递依赖。最终包携带并重新验证两类 manifest 和全部日志，拒绝候选错配、未知/重复门禁、路径逃逸、符号链接、日志覆盖及后续篡改。该模式证明受控本地主机边界内的执行记录和内容完整性，不声称第三方主机身份认证，也不冒充 GitHub workflow/run。

本地运维场景按 `0001 → 0002 → 0003 → 0004 → 0005 → 0006 → 0007 → 0005 → 0007 → 0003 → 0007 → base → 0007` 验证迁移往返；`0004` 为每个被接受的请求键保留任务幂等别名，`0005` 增加持久 insight 问题及只追加事件，`0006` 为证据查找增加非唯一复合索引，`0007` 增加 Investigation、Step、Claim 和 ClaimEvidence，并验证跨版本降级删除、再次升级恢复。队列合并后以任一原请求键重试都返回同一任务。项目、仓库和连接的 `If-Match` 更新在 PostgreSQL 使用行锁串行化，PostgreSQL 综合场景还会并发验证同 revision 只有一个请求成功、同幂等键只产生一个任务。发布事务在提交前注入异常后，失败任务未留下 publication，当前页面仍指向旧发布，随后重试只生成一个连续版本。生产 Compose G05 已在本机真实容器中通过：迁移完成，live/ready 正常，Worker 被 SIGKILL 后替代进程接管过期任务，PostgreSQL 停机时 ready 返回结构化 503 而 live 保持正常，Web 收到 SIGTERM 后记录 `web_stopping` 并在宽限期内退出。密码、Bearer token、cookie 和 URL 凭据哨兵未出现在捕获输出中。

取消路径现使用跨会话 fresh fence，覆盖分析和按需生成的外部调用前后、prepare 前及发布事务锁内最后切换点。综合场景验证 queued 取消、运行中分析取消、发布锁内竞态和模型返回后取消都进入 `cancelled`，不产生新 Publication 且 current 不变。reader 不能读取 Job，项目列表和详情也不查询或返回未发布的活动任务状态。

进程内 ASGI 性能冒烟已实际执行：完整 fixture 经 Worker 发布后，以 10 并发读取已发布 overview，共 5 轮、250 次请求；本机最终复测结果为 p50 10.11 ms、p95 13.52 ms、p99 17.12 ms、最大 18.03 ms、错误率 0。该数字只作为开发期退化基线，不代表标准硬件和 PostgreSQL 部署结果。真实部署入口 `./scripts/verify.sh performance-external` 已实现页面、证据和发布样本测量，并记录硬件、分位数、错误率及未测范围；当前未配置外部部署时按设计返回 3，不记为通过。

G11a-G11j 已有统一 `performance-acceptance` 入口：严格检查 8 vCPU / 16 GiB / SSD、固定基准规模、同一候选版本、每项至少五次原始结果及十项独立阈值，并保存原始结果 SHA-256。本机 Docker 历史实测环境满足下限，但每个最终候选仍须由环境采集器重新检查运行中的 Web/Worker/PostgreSQL 拓扑和候选 image ID。标准负载生成器会重新解析并核对 100000 行 Java、30000 个符号、150000 条关系、300 表、5000 个字段和 1500 个约束/索引。证据查找复合索引曾把初始分析从约 16–18 分钟降到约 56–58 秒、小更新降到约 40 秒；这些历史数字不替代最终候选十项五轮真实报告。

性能 runner 现在为每次运行返回原始观测路径和 SHA-256；编排器重新校验 JSON 内容和哈希，再复制到场景报告 `raw/` 目录并绑定相对路径。原始观测在 runner 返回后被篡改的综合场景已验证非零退出。

综合条件覆盖：

- 本地 Git 工作树包含已提交和未提交内容，使用独立 index 形成稳定快照；
- Spring 路由经显式字段类型调用到 Service、MyBatis Mapper 和 PostgreSQL 表；
- 同名表只在仓库显式绑定的数据库及允许 schema 中解析；
- 表到流程、流程到表均可导航，并保留源码或数据库定义证据；
- 删除唯一约束后重新分析，新发布不再显示约束，变化摘要锚定上一发布；
- 对完全相同且重新快照、重新采集后验证一致的输入复用当前事实和完整页面，不新增证据、事实、关系或模型运行；任何变化、部分采集或配置不确定均回退全量；
- 按需模型解释使用固定输入和证据白名单，发布为新的不可变版本；
- 无效仓库导致任务失败时，当前发布保持不变；
- OIDC Authorization Code + PKCE、签名会话、角色和 CSRF 流程通过模拟 Provider 验收；
- Worker 心跳、租约续期、任务幂等键和 owner/attempt/lease fencing 已通过故障场景；旧 Worker 不能覆盖新目标；
- 过期租约任务遇到更新目标时不会发布，接管后只有新任务产生连续版本；
- 越界仓库符号链接、DNS rebinding、reader 写操作以及缺少或伪造 CSRF 均被拒绝。
- `generate_core_understanding` 会在确定性事实完成后按任务数和输入 token 预算生成核心解释；模型失败时保留确定性页面并显式记录限制。
- JDT symbol binding、Joern call graph 和变化输入的选择性增量分析由单一 `unsupported.yaml` 明确声明，并随发布总览展示；相同输入安全复用、Tree-sitter、MyBatis 和 PostgreSQL 元数据能力不被误标为不支持。
- 固定材料包含 V0–V8 连续版本、20 个 Java 文件、重载/多实现/缺失依赖/动态 SQL/多数据源/中文路径，以及复合键、部分/表达式索引、generated/array/comment 和范围外外键；其中包含原始 CRLF 文件、真实生成源码目录及转义 SQL 字符串，`verify_fixture.py` 直接检查字节与精确路径并重算每份黄金结果的源码、数据库和工具哈希。
- 事实稳定键使用仓库名和连接名而非自增 ID，Java 方法签名规范化为参数类型；场景实际比对必需对象和关系，并断言禁止误连为 0、缺失依赖保持 `unknown`。
- Git、PostgreSQL 元数据、Tree-sitter Java、MyBatis XML 和 SQLGlot 均记录工具版本、输入哈希、成功状态、完成范围和失败范围；失败采集不会冒充完整结果。
- `unavailable`、`partial` 和采集中变化的数据库 capture 均阻断发布并保留 current；提交成功但确认丢失时按 job 对账为 succeeded，不重复发布；跨项目 evidence/object 在发布事务中被拒绝。
- Git 持续变化、staging 后崩溃、清理与读取并发、模型超时/429/非法 JSON/预算和模型晚到结果均有场景证据；本轮可靠性门禁为 12 条场景通过。

`./scripts/verify.sh fixtures` 已实际按 `versions.yaml` 在同一临时 Git 仓库顺序执行 V0–V8，2 个综合场景于 2026-12-01 全部通过（3.50 秒）。场景证明：V1 只改注释后关系集合不变；V2 删除唯一约束并从发布页消失；V3 Mapper SQL 与 `status` 字段使用同时更新；V4 非 HTTP 恢复写入者仍连接到 Mapper；V5 三参数调用只连接三参数重载；V6 权限减少导致采集失败且 current/旧数据保持；V7 staging 后故障不产生 Publication；V8 仅新增一个发布，并在新发布完成后释放阻塞的旧模型回答，旧 `ModelRun` 被标为 `discarded` 且不能覆盖 current。版本补丁本身也通过顺序 `git apply`，不再只是检查文件存在。

100 次“修改、分析、发布、读取”循环已于 2026-12-01 在进程内 SQLite 验收环境实际完成：累计产生 100 个唯一且连续的发布。场景将历史保留数设为 2 并固定首版，最终正确保留 4 个发布，删除 96 个旧 input 及 1 个无引用 artifact 行/文件；活动项目清理被跳过，残留 `queued`/`running` 任务为 0，旧发布序号读取返回版本冲突。清理并发执行期间完成 50 次 current publication/document 读取，均保持一致。最终更新项目与干净项目对同一 Git 工作树和数据库 capture 的规范化页面语义一致，最新验收 SHA-256 为 `8800d74af56803662d7971dd8b20d459101296d87dea01d902a07bd1fd57472d`。独立相同输入复用场景的页面语义 SHA-256 为 `d41a6bb8d003f94888a9cbdaa67c6f96a9dcaff61692e9970ffecacce142d0f5`，复用前后材料行计数一致。

当前 Worker 已支持严格相同输入的安全复用；变化输入仍执行完整确定性分析。对照门禁会阻止未来选择性增量路径偏离干净全量结果，因此本次通过不代表“修改少量文件时只重算依赖闭包”的选择性增量已经实现。

备份恢复 CLI 已使用 `pg_dump` 自定义格式、`pg_restore --single-transaction` 和 pax tar 实现，包含严格 manifest schema、payload SHA-256、manifest hash、绝对目标路径校验及空目标保护。恢复会在任何副作用前验证时间、格式、工具元数据和 payload；artifact 以独占目录发布，发布期间并发出现的目标不会被覆盖，异常清理前核对 inode；数据库失败会事务回滚并只删除本次 artifact。哈希自洽但缺字段、顶层符号链接、artifact 发布失败、并发目标和数据库恢复失败均已通过故障注入。真实 PostgreSQL 17.7 备份恢复容器已通过：Alembic 建立实际 schema 后写入并核对两版 Publication、current 指针、两版页面、Evidence、Artifact 引用及 artifact 文件，结果为 `database_equal=true`、`artifacts_equal=true`、`overwrite_refused=true`。

模型 rubric 已增加可机器判定的中英文概念规则、禁止结论规则、useful_detail 80% 阈值、证据白名单校验和固定配置三轮场景入口。报告保存脱敏 Provider 摘要、模型、temperature、超时、任务上限、输入 token 预算、两次重试、rubric 与结构化结果的 hash 和计数。正式发布只使用三轮真实模型自动报告，不要求 G10 或人员签署。冻结 Ollama/Qwen3 配置已连续真实运行三轮并 3/3 通过：每轮 4/4 ModelRun 成功，must-include 4/4、useful detail 5/5、禁止声明违规为 0；模型配置哈希为 `e38b03d5615226af3c72e0c7d9760904768604e4e1bab49067510b82a97b1bd2`。

模型结果在写入发布前还会执行运行时语义硬校验：必须覆盖输入、输出、职责、条件、状态、异常和问题七类陈述，流程必须说明完成含义，确定或声明步骤的证据不得遗漏，`supported` 陈述不得只依赖 `possible/unknown` 证据；SQL `JOIN` 不得被解释为外键，`ACCEPTED/已受理` 不得被解释为最终完成。缺少语义段、混淆 JOIN 与外键、夸大受理状态的三个综合任务均会失败且保持 current 不变。

模型客户端对网络、超时、429、5xx 以及确定性证据或顺序覆盖不足最多做两次有限重试/纠错；越界引用、无效 JSON/schema、危险语义和其他 4xx 立即失败。所有尝试的 token usage 累计记录，最终失败也保留 usage；Provider 缺少合法 usage 时不按 0 计费，而是保守停止该 input 的后续模型任务。核心 ModelRun 与尚未执行的详情任务共同占用 `model_max_tasks`，API 接收和 Worker 调用前均检查预算。故障矩阵验证瞬时错误调用三次、终态错误只调用一次，综合场景验证最后一个预留任务会阻止额外详情任务。

## 2. 前端静态验收

Playwright 在 CI 中的成功和失败运行都保留截图与 trace，并与 HTML 报告一起上传；本地默认仍只在失败时保留，不放大开发过程中的证据产物。

发布版本绑定增加了项目详情慢响应场景：页面已绑定版本 3 后，项目刷新即使返回当前版本 4，也只显示版本提示而不覆盖绑定；数据列表、详情和证据请求均继续携带 3。同一浏览器旅程还校验对话框 Tab 循环、证据抽屉关闭后焦点恢复，以及 390px 下流程失败状态仍可见。浏览器 mock 已与安全响应契约对齐：会话 ID 为字符串，仓库响应只返回目录名而不回显服务端绝对路径。

前端已由 npm 10.8.2 生成并提交 `package-lock.json`。在固定 Node 20.19.6 环境中，干净 `npm ci`、`vue-tsc` 类型检查、Vite 6.4.6 生产构建和 npm audit 均通过；审计结果为 0 个已知漏洞。当前依赖使用 Vue 3.5.46、Vue Router 4.5.0、Playwright 1.65.1 和 vue-tsc 3.3.14。

仓库包含 10 条正式场景级 Playwright 用例，覆盖项目创建和输入配置、连接测试、分析任务及失败、阅读双向导航、证据、发布变化、持续 insight 反馈以及 partial/unavailable/unsupported 状态。每条用例都在 1280 桌面和 390 移动视口运行并检查横向溢出，阅读路径包含键盘导航。正式 CI 配置使用系统 Google Chrome 和单 Worker，20/20 通过。

生产前端到真实 FastAPI 的独立浏览器冒烟已通过 1/1：使用临时数据库、真实 OIDC 会话、正式 Java fixture 和正式 Worker，验证无 CSRF 写请求被拒绝、页面写请求携带 CSRF、真实 JSON 序列化及创建后读取。冒烟连续完成两次分析发布，核对 overview、流程详情和证据的 `publication_id/publication_sequence/input_id`，并验证旧序列真实返回 409、页面提示新版本后刷新；后端链路实跑得到 3 个流程、212 字节证据正文和序列 `1 -> 2`。该入口不拦截或模拟 API。

项目、数据对象和流程列表现已完整消费后端 cursor，并提供键盘可用的“加载更多”操作，标准 300 表规模不会被默认 50 条截断。分页失败只显示局部错误并保留已有内容，搜索后的后续页固定使用已提交条件；总览、变化、数据对象、流程和证据抽屉均用请求代次隔离路由复用与慢响应，旧响应不能污染全局发布序号。流程关系列表把内部节点 ID 映射为页面可见步骤编号与标题；任务轮询遇到瞬时 5xx 时最多退避重试 5 次，并在恢复后清除对应瞬时错误。

移动端项目列表保留任务状态；按需生成在同步提交、queued 和 running 阶段按目标禁用，双事件只产生一个 POST。Session 初始化遇到非 401 错误时只显示可重试告警，不挂载管理页面；动态读取错误均进入 `role=alert`。项目摘要恢复 failed 状态后会继续读取完整 Job，因此刷新不会丢失失败原因和范围。

前端供应链入口固定 Node 20.19.6/npm 10.8.2，CI 和镜像只接受提交的 `package-lock.json` 并使用 `npm ci`。历史完整回归包含 19 条后端场景、20 条正式浏览器旅程及真实 API 浏览器冒烟 1/1；最终发布仍以机器证据包中绑定同一候选的结果为准。

原 G12 试运行不再是发布门禁。后端现提供项目级 insight issue 闭环：已认证用户可从当前发布的 flow/data-object 具体 claim 创建问题并追加评论；服务器保存来源发布序号、目标稳定键、claim 哈希以及 claim/证据摘要，后续发布不会覆盖旧快照。同一稳定目标和 claim 的重复报告被唯一约束拒绝。状态只有 `open/resolved`，仅 admin 可用 `If-Match` 解决或重开，所有操作保留 `reported/commented/resolved/reopened` 事件。状态权限只服务整改，不批准发布；当前范围没有删除、assignee 或 SLA。

统一 CI 已定义后端场景、100 次更新循环、发布 fail-closed 合同、G11 性能合同、PostgreSQL 14–17 矩阵、前端构建/Playwright、统一 Python/npm/镜像审计与 SBOM、备份恢复和生产 Compose 冒烟作业。供应链模式不再错误依赖已安装的后端 Python 包；静态门禁要求 Ruff 实际检查 `backend`、`migrations` 和 `scripts`，缺 Ruff 时返回 3。发布清单初始化器要求调用方提供实际构建镜像 SHA-256，同时计算源码修订、fixture 和工具配置哈希，生成全部 19 个 `not-run` 门禁并拒绝覆盖已有清单；G01 同时覆盖严格静态检查和后端场景，G02 同时覆盖浏览器旅程和真实 API 冒烟，G11a-G11j 生成的命令均包含可执行的场景与报告目录参数。初始化、命令入口和聚合场景均通过。当前受控工作区不允许写入 Git 元数据，且未配置可推送远端仓库或 GitHub API 凭据，因此这些 CI 作业尚未在托管运行器实际执行，不记为通过；本地候选使用规范化源码树 SHA-256 绑定证据。

Alembic 已完成 SQLite 实际往返：空库逐版升级到 `0004`、降级到 `0003`、重新升级、降级到
`base` 再升级到 `0004`。`0003` 补齐 `db_capture` 与 `worker_heartbeat`，`0004` 增加任务请求键别名、同项目复合外键并回填已有任务键。SQLite 往返会写入原始键和合并键，确认降级暂存、重新升级恢复两个键且清除迁移载荷；真实 PostgreSQL 门禁也已加入同样的数据断言及跨项目复合外键拒绝，不再只检查表结构。生成任务重试在发布版本变化后仍返回原任务，同一键跨操作复用返回 409。

OpenAPI 门禁现会解析全部本地 `$ref`，并逐操作比较路径、operationId、参数、请求体存在性、必填字段、类型、枚举与边界、成功状态、JSON 媒体类型及响应顶层字段/必填项/类型。Evidence 已使用明确响应模型；更新请求拒绝显式 null。Repository 响应只序列化工作树目录名，Worker 对外失败只返回允许的稳定领域消息或通用消息，原始异常路径不进入 Job API。

## 3. 尚需实际执行完成的门禁

日常工作流已明确命名为 `repository-acceptance`，只证明仓库场景和合同，不再伪称正式发布结论。独立 `production-release-gate` 必须下载指定运行的受信证据 artifact，校验完整清单与指定 commit 一致，并实际聚合 19 个自动门禁；缺清单或任一运行证据时不能绿色。

发布清单已收敛为一次自动组装。GitHub 模式验证同候选成功的 `repository-acceptance` 与 `runtime-evidence` 两个 run，并复用 acceptance workflow 产生的同一冻结镜像 artifact；无 Git 模式验证同一 invocation 的本地镜像 build manifest 与门禁 run manifest。两者都自动生成全部 19 项 attestation、聚合并打包 `production-release-evidence`，且禁止来源字段混用。G01–G08 使用结构化 decision 和传递文件哈希，其中 G02 绑定 lock、生产 index、双视口 Playwright 与真实 API 结果，G03 强制 PostgreSQL 14–17 全集，G05/G06/G07 分别绑定容器运维、备份恢复和全部审计/SBOM；G09 与 G11b 还强制绑定同一模型配置哈希。最终 `evidence-bundle.json` 覆盖清单、attestation、subject、传递证据、构建/运行日志及冻结镜像；正式 gate 独立复核 bundle、聚合 19 项并加载核对精确 image ID。该链只证明发布机制 fail-closed，不代表尚未实际执行的门禁已经通过。

- 使用固定工作区完成 G11 九项非模型和 `initial-model` 各五轮，G11 只有十项机器报告齐全且通过才关闭；

G11 所需的 Ollama/Qwen3、Docker 和固定性能硬件已有历史实测，但当前受控执行会话仍无法访问 Docker socket 或监听本地端口；机器报告不能用模拟结果替代。人员上线后持续反馈、记录和推动优化，但不承担发布批准职责。

备份验收镜像固定到 PostgreSQL 17.7 客户端，运行前核对 `pg_dump` 与服务器主版本；后端运行镜像固定 Python 3.12.12，验收工具锁固定 pytest、Ruff 和 pip-audit。PostgreSQL acceptance 从不含前端的 backend runtime 构建且位于前端 stage 之前，G03 不再被 npm 条件耦合。恢复前会拒绝非空目标，artifact tar 只允许目录与普通文件。`.dockerignore` 和无 Git源码哈希都排除整个 `deploy/secrets` 内容；构建摘要覆盖后端、前端、迁移、验收工具锁和容器输入。发布聚合拒绝未分配环境或空工具版本的伪通过清单。

GitHub Actions 现已根据官方 `actions/*` 仓库 `refs/tags` 固定 commit SHA：checkout v4 `11d5960...`、setup-python v5 `a26af69...`、setup-node v4 `49933ea...`、upload-artifact v4 `ea165f8...`、download-artifact v4 `d3f86a1...`；供应链合同拒绝浮动 Action tag。运行镜像使用 Python 3.12.12 slim-trixie，Maven 3.9.12/Temurin 21 固定为多架构摘要 `sha256:c3c9d3ac4ce8431a3995c0318b8d390f448e693dd4fabc16e9b68d2e1f3d7b46`；替换的 Guava 33.7.2 与 Plexus Utils 3.6.1 jar 均在构建时校验 SHA-256。历史候选的 G07 已完成 Debian OS、Python、npm 和容器依赖扫描及 CycloneDX SBOM；每个最终候选都必须重新扫描，不能继承历史报告。

历史双语言候选曾在 OrbStack/Docker 完成 PostgreSQL 14–17 矩阵、生产 Compose G05、PostgreSQL 17.7 真实备份恢复 G06 和供应链 G07；这些结果只证明入口和环境可行。此后实现加入证据索引、多语言适配器和内嵌 SQL，因此正式门禁必须重新绑定最终摘要，不继承旧候选结论。直接调用 Docker socket、启动浏览器或访问 registry 的权限失败属于执行通道边界，不等于本机不具备这些能力；机器发布包只接受实际运行成功的报告。

G11 十项真实机器报告全部通过前，系统可以用于开发和内部试用，但不应标记为生产发布候选。
