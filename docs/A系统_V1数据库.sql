-- A 系统 V1 PostgreSQL 物理模型草案
-- 目标版本：PostgreSQL 17
-- 约定：主键由数据库生成；业务稳定身份使用 stable_key；应用写入 UTC 时间。
-- 本文件可以在空数据库执行。正式开发后由 Alembic 迁移接管，禁止在生产直接重复执行。
-- 本文件保留完整关系模型上界；部署所需的收敛映射见实施基线第 8 节。

BEGIN;

CREATE SCHEMA meta;
CREATE SCHEMA core;
CREATE SCHEMA staging;
CREATE SCHEMA read_ui;
CREATE SCHEMA read_llm;

-- ---------------------------------------------------------------------------
-- meta：项目、输入、任务和发布
-- ---------------------------------------------------------------------------

CREATE TABLE meta.project (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slug                text NOT NULL UNIQUE,
    name                text NOT NULL,
    default_view        text NOT NULL DEFAULT 'data'
                            CHECK (default_view IN ('data', 'flow')),
    retention_count     integer NOT NULL DEFAULT 20
                            CHECK (retention_count BETWEEN 1 AND 500),
    config_revision     integer NOT NULL DEFAULT 1 CHECK (config_revision > 0),
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    disabled_at         timestamptz,
    CHECK (slug ~ '^[a-z0-9][a-z0-9-]{1,62}$'),
    CHECK (length(name) BETWEEN 1 AND 200)
);

CREATE TABLE meta.user_account (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    oidc_issuer         text NOT NULL,
    oidc_subject        text NOT NULL,
    display_name        text NOT NULL,
    role                text NOT NULL CHECK (role IN ('admin', 'reader')),
    created_at          timestamptz NOT NULL DEFAULT now(),
    last_login_at       timestamptz,
    disabled_at         timestamptz,
    UNIQUE (oidc_issuer, oidc_subject)
);

CREATE TABLE meta.repository (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    name                text NOT NULL,
    local_path          text NOT NULL,
    include_globs       jsonb NOT NULL DEFAULT '["**/*"]'::jsonb,
    exclude_globs       jsonb NOT NULL DEFAULT '[]'::jsonb,
    database_connection_id bigint,
    config_revision     integer NOT NULL DEFAULT 1 CHECK (config_revision > 0),
    enabled             boolean NOT NULL DEFAULT true,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, name),
    UNIQUE (project_id, local_path),
    CHECK (jsonb_typeof(include_globs) = 'array'),
    CHECK (jsonb_typeof(exclude_globs) = 'array')
);

CREATE TABLE meta.db_connection (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    name                text NOT NULL,
    engine              text NOT NULL DEFAULT 'postgresql'
                            CHECK (engine = 'postgresql'),
    host                text NOT NULL,
    port                integer NOT NULL DEFAULT 5432 CHECK (port BETWEEN 1 AND 65535),
    database_name       text NOT NULL,
    environment         text NOT NULL,
    credential_ref      text NOT NULL,
    allowed_schemas     text[] NOT NULL,
    config_revision     integer NOT NULL DEFAULT 1 CHECK (config_revision > 0),
    enabled             boolean NOT NULL DEFAULT true,
    created_at          timestamptz NOT NULL DEFAULT now(),
    updated_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, name),
    CHECK (cardinality(allowed_schemas) > 0),
    CHECK (length(environment) BETWEEN 1 AND 80)
);

ALTER TABLE meta.repository
    ADD CONSTRAINT repository_database_connection_fk
    FOREIGN KEY (database_connection_id) REFERENCES meta.db_connection(id) ON DELETE SET NULL;

