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
| `NG-M2-02` | `NG-M2` 声纹光晕演出 | 可插拔角色 TTS 适配器 + 独立用户配音开关 + Web Audio 四层光晕振幅共振 | Codex (`dnd`) | Antigravity | **Done (`e253609e`, Audited & Merged; TTS 密钥暂缓待选型)** |
| `NG-M3-01` | `NG-M3` 战场沙盘升维 | 渲染无关 `CombatSceneViewModel` + 2D/2.5D 零回归切换器 | Codex (`dnd`) | Antigravity | **Done (`4719cb18` / `578c40d5`, Audited & Merged)** |
| `NG-M3-02` | `NG-M3` 战场沙盘升维 | Three.js 3D 高低差微缩棋盘 + 252 去重内置/自定义立绘亚克力立牌 + 立体 AoE 法术模板 | Codex (`dnd`) | Antigravity | **Done (`4719cb18` / `578c40d5`, Audited & Merged)** |
| `NG-M4-01` | `NG-M4` 环境即兴与劝降 | `InteractiveProp` 战场交互物件 + 自然语言环境战术结算 | Codex (`dnd`) | Antigravity | **Done (`62a6df1f`, Audited & Merged)** |
| `NG-M4-02` | `NG-M4` 环境即兴与劝降 | 近战非致命击倒 + 战中交涉劝降 + 战后存活 NPC 世界状态续接 | Codex (`dnd`) | Antigravity | **Done (`62a6df1f`, Audited & Merged)** |
| `NG-M5-01` | `NG-M5` 模组工坊与编年史 | 离线 AI 模组编译器（PDF/大纲 → `ai-dnd-5e.module`）+ 拓扑预览 | Codex (`dnd`) | Antigravity | **Done (`37bc08ec`, Audited & Merged)** |
| `NG-M5-02` | `NG-M5` 模组工坊与编年史 | 结案暗金羊皮画报导出 + 角色人物志跨模组头衔/伤疤传承 | Codex (`dnd`) | Antigravity | **Done (`37bc08ec`, Audited & Merged)** |
| `P2-M1` | `P2-M1` 试玩闭环与极速破冰 | 局内一键「回合黑匣子反馈」+《极乐迪斯科》式 60 秒灵魂三问/一句话权威极速建卡与一键开团 | Codex (`dnd`) | Antigravity | **Done (`38153a21`, Audited & Merged)** |
| `P2-M2` | `P2-M2` 探索空间迷雾与怀表 | 服务端严格掩码「战争迷雾羊皮纸地城图」（中文化 + 图钉 + 一键移动）+「黄铜危机怀表」 | Codex (`dnd`) | Antigravity | **Done (`379479bf`, Audited & Merged)** |
| `P2-M3` | `P2-M3` 多人同屏骰盘与协助 | 原版 3D 骰盘多人同屏仪式 + 桌边快捷喝彩反应 + 5e 队友抢先「协助检定（Help 给优势）」 | Codex (`dnd`) | Antigravity | **Done (`55e4c300`, Audited & Merged)** |
| `P3-M1` | `P3-M1` 3D 预制棋子批量实装 | 全 13 职业 + 高频 NPC/怪物 30 尊分关节 3D 微缩雕像预设库 + 战斗沙盘无缝混排/立牌回退切换 | Codex (`dnd`) | Antigravity | **Done (`bff42162`, Audited & Merged)** |
| `P3-M2` | `P3-M2` 自定义 `.GLB` 上传与联机同步 | `MiniatureAsset` 后端二进制 GLB 2.0 严校验与存储 + 建卡/角色卡 3D 转盘涂装持久化 + 多人同桌共享 | Codex (`dnd`) | Antigravity | **Done (`89ef4a2f`, Audited & Merged)** |
| `P3-M3` | `P3-M3` 零配置场景框景与统一收尾 | 按环境标签自动生成沙盘边缘框景（上传模组零负担）+ 原型与正式引擎去重收拢 + 全栈验收合流 `main` | Codex (`dnd`) | Antigravity | **Done (`70fc4fad`, Audited & Merged)** |

---

## 五、Phase 2 体验跃迁工程规格（Milestones `P2-M1` ~ `P2-M3`）

> **启用日期**：2026-12-14（线上 `d4e7cd97` 试玩版上线后第二阶段，TTS 密钥选型期间保持 `NG-M2-02` 可插拔默认静默状态不变，聚焦「零门槛入戏 + 试玩黑匣子闭环 → 探索空间迷雾与时间紧迫感 → 多人围桌同屏掷骰狂欢」）

