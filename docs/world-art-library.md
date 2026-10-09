# 怪物与 NPC 基础立绘库
更新：2026-10-09。

已完成 **24 类常见遭遇 + 12 种 NPC 身份，共 36 张**，来源为内置 image_gen 的逐张独立生成。与现有人类 24 张合计 60 张，现已接入角色选图、公开 NPC 人物卡/对话、敌人检视、先攻与战斗棋子。NPC 每种身份先一张，不代表种族 × 性别变体已经补齐。

枭熊造型修订：以本项目旧稿为编辑输入，强化厚重肩背、低头逼近姿态、钩喙与长爪；同步调整头像裁切。稳定资源 ID 保留，catalog 标记 revision 2，提示词保存初稿历史与编辑输入哈希；旧图留在 workspace outputs/owlbear-revision/。

## 使用与文件
- 在「场景素材」或「角色与棋子」页进入「人物与生物」(`/world-art`)；可筛选、预览、选择配置用途、公开条件并复制作者 JSON。完整离线画册仍为 `/assets/world-library-v1/preview.html`。
- 分类筛选、中文/英文关键词搜索；点击图片看完整立绘和 88/56/32px 头像，切换关系边框，下载 WebP/PNG 或复制资源编号。
- 目录：`frontend/public/assets/world-library-v1/`。WebP 全部 800×1200，36 张合计 4,570,258 字节；原稿 1024×1536 PNG 位于 `originals/`。
- `catalog.json` 保存稳定 ID、种类、描述、推荐裁切、来源和 WebP SHA-256；`prompts.json` 保留全部原提示词，未输入外部参考图。
- 推荐裁切采用与角色头像相同的 object-position / transform-origin / scale 语义；人形强调面部，异形保留识别轮廓，动物逐图调整。不是预先破坏性裁剪图片。
- 修改目录后运行 `backend/.venv/Scripts/python.exe scripts/sync_world_art_catalog.py` 同步后端与前端目录，再运行 `scripts/build_world_art_preview.py` 重新生成总览。后端目录在启动时载入，更改后须重启；`sync_world_art_catalog.py --check` 检查副本一致性。
- workspace `outputs/world-art-library-v1.zip` 为完整离线包，解压打开 `preview.html`。PNG 原稿供后续加工，常规网页展示用 WebP。

## 已完成：常见遭遇 24 张
| 类型 | 稳定资源编号 |
| --- | --- |
| 哥布林 | `monster-goblin-v1` |
| 大地精 | `monster-hobgoblin-v1` |
| 熊地精 | `monster-bugbear-v1` |
| 狗头人 | `monster-kobold-v1` |
| 兽人 | `monster-orc-v1` |
| 豺狼人 | `monster-gnoll-v1` |
| 骷髅 | `monster-skeleton-v1` |
| 僵尸 | `monster-zombie-v1` |
| 食尸鬼 | `monster-ghoul-v1` |
| 幽魂 | `monster-ghost-v1` |
| 狼 | `monster-wolf-v1` |
| 恐狼 | `monster-dire-wolf-v1` |
| 巨鼠 | `monster-giant-rat-v1` |
| 巨蝙蝠 | `monster-giant-bat-v1` |
| 巨蜘蛛 | `monster-giant-spider-v1` |
| 棕熊 | `monster-brown-bear-v1` |
| 野猪 | `monster-boar-v1` |
| 食人魔 | `monster-ogre-v1` |
| 巨魔 | `monster-troll-v1` |
| 胶质方块 | `monster-gelatinous-cube-v1` |
| 拟形怪 | `monster-mimic-v1` |
| 枭熊 | `monster-owlbear-v1` |
| 盗匪 | `monster-bandit-v1` |
| 邪教徒 | `monster-cultist-v1` |

这是基础外观集合，不能视为 D&D 全怪物图鉴。狼人、吸血鬼、巨龙等尚无对应图；狼与恐狼也不能只凭立绘推断规则体型。

