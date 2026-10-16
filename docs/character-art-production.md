# 基础角色立绘生产记录

范围是既定的 9 个基础种族 × 12 职业 × 男女各一张，共 216 张。以 [逐张 TODO](character-art-todo.md) 为完成数依据。新增图全部本地保存，不代表线上已经发布；不修改人物规则能力或既有玩家外观选择。

所有图使用内置 image_gen 独立生成。原始 PNG 保留于 frontend/public/assets/character-library-v1/originals/，发布版为同名 800×1200 WebP（Lanczos、质量 88）。各批 *-prompts.json 保存精确提示词、生成来源及 SHA256。完整图、88px 头像与 36px 棋子均人工检查后才计入完成；前后端 catalog 同步，外观 API 保存重载及自动匹配/筛选/性别联动通过专项回归。

## 2026-10-16：精灵武职批次

- 新增圣武士、野蛮人、游侠男女，共 6 张。累计 32/216，其中精灵 8/24，剩余 184 张。
- 成套图维持实用护甲与同等级覆盖，用板甲/象征纹章、皮毛/斧、披风/弓区分职业。长尖耳与精灵面部结构清楚；无文字、水印或额外人物。
- elf-martial-prompts.json 记录 6 次独立生成与原稿；未替换既有战士或人类图。
- 自动匹配继续优先种族/职业/性别，缺少的组合沿用既有人类回退。角色编辑器说明改为随目录长期补齐；总览新增种族筛选、动态计数和每批来源入口，精灵预览由目录生成。
- 后端角色外观专项 17 项通过；前端外观专项 16 项通过。浏览器实查 88px/36px 裁切无面部截断，种族与职业组合筛选显示 2/32 张。完整图已逐张审阅。
- 视觉证据位于 workspace outputs/character-art-production/elf-martial-top.jpg 与 elf-martial-bottom.jpg。本批未运行全量游戏测试、未部署、未改 API 配置或线上存档。

后续继续精灵其余职业，再按 TODO 顺序推进其他种族。每批先完成成对资源与接入验收，再更新完成数和提交。生成或验收受阻时保留精确断点，不把候选图计入完成。

## 2026-10-16：精灵游荡者、武僧与牧师

- 新增 6 张，累计 38/216，其中精灵 14/24，剩余 178 张。精确来源为 elf-agile-divine-prompts.json。
- 用贴身皮甲/盗贼工具、布衣/长棍、链甲/圣徽/盾分别表达职业；男女皆保留实用完整服装。独立逐张审阅完整图，浏览器确认 88px/36px 裁切的脸部未截断；证据为 workspace outputs/character-art-production/elf-agile.jpg、elf-divine.jpg。
- 外观 API 保存重载与目录专项 23 项、前端外观专项 22 项通过。增加成对覆盖及 TODO 已完成 ID 与真实目录一致检查；总览脚本自动生成各已覆盖种族的头像裁切页。
- 本批无规则、接口或数据库变更，未全量测试、未部署。

## 2026-10-16：精灵德鲁伊、吟游诗人与法师

- 新增 6 张，累计 44/216，其中精灵 20/24，剩余 172 张；来源记录为 elf-nature-arcane-prompts.json。
- 自然编织/木杖、旅行服/鲁特琴、长袍/书卷形成不同职业轮廓，装备与施法能力仍不由插画授予。完整图逐张复核，88px/36px 面部裁切通过；证据为 workspace outputs/character-art-production/elf-nature.jpg、elf-arcane.jpg。
- 后端外观专项 29 项、前端外观专项 28 项通过。44 张已登记图片全部解码/尺寸/来源哈希校验通过，WebP 合计 5,830,590 字节。自动匹配按钮明确显示种族、职业与性别。
- 无规则、接口或数据库变更，未全量测试、未部署。

## 2026-10-16：精灵术士与邪术师，精灵基础包完成

- 新增 4 张，精灵十二职业男女均齐备，共 24/24。人类与精灵累计 48/216，剩余 168 张；来源记录为 elf-pact-magic-prompts.json。
- 术士用旅行装和微弱掌光，邪术师用暗色外套、契约卷和护符区分；面部无遮挡，避免用夸张光效代替角色形象。完整图逐张审阅，浏览器 88px/36px 裁切通过，截图为 workspace outputs/character-art-production/elf-pact-magic.jpg。
- 后端外观专项 33 项、前端外观专项 32 项通过。48 张目录对应原稿与成品解码、尺寸、来源哈希校验通过，WebP 合计 6,241,934 字节。
- 下一种族为矮人，必须使用独立的矮壮成人比例，不能沿用精灵骨架。无规则、接口或数据库变更，未全量测试、未部署。