CREATE TABLE meta.analysis_input (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    branch_key          text NOT NULL DEFAULT 'main',
    fingerprint         char(64) NOT NULL,
    state               text NOT NULL DEFAULT 'preparing'
                            CHECK (state IN ('preparing', 'ready', 'failed', 'published', 'discarded')),
    config_snapshot     jsonb NOT NULL,
    failure             jsonb,
    created_at          timestamptz NOT NULL DEFAULT now(),
    ready_at            timestamptz,
    UNIQUE (project_id, branch_key, fingerprint),
    CHECK (fingerprint ~ '^[0-9a-f]{64}$'),
    CHECK (jsonb_typeof(config_snapshot) = 'object'),
    CHECK (failure IS NULL OR jsonb_typeof(failure) = 'object')
);

CREATE TABLE meta.analysis_job (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    input_id            bigint REFERENCES meta.analysis_input(id) ON DELETE SET NULL,
    job_kind            text NOT NULL
                            CHECK (job_kind IN ('analyze', 'generate_detail', 'investigate', 'cleanup')),
    status              text NOT NULL DEFAULT 'queued'
                            CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    priority            smallint NOT NULL DEFAULT 100,
    idempotency_key     text,
    target_fingerprint  char(64),
    progress            jsonb NOT NULL DEFAULT '{}'::jsonb,
    attempt             integer NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    lease_owner         text,
    lease_until         timestamptz,
    cancel_requested    boolean NOT NULL DEFAULT false,
    error               jsonb,
    created_by          text NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    started_at          timestamptz,
    finished_at         timestamptz,
    UNIQUE (project_id, idempotency_key),
    UNIQUE (project_id, id),
    UNIQUE (project_id, id, input_id),
    CHECK (idempotency_key IS NULL OR length(idempotency_key) BETWEEN 8 AND 200),
    CHECK (target_fingerprint IS NULL OR target_fingerprint ~ '^[0-9a-f]{64}$'),
    CHECK (jsonb_typeof(progress) = 'object'),
    CHECK (error IS NULL OR jsonb_typeof(error) = 'object'),
    CHECK ((lease_owner IS NULL) = (lease_until IS NULL)),
    CHECK (finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at)
);

CREATE INDEX analysis_job_claim_idx
    ON meta.analysis_job (priority, created_at)
    WHERE status = 'queued';
CREATE INDEX analysis_job_lease_idx
    ON meta.analysis_job (lease_until)
    WHERE status = 'running';
CREATE INDEX analysis_job_project_idx
    ON meta.analysis_job (project_id, created_at DESC);

CREATE TABLE meta.job_idempotency_key (
    project_id          bigint NOT NULL,
    idempotency_key     text NOT NULL,
    job_id              bigint NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (project_id, idempotency_key),
    FOREIGN KEY (project_id, job_id)
        REFERENCES meta.analysis_job(project_id, id) ON DELETE CASCADE,
    CHECK (length(idempotency_key) BETWEEN 8 AND 200)
);

CREATE INDEX job_idempotency_key_job_idx
    ON meta.job_idempotency_key (job_id);

CREATE TABLE meta.capability_profile (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    capability_key      text NOT NULL,
    revision            integer NOT NULL CHECK (revision > 0),
    applies_to          jsonb NOT NULL,
    toolchain           jsonb NOT NULL,
    status              text NOT NULL
                            CHECK (status IN ('pending', 'verified', 'unsupported', 'disabled')),
    limitations         jsonb NOT NULL DEFAULT '[]'::jsonb,
    validation_ref      text,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (capability_key, revision),
    CHECK (jsonb_typeof(applies_to) = 'object'),
    CHECK (jsonb_typeof(toolchain) = 'object'),
    CHECK (jsonb_typeof(limitations) = 'array'),
    CHECK (status <> 'verified' OR validation_ref IS NOT NULL)
);

CREATE TABLE meta.worker_heartbeat (
    worker_id           text PRIMARY KEY,
    version             text NOT NULL,
    capabilities        jsonb NOT NULL DEFAULT '[]'::jsonb,
    current_job_id      bigint REFERENCES meta.analysis_job(id) ON DELETE SET NULL,
    started_at          timestamptz NOT NULL,
    heartbeat_at        timestamptz NOT NULL,
    CHECK (jsonb_typeof(capabilities) = 'array')
);

