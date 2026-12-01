# 编写可执行的冒险模组包

主页「上传新模组」支持 `.json` 模组包。PDF、DOCX、Markdown、TXT 仍走原有 AI 解析流程；JSON 包同步校验，成功后即可创建角色或多人房间，作者定义的世界事件和里程碑不会交给 AI 重新生成。

从 `examples/modules/the-last-beacon.json` 复制开始。结构由 `examples/modules/module.schema.json` 描述；语义约束以 `backend/schemas/authored_module.py` 为准。

## 格式与约束

- 包头必须包含 `format: "ai-dnd-5e.module"`、`schema_version: 1`、`ruleset_id: "dnd5e-2014"`、`name` 和 `content`。不支持导入存档或任意 JSON；未知顶层字段、重复 JSON 键和非标准数值都会被拒绝。
- `content` 包含设定、剧情摘要、按唯一 `order` 递增排列的场景，以及等级和队伍人数建议。最低/最高等级在 1–20 之间，队伍人数建议在 1–6 之间。人数只是建议，现有前端组队选择范围可能更小。
- `npcs`、`monsters`、`magic_items` 沿用既有解析模组的数据约定，仍是可扩展字典；导入校验不代表每项怪物能力都已实现。怪物应提供完整的 HP、AC、属性和行动数值。示例中的洛伊是本冒险自订 NPC。
- `gameplay_world` 是初始世界。`entities`、`facts`、`events` 的字典键必须与各自的 `id` 相同。`location_id` 必须引用本包定义的位置。时钟从零开始，没有旧存档的长休记录；事件不能标记为已触发。
- 模组中的可见性为 `party` 或 `dm`，不得绑定旧存档的角色 ID。游戏开始后，正常行动可生成角色私有事实。玩家快照隐藏 DM 事实与未来事件；作者自己的模组详情包含全部作者数据。
- `gameplay_milestones` 中编号唯一，目标等级不得超过模组上限。所有 requirements 均满足才解锁。`entity_state` 必须指定 `field`；`fact` 的 `subject_id` 指事实 ID，其他类型见 schema。允许要求尚未出现、将由行动产生的事实。
- 事件在游戏时间达到 `due_minute` 时触发一次；`interrupts_rest` 或不安全的休息条件会中断休息。实体按提供的字段更新，`state` 按键合并；事实按 ID 替换。NPC 的 `statistics` 仅合并非空字段，属性按键合并，未提供的数值保留。

失败会返回字段位置与错误原因，并且不保存文件或模组记录。不要把拼写错误的字段放入文本描述来绕过校验。当前 schema 对世界与成长结构严格校验，不保证冒险平衡或叙事质量。

## 具名 NPC 的天生施法次数

在 `gameplay_world.events` 中，为同一具名 NPC 配对一个长休起点和一个终点。该 NPC 须已在 `gameplay_world.entities` 中声明。安排至少 480 分钟，并按标准长休安排睡眠和轻度活动。

```json
{
  "guard-rest-start": {
    "id": "guard-rest-start",
    "due_minute": 60,
    "description": "守卫开始长休。",
    "visibility": {"scope": "dm"},
    "npc_long_rest": {"npc_id": "guard", "phase": "start"}
  },
  "guard-rest-finish": {
    "id": "guard-rest-finish",
    "due_minute": 540,
    "description": "守卫结束长休。",
    "visibility": {"scope": "dm"},
    "npc_long_rest": {"npc_id": "guard", "phase": "finish", "start_event_id": "guard-rest-start"}
  }
}
```

起点须有可信位置和至少 1 HP，可在 NPC 的 `statistics.hp_current` 提供初始生命值。休息期间移动、离场、加入战斗或原地点的休息中断会取消这组计划。有效终点只恢复该 NPC 的天生施法次数，每 24 小时至多恢复一次。

## 战场落差

正式作者包可在场景的 `battlefield.cells` 中定义落差，并在 `combat_start` 中明确参与者的起始高度。三种高度值都以尺计，落地点要低于出发高度。

```json
{
  "combat_start": { "party": [{ "x": 2, "y": 2, "z": 20 }], "enemies": {} },
  "battlefield": {
    "theme": "ruins",
    "cells": [
      { "x": 3, "y": 2, "terrain": "drop", "label": "断崖", "fall_from_z_ft": 20, "landing_z_ft": 0 }
    ]
  }
}
```

