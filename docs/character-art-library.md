# 角色性别与立绘资源

九个基础种族的十二职业男女立绘已全部完成，共 216 张，每个种族 24 张。逐图清单见 [character-art-todo.md](character-art-todo.md)，逐批验收见 [character-art-production.md](character-art-production.md)。这是本地完整基础库；线上已部署版本以发布记录为准，资源提交不代表自动上线。子种族与年龄等额外变体独立规划；怪物素材候选及授权判断见 [monster-art-sources.md](monster-art-sources.md)。

## 玩家体验

- 创建角色第一步可选择男性、女性、自定义或未设定；旧角色不会被猜测性别。
- 自动模式优先按种族、职业和性别选择基础图，尚无对应种族图时回退同职业与性别的人类基础图；未设定性别和未知职业使用徽章。玩家也可随时导入自设。
- 内置图库默认显示当前职业，支持冒险者/NPC/生物三类、种族/职业/性别筛选、每页 8 张翻页。浏览筛选不会改动角色身份。
- 主动选择明确标注男女的内置图才同步性别；未指定性别的生物图保留角色性别与自定义标签。职业、种族与数值不会随图改变。改变男性/女性选项时，不匹配的明确男女图会回到自动模式。
- 自设图片不推断性别。支持 PNG、JPEG、WebP 静态图，5 MB 以内，最短边至少 64，最多 1600 万像素。
- 同一资源提供完整立绘、头像与棋子。头像和棋子共享水平、垂直和缩放裁切；不改写原图。选图/重置采用该图片推荐裁切，手动裁切优先。
- 角色卡的「编辑性别与形象」可以更换、裁切、保存或取消。失败保留选择；冲突可重新加载。未使用的自设图可在「我的自设图片」重选或删除。
- 冒险队伍、战斗先攻/棋子/目标/HUD、房间成员与 AI 队友均读取同一外观。战斗棋子保留敌友、目标、当前回合和生命状态标记。

## 数据与权限

Character 新增可空的 gender、gender_label、portrait，及 appearance_revision（默认 0）。null 外观在投影时解释为未设定/自动，不改写旧角色。性别仅用于人物设定与展示，不参与 D&D 数值。

portrait 格式：

```json
{
  "source": "builtin",
  "asset_id": "fighter-female-v1",
  "crop": {"x": 0.5, "y": 0, "zoom": 1.8}
}
```

source 可为 auto / builtin / upload / emblem。auto 与 emblem 不接受 asset_id；builtin 必须命中目录，upload 必须属于上传者或已绑定在当前可编辑角色上。禁止任意 URL、路径和未知资源。裁切范围 x/y 为 0–1，zoom 为 1–3。

私有上传经 Pillow 完整解码、方向归一、去元数据、缩至最长边 1600，并重编码 WebP。服务器不采用原文件名、扩展名或请求 MIME 作为信任依据。拒绝动画与解压炸弹。资源存入 portrait_assets 的二进制列，随数据库一起备份，不依赖某台设备本地的图片路径。

私有图片只能由上传者或已关联角色所在存档/房间的授权用户获取。前端通过鉴权 API 获取 blob，退出组件时释放 URL，不在图片 URL 中放令牌。每用户最多 100 张上传；被角色引用的图片不可删除。上传未保存也可从个人图库重用。

外观写入由当前角色控制者执行，复用会话队列和资源锁。appearance_revision 防止旧页面覆盖；相同请求重试不重复递增。与 session/combat revision 一起提交后，通过 gameplay_updated 让多人客户端刷新权威快照。外观不会消耗动作、世界时间，也不会关闭休息窗口。外观响应只含外观字段，避免覆盖装备/战斗权限上下文。

新接口：

- POST /characters/portraits/upload
- GET /characters/portraits/library
- GET、DELETE /characters/portraits/{asset_id}
- PATCH /characters/{character_id}/appearance

## 美术与扩充

目录源：backend/data/character_art_catalog.json；前端副本：frontend/src/data/characterArtCatalog.json。集成测试核对两者一致。添加图片时更新两份目录和资源文件。

资源在 frontend/public/assets/character-library-v1/：800×1200 WebP、originals 下的原始 PNG，以及 prompts.json 和后续各批 *-prompts.json 精确提示词与来源。使用内置 image_gen 逐图生成，没有调用用户配置的叙事模型或额外生图 API。图像仅为通用原创基础形象，不含平台美术拷贝。

从「角色与棋子」的「角色立绘」进入 preview.html，可按种族/职业/男女查看完整基础包与默认头像裁切，并读取各批来源。运行 `python scripts/build_character_art_preview.py` 根据目录重建此便携预览和各基础种族 88px/36px 裁切页。既有资源 ID 保持不变；新增种族使用带种族的 ID，避免冲突。添加目录项后需重启后端以重新读取资源白名单。

玩家可选任何图作为任何职业/种族的形象。基础图明确标注种族，已覆盖创建页的九个基础种族；子种族、扩展书种族与外观变体不计入这 216 张。敌人不通过名字自动猜图；怪物与 NPC 库另见 world-art-library.md，不属于本轮基础角色矩阵。后续可沿用目录扩充额外变体，并为怪物建立明确的公开资源映射。

## 升级与维护

后端新增 Pillow 锁定依赖，启动前安装 requirements.txt。迁移为 20261009_0007_character_art；也保留 init_db 对旧本地数据库的轻量兼容补丁。迁移允许已有运行时补丁，空库、旧库与降级再升级均有 SQLite 回归。PostgreSQL 仍需对应环境验证。既有单 worker 锁/广播限制保持不变。

角色创建、详情、冒险 brief、战斗 HTTP/WS 共用外观投影。DM 上下文只加入明确填写的 gender / gender_label，不传私有图片引用。AI 队友生成提示词包含性别字段，无法确认时保持未设定；没有从姓名或描述猜性别。生成链路本轮未调用真实模型。

## 验收

自动测试覆盖性别与内置资源绑定、旧字段默认值、上传格式/大小/所有权、图库、引用删除保护、同房间图片读取、越权写入拒绝、外观幂等重试/并发版本冲突、HTTP/房间投影、裁切保存、取消/失败保留与刷新恢复。

浏览器使用独立固定训练场夹具：旧角色未设定 → 选女性战士 → 保存 → 刷新；导入本地 WebP → 保存 → 刷新 → 战斗三处私有图片加载；390px 无横向溢出；房主更换外观后访客战场无需手动刷新即更新。固定训练场不等于本轮新增模型整局试玩。

首批历史工作证据见 workspace outputs/character-art-report.html：当时人类包前端相关 18 项 / 4 文件、后端立绘 9 项、lint/build 通过；浏览器检查 24 图及头像、总览筛选、390px、编辑器三页浏览及新增邪术师图保存刷新。后续各批已分别提交本地 Git，准确提交范围与验证结果见 character-art-production.md；没有将基础立绘专项测试等同于全量规则测试或模型整局试玩。

完整库目录校验固定九种族 × 十二职业 × 男女的 216 项矩阵，同时验证前后端目录、来源记录唯一性、原始 PNG 与 800×1200 WebP 可解码及 SHA-256。早期 26 张的来源清单补录现存原稿和 WebP 的哈希，不重写提示词或图片。新增种族逐图覆盖自动匹配、筛选选择、性别联动与保存重载。