## 2026-10-16：矮人战士、圣武士与野蛮人

- 新增 6 张，累计 54/216，其中矮人 6/24，剩余 162 张。来源记录为 dwarf-martial-prompts.json；男战士全身初稿未采用，重新生成头至膝构图后归档。
- 宽肩厚胸、短粗四肢与成熟宽方面部构成独立矮人比例。男女维持相同实用覆盖；链甲钢肩甲、板甲纹章、厚布皮毛分别区分职业。完整图与浏览器 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/dwarf-martial-top.jpg、dwarf-martial-bottom.jpg。
- 后端外观专项 39 项、前端外观专项 38 项通过；54 张已登记图片的来源哈希、尺寸与解码校验通过。所有种族裁切页由同一预览脚本生成，无规则或数据库变更，未部署。

## 2026-10-16：矮人游侠、游荡者与武僧

- 新增 6 张，累计 60/216，其中矮人 12/24，剩余 156 张。来源记录为 dwarf-agile-prompts.json。
- 绿披风与弓、灰皮甲与工具袋、赭色训练服与长棍区分职业；继续宽厚短肢的成人比例。完整图和浏览器 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/dwarf-agile-top.jpg、dwarf-agile-bottom.jpg。
- 后端外观专项 45 项、前端外观专项 44 项通过；60 张目录图及原稿的解码、尺寸与来源哈希校验通过，WebP 合计 8,241,732 字节。未部署。

## 2026-10-16：矮人牧师、德鲁伊与吟游诗人

- 新增 6 张，累计 66/216，其中矮人 18/24，剩余 150 张；来源记录为 dwarf-divine-nature-prompts.json。
- 链甲圣徽、自然织物木杖、旅行服鲁特琴表达职业，保留成熟宽方面部、厚胸短肢与实用覆盖。逐张完整图审阅和浏览器 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/dwarf-divine-top.jpg、dwarf-divine-bottom.jpg。
- 后端外观专项 51 项、前端外观专项 50 项通过；66 张已登记资源解码、尺寸和来源哈希校验通过，WebP 合计 9,324,824 字节。本批无规则或数据库变更，未部署。

## 2026-10-16：矮人法师、术士与邪术师，矮人基础包完成

- 新增 6 张，矮人十二职业男女均齐备，共 24/24。人类、精灵与矮人累计 72/216，剩余 144 张；来源记录为 dwarf-arcane-prompts.json。
- 法师书卷、术士掌光和邪术师契约卷各有独立形象；体型保持矮壮，装备与掌光仅作视觉表达。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/dwarf-arcane-top.jpg、dwarf-arcane-bottom.jpg。
- 后端外观专项 57 项、前端外观专项 56 项通过；72 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 10,176,958 字节。下一种族为半身人，采用成熟圆颊与紧凑灵巧比例；未部署。

## 2026-10-16：半身人战士、圣武士与野蛮人

- 新增 6 张，累计 78/216，其中半身人 6/24，剩余 138 张；来源记录为 halfling-martial-prompts.json。
- 成熟圆颊、卷发、小圆耳与短巧四肢形成半身人形象，装甲、纹章和皮毛斧分别表达职业，男女覆盖一致。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/halfling-martial-top.jpg、halfling-martial-bottom.jpg。
- 后端外观专项 63 项、前端外观专项 62 项通过；78 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 11,073,388 字节。未部署。

## 2026-10-16：半身人游侠、游荡者与武僧

- 新增 6 张，累计 84/216，其中半身人 12/24，剩余 132 张；来源记录为 halfling-agile-prompts.json。
- 绿披风短弓、灰皮甲工具卷、赭色布衣木棍形成不同职业轮廓，保留成熟圆脸、自然卷发和灵巧的小体格。完整图与 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/halfling-agile-top.jpg、halfling-agile-bottom.jpg。
- 后端外观专项 69 项、前端外观专项 68 项通过；84 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 11,862,302 字节。未部署。

## 2026-10-16：半身人牧师、德鲁伊与吟游诗人

- 新增 6 张，累计 90/216，其中半身人 18/24，剩余 126 张；来源记录为 halfling-divine-nature-prompts.json。
- 链甲圣徽、植物编织木杖和小型鲁特琴对应三职业，保持成年面部与紧凑体格。完整图与 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/halfling-divine-top.jpg、halfling-divine-bottom.jpg。
- 后端外观专项 75 项、前端外观专项 74 项通过；90 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 12,772,436 字节。未部署。

