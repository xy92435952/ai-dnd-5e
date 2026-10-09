# 现成怪物美术来源调研

## 后续选型结果（2026-10-09）

已实际取得并检查下面六张 Wesnoth 原文件，固定上游版本 `9ec35a2f4cbaf036dedf9e96272a03387d7bc03a`，直接读取 EXIF 中的 Artist / Copyright。上游 [2024 年的元数据迁移提交](https://github.com/wesnoth/wesnoth/commit/033012219e737f8c1bca288e16700a8795e67117) 说明图像版权信息已从 copyrights.csv 迁移到 EXIF，不能只查 CSV 判定缺少作者。

| 候选 | 像素 | 文件内作者 | 文件内许可 |
| --- | --- | --- | --- |
| 哥布林 spearman | 500×400 | bera(Bora Orcal); Kathrin Polikeit(Kitty) | GNU GPL v2+ |
| 骷髅 skeleton | 400×400 | Chris Wilson(Valkier) | GNU GPL v2+ |
| 僵尸 walking-corpse | 400×400 | doofus-01 | GNU GPL v2+ |
| 狼 wolf-dark | 450×450 | doofus-01 | CC BY-SA 4.0 |
| 巨鼠 giant-rat | 400×200 | ZygoUgo | GNU GPL v2+ |
| 巨蜘蛛 giant-spider | 500×400 | unknown（上游未标具体作者） | CC0 |

视觉判断：这些图片有可用价值，但像素尺寸、透明留白和绘画笔触差别较大；哥布林等造型也带有原游戏特色。为了让默认库和已有 24 张冒险者统一，本项目这一轮制作独立原创的 24 类常见遭遇 + 12 种 NPC 身份，共 36 张基础图。没有将上述图片输入 image_gen，没有以改画方式消除来源许可。

六张原文件、SHA-256、EXIF、固定来源和许可文本保留在 workspace `outputs/wesnoth-art-review/` 作为独立选型资料；项目默认包不含这些外部图片。默认包与后续绑定范围见 [world-art-library.md](world-art-library.md)。下文保留此前来源调查及后续引入外部素材的方法。

以下保留 2026-10-09 初查记录：目标是能用于本项目角色卡、头像、棋子的常见怪物素材，初始方案为优先筛选 Wesnoth，再用逐件授权明确的 OpenGameArt 资源补缺。六张候选的后续下载与核对结果以上文为准；其余仅为候选，尚未纳入发行包。

## 来源比较

| 来源 | 已核对内容 | 授权与接入判断 | 适配方向 |
| --- | --- | --- | --- |
| [The Battle for Wesnoth](https://github.com/wesnoth/wesnoth/tree/master/data/core/images/portraits) | 官方源码含哥布林、兽人、巨魔、狼、不死生物和 monsters 目录；已核对文件名包含巨鼠、巨蜘蛛、蝙蝠、熊、野猪、骷髅、僵尸、幽魂、食尸鬼、食人魔等 | 官方说明美术采用 GPL v2+ 或 CC BY-SA 4.0；不能把全库当 CC0。逐张核对版本、作者、许可，保存所需署名、许可与修改记录 | 最值得先做小批选型的完整怪物插画库 |
| [OpenGameArt：Orc Portrait](https://opengameart.org/content/orc-portrait) | pauliuw 的兽人肖像，多色版本与源文件 | 该条目明确标 CC0；仍记录作者与原链接。此授权不能推广到站内其他素材 | 兽人单体候选 |
| [OpenGameArt：RPG Fantasy icons portraits](https://opengameart.org/content/rpg-fantasy-icons-portraits-monsters-heroes-vampires) | Pan długa ryba / Sons of Welder 的 27 个图标样包，含角色、怪物及技能，64/128px JPG | 该样包标 CC0；关联付费包需单独核对，不能继承样包授权 | 适合小头像，分辨率不足以充当大立绘 |
| [Forgotten Adventures Tokens Library](https://www.forgotten-adventures.net/product/tokens/tokens-library/) | 面向 VTT 的怪物/人物俯视棋子库 | FAQ 明确限制原图重分发及嵌入 VTT、游戏等软件；一般商用许可也不能直接推定覆盖软件内置，需另谈明确授权 | 玩家依许可自行导入；不直接随本项目分发 |
| [2-Minute Tabletop Token Collections](https://2minutetabletop.com/token-collections/) | 大量手绘数字棋子 | 免费 PWYW 基础内容通常 CC BY-NC 4.0；高级包、冒险与 creature tokens 有另外限制。逐件核对，不能把站内素材统一认作免费可商用 | 私人跑团导入/风格参考；不作为当前默认分发库 |
| [OpenGameArt：50+ Monsters Pack 2D](https://opengameart.org/content/50-monsters-pack-2d) | isaiah658 的 56 种怪物、64×64 正背面像素图 | 条目标 CC0，含两种衍生设计的来源说明 | 像素风备用，和当前人物立绘风格差异大 |

授权依据：[Wesnoth 官方版权说明](https://wiki.wesnoth.org/Wesnoth%3ACopyrights)、[Wesnoth 作者表](https://wiki.wesnoth.org/Credits)、[Forgotten Adventures FAQ](https://www.forgotten-adventures.net/info/)、[2-Minute Tabletop 授权说明](https://2minutetabletop.com/faq/license-and-attribution/)。其他单件许可直接见各素材条目。

## Wesnoth 的具体候选

初查时通过官方 GitHub 目录核对了下列文件存在；其中六张现已完成文件内作者/许可核对及画风比较，见文首。其余尚未逐图验收。

| 本项目目标 | 官方资源目录 / 文件 |
| --- | --- |
| 巨鼠、巨蜘蛛、蝙蝠、熊、野猪、食人魔 | `data/core/images/portraits/monsters/{giant-rat,giant-spider,bat,bear,woodland_boar,ogre}.webp` |
| 骷髅、僵尸、幽魂、食尸鬼 | `data/core/images/portraits/undead/{skeleton,walking-corpse,ghost,ghoul}.webp` |
| 哥布林 | `data/core/images/portraits/goblins/spearman.webp` |
| 狼、恐狼外观候选 | `data/core/images/portraits/wolves/{wolf-dark,wolf-great}.webp` |

源图库有自己的世界设定，映射到 D&D 时只采用外观，不导入其单位规则；不能把某张大狼图当成已经确认的 D&D 恐狼官方美术。

## 外部素材引入流程（初查方案）

1. 先从待办中的哥布林、骷髅、僵尸、狼、巨鼠、巨蜘蛛选 6 张候选，完成逐件许可和作者记录，再判断是否与当前手绘人物包协调。
2. 为入选图片建立独立 monster 目录与授权清单：原始来源、固定版本、作者、许可证、原图哈希、加工记录、允许分发范围。
3. WebP 只做尺寸、留白和裁切适配。需要改画风时优先另找适配资源或生成原创图，不把来源不明图片重新绘制后当作免授权资产。
4. 模组作者显式指定 `monster_art_id`，服务端验证已知目录并只投影玩家已公开看到的资源；未知怪物继续通用敌方徽章。
5. 按大立绘、头像、棋子三个尺寸验收；联网玩家应看到同一公开图片，且不能从网络资源请求窥见未揭示敌人。

本轮没有购买素材或联系作者。当前本地内置交付包含独立 image_gen 生成的人类 24 张和怪物/NPC 36 张；另有六张 Wesnoth 原图构成独立选型资料，保持逐件署名和许可。
