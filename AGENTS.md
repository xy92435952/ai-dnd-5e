# AGENTS.md — AI 跑团平台（DnD 5e）维护与架构宪法

> 本文件刻意控制在 **8 KB 以内**，确保所有 AI 协作工具完整加载不被截断。历史第 1–509 批流水记录已完整归档至 `docs/archive/agents-batches-history.md`。

## 1. 核心架构红线（强约束）

详细架构见 [`docs/architecture-unified-combat-pipeline.md`](docs/architecture-unified-combat-pipeline.md)。

1. **禁止继续横向制造“组合爆炸”胶水服务**
   - 严禁新增类似 `<trigger>_<reaction>_counterspell_service.py` 的多概念交叉文件。
   - 所有反制父级必须注册到 `backend/services/combat_pipeline/counterspell_adapters.py`（`COUNTERSPELL_PARENT_REGISTRY` / `MOVEMENT_FAMILY_BINDER_REGISTRY`）；`instant_counterspell_service.py` 与 `defense_counterspell_service.py` 禁止回退为硬编码 `if parent_kind == ...` 分发网。
   - 所有战斗反应路由、中间件链、坠落反应与 `control_damage_save` 源必须注册到 `backend/services/combat_pipeline/reaction_routes.py`（`reaction_registry.py`），禁止在 `backend/api/combat/reactions.py` 内堆砌嵌套闭包或长串 `if/elif`。
   - 所有伤后触发豁免/效果必须通过 `backend/services/combat_pipeline/post_damage_hooks.py`（`POST_DAMAGE_HOOK_REGISTRY`）挂载，而非在几十个伤害入口重复硬编码。
   - 羽落术反制适配必须复用 `backend/services/combat_pipeline/feather_fall_counter_base.py`。

2. **规则与 AI 职责分离**
   - 后端 Python 规则层是数值、HP、法术位、位置、条件和回执的唯一权威；AI 只负责叙事、意图理解与从引擎生成的合法候选中选择。
   - **分级交付原则**：
     - **Tier 1（高频核心战斗法术与反应）**：严格确定性事务与回执恢复。
     - **Tier 2（长尾探索/幻象/实用法术）**：使用受控 AI 裁决（引擎校验资源/DC/时钟 + 有界选择），不追求无上限的微交互穷举。

3. **数据与事务完整性**
   - 修改 `game_state`、`campaign_state`、`turn_states`、`derived`、`class_resources` 等 JSON 列时，严格遵守 `docs/json-field-convention.md`：拷贝、重新赋值、调用 `flag_modified`。
   - 玩法写入与幂等回执必须在同一事务提交；SQLite 保存点使用 `transactional_savepoint`。
   - 公开快照与 WS 投影不得泄露私有待选、隐藏实体坐标或他人回执；所有写操作先校验当前控制权。
   - 修改后端响应 schema 后，必须同步 OpenAPI 与前端类型：
     - `backend/.venv/Scripts/python.exe backend/scripts/export_openapi.py`
     - `npm --prefix frontend run types:api`

4. **Git 与磁盘卫生**
   - 禁止在 `D:\` 根目录批量遗留 `codex-*` 临时验收目录、重复 `node_modules`、`frontend/dist` 或源码压缩包。
   - 每次重大重构或阶段里程碑完成后及时推送备份分支到 GitHub，避免数百个本地提交长期单机孤立。
   - 不提交 `.env`、`frontend/dist/`、`.venv*` 或本地 `.db` 存档；不修改真人存档或生产 API 配置。

5. **必跑门禁（提交前）**
   - 架构与冒烟守卫：`backend/.venv/Scripts/python.exe -m pytest backend/tests/smoke/test_imports.py backend/tests/unit/test_counterspell_registry.py backend/tests/unit/test_combat_pipeline_architecture.py -q`
   - 受影响模块单元与集成回归
   - 前端：`npm --prefix frontend run lint -- --max-warnings 0`、`npm --prefix frontend run build`