-- ---------------------------------------------------------------------------
-- core：材料、事实、证据和解释
-- ---------------------------------------------------------------------------

CREATE TABLE core.artifact (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    artifact_kind       text NOT NULL,
    sha256              char(64) NOT NULL,
    size_bytes          bigint NOT NULL CHECK (size_bytes >= 0),
    storage_key         text NOT NULL,
    media_type          text NOT NULL DEFAULT 'application/octet-stream',
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, sha256),
    UNIQUE (storage_key),
    CHECK (sha256 ~ '^[0-9a-f]{64}$')
);

CREATE TABLE core.repository_snapshot (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    repository_id       bigint NOT NULL REFERENCES meta.repository(id) ON DELETE RESTRICT,
    git_head_oid        text,
    git_tree_oid        text NOT NULL,
    dirty               boolean NOT NULL,
    fingerprint         char(64) NOT NULL,
    status              text NOT NULL
                            CHECK (status IN ('complete', 'changed_during_snapshot', 'failed')),
    captured_at         timestamptz NOT NULL DEFAULT now(),
    UNIQUE (input_id, repository_id),
    CHECK (fingerprint ~ '^[0-9a-f]{64}$')
);

CREATE TABLE core.source_file (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    repository_id       bigint NOT NULL REFERENCES meta.repository(id) ON DELETE CASCADE,
    path                text NOT NULL,
    artifact_id         bigint NOT NULL REFERENCES core.artifact(id) ON DELETE RESTRICT,
    git_mode            text,
    language            text,
    is_generated        boolean NOT NULL DEFAULT false,
    UNIQUE (input_id, repository_id, path),
    CHECK (path <> '' AND path !~ '^/' AND path !~ '(^|/)\.\.(/|$)')
);

CREATE INDEX source_file_path_idx
    ON core.source_file (repository_id, path);

CREATE TABLE core.db_capture (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    connection_id       bigint NOT NULL REFERENCES meta.db_connection(id) ON DELETE RESTRICT,
    status              text NOT NULL
                            CHECK (status IN ('running', 'complete', 'partial', 'failed', 'changed_during_capture')),
    database_version    text,
    scope               jsonb NOT NULL,
    completeness        jsonb NOT NULL,
    raw_artifact_id     bigint REFERENCES core.artifact(id) ON DELETE RESTRICT,
    fingerprint         char(64),
    started_at          timestamptz NOT NULL,
    finished_at         timestamptz,
    UNIQUE (input_id, connection_id),
    CHECK (jsonb_typeof(scope) = 'object'),
    CHECK (jsonb_typeof(completeness) = 'object'),
    CHECK (fingerprint IS NULL OR fingerprint ~ '^[0-9a-f]{64}$'),
    CHECK (finished_at IS NULL OR finished_at >= started_at)
);

CREATE TABLE core.evidence (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    evidence_kind       text NOT NULL
                            CHECK (evidence_kind IN ('source', 'database_definition', 'tool_output', 'documentation')),
    artifact_id         bigint REFERENCES core.artifact(id) ON DELETE RESTRICT,
    locator             jsonb NOT NULL,
    excerpt_sha256      char(64),
    created_at          timestamptz NOT NULL DEFAULT now(),
    CHECK (jsonb_typeof(locator) = 'object'),
    CHECK (excerpt_sha256 IS NULL OR excerpt_sha256 ~ '^[0-9a-f]{64}$')
);

CREATE INDEX evidence_input_idx ON core.evidence (input_id, evidence_kind);