### Epic P2-M1：试玩反馈黑匣子 & 《极乐迪斯科》式 60 秒极速建卡破冰

#### 设计目标
1. 让试玩朋友在发现 AI 判罚存疑、规则异常或操作卡手（或遇到惊艳好回合）时，**10 秒内一键打包服务端权威回合快照**，同时严格保护多人私密日志与 DM 隐藏世界秘密零泄漏。
2. 把新手进入跑团前 15 分钟的 D&D 5e 建卡门槛压缩到 **60 秒**：通过「酒馆铜镜 · 灵魂三问」或「一句话英雄概念」，由后端规则编译器 100% 确定性生成合法 5e 角色草案（自动适配模组 `level_min`、房间 `SpellSourcePolicy`、`class_restrictions` 与 `NG-M1` 高光被动直觉技能），支持**一键铸造自动配队进戏 / 一键入座多人房间**，或**一键灌入下方完整表单微调**，且对既有专家多步建卡与 `CharacterCreate.smoke` 测试零破坏。

#### 工程契约（分支：`feat/p2-m1-feedback-and-quick-create`）

##### 1. 局内一键「回合黑匣子反馈」（Playtest Feedback Blackbox）
- **数据模型 (`backend/models/playtest_feedback.py` & `backend/models/__init__.py`)**：
  - 新增独立表 `playtest_feedbacks`（`PlaytestFeedback`），由 `Base.metadata.create_all` 在 SQLite 与 PostgreSQL 上无损建表，不改动既有 17 张核心业务表：
    - `id`: `String(36)` UUID 主键
    - `user_id`: `String(36)` 非空索引（提交者）
    - `session_id`: `String(36) | None` 可空索引（关联会话）
    - `category`: `String(40)`（枚举：`dm_ruling` / `rules_bug` / `ui_ux` / `pacing` / `praise`）
    - `comment`: `Text`（`1..2000` 字符）
    - `target_log_id`: `String(36) | None`（可选指向具体某条日志）
    - `client_context`: `JSON`（受控白名单结构：`route`, `surface` (`adventure`/`combat`/`create`), `viewport_width`, `viewport_height`, `renderer_mode` (`2d`/`2.5d`/null), `active_actor_id`）
    - `server_snapshot`: `JSON`（提交时由服务端在 `assert_session_access(session, user_id, db)` 校验通过后权威采集）
    - `created_at`: UTC 时间戳
- **隐私与安全红线 (`backend/services/playtest_feedback_service.py` & `backend/api/feedback.py`)**：
  - 若请求携带 `session_id`，必须先通过 `get_session_or_404` + `assert_session_access(session, user_id, db)`（非会话成员严格返回 `403`）；若携带 `target_log_id`，必须校验该日志属于 `session_id` 且 `can_user_see_log(log, user_id)` 为 `True`（禁止借 `target_log_id` 探测他人私密日志，违者返回 `404` 或 `403`）。
  - `server_snapshot` 采集内容必须严格遵循**提交者视角（Viewer-Scoped）**：记录 `session_revision`、`combat_revision`、`combat_active`、`module_id`、`module_name`、`current_scene`、当前待结算检定公开提示（若有）、当前战斗回合号与当前行动单位摘要（若在战斗中），以及**仅限 `can_user_see_log(log, user_id)` 为 `True` 的最近最多 5 条可见日志摘要**（绝不把其他玩家的私密低语或 `visibility.scope == "dm"` 的世界暗线暴露给客户端回执或列表查询）。
  - 提交反馈属于旁路诊断写入，**不得递增 `session_revision` / `combat_revision`**，不得阻塞或打断正在进行的流式叙事、待处理检定或战斗回合。
  - 端点契约（挂载至 `backend/main.py`）：
    - `POST /feedback/reports` → `FeedbackReportReceipt`（`id`, `session_id`, `category`, `comment`, `target_log_id`, `session_revision`, `combat_revision`, `captured_log_count`, `created_at`）
    - `GET /feedback/reports/mine`（可选 `?session_id=...&limit=20`，仅返回 `user_id` 本人提交的反馈回执列表，严禁跨用户读取）