普通移动从所注明的上层走入该格时触发坠落。棋盘显示作者填写的格名，服务端使用当前场景的高度来判定。当前入口一次处理一名移动者。省略起始 `z` 的老布阵继续使用二维位置。

## 场景插画

主页「场景素材」可以预览九类内置插画、选择环境并复制配置。把复制的 `visual` 加进对应的 `content.scenes` 场景；它是可选字段，旧模组不需要修改。该页面只生成配置片段，导入模组仍在主页完成。

```json
{
  "id": "arrival",
  "name": "旅人的歇脚处",
  "order": 1,
  "description": "你推开酒馆的木门。",
  "visual": { "environment": "tavern", "asset_id": "tavern-v1" }
}
```

`id` 可选，使用 1–80 个英文字母、数字、下划线或连字符；不写时为从零开始的 `scene_N`，所有显式和自动编号不得重复。稳定编号有助于场景改名后仍关联同一配置；旧地点可按唯一的完整名称匹配，重名不猜测。

| 环境 environment | 指定插画 asset_id |
| --- | --- |
| woodland | woodland-v1 |
| settlement | settlement-v1 |
| stone | stone-interior-v1 |
| tavern | tavern-v1 |
| harbor | harbor-v1 |
| room | room-v1 |
| cave | cave-v1 |
| underground | underground-v1 |
| camp | camp-v1 |

选图顺序为指定插画 → 环境类型 → 公开地点名的保守匹配 → 中性背景。`asset_id: "none"` 明确禁用插画；只设 `environment: "neutral"` 时使用中性背景，若同时指定有效插画则插画优先。字段可省略或为 null。未知值、任意 URL 和其他 visual 字段会被导入校验拒绝。

只把当前地点的美术配置放入玩家快照；未来地点不会提前暴露插画。美术字段不进入作者模组的叙事检索文本，也不创建家具、敌人、线索或碰撞规则。日夜预览只调整显示色调，不改变游戏时间。图片使用和维护见 [场景美术库](scene-art-library.md)。

## NPC 与敌人公开外观（2026-10-09）

`/world-art` 提供已有 60 张立绘、推荐裁切、用途选择和配置复制。素材类别与用途可独立选择，例如盗匪立绘既能用于 NPC，也能用于敌人。配置应合并到原有数值/叙事条目，不替换整个条目。

```json
{
  "entity_id": "ayla",
  "name": "艾拉",
  "visual": {
    "asset_id": "npc-guard-v1",
    "visibility": {"scope": "party"},
    "crop": {"x": 0.5, "y": 0, "zoom": 1.8}
  }
}
```

NPC 放在 `content.npcs`，`entity_id` 必须引用 `gameplay_world.entities` 中 `kind: "npc"` 的实体。NPC 实体尚未公开时不显示人物卡；卡片仅展示当前玩家已知的事实与地点。怪物放在 `content.monsters`，用稳定 `id` 替代 `entity_id`。遭遇输入可以通过 `monster_id` 显式引用该数值块；仍兼容原有准确名称引用，但不会单凭名称推断图库资源。

`visual` 可省略；`asset_id` 仅接受目录内资源，未知 ID、外部 URL、非法裁切或未知字段拒绝。未配置、旧存档或加载失败时使用通用徽章。服务端读取作者外观，忽略模型伪造的 visual。

可使用 `requires_fact: "mimic-revealed"`，仅在此线索已对当前玩家公开时显示真身；作者 `visibility.scope` 支持 `party` / `dm`，存档可进一步使用角色范围。公开快照只包含已放行的 `portrait`，不发送解锁条件、原始 visual 或作者源 ID；战斗 HTTP 与 WS 按各玩家分别投影。`visual` 不进入叙事 RAG 或模组摘要。导出 schema 包含资源白名单和 visual 结构，实体关联与唯一性仍由服务端验证。

示例「雾港最后的灯火」已给艾拉及洛伊配置外观；洛伊的世界实体初始为 DM 可见，遇见后须明确公开。旧存档不会自动新增这些世界实体。

## 规则选择

场景可选 `combat_start` 为该地点定义开战站位。例如 `{"party":[{"x":8,"y":4}],"enemies":{"loy":[{"x":9,"y":5}]}}`，敌方键引用作者怪物的稳定 `id`。坐标为 20×12 棋盘上的整数，所有格子不得重叠。队伍有 1–6 个位置，每类怪物可配置 1–20 个位置。