CREATE TABLE core.tool_run (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id              bigint NOT NULL REFERENCES meta.analysis_job(id) ON DELETE CASCADE,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    capability_profile_id bigint NOT NULL
        REFERENCES meta.capability_profile(id) ON DELETE RESTRICT,
    tool_name           text NOT NULL,
    tool_version        text NOT NULL,
    config_hash         char(64) NOT NULL,
    status              text NOT NULL
                            CHECK (status IN ('running', 'succeeded', 'partial', 'failed', 'cancelled')),
    complete_scope      jsonb NOT NULL DEFAULT '[]'::jsonb,
    failed_scope        jsonb NOT NULL DEFAULT '[]'::jsonb,
    output_artifact_id  bigint REFERENCES core.artifact(id) ON DELETE RESTRICT,
    error               jsonb,
    started_at          timestamptz NOT NULL,
    finished_at         timestamptz,
    CHECK (config_hash ~ '^[0-9a-f]{64}$'),
    CHECK (jsonb_typeof(complete_scope) = 'array'),
    CHECK (jsonb_typeof(failed_scope) = 'array'),
    CHECK (error IS NULL OR jsonb_typeof(error) = 'object'),
    CHECK (finished_at IS NULL OR finished_at >= started_at)
);

CREATE INDEX tool_run_job_idx ON core.tool_run (job_id, started_at);

CREATE TABLE core.fact_object (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    object_kind         text NOT NULL,
    stable_key          text NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, stable_key),
    CHECK (length(stable_key) BETWEEN 1 AND 1000)
);

CREATE INDEX fact_object_kind_idx
    ON core.fact_object (project_id, object_kind);

CREATE TABLE core.fact_version (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    object_id           bigint NOT NULL REFERENCES core.fact_object(id) ON DELETE CASCADE,
    content_hash        char(64) NOT NULL,
    name                text NOT NULL,
    qualified_name      text,
    attributes          jsonb NOT NULL DEFAULT '{}'::jsonb,
    primary_evidence_id bigint REFERENCES core.evidence(id) ON DELETE RESTRICT,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (object_id, content_hash),
    UNIQUE (object_id, id),
    CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    CHECK (jsonb_typeof(attributes) = 'object')
);

CREATE INDEX fact_version_name_idx
    ON core.fact_version (qualified_name);

CREATE TABLE core.input_fact (
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    object_id           bigint NOT NULL REFERENCES core.fact_object(id) ON DELETE CASCADE,
    fact_version_id     bigint NOT NULL,
    PRIMARY KEY (input_id, object_id),
    FOREIGN KEY (object_id, fact_version_id)
        REFERENCES core.fact_version(object_id, id) ON DELETE RESTRICT
);

CREATE INDEX input_fact_version_idx ON core.input_fact (fact_version_id);

CREATE TABLE core.fact_relation (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    relation_key        text NOT NULL,
    relation_kind       text NOT NULL,
    from_object_id      bigint NOT NULL REFERENCES core.fact_object(id) ON DELETE CASCADE,
    to_object_id        bigint REFERENCES core.fact_object(id) ON DELETE CASCADE,
    unresolved_target   text,
    certainty           text NOT NULL
                            CHECK (certainty IN ('declared', 'certain', 'possible', 'unknown')),
    attributes          jsonb NOT NULL DEFAULT '{}'::jsonb,
    evidence_id         bigint REFERENCES core.evidence(id) ON DELETE RESTRICT,
    content_hash        char(64) NOT NULL,
    UNIQUE (input_id, relation_key),
    CHECK (to_object_id IS NOT NULL OR unresolved_target IS NOT NULL),
    CHECK (jsonb_typeof(attributes) = 'object'),
    CHECK (content_hash ~ '^[0-9a-f]{64}$')
);

CREATE INDEX fact_relation_from_idx
    ON core.fact_relation (input_id, from_object_id, relation_kind);
CREATE INDEX fact_relation_to_idx
    ON core.fact_relation (input_id, to_object_id, relation_kind)
    WHERE to_object_id IS NOT NULL;

