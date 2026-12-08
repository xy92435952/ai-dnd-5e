# AI 跑团平台（DnD 5e）下一代体验演进开发总纲（Next-Gen Experience Master Spec）

> **状态**：Active（2026-12-08 正式启用，取代单纯按数量堆砌 101 子职/135 法术的线性排期，转入「核心戏剧张力 × 极速流式主持 × 微缩沙盘视觉 × 即兴战术 × 模组生态」五维跃迁）
> **代码基线**：主仓库 `D:\workspace\Codex\2026-10-08\git-github-com-xy92435952-ai-dnd\ai-dnd-5e`，分支 `main`（UI 2.0 正式版 `8daf37a8` 及后续主线提交）
> **研发协作拓扑**：**Antigravity（总架构师 & 代码审核/验收官）** ↔ **Codex `dnd` 工作流（Thread ID `01a1aed1-8d9f-74b2-ba70-972306c56522`，主力实现工程师）**

---

## 一、战略定位与不可妥协的架构红线

### 1.1 核心产品护城河
本项目的不可替代性不在于“复刻《博德之门 3》的固定脚本”，也不在于“无规则约束的自由聊天”，而在于：
1. **服务端权威规则兜底的即兴戏剧**：所有数值、被动/主动检定、豁免、资源扣减与可见性裁剪 100% 由 Python 规则层执行，LLM 负责提案与文学演出，绝不伪造数学结果。
2. **只有 AI DM 才能实现的非对称桌面体验**：角色卡上的被动技能、职业背景与秘密线索转化为《极乐迪斯科》式的内在人格低语；多人联机下严格按角色当前控制者私密投递（“DM 递小纸条”），由真人玩家自主决定是否向队友公开。
3. **2 秒内有反馈的流式剧场节奏**：消灭探索回合 30+ 秒“黑盒干等”，用快慢双轨导演与逐句流式演出把首响体感压到 2 秒内。
4. **暗黑实体桌游微缩沙盘美学**：复用已有 276 张高清立绘资产，用 Web 原生 Three.js / React Three Fiber 打造带真实高低差（`z_ft`）、动态火把体积光与 2.5D 亚克力立牌棋子的战术沙盘，避开重型 3D 建模泥潭。

### 1.2 全局架构红线（所有批次必须遵守）
1. **数学与权限权威（Server Authority）**：任何被动检定阈值比较、伤害/豁免计算、交互物件 DC/伤害模板、资源消耗均在后端结算；模型输出的越界字段由 normalizer/validator 剥离或拒绝。
2. **私密性零泄漏（Zero Privacy Leak）**：
   - 凡 `visibility.scope == "private"` 的日志、低语或提示，在 `api/deps.py:can_user_see_log`、`SessionDetail`、`PlayerActionResponse`（含幂等缓存与 `project_saved_exploration_response` 重放）以及 `ws_manager` 广播中**必须按当前 `viewer_user_id` 严格过滤**。
   - **安全铁律**：当 `visibility.scope == "private"` 且 `visible_to_user_ids` 为空或不包含当前 `user_id` 时，`can_user_see_log` 必须返回 `False`（禁止因空列表回退为全员可见）；多人房间中无真人控制者的 AI 角色不得产生空收件人的私密日志。
3. **单调版本与幂等恢复（Revision & Idempotency）**：
   - 所有状态变更通过 `state_revision_service` 原子递增 `session_revision` / `combat_revision`。
   - 流式中间态事件（如打字机片段、导演微反馈）不得提前污染持久态版本；断线刷新或重复 `idempotency_key` 请求必须精确返回已提交回执，不重掷骰、不重复写日志。
4. **契约与质量门禁（Contract & Quality Gates）**：
   - 后端 Schema 变更后必须同步导出 `backend/openapi.json` 并运行前端 `npm run types:api`（确保 `api.d.ts` 零漂移）。
   - 每批次必须通过：相关 + 核心回归 `pytest`、前端全量 `Vitest`、`npm --prefix frontend run lint -- --max-warnings 0`（0 error / 0 warning）、`npm --prefix frontend run build`。