服务器仅在当前地点和实际参战名单都匹配、所有参战者都有位置时采用完整配置；人数超出、其他怪物或旧模组没有配置时沿用原布阵，不部分覆盖站位，也不增加敌人。坐标不进入叙事检索，模型提供的坐标不会成为此配置。雾港门廊已配置近距离对峙；移动与同轮交谈/开战都应写入实际地点。

单人创建的最后一步、多人创建房间页可选择探索属性检定的自然 20 / 自然 1 房规。默认关闭，使用总值与 DC 比较。开启仅影响探索属性检定，不改变攻击、豁免或本身不可能完成的行动。

规则随会话保存，在多人准备阶段和冒险页可查看。模组包规定规则版本，不能静默替玩家开启房规。敌人检视和延后回合仍是项目自订规则，界面明确标识；这不表示全部 2014 规则均已覆盖。

## 「雾港最后的灯火」验收用途

这是面向 1–4 位一级角色的短冒险，45–60 分钟是设计目标，实际时长仍需真人试玩验证。六个场景涵盖码头、灯塔门廊、侧窗储物间、灯室、岸钟信号台和返乡船；支线无需全部经过。可以交涉、潜入或战斗取得灯芯，也可用岸钟与风灯救船，或引船进入避风湾。充分准备的可靠行动可直接成功；冒险抢修等检定失败会消耗时间或改变处境，并保留其他道路。

应分别检查：

1. 导入后初始 `beacon.state.lit` 为 false；未来事件和洛伊动机不出现在玩家快照。
2. 尝试在户外长休，第 30 分钟浓雾到达并中断休息；刷新/重试不能再次推进时间或获得长休收益。
3. 检定成功/失败均产生相应后果；等待掷骰时不能提前点亮灯塔或发奖。
4. 真正点亮灯塔解锁「重燃灯火」；船实际安全停靠或进入避风湾（`ferry.state.safe: true`）解锁「让他们平安归来」。两者均允许升至等级 2，不叠加为等级 3。仅承诺救援、摇钟或拿到灯芯不应提前解锁。
5. 单人、真人带 AI、两位真人联机均可开局；多人成员在准备前能看到相同房规。控制权变化与刷新后继续结算需要实际走一遍。

6. 艾拉承诺的 20 金币是全队总报酬。救船完成且玩家实际领取时才发现 `loot_gold_0`，由战利品接口结算；不同时通过叙事 `gold_changes` 重复发放。并发领取只成功一次，并向同房成员广播已提交版本。

作者描述须区分玩家当下可知信息和 DM 裁定；替代方案的约定见模组主线。旧存档保留原有世界与里程碑，不会自动改写，完整体验应重新导入 JSON 并开新档。

自动化覆盖上传、创建、准备/开局、时钟中断、隐私、成长及替代救援/重复领取；这些测试中的 DM 为固定输出。当前真实模型与浏览器试玩证据单独记录在 `docs/adventure-experience-goal.md`，测试通过不代表真人体验或全部模型裁定稳定。

## 敌人行为（2026-10-21）

`content.monsters` 的怪物对象可选 `ai_behavior`，例如 `{"archetype":"guard","retreat_threshold":0.15,"guard_radius":3}`。支持 auto、beast、raider、guard、mindless、leader；退却阈值为 0–1 的自身生命比例，0 表示不因伤势自动退却。guard_radius 为岗位追击范围（格）。上传会校验字段，未知配置不默默接受。新敌人继承作者设置；旧存档不批量改写。

行为影响当前合法候选的选择，不新增技能、不修改骰子、不自动结算投降或撤离。完整默认值、实现与验收边界见 [AI 行为专项](ai-behavior-specialization.md)。

石皮术内部执行链另接受 `ai_behavior.stoneskin_willingness`，表示该生物对收到的石皮术请求的明确选择：`refuse`（默认拒绝）、`same_side`（仅接受当前遭遇 enemies 名单内另一生物）、`any_caster`（接受当前遭遇任何合法施法者）。这是一项作者行为设定，不是 D&D 规则规定的自动同意；`same_side` 只沿用战斗的队伍/非队伍两侧，不推断世界中的友好关系。未设置或损坏的旧行为数据按拒绝处理，不修改旧存档。

