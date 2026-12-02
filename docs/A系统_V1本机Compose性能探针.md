# A 系统 V1 本机 Compose 性能探针

`scripts/local_compose_performance_probe.py` 在已经启动的生产 Compose 拓扑上采集 G11 原始观测。它不负责生成示例结果，也不会在缺少真实候选、标准负载、会话或项目时报告通过。

## 前置条件

1. 用 `scripts/performance_benchmark.py` 生成并校验固定规模基准。
2. 将容量基准 Java 目录初始化为 Git 仓库，将 SQL 导入被采集 PostgreSQL。Python 和 JS/TS/HTML/Shell/Go/配置/SQL 支持另由固定 fixture 做正确性门禁，不为每种语言重复构造等规模性能仓库。
3. 以冻结候选镜像启动 `deploy/compose.yaml`，Web、Worker 和 PostgreSQL 必须在同一主机。
4. 为五次运行分别准备项目。首次分析和接管项目必须尚未分析；更新项目必须已有基线发布；clean 对照项目必须已从更新后的相同输入完成一次全量分析。
5. 生成管理员 OIDC session token 和 CSRF token文件。凭据只写文件，不写配置或标准输出。

## 探针配置

配置使用绝对路径。示例中的 ID 必须替换为本次部署的实际项目、发布和证据 ID。

```json
{
  "compose_file": "/workspace/deploy/compose.yaml",
  "compose_project": "a-system-performance",
  "docker_bin": "docker",
  "base_url": "http://127.0.0.1:8000",
  "project_id": 101,
  "publication_sequence": 20,
  "evidence_id": 1234,
  "session_token_file": "/run/a-system-performance/session-token",
  "csrf_token_file": "/run/a-system-performance/csrf-token",
  "page_paths": [
    "/api/v1/projects/101/overview",
    "/api/v1/projects/101/data-objects?limit=200",
    "/api/v1/projects/101/flows?limit=200"
  ],
  "background_paths": [
    "/api/v1/projects/101/data-objects?limit=200",
    "/api/v1/projects/101/flows?limit=200"
  ],
  "artifact_root": "/var/lib/a-system/artifacts",
  "joern_cache_path": "/var/lib/a-system/joern-cache",
  "scenario_project_ids": {
    "initial-deterministic": [201, 202, 203, 204, 205],
    "small-update": [211, 212, 213, 214, 215],
    "constraint-update": [221, 222, 223, 224, 225],
    "publication": [231, 232, 233, 234, 235],
    "worker-takeover": [241, 242, 243, 244, 245],
    "background-availability": [251, 252, 253, 254, 255]
  },
  "comparison_project_ids": {
    "small-update": [311, 312, 313, 314, 315],
    "constraint-update": [321, 322, 323, 324, 325]
  },
  "prepare_commands": {
    "small-update": [
      ["/opt/a-system-performance/apply-small-update", "1"],
      ["/opt/a-system-performance/apply-small-update", "2"],
      ["/opt/a-system-performance/apply-small-update", "3"],
      ["/opt/a-system-performance/apply-small-update", "4"],
      ["/opt/a-system-performance/apply-small-update", "5"]
    ],
    "constraint-update": [
      ["/opt/a-system-performance/apply-constraint-update", "1"],
      ["/opt/a-system-performance/apply-constraint-update", "2"],
      ["/opt/a-system-performance/apply-constraint-update", "3"],
      ["/opt/a-system-performance/apply-constraint-update", "4"],
      ["/opt/a-system-performance/apply-constraint-update", "5"]
    ]
  }
}
```

准备命令以参数数组直接执行，不经过 shell。`small-update` 从前后 Git tree 实算变化文件数；`constraint-update` 从前后输入的 `db_constraint` 事实实算变化数；两者都与预先完成的 clean 项目比较对象、版本和关系集合，不能由配置声明 `semantic_match`。

## 接入生产 runner

`production-performance.json` 的九个非模型场景使用相同命令，只改变 `--scenario`。`initial-model` 仍使用真实 Provider 探针。

```json
{
  "schema_version": 1,
  "source_revision": "与 metadata 相同",
  "build_digest": "与 metadata 相同",
  "evidence_dir": "/workspace/build/performance-raw",
  "scenarios": {
    "page-read": {
      "command": [
        "/workspace/.venv/bin/python",
        "/workspace/scripts/local_compose_performance_probe.py",
        "--scenario",
        "page-read"
      ],
      "timeout_seconds": 600
    }
  }
}
```

执行时设置：

```bash
export A_SYSTEM_LOCAL_PERFORMANCE_PROBE_CONFIG=/absolute/local-compose-probe.json
export A_SYSTEM_PERFORMANCE_CONFIG_FILE=/absolute/production-performance.json
./scripts/verify.sh performance-acceptance \
  --scenario all \
  --report-dir build/performance \
  --runner ./scripts/production_performance_runner.py \
  --metadata-file /absolute/performance-metadata.json
```

探针会先核对 Web、Worker 容器实际 image ID 与 metadata 的构建摘要。页面和证据经真实 HTTP 测量；发布耗时来自 Worker 对实际发布事务记录的结构化事件；接管必须由替代 Worker 以第二次 attempt 成功完成真实分析并且只产生一个 Publication；容量直接读取 PostgreSQL 大小、保留发布数和 artifact 文件字节数。

## 自动准备与九项执行

正式本机执行不需要手工创建项目。`local_performance_workspace.py` 会生成标准负载、候选绑定的生产 Compose、固定 `172.30.0.0/24` 私网和隔离数据库，并自动创建 36 个项目角色：五轮初始分析、两类更新、发布和接管目标，两类 clean 对照，以及一个保留 20 个发布的读取/容量项目。生成的标准负载目录保持不可变；Git 仓库位于独立副本中，避免 `.git` 污染负载内容哈希。

```bash
WORKSPACE=/absolute/path/to/a-system-performance
SOURCE_REVISION=<当前源码修订或源码树SHA-256>
CANDIDATE_IMAGE=sha256:<候选镜像ID>

python scripts/local_performance_workspace.py prepare \
  --workspace "$WORKSPACE" \
  --image "$CANDIDATE_IMAGE" \
  --source-revision "$SOURCE_REVISION"

python scripts/local_performance_workspace.py run-non-model \
  --workspace "$WORKSPACE"
```

`prepare` 完成真实基线和 clean 对照分析，显式保留 20 个发布，生成 `environment.json`、`performance-metadata.json`、`local-probe.json` 和 `production-performance.json`。为缩短纯准备时间，彼此隔离的基线项目由四个相同候选 Worker 并行处理；环境证明生成前会缩回一个 Worker，正式九项测量始终使用规定的单 Web、单 Worker、单 PostgreSQL 拓扑。`run-non-model` 对九个非模型场景各执行五次，并输出到 `reports/`。它会把 `initial-model` 明确记录为 `not-run`，不会使用占位密钥或合成延迟冒充真实模型结果。

完成或失败后只停止该工作区对应的 Compose project，并删除其命名卷；证据文件默认保留：

```bash
python scripts/local_performance_workspace.py cleanup \
  --workspace "$WORKSPACE"
```

工作区必须为空目录；编排器不会覆盖已有证据。小更新命令对重复执行 fail-closed。Compose、项目、数据库和候选摘要都记录在工作区 marker 中，清理命令只接受带该 marker 的精确目录。
