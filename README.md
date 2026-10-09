# AI 跑团平台 — DnD 5e

基于 DnD 5e 规则的 AI 跑团平台。玩家上传模组、创建角色，AI 担任地下城主和队友；支持单人冒险、多人房间、网格战斗、自然语言战斗行动和本地规则结算。

> 当前文档快照：2026-10-08（接手基线：`563c1a7`，加本地 P1 修复）
> 当前阶段：状态可靠性 Batch 1–3 已在本地落地。幂等租约、锁/慢连接回收、`/game/action` 原子完成，以及状态 revision、WebSocket 事件顺序与 HTTP 刷新恢复均已有回归覆盖；公开发布仍取决于待发布提交对应的 Stage 8 完整证据链。

## 当前能力

- **规则在后端本地结算**：骰子、技能检定、攻击、伤害、移动、法术、回合资源由 Python 规则层执行，AI 不直接决定数学结果。
- **AI DM 编排**：LangGraph 驱动模组解析、队友生成、DM 代理；DM Agent 已按输入、规则、叙事、记忆拆层。
- **输入安全层**：区分 `human_input`、`ai_generated_choice`、`system_action`、`ai_takeover`，拦截明显越界、注入、作弊和与游戏无关内容；AI 生成选项由后端校验来源后放行。
- **Living Campaign State**：DM 每轮可输出 `campaign_delta`，后端会归一化并合并任务、NPC 关系、关键决定、世界 flag、线索和场景氛围，Adventure HUD 会显示最近记忆摘要。
- **自然语言战斗**：玩家可以输入“我靠近最近的骷髅并用长剑攻击”。解析器会先用本地规则处理常见意图，再回退 LLM；近战目标不可达时只移动，不伪造攻击。
- **多人联机**：房间、成员、发言权、分队行动、分队确认状态、桌面焦点、可见时间线、WebSocket 广播、战斗回合归属校验；复杂分队/切镜头场景由 Multiplayer DM v2 做桌面裁决，简单同组行动仍走确定性聚合。
- **实时状态顺序与恢复**：`Session` 持有单调递增的 `session_revision` / `combat_revision`；状态型 WS 事件携带 `event_id` 和对应已提交 revision。Room、Adventure、Combat 会拒绝旧事件与旧 HTTP 响应，并在发现 revision 缺口时通过权威 HTTP snapshot 恢复。上线心跳只更新成员 presence 与 revision，不再为清理历史离线标记而整列回写 `game_state`。
- **前端拆分**：Adventure / Combat 已拆成页面、hooks、adventure components、combat components、utils 和测试。
- **发布证据链**：Stage 7 覆盖部署、健康检查、ReactionPrompt 恢复和多人负载证据；Stage 7.5 提供可重置的公开探索到战斗烟测；Stage 8 用矩阵和 evidence manifest 汇总账号、探索、战斗、经济、多人及生产一致性。

## 当前发布状态

- 2026-10-08：五个战斗写接口统一要求登录并校验会话访问；后端 Python 3.12 和传递依赖已锁定；空库 Alembic 建表、旧库校验接入和 SQLite/PostgreSQL 迁移已有回归覆盖。完整后端、前端测试及本地启动验证通过，具体记录见 `AGENTS.md`；当前修改尚未构成公开部署验证。

- 此前状态可靠性验证建立在 `c8b2c86 fix: close abandoned room lifecycle races` 上；自动废弃等候房清理会在房间 presence 锁内完成最终在线/成员复查，HTTP join/rejoin 与最终 start 提交共享同一把锁，并以一个 `session_revision` 提交解散、标记终止事件、逐房间隔离失败。
- State Reliability Batch 3 已通过本地全量 pytest、Vitest、严格 lint、Vite build、OpenAPI/type 同步、Alembic 单一 head 和 Stage 8 本地矩阵/WS proxy 检查。
- Stage 8 已具备本地矩阵完整性门禁、完整证据 manifest 校验和公开 API/WebSocket 烟测脚本。
- 公开烟测已支持注册临时访客、双客户端进房、发言权交接，以及通过确定性种子尝试多人战斗同步。
- **Stage 8 不能仅凭本地测试宣布完成**：发布晋级仍要求当前提交对应的 GitHub Actions、公开健康检查、Stage 7.5 mutating artifact、Stage 8 public artifact 和 PostgreSQL seed/reset 证据；有 blocker 的 manifest 只用于审计交接。

详细规则见 [Stage 8 Comprehensive Test Matrix](docs/stage8-comprehensive-test-matrix.md)。
状态治理计划见 [State Reliability Roadmap](docs/state-reliability-roadmap.md)。

## 快速启动

后端统一使用 **CPython 3.12**（本机、CI、Docker），依赖安装读取完整锁定的 `backend/requirements.txt`。Windows 可运行根目录 `start.bat`：它使用 Python 3.12/uv 建环境、安装锁定依赖、迁移数据库后启动服务，不会强制结束占用端口的其他进程。只准备环境可运行 `powershell -File scripts/start-local.ps1 -SetupOnly`。

