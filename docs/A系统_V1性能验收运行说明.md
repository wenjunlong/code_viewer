# A 系统 V1 性能验收运行说明

本说明用于执行验收标准第 7.2 节的 G11a-G11j。执行器不负责部署系统，也不伪造负载；它在标准环境中调用项目提供的场景 runner，每项至少五次，校验原始指标并生成统一证据。

## 1. 准备元数据

先为冻结候选生成确定性标准负载。生成器创建 1000 个真实可解析的 Java 文件（共 100000 行、30000 个声明和 150000 条调用关系）、300 张 PostgreSQL 表（5000 个字段、1500 个约束/索引）、MyBatis 映射，以及 20 条主要流程和 50 个核心对象。manifest 绑定候选摘要和完整负载内容哈希；验证器会重新运行 Java 解析器并独立计数，不信任 manifest 自报数据。

这套负载测量统一分析、发布和读取管线的容量，不等于语言支持清单。Python 由独立固定 fixture 验证；JS/TS/HTML/Shell/Go/配置/SQL 由同仓库混合 fixture 验证正确性、证据和动态边界。V1 不为每种语言重复生成一套 100000 行容量负载；包含任一新增适配器的候选仍必须运行本说明全部性能场景。

```bash
python scripts/performance_benchmark.py generate /absolute/path/to/benchmark \
  --source-revision <40或64位源码摘要> \
  --build-digest <64位构建摘要>
python scripts/performance_benchmark.py verify /absolute/path/to/benchmark
./scripts/verify.sh performance-benchmark
```

随后在实际承载 Compose 的目标主机采集环境证明，不能手工编写：

```bash
python scripts/performance_environment.py \
  --output /absolute/path/to/environment.json \
  --source-revision <源码修订或源码树哈希> \
  --build-digest <候选镜像 ID，不含 sha256: 前缀> \
  --compose-file deploy/compose.yaml \
  --project-name <实际 Compose project>
```

collector 从 Docker daemon 读取可用 CPU/内存，从宿主根磁盘读取 SSD 类型和型号，并检查正在运行的 Web、Worker、PostgreSQL 容器。Web/Worker 的不可变 image ID 必须等于候选摘要；Docker 可用内存小于 16 GiB 时直接失败。

元数据必须对应同一冻结候选版本，示例：

```json
{
  "source_revision": "源码修订或源码树哈希",
  "build_digest": "镜像或构建摘要",
  "target": {
    "cpu_count": 8,
    "memory_gib": 16,
    "disk_type": "SSD",
    "topology": "Web, Worker and PostgreSQL on one host"
  },
  "benchmark": {
    "java_lines": 100000,
    "source_files": 1000,
    "code_symbols": 30000,
    "tool_relations": 150000,
    "tables": 300,
    "columns": 5000,
    "constraints_indexes": 1500,
    "major_flows": 20,
    "core_objects": 50
  },
  "environment_evidence_file": "/absolute/path/to/environment.json",
  "environment_evidence_sha256": "环境证明文件的 SHA-256",
  "workload_manifest_file": "/absolute/path/to/benchmark-manifest.json",
  "workload_manifest_sha256": "基准 manifest 的 SHA-256"
}
```

环境证明必须由被测主机采集并绑定同一 `source_revision/build_digest`，记录实际 CPU、内存、SSD 型号，以及 Web、Worker、PostgreSQL 是否在同一主机且使用同一候选。基准 manifest 必须由 `scripts/performance_benchmark.py` 生成，包含实际规模、负载内容摘要和文件数；执行器会重新解析 Java、SQL、Mapper 和流程/对象清单并重算内容树哈希，不接受仅修改 manifest 的规模声明。两份文件都必须是绝对路径普通文件；元数据中的哈希、声明值和文件内容有任一差异，执行器返回 2，不产生通过结论。

## 2. 生产 runner 与探针契约

仓库提供 `scripts/production_performance_runner.py`，负责绑定候选版本、执行真实探针、保存原始观测并把观测归一化为 G11 契约。它不包含演示数据，也不会在缺少真实部署输入时生成通过结果。

先创建只包含非敏感命令和候选绑定的配置文件，路径必须为绝对路径：

```json
{
  "schema_version": 1,
  "source_revision": "与 metadata 完全相同",
  "build_digest": "与 metadata 完全相同",
  "evidence_dir": "/absolute/path/to/performance-raw",
  "scenarios": {
    "page-read": {
      "command": ["ssh", "benchmark-host", "/opt/a-system/probes/page-read"],
      "timeout_seconds": 600
    }
  }
}
```

命令始终通过参数数组直接执行，不经过 shell。它可以是部署主机上的脚本，也可以是 `ssh`、容器编排命令或受控的 API/SQL 探针。凭据必须通过文件或部署环境注入，不能写入配置或标准输出。runner 向探针提供 `A_SYSTEM_PERFORMANCE_SCENARIO`、`A_SYSTEM_PERFORMANCE_RUN_INDEX` 和 `A_SYSTEM_PERFORMANCE_METADATA_FILE`。

