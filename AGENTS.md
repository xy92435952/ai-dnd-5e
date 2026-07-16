# AGENTS.md — AI 跑团平台项目档案

> 最后更新：2026-07-16（已验证实现基线：`c8b2c86`）
> 当前代码状态：状态可靠性 Batch 3 与废弃等候房 revision 清理本地门禁通过，前端 lint 已清零；公开发布证据仍待当前发布提交重新生成
> 本次更新：同步废弃等候房、HTTP join/rejoin 与最终 start 的共享 presence 锁、revision 提交、弱引用锁回收及当前完整本地测试基线
> 项目路径：以当前 Git checkout 根目录为准，不依赖固定绝对路径

---

## 1. 产品定位

这是一个基于 DnD 5e 规则、运行在浏览器中的 AI 跑团平台。

当前代码已经不再只是“本地单人 MVP”，而是同时覆盖：

- 模组上传与解析
- 玩家角色创建与养成
- AI 地下城主叙事
- AI 队友人格化陪跑
- 网格战斗与规则结算
- 登录鉴权
- 多人房间与 WebSocket 同步

一句话概括：

> 本地规则引擎负责数学与状态，LangGraph 负责叙事与生成，前端负责单人/多人体验承接。

---

## 2. 技术栈

### 后端

- FastAPI
- SQLAlchemy 2.0 + async session
- SQLite（本地开发默认）
- Pydantic v2 / pydantic-settings
- LangGraph StateGraph
- langchain-openai
- ChromaDB
- JWT + bcrypt
- Alembic

### 前端

- React 19
- Vite
- React Router DOM 7
- Zustand
- Axios
- 原生 CSS
- Vitest / Testing Library

### AI 层

- `module_parser` graph：模组解析 + RAG chunk 生成
- `party_generator` graph：AI 队友生成
- `dm_agent` graph：输入安全、预掷骰、规则上下文、记忆上下文、探索/战斗叙事和输出归一化
- `multiplayer_dm_agent` graph：复杂分队、切镜头、等待和可见性等多人桌面裁决

#### 当前 DM Agent 特点

`backend/services/graphs/dm_agent.py` 当前公开链路为：

- `input_layer` → `pre_roll_dice` → `rules_layer` → `memory_layer`
- 按模式进入 `explore_dm` 或 `combat_dm`
- `parse_validate` 负责输出归一化与降级修复
- 有 AI 队友时再进入 `generate_companion_reactions`

AI 负责叙事和意图组织；规则数学、状态写入、权限与可见性仍由本地后端负责。

---

## 3. 当前目录结构

```text
ai-dnd-5e/
├── AGENTS.md
├── README.md
├── PRD.md
├── start.bat
├── backend/
│   ├── main.py
│   ├── config.py
│   ├── database.py
│   ├── requirements.txt
│   ├── openapi.json
│   ├── api/
│   │   ├── auth.py
│   │   ├── modules.py
│   │   ├── characters.py
│   │   ├── game.py
│   │   ├── rooms.py
│   │   ├── ws.py
│   │   └── combat/
│   │       ├── __init__.py
│   │       ├── info.py
│   │       ├── attacks.py
│   │       ├── turns.py
│   │       ├── movement.py
│   │       ├── reactions.py
│   │       ├── spellcasting.py
│   │       ├── conditions.py
│   │       ├── deathsaves.py
│   │       └── ai_turn.py
│   ├── models/
│   ├── schemas/
│   ├── services/
│   │   ├── dnd_rules.py
│   │   ├── combat_service.py
│   │   ├── spell_service.py
│   │   ├── context_builder.py
│   │   ├── state_applicator.py
│   │   ├── character_roster.py
│   │   ├── rag_service.py
│   │   ├── local_rag_service.py
│   │   ├── local_rag_uploader.py
│   │   ├── llm.py
│   │   ├── langgraph_client.py
│   │   └── graphs/
│   │       ├── module_parser.py
│   │       ├── party_generator.py
│   │       └── dm_agent.py
│   └── tests/
├── frontend/
│   ├── package.json
│   ├── vite.config.js
│   ├── src/
│   │   ├── App.jsx
│   │   ├── api/client.js
│   │   ├── hooks/
│   │   ├── pages/
│   │   ├── components/
│   │   ├── store/gameStore.js
│   │   ├── utils/
│   │   └── data/
│   └── public/
└── docs/
```