已有其他设备的数据库需要先备份，再按 [迁移接入说明](backend/alembic/README.md) 校验版本。新机器拉取 Git 不会包含 `.env`、存档、上传模组或向量库。

### 后端

```bash
cd backend
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
pip check

cp .env.example .env
# 编辑 .env，填入 LLM 配置及独立 JWT_SECRET
# 生成密钥：python -c "import secrets; print(secrets.token_urlsafe(48))"
python -m alembic upgrade head
```

`.env` 最小示例：

```env
LLM_API_KEY=sk-xxxxxxxxxxxxxxxx
LLM_BASE_URL=https://api.deepseek.com
LLM_MODEL=deepseek-v4-flash

DATABASE_URL=sqlite+aiosqlite:///./ai_trpg.db
CHROMADB_PATH=./chromadb_data
LANGGRAPH_DB_PATH=./langgraph_memory.db
JWT_SECRET=dev-secret-change-me-at-least-32-bytes
ENV=development
CORS_ALLOW_ORIGINS=http://localhost:3000,http://127.0.0.1:3000
```

启动本地后端：

```bash
cd backend
source .venv/bin/activate
python -m uvicorn main:app --host 127.0.0.1 --port 8002
```

本地开发使用 8002 是因为 [frontend/vite.config.js](frontend/vite.config.js) 的 `/api` 代理指向 `http://localhost:8002`。

### 前端

```bash
cd frontend
npm ci
npm run dev
```

访问：

- 前端开发页：`http://127.0.0.1:3000`
- 后端健康检查：`http://127.0.0.1:8002/health`
- API 文档：`http://127.0.0.1:8002/docs`

## 部署简版

如果服务器沿用当前 nginx 读取静态 `dist/` 的方式：

```bash
cd /opt/ai-trpg/app
git pull

cd backend
pip install -r requirements.txt
pip check
python -m alembic upgrade head

cd ../frontend
npm ci
npm run build
```

纯前端改动构建完成后 nginx 通常不需要重启。后端代码同步部署后，需要按服务器当前方式重启后端服务。

更完整的生产部署清单见 [doc/DEPLOY.md](doc/DEPLOY.md)。

### 更新后端依赖

`requirements.in` 维护直接依赖意图，`requirements.txt` 锁定直接与传递依赖，并保留 Windows/Linux 平台条件（包括 Linux 的 uvloop）。不要直接运行无约束升级覆盖锁文件。

```bash
cd backend
uv pip compile requirements.in --python-version 3.12 --universal --output-file requirements.txt --no-annotate --upgrade
```

更新后从空虚拟环境安装，运行 `pip check`、完整 pytest 和 SQLite/PostgreSQL 迁移回归，再同时提交两个 requirements 文件。`sqlalchemy[asyncio]` 必须保留，确保异步驱动所需的 greenlet 被安装。

## 项目结构