5. **磁盘卫生约定（Disk Hygiene）**：
   - 统一在主仓库 `D:\workspace\Codex\2026-10-08\git-github-com-xy92435952-ai-dnd\ai-dnd-5e` 基于 `main` 切分特性分支（如 `feat/ng-m1-passive-whispers`）开发（旧 `D:\codex-e02-*` 临时目录已退役，勿再引用旧 `s460`/`510dir` 句柄）。
   - 禁止在仓库内遗留临时数据库副本、源码 ZIP 或多余 `dist` 备份。

---

## 二、Antigravity ↔ Codex (`dnd`) 双智能体协作工作流

每个里程碑批次（Batch）严格按以下四步闭环推进：

1. **派单（Architect Work Order）**：Antigravity 基于本总纲向 Codex `dnd` 任务（`codex exec resume 01a1aed1-8d9f-74b2-ba70-972306c56522`）下发当前批次的精确契约（分支名、涉及文件、Pydantic/TS 接口、边界条件、必测用例）。
2. **实现与自测（Codex Implementation）**：Codex 在特性分支完成前后端代码、OpenAPI/类型同步与单元/集成测试，自检通过后在特性分支本地提交并输出变更摘要（不自行强推 `main`）。
3. **架构与安全审计（Antigravity Code Review）**：
   - Antigravity 逐行审查 `git diff main...<feature-branch>`：核查权限越权（403）、状态冲突（409）、私密字段投影泄漏、幂等重放一致性、UI 2.0 视觉规范一致性（桌面 `1280×800` 与移动端 `390×844`）。
   - Antigravity 独立复跑 `pytest`、`Vitest`、`eslint --max-warnings 0`、`vite build`（必要时拉起实机浏览器视觉巡检）。
   - 若发现缺陷，Antigravity 将精确 Review 意见打回 Codex `dnd` 线程修正，直至 100% 达标。
4. **签收合流（Merge & Advance）**：审核通过后由 Antigravity 快进合入 `main`，更新本总纲批次状态表，进入下一批次。

---

## 三、五大史诗方向与分批次工程规格（Milestones NG-M1 ~ NG-M5）

### Epic NG-M1：《极乐迪斯科》灵魂化——被动技能人格低语 & 多人非对称私密情报

#### 设计目标
让角色卡上的 5e 技能熟练项与属性值在探索对话中真正“活过来”，并在多人跑团中创造真实的“DM 递私密小纸条 -> 玩家自主决定是否向全队揭露”的非对称社交戏剧。

#### 批次拆解