CREATE TABLE core.model_run (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id              bigint NOT NULL REFERENCES meta.analysis_job(id) ON DELETE CASCADE,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    target_key          text NOT NULL,
    task_type           text NOT NULL,
    provider            text NOT NULL,
    model               text NOT NULL,
    config_revision     integer NOT NULL CHECK (config_revision > 0),
    status              text NOT NULL
                            CHECK (status IN ('running', 'succeeded', 'failed', 'cancelled', 'discarded')),
    input_tokens        bigint CHECK (input_tokens >= 0),
    output_tokens       bigint CHECK (output_tokens >= 0),
    tool_log_artifact_id bigint REFERENCES core.artifact(id) ON DELETE RESTRICT,
    result_artifact_id  bigint REFERENCES core.artifact(id) ON DELETE RESTRICT,
    error               jsonb,
    started_at          timestamptz NOT NULL,
    finished_at         timestamptz,
    CHECK (error IS NULL OR jsonb_typeof(error) = 'object'),
    CHECK (finished_at IS NULL OR finished_at >= started_at)
);

CREATE INDEX model_run_job_idx ON core.model_run (job_id, started_at);

CREATE TABLE core.understanding_node (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    node_kind           text NOT NULL,
    stable_key          text NOT NULL,
    focus_object_id     bigint REFERENCES core.fact_object(id) ON DELETE SET NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (project_id, stable_key)
);

CREATE TABLE core.understanding_version (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    node_id             bigint NOT NULL REFERENCES core.understanding_node(id) ON DELETE CASCADE,
    content_hash        char(64) NOT NULL,
    status              text NOT NULL
                            CHECK (status IN ('valid', 'failed', 'incomplete')),
    title               text NOT NULL,
    summary             text NOT NULL,
    completion_meaning  text,
    details             jsonb NOT NULL,
    model_run_id        bigint REFERENCES core.model_run(id) ON DELETE SET NULL,
    author_type         text NOT NULL CHECK (author_type IN ('model', 'human')),
    created_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE (node_id, content_hash),
    UNIQUE (node_id, id),
    CHECK (content_hash ~ '^[0-9a-f]{64}$'),
    CHECK (jsonb_typeof(details) = 'object')
);

CREATE TABLE core.input_understanding (
    input_id                bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    node_id                 bigint NOT NULL REFERENCES core.understanding_node(id) ON DELETE CASCADE,
    understanding_version_id bigint,
    validity                text NOT NULL
                                CHECK (validity IN ('valid', 'stale', 'generating', 'failed', 'missing')),
    PRIMARY KEY (input_id, node_id),
    FOREIGN KEY (node_id, understanding_version_id)
        REFERENCES core.understanding_version(node_id, id) ON DELETE RESTRICT,
    CHECK (
        (validity IN ('valid', 'stale') AND understanding_version_id IS NOT NULL)
        OR
        (validity IN ('generating', 'failed', 'missing') AND understanding_version_id IS NULL)
    )
);

CREATE TABLE core.understanding_evidence (
    understanding_version_id bigint NOT NULL
        REFERENCES core.understanding_version(id) ON DELETE CASCADE,
    evidence_id         bigint NOT NULL REFERENCES core.evidence(id) ON DELETE RESTRICT,
    role                text NOT NULL,
    PRIMARY KEY (understanding_version_id, evidence_id, role)
);

CREATE TABLE core.result_dependency (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    understanding_version_id bigint NOT NULL
        REFERENCES core.understanding_version(id) ON DELETE CASCADE,
    upstream_kind       text NOT NULL,
    upstream_key        text NOT NULL,
    upstream_hash       char(64) NOT NULL,
    role                text NOT NULL,
    query_spec          jsonb,
    UNIQUE (understanding_version_id, upstream_kind, upstream_key, role),
    CHECK (upstream_hash ~ '^[0-9a-f]{64}$'),
    CHECK (query_spec IS NULL OR jsonb_typeof(query_spec) = 'object')
);

CREATE INDEX result_dependency_upstream_idx
    ON core.result_dependency (upstream_kind, upstream_key, upstream_hash);