请求不消耗资源，也不会自动施法；队伍玩家不能代替非队伍生物同意。NPC 请求对玩家施法时，必须由目标当前控制者在「施法意愿」中确认；等待或拒绝时 NPC 本回合暂缓石皮并闪避，后续真正施法前重新检查。当前策略与授权记录不匹配时意愿失效，但不会驱散已有石皮。本字段目前只通过 `content.monsters` 的作者校验及遭遇构建接入，未接世界 NPC 数值的自动战斗转换；石皮术正式目录仍为未支持，完整成分/跨战场验收结束后才开放。

## NPC 数值与战斗大师观察（2014）

7级起战斗大师可在角色表的「了解敌人」面板，选择当前在场目标并花费游戏内1分钟，对力量、敏捷、体质、AC、当前HP、总职业等级、战士职业等级中的两项获得相对比较。结果按角色私有事实保存，控制权交接后跟随角色。观察不会花费优势骰，也不会进行能力检定；遇到未录入的数值会明确返回无法判断。

结构化 JSON 模组可在 `content.gameplay_world.entities` 中的 NPC 实体提供独立 `statistics` 字段，例如：

```json
{
  "id": "guard",
  "kind": "npc",
  "name": "守卫",
  "location_id": "harbor",
  "statistics": {
    "ability_scores": { "str": 16, "dex": 12, "con": 14 },
    "ac": 16,
    "hp_current": 22,
    "class_levels": {}
  }
}
```

`harbor` 必须是本包的位置。属性范围1–30，AC/HP不能为负，职业等级映射每项1–20；`class_levels: {}` 明确表示没有职业等级，省略或null表示尚未录入，不能用怪物生命骰数量代替职业等级。这些字段只为已有数值提供权威记录，不自动赋予 NPC 完整职业能力。新建战役导入该资料；玩家世界快照始终隐藏完整 `statistics`，观察只返回所选两项的高低关系。作者自己的模组详情仍包含作者数据。

更新 NPC 时，`statistics` 的非空字段合并到原记录，`ability_scores` 按属性键合并；仅修改HP不会清掉力量/AC，省略或null不会擦除已知数据。记录变动应反映实际剧情/规则结果，不能为了满足一次观察临时编造。PDF/DOCX等普通叙事导入并不会因此自动补全所有NPC数值。

目标需有已公开身份及可靠在场信息：队伍角色、当前地点的世界NPC，或明确记录当前 `location_id` 的活敌人。已离场、隐藏、其他地点或异位面目标不能选；旧战斗残留敌人不会自动视作仍在附近。普通观察需要能看见，互动需要能接触响应目标；完整特殊感官及远距感知仍待统一。目标记录的 `state.present/hidden/dead/departed/visible/invisible/can_interact/unresponsive/current_plane` 可表达当前接触条件。

世界事件可使用 `interrupts_observation: true` 中断观察；可选 `observation_location_ids` 将中断限定在指定已定义地点，空列表表示不限定。该字段独立于 `interrupts_rest`。事件导致目标离场、隐去或无法继续接触时也会中断，已经过的时间保留，尚未完成一分钟不返回比较结果；目标后来回来不会补算此前观察。网络重试复用同一请求，不重复消耗一分钟。

## 攻击伤害的魔法属性

怪物actions及支持此字段的伤害能力可填写`magical: true`或`magical: false`；未知时省略或填null。该值用于克服非魔法伤害抗性/免疫，字符串"false"和数字0不会被当作布尔值。`natural: true`只说明天生武器，不能据此推断魔法属性；不要依据名字、伤害类型或命中加值分类。例：`{"name":"爪击","type":"melee_attack","natural":true,"magical":false,"attack_bonus":4,"damage_dice":"1d6+2","damage_type":"slashing"}`仅适用于作者已确认的普通爪击。