- **前端 UI 2.0 (`frontend/src/components/PlaytestFeedbackModal.jsx`)**：
  - 在 `AdventureTopBar.jsx`（右侧工具区）与 `Combat.jsx`（顶部工具栏）提供简洁暗金按钮 `⚑ 反馈`（不遮挡既有 HUD 与 `.audio-launcher`），并在 `DialogueHistoryView` / `LogLine` 支持点击单条日志的轻量 `⚑` 预选 `target_log_id` 打开同一弹窗。
  - 弹窗内置 5 类暗金标签芯片（`AI 判罚存疑`、`规则结算异常`、`界面或操作卡手`、`节奏与引导建议`、`精彩回合点赞`）、自动快照状态条（如 `已自动附带当前回合快照 · 版本 #12`）、输入文本框与一键提交回执提示。

##### 2. 《极乐迪斯科》式 60 秒「酒馆铜镜 · 灵魂三问 & 一句话极速建卡」
- **后端权威草案编译器 (`backend/schemas/quick_character.py` & `backend/services/quick_character_builder_service.py` & `POST /characters/quick-draft`)**：
  - 请求体 `QuickCharacterDraftRequest`（`extra="forbid"`）：
    - `module_id: str`
    - `room_session_id: str | None = None`
    - `concept_prompt: str = Field(default="", max_length=300)`（可选一句话英雄概念，如“满嘴跑火车、怕黑但手极稳的落魄贵族神射手”）
    - `soul_answers: SoulQuizAnswers`（三道情境抉择，各有默认值并支持随机种子 `seed: int | None = None`）：
      - `instinct`: `Literal["frontline_shield", "shadow_precision", "arcane_weaver", "divine_or_silver_tongue"]`（危机本能 → 职业/战斗定位倾向）
      - `inner_voice`: `Literal["insight_perception", "investigation_arcana", "history_religion", "survival_medicine"]`（内在回响 → 优先点亮 `NG-M1` 对应被动低语熟练技能）
      - `past_mark`: `Literal["fallen_noble", "exiled_scholar", "street_survivor", "veteran_watcher"]`（过往烙印 → 合法 5e 背景、性格、说话风格与口头禅）
    - `gender: Gender | None = None`
    - `preferred_name: str | None = Field(default=None, max_length=60)`
    - `inherit_from_character_id: str | None = Field(default=None, max_length=100)`
  - 权威编译与自校验铁律：
    1. 校验 `module_id` / `room_session_id` 访问权限（与 `create_player_character` 一致：房间模式遵循 `require_room_module` 与 `effective_spell_sources`；单人模式遵循 `assert_module_access`）。
    2. 目标等级严格采用模组起始等级 `max(1, min(20, module.level_min or 1))`，若模组声明了 `class_restrictions` 则仅在允许职业集合内匹配。
    3. 零外部 LLM 阻塞（`<100ms` 确定性规则引擎 + 中文语义关键词映射：识别“射手/游侠/弓/潜行/盗贼/法师/术士/邪术/牧师/圣武/野蛮人/诗人/武僧/德鲁伊/奇械师”及种族/性别/性格词根，结合 `soul_answers` 综合评分）。
    4. 使用合法标准数组 `[15, 14, 13, 12, 10, 8]` 分配基础六维属性（主属性 15，兼顾体质与 `inner_voice` 对应感知/智力/魅力），自动补齐该等级所需的**合法子职（`subclass`）、战斗风格（`fighting_style`）、职业特性选项（`feature_choices`）、战技（`maneuver_choices`）、超魔（`metamagic_choices`）、奇械师工具/备法、魔契之书戏法、魔法奥秘、三一施法者不限学派法术、起始戏法与法术（严格过滤 `spell_sources`）**，并从内置立绘目录匹配契合种族/职业/性别的高清立绘。
    5. **强一致干跑校验**：编译出的 `character_request: CreateCharacterRequest` 必须在服务端通过与 `create_player_character` 完全一致的规则校验链计算 `derived`、`final_scores`、`proficient_skills` 与前 3 项高光被动分 `passive_highlights: list[{skill, skill_label, passive_score}]`（如 `洞悉 被动 15`），确保前端拿到的草案提交 `POST /characters/create` 时 **100% 一次通过，绝不出现 400 非法组合**。