---

## 4. 后端主链路

### 4.1 模组上传

`/modules/upload`

流程：

1. 解析原始文件
2. 调用 `module_parser` graph
3. 产出结构化模组数据
4. 写入本地 RAG（ChromaDB）

### 4.2 角色创建

`/characters/*`

包含：

- 玩家角色创建
- 角色选项查询
- AI 队友生成
- 法术准备与角色养成辅助操作

### 4.3 主叙事动作

`/game/action`

主流程：

1. `ContextBuilder` 组装输入
2. `LangGraphClient.call_dm_agent()`
3. `StateApplicator` 解析并落库
4. 如有需要触发战斗初始化
5. 多人模式下通过 WS 广播

### 4.4 战斗动作

战斗接口按功能拆到了 `backend/api/combat/` 子包内，外部路径不变，仍然挂在：

- `/game/combat/{session_id}`
- `/game/combat/{session_id}/action`
- `/game/combat/{session_id}/attack-roll`
- `/game/combat/{session_id}/damage-roll`
- `/game/combat/{session_id}/move`
- `/game/combat/{session_id}/spell`
- `/game/combat/{session_id}/end-turn`
- `/game/combat/{session_id}/ai-turn`
- `/game/combat/{session_id}/reaction`
- `/game/combat/{session_id}/death-save`

---

## 5. 当前数据模型要点

### Session

`backend/models/session.py`

除单人会话字段外，已包含多人字段：

- `is_multiplayer`
- `room_code`
- `host_user_id`
- `max_players`
- `session_revision`
- `combat_revision`

两个 revision 都由 `Session` 持有并单调递增：`session_revision` 覆盖房间、成员、发言权和探索/叙事协作状态，`combat_revision` 覆盖战斗初始化、动作、移动、反应、回合和结束。业务状态与选中的 revision 在同一事务中提交。

### Character

角色模型除了基础职业/属性外，还承担：

- 玩家角色
- AI 队友
- 多职业信息
- 法术位 / 已知法术 / 准备法术
- 条件与持续时间
- 死亡豁免
- 个性字段：
  - `personality`
  - `speech_style`
  - `combat_preference`
  - `catchphrase`
  - `backstory`

这些人格字段现在会被 DM/队友反应链路消费。

### CombatState

当前战斗状态除位置、先攻、日志外，还包含：

- `turn_states`

用于追踪：

- `action_used`
- `bonus_action_used`
- `reaction_used`
- `movement_used`
- `movement_max`
- `disengaged`
- `being_helped`

---

## 6. 前端架构要点

### 当前页面

- `Login.jsx`
- `Home.jsx`
- `CharacterCreate.jsx`
- `Adventure.jsx`
- `Combat.jsx`
- `CharacterSheet.jsx`
- `RoomLobby.jsx`
- `Room.jsx`

### 当前特点

- `Adventure.jsx` 和 `Combat.jsx` 仍然是高复杂度页面
- 但已经拆出不少 hooks / components / utils
- WS 连接逻辑集中在 `src/hooks/useWebSocket.js`
- API 调用集中在 `src/api/client.js`
- revision 顺序、去重和 gap buffer 的纯逻辑集中在 `src/utils/revisionOrdering.js`
- Room / Adventure / Combat 的 snapshot 接受、缺口恢复和同步阻断由 `src/hooks/useRevisionedSync.js` 协调

### 设计方向

当前前端不是单纯原型，而是偏“沉浸式桌游风格 + CRPG 感”的混合体验，已经有：

- 3D 骰子动画
- 战斗网格地图
- 角色头像/精灵资源
- 冒险与战斗的分屏 UI
- 多人回合提示与房间同步

---

## 7. 多人联机现状

当前代码已支持：

