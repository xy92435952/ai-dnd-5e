# 数据库迁移与旧存档接入

所有命令在 `backend/` 下使用 Python 3.12 虚拟环境执行，连接配置读取 `.env` 的 `DATABASE_URL`。升级旧库前停止后端并备份数据库；SQLite 使用一致性备份，PostgreSQL 使用 `pg_dump`。先在存档副本上验证。

## 全新数据库

```bash
python -m alembic upgrade head
python -m alembic check
```

`20260417_0001_baseline_v08` 现在为**空库**创建冻结的单人版六张表，后续修订依次添加多人、日志、revision 字段和 room-code 索引。它不导入当前 ORM 模型，因此将来的模型变更不会改变历史建表语义。已有版本标记的数据库跳过这一步；非空且未标记的库会被拒绝。

历史修订名包含超过 32 字符的 ID。PostgreSQL 的 Alembic 版本列使用 `VARCHAR(128)`，已有较短版本列会在迁移时扩宽，保留原版本标记。

## 已由 Alembic 管理的库

```bash
python -m alembic current
python -m alembic upgrade head
python -m alembic check
```

如果运行时 `init_db()` 曾提前补了某个修订的字段，出现 duplicate column 表示实际 schema 与版本标记漂移。先在备份副本上比对实际字段和对应修订，再制定恢复方案；不要盲目 stamp head 或删除字段。

## 由 init_db / 旧脚本建表、没有版本标记的库

不要将所有旧库一律 stamp 到 v0.8：当前模型已经包含后续字段，错误标记会导致重复加列。

对于当前模型建出的库：

```bash
python adopt_database.py --schema current          # 只校验，不写版本
python adopt_database.py --schema current --apply  # 校验通过后才标记到当前 head
python -m alembic upgrade head
python -m alembic check
```

对于已经跑齐早期脚本、但尚未引入多人字段的 v0.8 库：

```bash
python adopt_database.py --schema baseline
python adopt_database.py --schema baseline --apply
python -m alembic upgrade head
python -m alembic check
```

接入工具比较表、列、类型、可空性、主键、索引及唯一/外键约束；不比较 ORM 客户端默认值与数据库默认值，也不转换数据。已版本化、缺列、额外表或其他 schema 差异会阻止 stamp。更早或部分迁移的库需要先在副本上修复到明确版本，不做猜测性升级。

## 本地开发与生产

`main.py` 的 `init_db()` 仍为本地开发保留自动建表和小范围兼容补列。新环境优先在首次启动前运行 Alembic；已有自动建表库按上面的显式接入流程处理。生产升级应先停服务、备份、迁移、检查，再启动，避免运行时补列和 Alembic 同时修改 schema。

## 迁移回归

```bash
python -m pytest tests/integration/test_alembic_migrations.py -q
```

默认执行 SQLite；设置 `TEST_MIGRATION_POSTGRES_URL=postgresql+psycopg://...` 后同时执行 PostgreSQL。测试账号需有创建 schema 权限，每个用例创建随机独立 schema 并在结束后删除；禁止填生产连接串。CI 自带 PostgreSQL 16 服务，并执行空库建表、重复升级、旧存档保留、降级再升级、显式接入及拒绝 schema 漂移测试。

新增 schema 改动必须同时提交模型和新的 Alembic revision，运行上述回归并确认 `alembic check` 无差异。不要用修改当前模型或临时 `create_all` 代替迁移。