## 2026-10-16：半身人法师、术士与邪术师，半身人基础包完成

- 新增 6 张，半身人十二职业男女均齐备，共 24/24。四个种族累计 96/216，剩余 120 张；来源记录为 halfling-arcane-prompts.json。
- 书卷、微弱掌光与封印契约对应三职业，保留成熟脸部与紧凑成人体格。逐张完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/halfling-arcane-top.jpg、halfling-arcane-bottom.jpg。
- 后端外观专项 81 项、前端外观专项 80 项通过；96 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 13,540,614 字节。下一种族为侏儒；未部署。

## 2026-10-16：侏儒战士、圣武士与野蛮人

- 新增 6 张，累计 102/216，其中侏儒 6/24，剩余 114 张；来源记录为 gnome-martial-prompts.json。
- 长鼻、短尖耳、成熟细纹与轻巧窄肩骨架形成独立侏儒比例，盔甲与皮毛均按小体格制作。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/gnome-martial-top.jpg、gnome-martial-bottom.jpg。
- 后端外观专项 87 项、前端外观专项 86 项通过；102 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 14,388,880 字节。未部署。

## 2026-10-16：侏儒游侠、游荡者与武僧

- 新增 6 张，累计 108/216，其中侏儒 12/24，剩余 108 张；来源记录为 gnome-agile-prompts.json。
- 轻型皮甲短弓、工具皮袋、布衣长棍对应三职业，保持侏儒长鼻、短尖耳、细骨架与成年面部。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/gnome-agile-top.jpg、gnome-agile-bottom.jpg。
- 后端外观专项 93 项、前端外观专项 92 项通过；108 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 15,248,926 字节。未部署。

## 2026-10-16：侏儒牧师、德鲁伊与吟游诗人

- 新增 6 张，累计 114/216，其中侏儒 18/24，剩余 102 张；来源记录为 gnome-divine-nature-prompts.json。
- 神圣罩袍、自然编织与小型琴分别表达职业，仍保持轻巧骨架、成熟长鼻与短尖耳。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/gnome-divine-top.jpg、gnome-divine-bottom.jpg。
- 后端外观专项 99 项、前端外观专项 98 项通过；114 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 16,194,444 字节。未部署。

## 2026-10-16：侏儒法师、术士与邪术师，侏儒基础包完成

- 新增 6 张，侏儒十二职业男女均齐备，共 24/24。五个种族累计 120/216，剩余 96 张；来源记录为 gnome-arcane-prompts.json。
- 书卷、掌中微光与契约卷区分三职业，所有角色保持长鼻、轻巧骨架和成熟面部。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/gnome-arcane-top.jpg、gnome-arcane-bottom.jpg。
- 后端外观专项 105 项、前端外观专项 104 项通过；120 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 17,013,616 字节。下一种族为半精灵；未部署。

## 2026-10-16：半精灵战士、圣武士与野蛮人

- 新增 6 张，累计 126/216，其中半精灵 6/24，剩余 90 张；来源记录为 half-elf-martial-prompts.json。
- 较短尖耳与自然宽肩、较强下颌形成半精灵混合特征，三职业通过链甲、誓约罩袍和皮毛护具区分。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/half-elf-martial-top.jpg、half-elf-martial-bottom.jpg。
- 后端外观专项 111 项、前端外观专项 110 项通过；126 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 17,911,700 字节。未部署。

## 2026-10-16：半精灵游侠、游荡者与武僧

- 新增 6 张，累计 132/216，其中半精灵 12/24，剩余 84 张；来源记录为 half-elf-agile-prompts.json。
- 短尖耳与自然宽肩维持混合特征，森林皮甲、工具皮袋和布衣长棍区分职业。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/half-elf-agile-top.jpg、half-elf-agile-bottom.jpg。
- 后端外观专项 117 项、前端外观专项 116 项通过；132 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 18,661,942 字节。未部署。

## 2026-10-16：半精灵牧师、德鲁伊与吟游诗人

- 新增 6 张，累计 138/216，其中半精灵 18/24，剩余 78 张；来源记录为 half-elf-divine-nature-prompts.json。
- 实用链甲罩袍、自然编织和旅人鲁特琴分别表达职业。男德鲁伊耳部偏色版本弃用，重新生成自然肤色版本后验收。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/half-elf-divine-top.jpg、half-elf-divine-bottom.jpg。
- 后端外观专项 123 项、前端外观专项 122 项通过；138 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 19,529,324 字节。未部署。

## 2026-10-16：半精灵法师、术士与邪术师，半精灵基础包完成

