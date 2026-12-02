# A 系统 V1 备份恢复运行说明

本流程使用 PostgreSQL 官方 `pg_dump`/`pg_restore` 和系统 `tar`，不增加常驻服务。备份把数据库与 artifact 目录放入同一个不可覆盖的 bundle；bundle 含 JSON manifest、文件大小、SHA-256 和 manifest 自身哈希。

## 备份

前置条件：

- `pg_dump` 的主版本不低于 PostgreSQL 服务端主版本；
- 数据库 URL 文件只含一行 SQLAlchemy URL，例如 `postgresql+psycopg://...`；
- Web 和 Worker 已停止，或已进入确认不会产生数据库及 artifact 写入的维护窗口；
- artifact 根目录和备份目标的父目录已存在，备份目标本身不存在。

```bash
python3 scripts/backup_restore.py backup \
  --database-url-file /run/secrets/database_url \
  --artifact-root /var/lib/a-system/artifacts \
  --output /backups/a-system-20261201T020000Z \
  --maintenance-confirmed
```

脚本先写同目录临时目录，数据库 dump、artifact tar 和 manifest 全部完成后才以独占方式创建目标目录并发布文件。目标已存在或发布期间出现时直接拒绝，不提供覆盖参数；异常清理前会核对目标目录 inode，避免删除其他进程创建的路径。数据库认证不会放入 `pg_dump`/`psql`/`pg_restore` 的命令行参数，而是通过 `PGUSER` 和 `PGPASSWORD` 传给子进程。

离线或传输后校验：

```bash
python3 scripts/backup_restore.py verify \
  --backup /backups/a-system-20261201T020000Z
```

SHA-256 用于发现损坏和误改，不是数字签名。bundle 含源码证据和数据库元数据，应由备份系统另行实施访问控制、传输加密和静态加密。

## 恢复

恢复必须使用新建的空 PostgreSQL 数据库和不存在的 artifact 目标目录。脚本会拒绝包含用户 schema 的数据库、已存在的 artifact 目录、哈希不一致的 bundle，以及包含越界路径或链接的 tar。

```bash
python3 scripts/backup_restore.py restore \
  --database-url-file /run/secrets/restore_database_url \
  --artifact-target /var/lib/a-system/restored-artifacts \
  --backup /backups/a-system-20261201T020000Z
```

恢复顺序为：严格校验 manifest 和全部内容、在临时目录解包 artifact、独占创建并发布 artifact 目录、再使用 `pg_restore --single-transaction` 恢复数据库。artifact 发布失败或目标并发出现时不会触碰数据库；数据库恢复失败时事务回滚，并只在 inode 仍属于本次恢复时删除 artifact 目录。失败后确认两个目标均为空再重试。恢复后运行迁移版本检查和只读页面抽查，再启动 Worker，最后启动 Web。

## 场景验收

本机静态与防误覆盖检查：

```bash
./scripts/verify.sh backup
```

没有测试 PostgreSQL 时，该命令完成静态检查后以状态码 3 明确跳过完整恢复。CI 使用 PostgreSQL 17 客户端和服务端执行真实场景：通过 Alembic 建立实际 A 系统 schema，写入两个连续发布、current 指针、两版页面、Evidence 和 Artifact 引用；随后备份、校验 hash、恢复到空目标、比较上述数据库状态与文件，并确认重复备份/恢复被拒绝。

```bash
docker compose -f deploy/compose.backup-test.yaml up \
  --build --abort-on-container-exit --exit-code-from backup-acceptance
docker compose -f deploy/compose.backup-test.yaml down --volumes
```