每个探针必须实际操作冻结候选并只在标准输出写一个 JSON 对象。字段如下：

| scenario | 探针原始观测字段 |
|---|---|
| `initial-deterministic` | `cpu_peak_percent`, `memory_peak_bytes`, `errors` |
| `initial-model` | `within_budget`, `provider_latency_seconds`, `errors` |
| `small-update` | `changed_files`, `duration_seconds`, `semantic_match`, `errors` |
| `constraint-update` | `changed_constraints`, `duration_seconds`, `semantic_match`, `errors` |
| `page-read` | `concurrency`, `latencies_ms`, `statuses` |
| `evidence-read` | `latencies_ms`, `statuses`, `response_bytes` |
| `publication` | `latencies_ms`, `rollback_count` |
| `worker-takeover` | `recovery_seconds`, `duplicate_publications` |
| `background-availability` | `statuses`, `publication_sequences`, `response_version_mixes` |
| `retained-capacity` | `publications`, `database_bytes`, `artifact_bytes`, `joern_cache_excluded` |

runner 测量首次分析的墙钟时间，并从逐请求样本计算分位数、错误率和版本混用次数。增量更新的 `duration_seconds` 必须只包围更新任务本身，不包含准备输入或干净全量对照；Worker 的 `recovery_seconds` 必须从原 Worker 被 kill 后开始，到替代 Worker 完成接管任务为止。`semantic_match` 必须由探针用同一输入的更新结果与干净全量分析对照得出。每次原始观测、命令摘要哈希、候选绑定、完整环境证明和完整基准 manifest 写入 `evidence_dir`；runner 会重新校验两份文件哈希、实际硬件下限、生产拓扑、候选摘要与基准规模。探针失败或观测不完整返回非 0。配置、场景或真实探针缺失时 runner 返回 3。

### 自定义 runner 契约

需要接入已有压测平台时，也可提供实现相同输出契约的自定义 runner。执行器按以下形式调用它：

```text
runner --scenario <name> --run-index <1..N> --metadata-file <path>
```

runner 成功时退出 0，并在标准输出只写一个 JSON 对象；诊断日志写标准错误。每个场景除下表字段外，都必须返回 `raw_evidence_path` 和 `raw_evidence_sha256`；路径可为绝对路径，或相对 metadata 目录的路径。

| scenario | JSON 字段 |
|---|---|
| `initial-deterministic` | `duration_seconds`, `cpu_peak_percent`, `memory_peak_bytes`, `errors` |
| `initial-model` | `duration_seconds`, `within_budget`, `provider_latency_seconds`, `errors` |
| `small-update` | `changed_files`, `duration_seconds`, `semantic_match`, `errors` |
| `constraint-update` | `changed_constraints`, `duration_seconds`, `semantic_match`, `errors` |
| `page-read` | `concurrency`, `p95_ms`, `p99_ms`, `error_rate` |
| `evidence-read` | `p95_ms`, `response_bytes_max`, `error_rate` |
| `publication` | `p95_ms`, `max_ms`, `rollback_count` |
| `worker-takeover` | `recovery_seconds`, `duplicate_publications` |
| `background-availability` | `requests`, `error_rate`, `version_mixes` |
| `retained-capacity` | `publications`, `database_bytes`, `artifact_bytes`, `joern_cache_excluded` |

执行器拒绝缺失字段和额外字段，避免把日志、凭据或未经定义的数据写进发布证据。它会重新计算原始证据 SHA-256，独立复核其中嵌入的环境和负载证明，将验证后的 JSON 复制到报告目录 `raw/`，并把相对路径和哈希绑定进每次运行结果。`semantic_match` 必须来自同一输入的更新结果与干净全量分析对照。

## 3. 执行

```bash
./scripts/verify.sh performance-contract
./scripts/verify.sh performance-acceptance \
  --scenario all \
  --report-dir build/performance \
  --runner ./scripts/production_performance_runner.py \
  --metadata-file /absolute/path/to/performance-metadata.json
```

执行前设置 `A_SYSTEM_PERFORMANCE_CONFIG_FILE=/absolute/path/to/production-performance.json`。也可用 `A_SYSTEM_PERFORMANCE_RUNNER` 和 `A_SYSTEM_PERFORMANCE_METADATA_FILE` 提供 runner 与 metadata 路径。单项重跑时把 `all` 替换为场景名，但 G11 只有十项都通过才可关闭。

报告目录包含每个场景的五次绑定结果、`raw/` 下已校验的原始观测、摘要、原始结果 SHA-256、候选版本和环境元数据，以及 `summary.json`。原始文件缺失、符号链接、超过 50 MiB、非 JSON 或哈希不符时立即失败。退出码语义：0 全部通过，1 指标失败或 runner 失败，2 配置/契约错误，3 外部 runner 或元数据未提供。任何非 0 都不得记为通过。