##### `NG-M1-01` + `NG-M1-02`（垂直闭环首批）：被动技能低语权威结算、多人私密投影、灵能光晕 UI 与一键向队友透露
- **后端契约**：
  1. **Schema (`backend/schemas/passive_whispers.py` & `backend/schemas/game_responses.py`)**：
     - 支持 9 类探索直觉技能：`insight`（洞悉）、`perception`（察觉）、`investigation`（调查）、`arcana`（奥秘）、`religion`（宗教）、`history`（历史）、`nature`（自然）、`survival`（求生）、`medicine`（医药）。
     - DM 输出可选结构 `skill_whispers`: `list[{ "skill": str, "dc": int (8..25), "content": str }]`（由 `dm_agent_output_normalizer.py` / `dm_agent_output_validator.py` 清洗校验，单轮最多保留 2 条高价值低语；在 `dm_agent_explore_output_prompt.py` 中引导 DM 当场景存在隐瞒动机、奥术/宗教痕迹或环境暗藏细节时产出候选低语，且**正文中绝不剧透低语内容**）。
     - 同时支持模组作者在当前场景或在场公开实体上声明确定性 `passive_whispers`（同一 `whisper_id` 在同一存档内去重触发，不重复刷屏）。
  2. **权威被动分计算 (`backend/services/passive_whisper_service.py`)**：
     - 对当前 `present_in_scene` 且未失能（非昏迷/石化/死亡）的队伍角色，服务端权威计算 `passive_score = 10 + ability_mod + (proficiency_bonus if proficient) + (proficiency_bonus if expertise) + passive_bonus`。
     - 仅 `passive_score >= dc` 的角色通过检定；未通过的低语**静默丢弃**，绝不落库、绝不暴露 DC。
     - **收件人解析**：
       - 多人模式（`session.is_multiplayer == True`）：查找通过检定角色的当前真人操作者 `character_operator(db, session, char)`。若通过者中无任何真人操作者（如纯 AI 托管角色），则不写入无人可见的私密日志；若有 1 名或多名真人操作者通过，生成 `visibility = {"scope": "private", "visible_to_user_ids": [...], "character_ids": [...]}` 的 `GameLog`（`role="whisper"`, `log_type="skill_whisper"`，`dice_result` 记录结构化元数据 `kind="passive_whisper"`, `skill`, `skill_label`, `dc`, `passive_score`, `character_id`, `character_name`, `shared_by_user_id=None`）。若收件人包含非当前行动发起者的其他在线成员，通过 `ws_manager.send_to_user` 向对应成员私密推送更新通知。
       - 单人模式（`session.is_multiplayer == False`）：主角或在场同伴通过被动检定时，归属当前 `session.user_id` 可见，标注触发直觉的具体角色名（如 `[洞悉 · 艾莉亚 被动 15]`）。
  3. **隐私防漏加固 (`backend/api/deps.py` & `actions.py`)**：
     - 加固 `can_user_see_log(log, user_id)`：当 `(log.visibility or {}).get("scope") == "private"` 时，必须严格要求 `bool(user_id and user_id in (visibility.get("visible_to_user_ids") or []))`，彻底封堵空列表全员可见漏洞。
     - `PlayerActionResponse` 新增 `skill_whispers: list[SkillWhisperView] = []`；幂等缓存命中与 `project_saved_exploration_response` 均按当前请求者 `viewer_user_id` 动态裁剪 `skill_whispers`，禁止把玩家 A 的缓存私密低语原样返给玩家 B。
  4. **多人“向全队透露直觉”端点 (`POST /game/sessions/{session_id}/whispers/{log_id}/share`)**：
     - 仅允许该私密低语 `visible_to_user_ids` 中的真人玩家调用（越权返回 `403`，非私密低语或已公开返回 `409` 或幂等成功）。
     - 在 `gameplay_session_lock` 内将该条低语升级为 `visibility.scope = "party"`（保留原 `visible_to_user_ids` 历史归属到 `shared_from_user_id`，清空访问限制列表使其对全队可见，递增 `session_revision` 并向房间广播 WS 事件）。
- **前端 UI 2.0 契约**：
  1. **灵能靛紫光晕（Psychic Aura Tone `whisper`）**：
     - 在 `adventureSpeakerFocus.js`、`AdventureSpeakerStage.jsx`、`adventure-v2.css` 与 `LogLine.jsx` 中新增 `whisper`（灵能靛紫 `#9d7bff` / `#c4b5fd`）视觉模态：`✦ 内在回响` 顶冠徽章、专属衬线斜体低语排版、`[技能名 · 角色名 被动 N]` 徽章。
     - 点击某条低语日志可在左侧立绘舞台聚焦触发该直觉的角色立绘并点亮四层灵能紫呼吸光晕。
  2. **多人一键公开交互**：
     - 在多人模式且 `entry.role === 'whisper'` 处于 `visibility.scope === 'private'` 时，日志右下角提供精致幽紫描边按钮 `向队友透露这条直觉`，点击调用分享接口并乐观/版本同步更新为 `已向全队透露`；同时在 `multiplayerTimeline.js` 中确保 `role === 'whisper'` 正确归入 `私密` / `公共` 时间线泳道。

---

### Epic NG-M2：消灭“34 秒真空期”——双速流式导演引擎 & 声纹呼吸光晕演出