- 注册 / 登录
- 创建房间
- 通过房间码加入
- 分配角色
- WebSocket 在线状态同步
- 发言权轮转
- DM 思考中广播
- 联机战斗状态刷新
- 带 `event_id` 和已提交 revision 的状态型事件
- 旧事件/旧 HTTP 响应拒绝与 revision gap 的 HTTP snapshot 恢复

相关文件：

- `backend/api/rooms.py`
- `backend/api/ws.py`
- `backend/models/session_member.py`
- `backend/services/ws_manager.py`
- `frontend/src/hooks/useWebSocket.js`
- `frontend/src/pages/RoomLobby.jsx`
- `frontend/src/pages/Room.jsx`

---

## 8. 规则引擎现状

核心规则仍在本地后端处理，而不是交给 LLM：

- 掷骰
- 命中判定
- 伤害 / 治疗
- 豁免
- 先攻
- 条件效果
- 集中检定
- 死亡豁免
- 部分职业特性
- 借机攻击
- 双持攻击

主要文件：

- `backend/services/dnd_rules.py`
- `backend/services/combat_service.py`
- `backend/services/spell_service.py`

原则保持不变：

> AI 负责叙事与意图组织，本地代码负责规则与数值可信度。

---

## 9. 当前已知现实情况

这份文档刻意以**代码实际状态**为准，而不是历史设计稿。

需要特别记住的几点：

1. 仓库已经不是单人 MVP
2. combat 路由已经拆包，不再是单文件巨型实现
3. 前端实际依赖不是 React 18 / Router v6 / fetch，而是：
   - React 19
   - Router 7
   - Axios
4. `dm_agent` 已经开始做内部职责解耦，避免队友反应抢占主叙事
5. P2 探索体验已经开始落地：
   - `location_graph` 会随会话初始化和场景推进维护当前地点、已访问地点与出口上下文
   - encounter template 会从模组场景与怪物中生成，可在当前地点预览和选择，并被战斗初始化优先消费
   - 敌人检视已支持按角色私有揭示，避免一个玩家的成功检视直接泄漏给全队客户端
6. 战利品循环已有第一批可用能力：
   - `backend/services/loot_service.py` 从 `key_rewards` / `magic_items` 生成 `game_state.loot_pool`
   - `/game/sessions/{session_id}/loot` 和 `/game/sessions/{session_id}/loot/claim` 支持查看、领取、金币队伍均分、非金币共享入队伍池、非金币队伍掷骰分配
   - `frontend/src/components/adventure/LootModal.jsx` 已提供 Claim / Split / Share / Roll 入口
   - 商店价格和可售库存会根据角色所在 session 的地点上下文浮动；`/characters/shop/inventory?character_id=...` 会返回当前 pricing，实际 buy/sell 也使用同一套后端定价与库存校验
   - DM 输入会包含 `reward_context`，提示 DM 把金币即时变化写入 `state_delta.gold_changes`，把非金币或有争议奖励交给 Loot UI / `/loot/claim` 流程
7. State Reliability Batch 3 已在本地落地：
   - `Session` 持有独立、单调的 `session_revision` / `combat_revision`，新战斗不会重置 combat counter
   - 状态型 WS 事件携带稳定 `event_id` 和对应已提交 revision；广播发生在事务提交之后
   - 前端拒绝 stale/duplicate 事件与 stale HTTP 响应，检测到 revision gap 时 single-flight 刷新权威 snapshot，并在恢复失败时阻断相关多人 mutation
   - WS 发送失败不会回滚已经成功的 HTTP 动作；后续 revision gap 驱动客户端恢复
   - 上线 heartbeat 只更新 `SessionMember.last_seen_at` 与 presence revision，不再清理并整列回写 `Session.game_state`；旧离线时间标记不会让在线成员被清理，下一次离线会覆盖该标记
   - 自动废弃等候房清理在每个房间的 presence 锁内完成最终在线/成员复查，以一次 `session_revision` 提交解散并标记 `room_dissolved`，提交前、提交后投递失败都按房间隔离
   - HTTP join/rejoin 与最终 start 提交使用同一房间锁并在取锁后重新读取权威状态；开场生成发生在锁外，历史房间的无持有者锁通过弱引用注册表回收