CREATE TABLE core.result_check (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    job_id              bigint NOT NULL REFERENCES meta.analysis_job(id) ON DELETE CASCADE,
    tool_run_id         bigint REFERENCES core.tool_run(id) ON DELETE CASCADE,
    model_run_id        bigint REFERENCES core.model_run(id) ON DELETE CASCADE,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    stage               text NOT NULL
                            CHECK (stage IN ('tool', 'model', 'pre_publish')),
    check_key           text NOT NULL,
    check_version       text NOT NULL,
    status              text NOT NULL
                            CHECK (status IN ('passed', 'failed', 'not_applicable', 'not_run')),
    severity            text NOT NULL
                            CHECK (severity IN ('info', 'warning', 'error', 'critical')),
    failure_count       integer NOT NULL DEFAULT 0 CHECK (failure_count >= 0),
    affected_refs       jsonb NOT NULL DEFAULT '[]'::jsonb,
    detail_artifact_id  bigint REFERENCES core.artifact(id) ON DELETE RESTRICT,
    checked_at          timestamptz NOT NULL DEFAULT now(),
    UNIQUE NULLS NOT DISTINCT (job_id, check_key, tool_run_id, model_run_id),
    CHECK (jsonb_typeof(affected_refs) = 'array'),
    CHECK ((status = 'failed') = (failure_count > 0)),
    CHECK (
        (stage = 'tool' AND tool_run_id IS NOT NULL AND model_run_id IS NULL)
        OR
        (stage = 'model' AND tool_run_id IS NULL AND model_run_id IS NOT NULL)
        OR
        (stage = 'pre_publish' AND tool_run_id IS NULL AND model_run_id IS NULL)
    )
);

-- ---------------------------------------------------------------------------
-- 发布记录与当前指针
-- ---------------------------------------------------------------------------

CREATE TABLE meta.publication (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    sequence            bigint NOT NULL CHECK (sequence > 0),
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE RESTRICT,
    job_id              bigint NOT NULL REFERENCES meta.analysis_job(id) ON DELETE RESTRICT,
    base_publication_id bigint REFERENCES meta.publication(id) ON DELETE RESTRICT,
    status              text NOT NULL DEFAULT 'published'
                            CHECK (status IN ('published', 'superseded')),
    summary             jsonb NOT NULL DEFAULT '{}'::jsonb,
    published_at        timestamptz NOT NULL DEFAULT now(),
    pinned              boolean NOT NULL DEFAULT false,
    UNIQUE (project_id, sequence),
    UNIQUE (project_id, id),
    UNIQUE (project_id, id, input_id),
    UNIQUE (job_id),
    CHECK (jsonb_typeof(summary) = 'object')
);