#### 批次拆解
- **`NG-M2-01` 快慢双轨导演与逐句流式剧场（Fast-Path Micro-Beat & Streaming Beats）**：
  - `/game/action`（及配套流式/WS 通道 `dm_stream_beat`）在通过 `input_layer` 与 `rules_layer` 后 **1.5–2 秒内** 先推送首帧桌面微反馈（`stage_cue`: 发言者焦点预热、检定即时提前拦截或首句环境起手描写）。
  - `explore_dm` 改为流式结构化分段解析：主叙事按自然句/段实时流入前端 `dialogueQueue`，玩家阅读第 1–2 句的同时后台完成 `state_delta` 校验与 `StateApplicator` 原子提交；**唯有最终校验通过的事务才递增 `session_revision`**，若中途模型异常可无损回滚并触发既有友好重试卡片。
- **`NG-M2-02` 可插拔低延迟角色配音与四层光晕声纹共振（Voice Acting & Aura Resonance）**：
  - 后端抽象可选 `TTSProvider`（默认关闭/按配置启用，零外部强依赖阻塞测试），按发言人角色（`DM` 沉稳叙事 / NPC 声线标签）缓存与流式下发音频片段。
  - 前端接入既有音量/静音设置体系，使用 Web Audio `AnalyserNode` 提取实时包络驱动 `AdventureSpeakerStage` 四层光晕的呼吸亮度与外扩幅度；无音频时平滑退回 CSS 呼吸动画。

---

### Epic NG-M3：战场视觉升维——Three.js 微缩桌游沙盘 & 2.5D 亚克力立牌棋子

#### 批次拆解
- **`NG-M3-01` 渲染无关战场视图层（`CombatSceneViewModel`）与双渲染器无缝切换**：
  - 从 `Combat.jsx` / `IsoBattlefield.jsx` 抽离纯数据视图模型（格点坐标、高度 `z_ft`、地形标签、可达路径、危险格、受击/施法脉冲、单位立绘与朝向、生命/专注环）。
  - 保留现有 DOM `2D 战术平面` 作为稳定回退与低配开关，所有 66+ `Combat.smoke` 测试零回归。
- **`NG-M3-02` React Three Fiber 2.5D 微缩沙盘（Tabletop Diorama）与立体法术模板**：
  - 使用 Three.js / R3F 构建四类主题石质/木桌微缩立体棋盘，原生渲染作者模组中的 `z_ft` 高低差台阶与断崖。
  - 将现有 **276 张英雄/NPC/怪物立绘** 渲染为带黄铜雕花底座、阵营高光描边、受击晃动与倒地倾倒动画的 **2.5D 亚克力立牌棋子（Acrylic Standee Miniatures）**。
  - 瞄准范围法术时在 3D 沙盘投射权威几何体积（20 尺火球半透明赤金球体、15 尺雷鸣波立方体、视线/掩护检测射线）。

---

### Epic NG-M4：打破脚本边界——战场环境即兴交互 & 战中交涉/非致命收尾

#### 批次拆解
- **`NG-M4-01` 标准化可交互战场物件（`InteractiveProp`）与规则模板化即兴裁判**：
  - 在 `schemas/battlefield.py` 与战斗引擎中引入标准战术物件实体（火盆 `brazier`、吊灯 `chandelier`、油桶 `oil_barrel`、脆弱掩体 `barricade`、警钟 `alarm_bell`），具备坐标、AC/HP、状态与受控规则效果模板（锥形/区域豁免伤害、制造困难/火焰地形、坠落砸击）。
  - 升级 `action_parser.py`：玩家自然语言输入“踢翻火盆”或“射断吊灯绳索”时，映射到权威物件交互结算而非退回普通平 A。
- **`NG-M4-02` 非致命击倒（Non-Lethal Knockout）与战中交涉/劝降（Mid-Combat Parley）**：
  - 近战攻击支持宣告 `non_lethal: true`（归零时置为 `unconscious + stable` 而非击杀）；新增消耗动作的战中交涉（威吓劝降 / 说服停火），检定成功后可触发遭遇体面收尾并将存活俘虏/停战状态精确写回 `previous_encounter` 与 `Living Campaign State`。