### 9.1 Batch 3 与维护基线本地证据（2026-07-16，`c8b2c86`）

- Batch 3 focused backend：`374 passed`
- Batch 3 focused frontend：`10 files / 235 tests passed`
- abandoned cleanup / revision 单测：`28 passed`
- multiplayer WS / flow 集成：`119 passed`
- full backend：`1713 passed`
- full frontend：`184 files / 1249 tests passed`
- strict frontend lint：`npm run lint -- --max-warnings 0` 成功，`0 errors / 0 warnings`
- Vite build：成功，`292 modules transformed`；既有 `vendor-dice` 体积 warning 仍存在（`4,337.17 kB` 超过 `3,000 kB` warning threshold）
- OpenAPI/TypeScript 再生成：成功，生成契约 diff 为零
- Alembic heads：仅 `20260713_0005_state_revisions` 一个 head；这不等价于真实数据迁移或 PostgreSQL seed/reset 验证
- Stage 8 local：`matrix_ok=true`、`deployment_ws_proxy_ok=true`
- 本次 Stage 8 未要求 Stage 7.5 artifact、未加载 suite evidence manifest，因此不能据此宣称公开环境或发布门禁完成

---

## 10. 启动方式

### 后端

```bash
cd backend
pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8002
```

### 前端

```bash
cd frontend
npm install
npm run dev
```

默认访问：

- 前端：`http://localhost:3000` 或 Vite 当前端口
- 后端健康检查：`http://127.0.0.1:8002/health`
- 后端文档：`http://127.0.0.1:8002/docs`

端口以实际 `.env`、Vite proxy、nginx 和 systemd 配置为准；当前本地 Vite 默认代理到 `8002`。

---

## 11. 维护建议

如果后续继续演进，优先保持这几个约束：

1. **前后端接口稳定**
   - 内部 graph 怎么拆都行，外部字段尽量别抖

2. **规则结算留在本地**
   - 不把核心数学交给模型

3. **AI prompt 职责分层**
   - DM 主叙事
   - 队友人格化反应
   - 不让附属输出挤压主体验

4. **多人逻辑单独审视**
   - 单人可行不代表多人也可行
   - 发言权、当前行动者、WS 重连都要单独验证

5. **文档以代码为准**
   - 每次结构变化后同步这里，避免档案继续漂移

6. **JSON 字段修改必须显式持久化**
   - 修改 `game_state`、`campaign_state`、`turn_states`、`derived` 等 JSON 列时，遵守 `docs/json-field-convention.md`
   - 浅拷贝、重新赋值，并在嵌套修改后调用 `flag_modified`

7. **发布结论必须绑定证据**
   - 本地门禁：后端 pytest、前端 Vitest、Vite build、OpenAPI/type 同步
   - 发布门禁：Stage 8 evidence manifest、公开健康检查、公开烟测和 PostgreSQL seed/reset
   - `--allow-blockers` 只表示审计可交接，不表示可以晋级发布

---

## 12. TODO / 已知问题

当前没有从仓库文档中确认的开放 P0/P1；发布前仍须用当前提交对应的 Stage 8 evidence manifest 重新证明。

当前维护重点：

1. 生成并验证无 blocker 的 Stage 8 完整证据 manifest。
2. 在公开部署上复验确定性多人战斗同步。
3. 验证 PostgreSQL seed/reset 与部署脚本、nginx WebSocket proxy 一致。

已清理的旧问题：

1. **探索模式下，带技能检定的选项点击无反应**
   - 状态：已修复。
   - 当前代码已经将 `KIND_TO_SKILL_ZH`、`computeChoicePreview` 等技能检定元数据逻辑收敛到 `frontend/src/utils/skillCheck.js`，并由 Adventure 点击路径复用。
   - 回归覆盖：`frontend/src/pages/__tests__/Adventure.smoke.test.jsx` 已覆盖点击 `skill_check=true` 选项、进入掷骰流程、成功/失败结算、调用 `/game/skill-check`，以及将结果作为 `system_action` 回传 `/game/action`。
   - 后续 TODO 以 `docs/rules-coverage-and-experience-todo.md` 为准。