若原资料明确某怪物的全部武器攻击视为魔法，可在怪物对象上写`weapon_attacks_magical: true`，并在适用动作上写`attack_kind: "weapon"`。原资料明确Spell Attack的动作写`attack_kind: "spell"`，即使没有全体武器魔法特性也按魔法攻击处理；未知类型省略或null。逐动作显式magical布尔值优先；非法值保持未知，缺省/null才采用这些已声明事实。weapon_attacks_magical为false不代表所有攻击非魔法。不要把特性扩展到吐息、环境危险或要求豁免的传奇能力；该字段不会让掉落的普通物品永久成为魔法装备。自然语言特性描述本身不会自动改写结算。目录内确定的普通装备可按既有规则判非魔法，未知旧动作保持未知；对于需要“非魔法”前提的减伤，未知不会擅自满足前提。持久待结算使用攻击时已保存的来源，后改模组/装备不会追溯改变原攻击。PDF/DOCX提取已增加该字段提示，仍需作者核对；未验证真实模型的自动标注正确率。

来源未知且影响条件减伤时，已接入的反应弹窗/攻击战报会显示未采用该防护的原因；不能据此认定伤害已被确认是魔法。危险、充能和传奇豁免也保存豁免后的来源说明，多目标分别显示。旧直接/副手及部分准备/借机等分支仍待贯通；危险不屈选择前尚无完整来源预览，范围见`eldritch-e-implementation.md`第六、七批。

## 探索物件的破损与可信触及布局（2026-10-31）

可从 `examples/modules/menders-workshop.json` 复制两场景示例，再通过大厅的JSON模组上传入口导入。当前只适用于已登记修复术的角色；正式学习目录仍待验收，导入示例不会自动赠予戏法或材料，也没有新增地图编辑器。

每个场景可选 `physical_space`，例如：

```json
{
  "id": "workshop",
  "name": "工坊",
  "description": "你站在破铃旁。",
  "order": 0,
  "physical_space": {
    "width": 8, "height": 6, "plane": "material",
    "party_start": [{"x": 1, "y": 1}, {"x": 1, "y": 2}],
    "entities": {"bell": {"x": 2, "y": 1}},
    "grid_data": {"4_2": "wall", "4_3": "total_cover", "3_4": "difficult"}
  }
}
```

世界实体中须有 `id: "workshop", kind: "location"`；`bell` 必须是同地点的物体或NPC，并在 `gameplay_world.entities` 定义。场景ID省略时仍使用scene_N，但对应的世界地点必须同编号。位置只接受整数x/y，尺寸1–40格，沿用现有每格5尺的平面约定；可选z为英尺高度，用于触及高差，不代表已实现立体寻路。地形键必须为规范的x_y，未填格为普通地面，只接受wall/total_cover/difficult。入口1–6个且不重叠；触点/入口不能放在墙或完全掩蔽格。大型物件应把可触及的表面放在可接近格，多个小物件可共用触点。

`party_start` 是当前真实队伍的入口槽，不能写旧存档角色ID。人数超过槽数或位面不匹配时不生成部分站位。布局只在新开局或真正换地点进入时绑定；刷新、读档和普通对话不复位。未知目的地的同场景移动清除旧触及信息，可信位置中的主动靠近见下节；未知站位不能因此假设角色又回到入口。返回地点不会还原已修好的破损。

物件破损单独填写，例如：

```json
{
  "id": "bell", "kind": "object", "name": "黄铜小铃", "location_id": "workshop",
  "physical_damage": {"breaks": [
    {"id": "split", "description": "铃沿裂口，边缘齐全。",
     "dimensions_inches": [2, 0, 0], "parts_present": true}
  ]}
}
```

每处破损用唯一ID、三个方向的英寸尺寸和明确部件是否齐全。修复术只接受部件齐全且各方向不超过12英寸的单处破损；描述不提供规则数值。可记录超过范围或缺部件的破损；尺寸超限或尚未找齐对应部件时不会成为合法候选。NPC只有明确 `state.creature_type: "construct"`（或“构装体”）时才可带这类破损，修补外壳不恢复HP；物件魔力、充能和其他破损也不会随之恢复。独立散片身份与组装关系见下文第十五批。

`gameplay_world.physical_scene` 属于存档，模组上传会拒绝此字段的非空值。PDF/DOCX等普通模型解析不建立可信布局或破损；不会从“断裂的门”推断尺寸。作者布局不进入叙事RAG，私有施法候选只显示当前可见且可触及的合法目标，公共快照不提供原始破损或坐标。完整实现及单人/AI同伴/多人、重放/往返/停服恢复证据见 `docs/eldritch-e-implementation.md` 第三十二批。

### 探索靠近（E00-4b 第十四批）