```text
ai-dnd-5e/
├── backend/
│   ├── main.py                         FastAPI 入口
│   ├── api/
│   │   ├── game.py                     /game 会话、探索、自然语言战斗入口
│   │   ├── combat/                     战斗端点包，按攻击/法术/AI回合/状态拆分
│   │   ├── rooms.py                    多人房间
│   │   ├── modules.py                  模组上传与解析
│   │   ├── characters.py               角色创建、队友生成、准备法术
│   │   └── auth.py / ws.py / deps.py
│   ├── services/
│   │   ├── campaign_delta.py           Living Campaign State 归一化与合并
│   │   ├── graphs/dm_agent.py          DM Agent 公开入口和 LangGraph 连线
│   │   ├── graphs/dm_agent_nodes.py    input/rules/memory/combat/explore/parse 节点
│   │   ├── graphs/dm_agent_state.py    LangGraph state 类型和消息窗口
│   │   ├── graphs/dm_agent_prompts.py  探索/战斗/战役状态提示词
│   │   ├── graphs/dm_agent_utils.py    兼容出口：输入/规则/记忆/输出 helper
│   │   ├── graphs/dm_agent_input_meta.py        输入元数据
│   │   ├── graphs/dm_agent_rules_context.py     规则层上下文
│   │   ├── graphs/dm_agent_memory_context.py    记忆层上下文
│   │   ├── graphs/dm_agent_output_normalizer.py DM 输出归一化与 schema repair
│   │   ├── graphs/dm_agent_runtime.py  骰池、初始状态、最终响应包装
│   │   ├── graphs/dm_agent_messages.py LLM 用户消息组装
│   │   ├── graphs/dm_agent_memory.py   LangGraph checkpoint 初始化
│   │   ├── graphs/dm_campaign_state.py 战役状态摘要生成
│   │   ├── graphs/multiplayer_dm_agent.py     多人桌面裁决入口
│   │   ├── graphs/multiplayer_dm_context.py   多人房间上下文快照
│   │   ├── graphs/multiplayer_dm_prompts.py   v2 桌面裁决提示词
│   │   ├── graphs/multiplayer_dm_state.py     v1/v2 裁决结果类型
│   │   ├── input_guard.py              输入来源和拦截入口
│   │   ├── input_guard_policy.py       本地高置信度拦截/放行规则
│   │   ├── input_guard_types.py        输入守卫类型定义
│   │   ├── action_parser.py            自然语言战斗行动解析
│   │   ├── combat_service.py           攻击、伤害、条件等规则计算
│   │   ├── dnd_rules.py                5e 规则纯函数
│   │   ├── context_builder.py          DM 输入上下文
│   │   ├── state_applicator.py         DM 输出写回数据库
│   │   ├── state_revision_service.py   session/combat revision 原子递增与提交边界
│   │   └── local_rag_service.py        ChromaDB 检索
│   ├── models/                         SQLAlchemy ORM
│   ├── schemas/                        HTTP / WS / 游戏响应 schema
│   └── tests/                          pytest: unit / integration / smoke
├── frontend/
│   └── src/
│       ├── pages/                      Home / Login / CharacterCreate / Adventure / Combat
│       ├── components/adventure/       Adventure 页面组件
│       ├── components/combat/          Combat 页面组件
│       ├── hooks/                      Adventure / Combat / WebSocket / User hooks
│       │   ├── useAdventureRoom.js     Adventure 多人房间查询
│       │   ├── useAdventureUiState.js  Adventure 页面 UI 状态和派生数据
│       │   ├── useCombatRuntime.js     Combat 页面流程接线
│       │   ├── useRevisionedSync.js    revision gap 协调、snapshot 接受与同步阻断
│       │   └── useCombatPageState.js   Combat 页面状态容器
│       ├── utils/                      combat、skillCheck、dialogue 等纯工具
│       │   ├── adventureSessionLoaded.js  Adventure session 恢复/开场剧场逻辑
│       │   ├── multiplayerTimeline.js     多人可见时间线分类
│       │   ├── revisionOrdering.js         stale/duplicate/gap 纯顺序引擎
│       │   └── combatPage.js              Combat 页面常量和可选副作用工具
│       ├── api/client.js               axios API 客户端
│       └── store/gameStore.js          Zustand 全局状态
├── docs/
│   └── json-field-convention.md        JSON 字段修改约定
├── doc/
│   ├── DEPLOY.md                       部署清单
│   ├── Technical_Architecture.md       当前技术架构
│   ├── DM_Agent_Architecture.html      DM Agent 四层可视化架构
│   └── Update_Roadmap.md               当前路线图和历史阶段
└── README.md
```

## 测试与发布前检查

在 Unix-compatible shell 中可从仓库根目录运行一键检查：

```bash
bash scripts/check.sh
```

该脚本会依次运行：

- 后端 pytest
- 前端 Vitest
- 前端生产构建

以下命令均可从仓库根目录独立运行：

```bash
python -m pytest backend/tests -q
```

常用定向回归：

```bash
python -m pytest \
  backend/tests/unit/test_action_parser.py \
  backend/tests/integration/test_combat_endpoints.py \
  backend/tests/smoke/test_imports.py -q
```

前端测试与构建：

```bash
npm --prefix frontend test
npm --prefix frontend run build
```

Windows 先激活 `backend\.venv\Scripts\Activate.ps1`，或直接使用 `backend\.venv\Scripts\python.exe -m pytest backend/tests -q`，避免调用系统里其他版本的 Python。

当前已知情况：

- `npm test` 应通过全部 Vitest 测试。
- `npm run build` 应成功；3D 骰子库是按需加载的大异步 chunk，已在 Vite 配置中单独说明。
- 测试文件和用例数量会持续增长；以当前 runner 汇总为准，不在入口文档中固化易过期的文件计数。
- `npm --prefix frontend run lint -- --max-warnings 0` 已作为严格本地门禁通过，当前为 `0 errors / 0 warnings`。
- 本地 pytest、Vitest 和 build 通过仍不足以发布；必须补齐当前提交对应的 Stage 7.5/Stage 8 公开证据、公开健康与烟测，以及 PostgreSQL seed/reset 证据。
- 新检出环境需要先安装 Python 与 npm 依赖，再建立本机测试基线；README 中不把历史 CI 结果当作当前提交的发布证据。

## 重要约定

- 不要提交 `backend/.env`、`frontend/dist/`、`.venv*`、`backend/.venv*`。
- 修改 SQLAlchemy JSON 字段时遵守 [docs/json-field-convention.md](docs/json-field-convention.md)。
- 改后端响应 schema 后，同步 OpenAPI 和前端类型：

```bash
python backend/scripts/export_openapi.py
npm --prefix frontend run types:api
```

## 许可

项目仅供个人学习和原型验证使用。D&D 5e SRD 内容请遵守 Wizards of the Coast `Systems Reference Document 5.1 CC-BY-4.0`。