## 已完成：NPC 12 张
| 身份 | 稳定资源编号 |
| --- | --- |
| 城镇守卫 | `npc-guard-v1` |
| 酒馆老板 | `npc-innkeeper-v1` |
| 杂货商人 | `npc-merchant-v1` |
| 铁匠 | `npc-blacksmith-v1` |
| 神殿祭司 | `npc-priest-v1` |
| 学者 | `npc-scholar-v1` |
| 贵族 | `npc-noble-v1` |
| 猎人 | `npc-hunter-v1` |
| 水手 | `npc-sailor-v1` |
| 村民农夫 | `npc-farmer-v1` |
| 信使 | `npc-messenger-v1` |
| 佣兵 | `npc-mercenary-v1` |

本批包含六张女性、六张男性样板；铁匠为矮人、猎人为半精灵、农夫为半身人，其余以人类为主。装束只帮助识别场景用途，不授予职业、装备或法术。性别和种族最终应以作者显式数据为准，不从图像识别反写角色资料。

## 后续 TODO
### 接入正式游戏（已完成）
- [x] 作者字段为 `visual.asset_id`，NPC 以 `entity_id` 对应世界 NPC，怪物以 `id` 对应作者数值块。详见 [作者协议](authored-modules.md)。
- [x] 外观与实体可见性独立检查；`requires_fact` 必须已对当前玩家公开，真身图片、作者源 ID 与条件不会泄露给其他玩家。
- [x] NPC 人物卡/对话、敌人检视、先攻与棋子共用公开外观和推荐裁切，保留玩家自设优先。
- [x] HTTP、逐用户战斗广播、刷新、旧存档回退及双客户端实际更新通过；关系颜色仍由游戏状态驱动。
- [x] 玩家 appearance API 已扩展到 60 张内置资源；明确男女样板与性别联动，生物图保留角色身份设定。更换立绘不授予种族、职业或怪物能力。

旧模组缺少显式关联时仍显示通用徽章；不会根据敌人名字自动猜图。已有存档若作者元数据没有对应绑定，也不会被批量改写。本轮 UI 完整记录见 [收尾验收](ui-completion-goal.md)。

### 第二批常见敌人
- [ ] 暗影
- [ ] 幽灵（Specter，区别于本批 Ghost）
- [ ] 尸妖
- [ ] 怨魂
- [ ] 木乃伊
- [ ] 吸血鬼衍体
- [ ] 吸血鬼
- [ ] 狼人
- [ ] 小魔鬼
- [ ] 夸塞魔
- [ ] 地狱犬
- [ ] 石像鬼
- [ ] 活化盔甲
- [ ] 飞剑
- [ ] 巨蝎
- [ ] 巨蟒
- [ ] 鳄鱼
- [ ] 鹰身女妖
- [ ] 牛头人
- [ ] 蛇发女妖
- [ ] 火元素
- [ ] 水元素
- [ ] 土元素
- [ ] 风元素
- [ ] 红龙（先基础成年外观；后续按年龄段扩展）
- [ ] 绿龙（先基础成年外观；后续按年龄段扩展）

### NPC 扩充
- [ ] 现有 12 种身份补齐另一性别版本。
- [ ] 老年村民、孩童、乞者、医师、厨师、车夫、矿工、渔民。
- [ ] 城镇与野外常用身份增加精灵、侏儒、半兽人、龙裔、提夫林版本，按模组需要排序。
- [ ] 同一身份增加年龄、肤色、衣着与表情变体，重要剧情 NPC 支持独立自设。

## 现成素材选型
实际核对了 Wesnoth 六张候选的原文件、像素、EXIF 作者/许可与哈希，见 [来源调研](monster-art-sources.md)。其风格、构图和尺寸不统一，当前默认包采用独立生成；外部候选及许可资料单独保留在 workspace `outputs/wesnoth-art-review/`，没有混入默认包，也未用作 image_gen 输入。

## 验证范围
资产解码、尺寸、唯一 ID、提示词与文件覆盖、哈希及推荐裁切范围检查；预览脚本语法、前端 lint/build 和既有 TokenArtLibrary 专项回归。本批未修改后端规则或外观接口，也不包含新模型整局试玩。浏览器截图与最终检查记录位于 workspace `outputs/world-art-evidence/`。