---

### Epic NG-M5：内容生态飞轮——离线 AI 模组造物主工坊 & 跑团结案羊皮画报

#### 批次拆解
- **`NG-M5-01` 离线 AI 模组编译器与可视化拓扑检查器（Module Studio）**：
  - 将自由文本大纲 / Markdown / PDF 离线编译为通过 `authored_module.py` 严格校验的 `ai-dnd-5e.module` JSON 包（自动生成地点连通图、`due_minute` 危机时钟、`party/dm` 双层线索、`passive_whispers`、战斗布阵与内置图库匹配），在前端提供节点拓扑预览与一键导出/开团。
- **`NG-M5-02` 跑团结案暗金羊皮画报（Session Chronicle）与跨模组伤疤/头衔传承**：
  - 冒险通关或团灭结算时，基于权威 `GameLog`（天然 20 暴击、天然 1 大失败、关键抉择、揭露的私密直觉、耗时与战损）生成可导出 PNG/长图分享的暗金插画风「冒险编年史卷轴」。
  - 存活角色可将本局获得的纪念头衔与伤疤词条持久化至 `Character Folio` 人物志，带入下一部模组。

---

## 四、里程碑执行进度表（持续更新）

| 批次编号 | 所属史诗 | 核心交付物 | 实现者 | 审核/验收者 | 当前状态 |
| --- | --- | --- | --- | --- | --- |
| `NG-M1-01/02` | `NG-M1` 被动低语与非对称情报 | 权威被动技能低语引擎、私密日志防漏加固、多人一键透露 API、UI 2.0 灵能紫光晕演出 | Codex (`dnd`) | Antigravity | **Done (`9f1f9c20`, Audited & Merged)** |
| `NG-M2-01` | `NG-M2` 双速流式剧场 | `<2s` 桌面微反馈 + 逐句流式叙事队列 + 事务级 revision 提交 | Codex (`dnd`) | Antigravity | **Done (`4e3809cf`, Audited & Merged)** |
| `NG-M2-02` | `NG-M2` 声纹光晕演出 | 可插拔角色 TTS 适配器 + 独立用户配音开关 + Web Audio 四层光晕振幅共振 | Codex (`dnd`) | Antigravity | **Done (`e253609e`, Audited & Merged; 填密钥即出声)** |
| `NG-M3-01` | `NG-M3` 战场沙盘升维 | 渲染无关 `CombatSceneViewModel` + 2D/2.5D 零回归切换器 | Codex (`dnd`) | Antigravity | **Done (`4719cb18` / `578c40d5`, Audited & Merged)** |
| `NG-M3-02` | `NG-M3` 战场沙盘升维 | Three.js 3D 高低差微缩棋盘 + 252 去重内置/自定义立绘亚克力立牌 + 立体 AoE 法术模板 | Codex (`dnd`) | Antigravity | **Done (`4719cb18` / `578c40d5`, Audited & Merged)** |
| `NG-M4-01` | `NG-M4` 环境即兴与劝降 | `InteractiveProp` 战场交互物件 + 自然语言环境战术结算 | Codex (`dnd`) | Antigravity | **Done (`62a6df1f`, Audited & Merged)** |
| `NG-M4-02` | `NG-M4` 环境即兴与劝降 | 近战非致命击倒 + 战中交涉劝降 + 战后存活 NPC 世界状态续接 | Codex (`dnd`) | Antigravity | **Done (`62a6df1f`, Audited & Merged)** |
| `NG-M5-01` | `NG-M5` 模组工坊与编年史 | 离线 AI 模组编译器（PDF/大纲 → `ai-dnd-5e.module`）+ 拓扑预览 | Codex (`dnd`) | Antigravity | **Done (`37bc08ec`, Audited & Merged)** |
| `NG-M5-02` | `NG-M5` 模组工坊与编年史 | 结案暗金羊皮画报导出 + 角色人物志跨模组头衔/伤疤传承 | Codex (`dnd`) | Antigravity | **Done (`37bc08ec`, Audited & Merged)** |