CREATE TABLE meta.project_state (
    project_id              bigint PRIMARY KEY REFERENCES meta.project(id) ON DELETE CASCADE,
    current_publication_id  bigint REFERENCES meta.publication(id) ON DELETE RESTRICT,
    target_input_id         bigint REFERENCES meta.analysis_input(id) ON DELETE SET NULL,
    updated_at              timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX publication_project_idx
    ON meta.publication (project_id, sequence DESC);

-- ---------------------------------------------------------------------------
-- 受限 ReAct 调查：固定发布、只读工具轨迹和分级结论
-- ---------------------------------------------------------------------------

CREATE TABLE meta.investigation (
    id                  bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    publication_id      bigint NOT NULL,
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    job_id              bigint NOT NULL UNIQUE,
    base_publication_id bigint,
    investigation_kind  text NOT NULL
                            CHECK (investigation_kind IN
                                ('question', 'gap', 'refinement', 'impact', 'remediation')),
    question            text NOT NULL,
    target_kind         text,
    target_key          text,
    status              text NOT NULL DEFAULT 'queued'
                            CHECK (status IN
                                ('queued', 'running', 'succeeded', 'partial', 'failed',
                                 'cancelled', 'exhausted')),
    policy_version      integer NOT NULL DEFAULT 1 CHECK (policy_version > 0),
    model_config_hash   char(64) NOT NULL,
    budget              jsonb NOT NULL,
    result_artifact_id  bigint REFERENCES core.artifact(id) ON DELETE RESTRICT,
    result_sha256       char(64),
    stop_reason         jsonb,
    created_by          text NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    started_at          timestamptz,
    finished_at         timestamptz,
    CHECK (length(question) BETWEEN 1 AND 4000),
    CHECK (model_config_hash ~ '^[0-9a-f]{64}$'),
    CHECK (result_sha256 IS NULL OR result_sha256 ~ '^[0-9a-f]{64}$'),
    CHECK (jsonb_typeof(budget) = 'object'),
    CHECK (stop_reason IS NULL OR jsonb_typeof(stop_reason) = 'object'),
    CHECK (finished_at IS NULL OR started_at IS NULL OR finished_at >= started_at),
    FOREIGN KEY (project_id, publication_id, input_id)
        REFERENCES meta.publication(project_id, id, input_id) ON DELETE RESTRICT,
    FOREIGN KEY (project_id, job_id, input_id)
        REFERENCES meta.analysis_job(project_id, id, input_id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, base_publication_id)
        REFERENCES meta.publication(project_id, id) ON DELETE RESTRICT
);

CREATE INDEX investigation_project_created_idx
    ON meta.investigation (project_id, created_at, id);

CREATE TABLE core.investigation_step (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    investigation_id        bigint NOT NULL
                                REFERENCES meta.investigation(id) ON DELETE CASCADE,
    sequence                integer NOT NULL CHECK (sequence > 0),
    model_run_id            bigint REFERENCES core.model_run(id) ON DELETE SET NULL,
    action_kind             text NOT NULL CHECK (action_kind IN ('tool', 'final')),
    rationale_summary       text,
    tool_name               text,
    arguments               jsonb,
    arguments_sha256        char(64),
    observation_artifact_id bigint REFERENCES core.artifact(id) ON DELETE RESTRICT,
    observation_sha256      char(64),
    item_count              integer NOT NULL DEFAULT 0 CHECK (item_count >= 0),
    truncated               boolean NOT NULL DEFAULT false,
    started_at              timestamptz NOT NULL,
    finished_at             timestamptz,
    UNIQUE (investigation_id, sequence),
    CHECK (rationale_summary IS NULL OR length(rationale_summary) <= 500),
    CHECK (arguments IS NULL OR jsonb_typeof(arguments) = 'object'),
    CHECK (arguments_sha256 IS NULL OR arguments_sha256 ~ '^[0-9a-f]{64}$'),
    CHECK (observation_sha256 IS NULL OR observation_sha256 ~ '^[0-9a-f]{64}$'),
    CHECK (finished_at IS NULL OR finished_at >= started_at)
);

CREATE INDEX investigation_step_lookup_idx
    ON core.investigation_step (investigation_id, sequence);

CREATE TABLE core.investigation_claim (
    id                      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    investigation_id        bigint NOT NULL
                                REFERENCES meta.investigation(id) ON DELETE CASCADE,
    sequence                integer NOT NULL CHECK (sequence > 0),
    claim_kind              text NOT NULL,
    statement               text NOT NULL,
    statement_hash          char(64) NOT NULL,
    support_level           text NOT NULL
                                CHECK (support_level IN
                                    ('supported', 'possible', 'unknown', 'contradicted')),
    fact_keys               jsonb NOT NULL DEFAULT '[]'::jsonb,
    relation_keys           jsonb NOT NULL DEFAULT '[]'::jsonb,
    counter_evidence_ids    jsonb NOT NULL DEFAULT '[]'::jsonb,
    limitations             jsonb NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE (investigation_id, sequence),
    CHECK (statement_hash ~ '^[0-9a-f]{64}$'),
    CHECK (jsonb_typeof(fact_keys) = 'array'),
    CHECK (jsonb_typeof(relation_keys) = 'array'),
    CHECK (jsonb_typeof(counter_evidence_ids) = 'array'),
    CHECK (jsonb_typeof(limitations) = 'array')
);

CREATE INDEX investigation_claim_lookup_idx
    ON core.investigation_claim (investigation_id, sequence);

CREATE TABLE core.investigation_claim_evidence (
    claim_id            bigint NOT NULL
                            REFERENCES core.investigation_claim(id) ON DELETE CASCADE,
    evidence_id         bigint NOT NULL REFERENCES core.evidence(id) ON DELETE RESTRICT,
    PRIMARY KEY (claim_id, evidence_id)
);

-- ---------------------------------------------------------------------------
-- staging：发布前已完成的读文档
-- ---------------------------------------------------------------------------

CREATE TABLE staging.ui_document (
    job_id              bigint NOT NULL REFERENCES meta.analysis_job(id) ON DELETE CASCADE,
    document_kind       text NOT NULL,
    document_key        text NOT NULL,
    payload             jsonb NOT NULL,
    checksum            char(64) NOT NULL,
    PRIMARY KEY (job_id, document_kind, document_key),
    CHECK (jsonb_typeof(payload) = 'object'),
    CHECK (checksum ~ '^[0-9a-f]{64}$')
);

CREATE TABLE staging.llm_context (
    job_id              bigint NOT NULL REFERENCES meta.analysis_job(id) ON DELETE CASCADE,
    target_key          text NOT NULL,
    context_kind        text NOT NULL,
    payload             jsonb NOT NULL,
    dependency_hash     char(64) NOT NULL,
    PRIMARY KEY (job_id, target_key, context_kind),
    CHECK (jsonb_typeof(payload) = 'object'),
    CHECK (dependency_hash ~ '^[0-9a-f]{64}$')
);

-- ---------------------------------------------------------------------------
-- read_ui/read_llm：只读路径
-- ---------------------------------------------------------------------------

CREATE TABLE read_ui.document (
    publication_id      bigint NOT NULL REFERENCES meta.publication(id) ON DELETE CASCADE,
    project_id          bigint NOT NULL REFERENCES meta.project(id) ON DELETE CASCADE,
    document_kind       text NOT NULL,
    document_key        text NOT NULL,
    payload             jsonb NOT NULL,
    checksum            char(64) NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (publication_id, document_kind, document_key),
    CHECK (jsonb_typeof(payload) = 'object'),
    CHECK (checksum ~ '^[0-9a-f]{64}$')
);

CREATE INDEX read_ui_lookup_idx
    ON read_ui.document (project_id, document_kind, document_key, publication_id);

CREATE TABLE read_llm.context (
    input_id            bigint NOT NULL REFERENCES meta.analysis_input(id) ON DELETE CASCADE,
    target_key          text NOT NULL,
    context_kind        text NOT NULL,
    payload             jsonb NOT NULL,
    dependency_hash     char(64) NOT NULL,
    created_at          timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (input_id, target_key, context_kind),
    CHECK (jsonb_typeof(payload) = 'object'),
    CHECK (dependency_hash ~ '^[0-9a-f]{64}$')
);

COMMIT;

-- 必须由应用层和发布前检查保证、但不适合用简单外键表达的规则：
-- 1. input_fact.fact_version 的证据属于同一个 analysis_input。
-- 2. fact_relation 两端在该 input 中有效，或明确记录为 unresolved_target。
-- 3. understanding 的证据和依赖属于同一个 input。
-- 4. project_state.current_publication_id 属于同一个 project。
-- 5. publication 的 input、job 和 staging 文档属于同一个 project。
-- 6. investigation 的 publication、input 和 job 由复合外键约束为同一个 project，且
--    publication.input_id、job.input_id 都等于 investigation.input_id。
-- 7. investigation claim 的 Evidence、Fact 和 Relation key 属于固定 input；supported
--    结论不得只依赖 possible/unknown 关系。
-- 这些规则必须有数据库集成测试；不能只依赖模型输出。