- **前端「酒馆铜镜」极速面板 (`frontend/src/components/character-create/SoulMirrorQuickBuilder.jsx` & `CharacterCreate.jsx`)**：
  - 挂载在 `CharacterCreate.jsx` 第 1 步顶部（升级扩展既有仅限 1 级的简易预设区，支持任意模组等级，且**保持下方 `CharacterCreateStepBasics` 默认挂载，确保既有 `CharacterCreate.smoke.test.jsx` 100% 零回归**；URL 携带 `?mode=quick` 时自动展开并聚焦铜镜面板）。
  - 交互闭环：
    1. 支持点选「灵魂三问」卡片、输入「一句话英雄设想」或点击 `🎲 随机命定灵魂`，点 `✦ 凝视铜镜生成英雄 ✦` 即刻预览生成的暗金角色立绘卡（含种族/职业/子职/等级、HP/AC、六维、起始法术/武器、**`✦ 内在回响高光` 被动分徽章**、性格与口头禅）。
    2. 提供双轨出口：
       - **一键极速直通车**：单人模式下点击 `✦ 一键铸造并立刻开团 ✦`（自动串联 `charactersApi.create` → 若 `partySize > 1` 自动 `charactersApi.generateParty` → `gameApi.createSession` → 触发 `LegendForge` 进 `/adventure/:sessionId`）；多人房间模式下点击 `✦ 一键铸造并入座房间 ✦`（自动串联 `charactersApi.create` → `roomsApi.claimChar` 返回 `/room/:roomSessionId`）。
       - **载入完整建卡微调**：点击 `载入下方表单微调细节`，将草案完整同步至 `CharacterCreate.jsx` 各步骤状态（支持换名字、换立绘、改技能法术）。

---

### Epic P2-M2：探索空间迷雾升维——战争迷雾羊皮纸地城图 & 黄铜危机怀表

#### 核心契约预览（分支：`feat/p2-m2-fog-map-and-crisis-watch`）
1. **服务端严格掩码地图投影 (`backend/services/exploration_map_projection_service.py`)**：
   - 统一从 `AuthoredModule` 场景图 + `gameplay.world` + `session.game_state.location_graph` 生成**严格玩家视角（`party` 可见）**的 `ExplorationMapView`：未访问且未被公开线索揭示的隐藏节点/暗门在服务端彻底剥离（绝不在 JSON 中下发隐藏房间名、怪物配置或未触发陷阱）；已探索节点附带在场可见 NPC、已发现线索与已知门锁/检定图钉。
2. **暗金羊皮纸地图与一键移动 (`LocationMapModal.jsx` 全面中文化重铸 + `Adventure` 嵌入式迷雾小地图)**：
   - 彻底清理 `LocationMapModal.jsx` 中残留的英文调试文案（`exits`/`gated`/`Templates`/`Terrain` 等），重铸为手绘暗金羊皮纸拓扑图；点击相邻可通行地点可直接发起旅行行动。
3. **黄铜危机怀表 (`BrassCrisisWatch.jsx`)**：
   - 在探索顶栏/处境区渲染精致黄铜怀表，展示游戏内流逝时间（时:分）、昼夜阶段与**仅限玩家已知公开期限（`visibility.scope == "party"` 的未触发世界事件或任务风险）**的紧迫度脉冲（绝不泄露 `dm` 私密倒计时具体分钟数）。

---

### Epic P2-M3：多人围桌社交狂欢——同屏公共 3D 骰盘仪式 & 5e 队友抢先协助检定

#### 核心契约预览（分支：`feat/p2-m3-multiplayer-dice-and-help`）
1. **待检定桌面预告与 5e 队友抢先「协助检定（Help Action）」(`POST /game/sessions/{session_id}/checks/{check_id}/help`)**：
   - 多人模式下当公开/小队可见检定挂起（`phase == "pending"`）时，向可见成员广播 `CheckPendingCeremony`：主检定玩家掷骰前，同场景在场（`present_in_scene`）且未失能的其他真人队友可提交一句扮演协助理由（如“我帮他撬住门缝”）调用协助端点；服务端权威校验同场、非本人、未失能且未重复协助后，将该 `CheckResolution.advantage` 升级为优势（若原为劣势则按 5e 规则抵消为平掷），写入协助记录并实时广播。
2. **原版 `@3d-dice/dice-box` 多人同屏掷骰仪式 & 桌边喝彩反应 (`DiceRollCeremony` & `TableReaction`)**：
   - 严格保留现有原版 3D 物理骰盘视觉，当 `/game/skill-check` 结算时，按 `record.visibility` 向所有有权看见该检定的房间成员广播服务端权威点数（`d20` / `other_roll` / 修正值 / 大成功或大失败），全桌同屏飞出 3D 骰子；同时提供轻量非阻塞桌边快捷反应（如 `🔥 天命！` / `👏 漂亮` / `😱 悬了` / `💀 完蛋`）实时浮现，私密检定严格仅向可见者投递，零隐私泄漏。