- 新增 6 张，半精灵十二职业男女均齐备，共 24/24。六个种族累计 144/216，剩余 72 张；来源记录为 half-elf-arcane-prompts.json。
- 书卷、掌中微光和封缄契约区分三职业，保持短尖耳、自然下颌及成熟面部。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/half-elf-arcane-top.jpg、half-elf-arcane-bottom.jpg。
- 后端外观专项 129 项、前端外观专项 128 项通过；144 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 20,375,964 字节。下一种族为半兽人；未部署。

## 2026-10-16：半兽人战士、圣武士与野蛮人

- 新增 6 张，累计 150/216，其中半兽人 6/24，剩余 66 张；来源记录为 half-orc-martial-prompts.json。
- 宽下颌、小獠牙、厚颈与强壮肩臂体现半兽人体貌，表情中立可靠，男女装备覆盖一致。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/half-orc-martial-top.jpg、half-orc-martial-bottom.jpg。
- 后端外观专项 135 项、前端外观专项 134 项通过；150 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 21,287,652 字节。未部署。

## 2026-10-16：半兽人游侠、游荡者与武僧

- 新增 6 张，累计 156/216，其中半兽人 12/24，剩余 60 张；来源记录为 half-orc-agile-prompts.json。
- 短弓皮甲、工具袋和布衣长棍区分职业；灰绿肤色、宽下颌、粗颈与小獠牙保持一致，男女都是强壮成人体型。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/half-orc-agile-top.jpg、half-orc-agile-bottom.jpg。
- 后端外观专项 141 项、前端外观专项 140 项通过；156 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 22,073,994 字节。未部署。

## 2026-10-16：半兽人牧师、德鲁伊与吟游诗人

- 新增 6 张，累计 162/216，其中半兽人 18/24，剩余 54 张；来源记录为 half-orc-divine-nature-prompts.json。
- 链甲罩袍与盾锤、草药木杖、旅人鲁特琴分别表达职业，宽下颌和小獠牙保持清晰。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/half-orc-divine-top.jpg、half-orc-divine-bottom.jpg。
- 后端外观专项 147 项、前端外观专项 146 项通过；162 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 22,976,950 字节。未部署。

## 2026-10-16：半兽人法师、术士与邪术师，半兽人基础包完成

- 新增 6 张，半兽人十二职业男女均齐备，共 24/24。七个种族累计 168/216，剩余 48 张；来源记录为 half-orc-arcane-prompts.json。
- 法系人物仍保留粗颈、宽下颌、小獠牙及成年表情，书卷、微光和封缄契约区分职业。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/half-orc-arcane-top.jpg、half-orc-arcane-bottom.jpg。
- 后端外观专项 153 项、前端外观专项 152 项通过；168 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 23,747,890 字节。下一种族为龙裔；未部署。

## 2026-10-16：龙裔战士、圣武士与野蛮人

- 新增 6 张，累计 174/216，其中龙裔 6/24，剩余 42 张；来源记录为 dragonborn-martial-prompts.json。
- 独立龙形头骨、长口鼻、鳞片与角冠，无尾无翼；装备按直立强壮体格制作。角冠完整在画内，头像和棋子中龙形轮廓清楚。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/dragonborn-martial-top.jpg、dragonborn-martial-bottom.jpg。
- 后端外观专项 159 项、前端外观专项 158 项通过；174 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 24,705,078 字节。未部署。

## 2026-10-16：龙裔游侠、游荡者与武僧

- 新增 6 张，累计 180/216，其中龙裔 12/24，剩余 36 张；来源记录为 dragonborn-agile-prompts.json。
- 角冠、长口鼻与鳞片持续独立设计，短弓皮甲、工具袋、布衣长棍区分职业。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/dragonborn-agile-top.jpg、dragonborn-agile-bottom.jpg。
- 后端外观专项 165 项、前端外观专项 164 项通过；180 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 25,552,982 字节。未部署。

## 2026-10-16：龙裔牧师、德鲁伊与吟游诗人

- 新增 6 张，累计 186/216，其中龙裔 18/24，剩余 30 张；来源记录为 dragonborn-divine-nature-prompts.json。
- 神术自然批扩大角冠顶边留白，男牧师首版因留白不足重生成；链甲盾锤、草药木杖和鲁特琴可读。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/dragonborn-divine-top.jpg、dragonborn-divine-bottom.jpg。
- 后端外观专项 171 项、前端外观专项 170 项通过；186 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 26,360,332 字节。未部署。

## 2026-10-16：龙裔法师、术士与邪术师，龙裔基础包完成