已有可信 `physical_space` 且角色站位未失效时，冒险页可展开“场景走位”，选择已知物件、NPC或同伴。服务器按真实速度与障碍规划，必要时分多次六秒前进；到达后现有修复术目标列表自动更新。布局坐标不会发送到玩家页面。

这不是地图编辑或自动寻路叙事生成器：未知旧站位仍拒绝；攀爬、飞行、跳跃、拖拽、多格大型生物及完整感官尚待专门实现。NPC未注明非敌对时不允许穿过其占位，明确敌对场景先进入遭遇裁定；此限制不等于生成了正式战斗。公开已知地点可用于靠近，不把路线预览当作发现隐秘物件。

### 可找回的缺失部件（E00-4b 第十五批）

破损的`parts_present: false`可配`required_part_ids`列出真实散片。每片在同一`gameplay_world.entities`中作为独立object，用`physical_part.target`反向指定唯一父物件和断口；禁止自指、重名ID、错误或缺失引用。如下是两个实体的片段，可结合上面的workshop地点和场景布局：

```json
{
  "rope": {
    "id": "rope", "kind": "object", "name": "断绳", "location_id": "workshop",
    "physical_damage": {"breaks": [{
      "id": "split", "description": "一处断口，需要找回绳端。",
      "dimensions_inches": [1, 0, 0], "parts_present": false,
      "required_part_ids": ["rope-end"]
    }]}
  },
  "rope-end": {
    "id": "rope-end", "kind": "object", "name": "散落的绳端", "location_id": "workshop",
    "physical_part": {
      "target": {"kind": "world", "entity_id": "rope", "break_id": "split"},
      "weight_lb": 0.2
    }
  }
}
```

在`physical_space.entities`中分别放置`rope`和`rope-end`的触点。玩家靠近散片后可点“拾取部件”，带回父物件旁修复；也可以在全部部件已触及的情况下直接修复。拾取为背包生成真实唯一实例，正常转交保留身份，修复后合并消失；重试和重入场景都不会复制。别人背包中的部件需明确拿出/暴露且可触及，不能靠知道编号使用私人物品。

`item_id`、`joined`属于运行时，不得在作者文件预填非空/true。缺部件而未列身份仍不可修；旧文件继续兼容。PDF/DOCX的自然语言描述不会自动获得此权限。重量目前只记录到物品，本阶段未实现完整负重、体型搬运或战斗散片拾取；大型构件不要当作已支持普通背包搬运。完整示例见`examples/modules/menders-workshop.json`。

### 普通遭遇的构装体破损（E00-4b 第十六批）

不需要提前放进`gameplay_world.entities`的构装体，可以在`monsters`模板中明确提供物理破损：

```json
{
  "id": "practice-construct", "name": "黄铜练习守卫", "type": "construct",
  "hp": 18, "ac": 12,
  "physical_damage": {"breaks": [{
    "id": "shell-split", "description": "胸甲一道两英寸裂口，边缘齐全。",
    "dimensions_inches": [2, 0, 0], "parts_present": true
  }]}
}
```

这是原创演练数据，不是官方怪物属性。实际生成两个同模板敌人时，各有独立实物身份和破损，页面以编号区分同名个体；修好其中一个不会修好另一个，也不修改模板。新遭遇生成的新个体不会自动冒认旧身体。`physical_entity_id`和`physical_creature`为存档绑定，作者文件不能预填。

模板ID必须唯一，类型须明确为construct/构装体（兼容既有creature_type/creatureType字段）；名称1–80字。若该ID已经是世界构装体，请只在世界实体定义破损，不同时在模板声明。共享模板不得引用唯一世界散片；需要“找回该NPC的手臂”等独立部件关系时，应使用已有的唯一世界NPC构装体及双向散片定义。

战斗中沿实际站位判断触及；战斗结束只在全部在场演员有可信世界映射、地形为已支持平面格时保留真实站位供探索继续。复杂危险地形或未知映射会保留破损记录、清除未知触及信息，不能把模组入口当成当前位置。跨场景重遇同一个构装体尚无自动识别功能。

只修明确的小范围物理破损，不回血、不复活、不恢复魔力/充能。没有`physical_damage`的旧怪物继续原行为；普通PDF/DOCX解析和临时模型敌人不会凭外观或掉血获得破损规则。完整双个体例子见`examples/modules/construct-workshop.json`，验收见`docs/eldritch-e-implementation.md`第三十五批。