---

## 六、Phase 3 工程规格：3D 微缩棋子预制库、自定义 `.GLB` 上传与零配置场景氛围（`P3-M1` ~ `P3-M3`）

> **启用日期**：2026-12-15（经 `proto/3d-miniature-demo` `b7ac0f22` 原型验证视觉成效后正式转入主线批量实装；大模型生成 3D 棋子能力与 TTS 密钥选型继续保持预留/暂缓，优先完成预制库、用户 `.GLB` 上传与联机同步）

### Epic `P3-M1`：全职业与高频怪物 3D 预制棋子批量实装 & 战斗沙盘无缝混排

#### 设计目标
将 `proto/3d-miniature-demo` 验证通过的合批程序化雕塑、微粒水洗着色器（patina）与 `createDioramaBase` 底座能力正式产品化：一次性批量覆蓋全 13 职业、关键 NPC 与高频怪物家族（26+ 尊独立关节造型雕像），无缝嵌入正式战斗沙盘 `DioramaBattlefield`，同时为未映射奇异生物保留 2.5D 亚克力立牌自动回退，并提供一键切换开关。

#### 工程契约（分支：`feat/p3-m1-miniature-presets`）
1. **共享铸造底座抽离与生产化 (`frontend/src/utils/miniatureAtelier.js` & `frontend/src/utils/dioramaSculptedMiniatures.js`)**：
   - 将程序化铸造原语与 `mergeBufferGeometries` + `patina` 着色器升格至 `frontend/src/utils/miniatureAtelier.js`。
   - 将 `dioramaSculptedMiniatures.js` 扩充至 **26+ 尊分关节（`legs / torso / head / weaponArm / offArm / cloak`）3D 雕像模板**：
     - **全 13 玩家职业**：`paladin`、`fighter`、`barbarian`、`rogue`、`ranger`、`monk`、`cleric`、`druid`、`bard`、`wizard`、`sorcerer`、`warlock`、`artificer`。
     - **常见 NPC 与高频怪物家族**：`keeper`、`guard`、`civilian`、`goblin`、`orc`、`ogre`、`skeleton`、`zombie`、`ghost`、`wolf`、`spider`、`cultist`、`mimic`、`owlbear`。
2. **语义自动映射与混排回退 (`frontend/src/utils/miniaturePresetResolver.js`)**：
   - `resolveMiniatureSpec(entity, { mode })` 支持 `'hybrid'`（优先 3D · 奇异生物自动 2.5D 立牌，默认）、`'mixed'`（我方 3D · 敌方 2.5D 立牌）与 `'standee'`（全员 2.5D 立牌）。
   - 依 `entity.miniature` → `portrait.asset_id` → `char_class` → `type/creature_type` → `name/true_name` 精确解析预设，未命中预设时干净回退 `format: 'card'`。
3. **正式战斗沙盘接入与零回归保护 (`dioramaMiniatures.js`, `dioramaSceneEngine.js`, `combatSceneViewModel.js`, `combatRendererMode.js`, `CombatStage.jsx`)**：
   - 在 `combatRendererMode.js` 持久化 `combat_miniature_mode`，在 `CombatStage.jsx` 工具栏（仅 2.5D/3D 沙盘激活时可见）提供切换组：`全/优先 3D` / `混排` / `仅立牌`。
   - 3D 棋子完整继承既有 `createDioramaBase` 血量弧、回合符文、专注环、停战环、受击闪烁/震动与 `82°` 击倒倾斜，并具备真实战术朝向转向（`facingYaw`）、呼吸与攻击前扑挥击动画；当单测传入无 WebGL 上下文的 mock 渲染器时必须安全跳过 `RoomEnvironment` PMREM 与 `GLTFLoader`，确保既有 `DioramaBattlefield.test.jsx` 100% 绿灯。

---

### Epic `P3-M2`：玩家自定义 `.GLB` 上传、桌面涂装持久化与联机同桌同步

#### 工程契约（分支：`feat/p3-m2-custom-glb-miniatures`）
1. **数据库与迁移 (`backend/models/miniature_asset.py`, `backend/models/character.py`, `backend/alembic/versions/20261215_0013_miniature_assets.py`)**：
   - 新增独立表 `miniature_assets`（`id`, `user_id`, `label`, `byte_size`, `triangle_count`, `glb_data`, `created_at`）及 `Character.miniature`（可空 JSON，向后兼容旧角色与 `create_all`）。