- 新增 6 张，龙裔十二职业男女均齐备，共 24/24。八个种族累计 192/216，剩余 24 张；来源记录为 dragonborn-arcane-prompts.json。
- 低角冠、鳞片口鼻与直立龙形体格保留，书卷、掌中微光和封缄契约区分职业。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/dragonborn-arcane-top.jpg、dragonborn-arcane-bottom.jpg。
- 后端外观专项 177 项、前端外观专项 176 项通过；192 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 27,100,340 字节。下一种族为提夫林；未部署。

## 2026-10-16：提夫林战士、圣武士与野蛮人

- 新增 6 张，累计 198/216，其中提夫林 6/24，剩余 18 张；来源记录为 tiefling-martial-prompts.json。
- 额角、尖耳、单尾与单色眼睛区分种族，采用成熟可靠冒险者气质；女战士重生成以修正眼睛。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/tiefling-martial-top.jpg、tiefling-martial-bottom.jpg。
- 后端外观专项 183 项、前端外观专项 182 项通过；198 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 27,944,624 字节。未部署。

## 2026-10-16：提夫林游侠、游荡者与武僧

- 新增 6 张，累计 204/216，其中提夫林 12/24，剩余 12 张；来源记录为 tiefling-agile-prompts.json。
- 游侠短弓、游荡者工具袋、武僧布衣长棍清楚，保持额角、单尾和金色眼睛；男武僧因构图过远、女武僧因明显瞳孔重生成后通过验收。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/tiefling-agile-top.jpg、tiefling-agile-bottom.jpg。
- 后端外观专项 189 项、前端外观专项 188 项通过；204 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 28,628,362 字节。未部署。

## 2026-10-16：提夫林牧师、德鲁伊与吟游诗人

- 新增 6 张，累计 210/216，其中提夫林 18/24，剩余 6 张；来源记录为 tiefling-divine-nature-prompts.json。
- 额角和单尾保留，盾锤罩袍、自然木杖草药、鲁特琴区分三职业，装备覆盖一致。完整图及 88px/36px 裁切通过，证据为 workspace outputs/character-art-production/tiefling-divine-top.jpg、tiefling-divine-bottom.jpg。
- 后端外观专项 195 项、前端外观专项 194 项通过；210 张已登记图片解码、尺寸与来源哈希校验通过，WebP 合计 29,402,612 字节。未部署。

## 2026-10-16：提夫林法师、术士与邪术师，216 张基础矩阵完成

- 最后一批新增 6 张，提夫林 24/24，九个基础种族全部达到 24/24，总计 216/216，无基础矩阵欠图。本轮相对起点 26 张新增 190 张，按成对小批次完成并分别提交本地 Git。
- 最后一批来源为 tiefling-arcane-prompts.json；书卷法杖、掌中微光、契约卷轴区分职业，保留额角、单尾、尖耳和单色金眼。完整图及 88px 头像、36px 棋子通过检查，证据为 workspace outputs/character-art-production/tiefling-arcane-top.jpg、tiefling-arcane-bottom.jpg。
- 216 份原始 PNG、216 份 800×1200 WebP 和 216 条精确提示词均齐全；PNG 与 WebP 各自 SHA-256 无重复。WebP 合计 30,045,652 字节（约 28.65 MiB）。早期 26 张清单仅补充现存文件哈希与身份元数据，原图与提示词保持不变。
- 目录回归固定九种族 × 十二职业 × 男女的预期矩阵，避免整个职业男女对缺失仍被通过；同时核对前后端目录、来源唯一性、TODO、身份字段、PNG/WebP 解码与哈希。后端外观专项 **201 项通过**（70.20 秒），前端外观专项 **200 项通过**（10.09 秒），前端生产构建通过。没有运行全量规则测试或模型整局试玩。
- 独立只读复核确认总览 216 张、各种族裁切页 24 张且十二职业成对，无漏项、重复项或未登记图片。浏览器依次选择提夫林、邪术师、女性，数量分别为 24、2、1；截图为 workspace outputs/character-art-production/complete-library-filter.jpg。
- 角色编辑器、图库说明和 TODO 已明确基础九种族完成；总览与种族页共用推荐裁切样式。自定义种族回退提示、子种族变体以及怪物/NPC 后续工作保留在独立待办中，不计入这 216 张。
- 本轮不推送、不部署，也未修改叙事/生图 API 配置或音频文件。父任务已另行部署固定版本 025971b（含前六种族 144 张）；后续半兽人、龙裔、提夫林共 72 张仍待未来发布。线上状态以发布记录为准。