2. **后端严格二进制 GLB 2.0 校验与安全端点 (`backend/services/miniature_asset_service.py`, `backend/api/character_miniatures.py`)**：
   - 后端纯 Python 严格校验证书/头魔数（`0x46546C67`）、版本 `2`、字节长度 `<= 8 MB`、JSON 块合法 UTF-8、禁止 `buffers`/`images` 外链 `uri`、禁止 `draco`/`meshopt`/`basisu` 压缩扩展、校验 `meshes` 非空与三角面数 `<= 400,000`。
   - 挂载 `/characters/miniatures/library`、`POST /characters/miniatures/upload`、`GET /characters/miniatures/{asset_id}`（仅限本人或与使用该模型的角色处于同一 `Session` 的成员访问，响应强制 `Content-Type: model/gltf-binary` 与 `X-Content-Type-Options: nosniff` + `Content-Disposition: attachment`）、`DELETE /characters/miniatures/{asset_id}`（若正在被角色引用返回 `409`）。
3. **外观 Schema 与向后兼容投影 (`schemas/character_appearance.py`, `services/character_appearance_service.py`, `api/character_art.py`)**：
   - 新增 `CharacterMiniature`（`source: 'auto' | 'preset' | 'upload' | 'standee'`, `preset_id`, `asset_id`, `finish: 'paint' | 'brass' | 'basalt' | 'ivory'`, `scale: 0.6..1.6`, `facing_deg: -180..180`），接入 `CreateCharacterRequest`、`AppearanceUpdate`、`appearance_fields` 与 `entity_snapshot` / `char_brief` / `serialize_character` / `room_member_service`。
   - `PATCH /characters/{id}/appearance` 省略 `miniature` 字段时保留既有 `miniature`（防止旧客户端误覆盖并保证现有立绘测试 100% 通过），更新时校验所有权、递增 `appearance_revision` 并广播 `GameplayUpdated(reason='character_appearance')`。
4. **前端角色铸造器与联机同步 (`CharacterMiniatureEditor.jsx`, `CharacterAppearanceEditor.jsx`, `dioramaSceneEngine.js`, `Combat.jsx`)**：
   - 在建卡页与角色卡详情页提供 3D 棋子面板（支持选内置预设、4 种桌面涂装、大小/朝向调节、上传本地 `.glb`、从个人 `.glb` 库选用或删除、以及一键导出 `.glb`；无 WebGL 环境降级为清晰状态卡片不崩溃）。
   - 战斗沙盘自动携带鉴权拉取队友已挂载 `.glb` 二进制流并缓存，按预设骨架先行占位再无缝热替为 `Box3` 自动贴合底座的 `.glb` 模型，并在销毁时完整 `dispose()` 释放纹理与几何体显存。

---

### Epic `P3-M3`：用户自上传模组零配置 3D 边缘框景 & 原型去重收尾

#### 工程契约（分支：`feat/p3-m3-scenery-and-polish`）
1. **零配置自动环境边缘框景 (`dioramaTerrain.js`, `dioramaSceneEngine.js`, `CombatStage.jsx`)**：
   - 保持 `combat_prop_service.py` 自动按主题摆放 5 类可交互道具与规则判定不变，绝不增加上传模组用户的手工坐标配置负担。
   - 在 `dioramaTerrain.js` 中按战场主题与环境标签（`harbor` / `mine` / `underground` / `forest` / `tavern` / `ruins` / `dungeon`）在棋盘底座外缘（不占战斗格、不遮挡视线与点击）自动生成轻量氛围饰件（如系缆铜桩、矿井晶簇枕木、林地断木巨石、酒馆木桶角灯、遗迹残柱），让任意 TXT/PDF/Markdown 上传模组开战即得微缩氛围。
2. **代码去重与全栈验收合流**：
   - 统一 `/prototype/miniatures` 展厅与正式战斗共用同一套 `utils/` 模块，零重复雕塑/工具代码。
   - 同步 `backend/openapi.json` 与 `frontend/src/types/api.d.ts`，完成全套后端 `pytest`、全套前端 `Vitest`、`ESLint --max-warnings 0`、`Vite build` 与实机 WebGL 渲染巡检后合入 `main`。
