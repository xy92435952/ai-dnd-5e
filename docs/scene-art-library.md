# 通用场景美术库

日期：2026-10-09。两批共九类素材已接入实际冒险页面，支持单人和多人。使用内置 image_gen 生成，没有新增外部生图服务或修改叙事模型配置。主页「场景素材」打开 `/scene-art`，可预览、选图并复制作者配置。

## 第二批：六类常用环境

角色资源入口位于素材库右上方「角色与棋子」，用法与重设计方向见 [角色与棋子视觉层](token-art-library.md)。

`frontend/public/assets/scene-library-v2/` 新增 `tavern-v1`（酒馆）、`harbor-v1`（港口码头）、`room-v1`（普通室内）、`cave-v1`（自然洞穴）、`underground-v1`（地下通道）、`camp-v1`（野外营地）。每项保留 PNG 原图及 640/1280px WebP。自然洞穴与人工地下通道分别使用独立插画。

`manifest.json` 记录尺寸、字节数和原稿 SHA-256；`prompts.json` 保留本轮六个完整提示词与生成方式。workspace `outputs/scene-library-v2/` 及 zip 提供六张原稿、优化版本、提示词和可离线打开的素材预览；`outputs/scene-library-v2-report.html` 为本轮报告。

权威目录为 `backend/data/scene_art_catalog.json`；前端 `src/data/sceneArtCatalog.json` 和 `public/assets/scene-art-catalog.json` 是同步副本。扩展时同时维护导入校验与前端目录，后端测试会检查目录一致及 WebP 存在。编码与同步命令：`node scripts/prepare_scene_web_assets.mjs [包含 sharp 的 node_modules 路径] scene-library-v2`。

模组作者可以通过场景的可选 `visual.environment` 和 `visual.asset_id` 指定表现，格式与完整取值见 [作者模组说明](authored-modules.md#场景插画)。选图优先级：指定内置插画 → 明确环境 → 保守的公开地点名匹配 → 中性背景。支持明确禁用插画；不接受任意 URL。

后端按场景稳定编号或唯一完整名称关联配置，兼容旧图节点；每次仅向玩家暴露当前节点的配置。模型输出的美术字段不作为作者配置使用。场景切换时前端不会把旧节点的指定插画套用到新地点。视觉元数据不会写入作者模组的叙事检索文本。

本轮验证：全量前端 1,425 项 / 194 文件通过，后端相关 41 项通过，lint、生产构建、OpenAPI/types 与作者 JSON Schema 导出通过。实际浏览器检查九张图片加载、指定插画优先、按环境回退、中性背景、复制配置、主页入口、1280×720 / 390×844 布局；独立固定叙事存档验证作者指定酒馆，已有真实单人存档验证储物间自动匹配。多人双方快照一致与未到达地点配置隐藏由集成测试覆盖。本轮没有新增模型整局试玩或发布部署。

## 第一批资产

目录：`frontend/public/assets/scene-library-v1/`。

- `woodland-v1.png`：温带林地与空地。
- `settlement-v1.png`：石木聚落；图中的井和建筑不代表可交互对象。
- `stone-interior-v1.png`：石砌厅堂、拱廊和遗迹；不匹配自然洞穴。
- `manifest.json`：尺寸、SHA-256、适用范围、标签和公共路径。
- `prompts.json`：三个完整提示词，内置 image_gen 生成，无外部参考图输入。
- `*-640.webp`、`*-1280.webp`：游戏实际使用的响应式版本，每次显示一张匹配的底图。
- `index.html`、`preview.css`、`preview.js`：独立素材预览；可切换三张底图、中性兜底、日间/暮色/夜色色调、薄雾及窄幅裁切。

本地前端运行时可打开 `/assets/scene-library-v1/index.html` 查看原始素材。workspace `outputs/scene-library-v1/` 及 zip 保留准备阶段的离线交付；最新接入效果和验收范围见 `outputs/scene-art-integration-report.html`。

## 设计与使用约束

使用有笔触的奇幻插画，灰蓝、橄榄与土色配合轻暖色光照；无人物、文字和模组标识，使素材可在相符环境间复用。现有 `public/sprites/` 与 `public/textures/` 保留原样。

场景氛围与规则空间分开：图片不产生碰撞、遮挡、互动点或秘密。没有作者配置时，只使用公开的 `scene_vibe.location`，缺失时使用当前地点节点名，再回退 `current_scene`；不读取叙事正文、相邻地点或线索来猜背景。地点名称必须明确符合九类环境之一，沙漠、雪地、异界等不相符环境保留中性背景。石砌大厅外的草地也不会被当成大厅内部。

日夜色调只使用明确的 `time_of_day`，不会把累计经过分钟数当成一天中的时刻。色调叠加不能精确重绘光源；预览中的薄雾等选项仅用于检视表现。用户可隐藏插画，偏好保存在当前浏览器；图片加载失败后保留文字和中性底色。插画不接受鼠标事件，也不参与读屏内容。

三张原始 PNG 合计 8,567,503 字节，仍完整保留。640px WebP 单张 30,248–57,484 字节；1280px 单张 94,052–186,764 字节。浏览器通过 `srcset` 选择版本，原稿不会作为游戏首屏图片加载。再编码命令：`node scripts/prepare_scene_web_assets.mjs [包含 sharp 的 node_modules 路径]`。这批不覆盖所有模组、种族或环境，也不承担战术地图用途。

## 实际页面变化

- 处境区展示插画、地点、明确时段、目标进展和当前选择的行动角色。
- 队伍卡片使用已有职业徽记、实际等级与生命值，并展示真人/AI 控制者；高亮跟随选择的行动角色。
- 公开线索采用卡片及“新发现”标记；点击直接定位卷宗线索区，并保持隐藏线索过滤。线索/羁绊入口只查看已有记录，不自动调用 AI 生成日志。
- 统一叙事、选择、休息结果与队伍区域的色彩和边框。手机保持“前往行动”入口；减少动态效果的系统偏好可关闭过渡动画。

## 第一批历史验证

准备阶段已检查三张原图与预览。接入阶段在 1280×720 和 390×844 浏览器验收：独立固定叙事存档的林地背景、显示偏好刷新恢复、AI 队友切换、线索跳转、手机角色卡和行动定位；读取既有真实单人存档的目标完成/中性背景，以及多人房主和访客等待界面。390px 检查无横向溢出，访客行动选项保持禁用。截图位于 workspace `outputs/scene-art-integration-evidence/`。

全量前端 1,406 项 / 193 文件通过；随后增加线索定位与保守匹配边界修复，最终相关回归 44 项 / 4 文件通过（与全量有重叠，不相加）。Lint 和生产构建通过。本轮未修改后端规则，没有重新进行整局模型试玩。首次测试线索入口时发现沿用旧日志自动生成路径，已修正并验证后续打开不再触发生成。

## 平台参考

以下功能来自 2026-10-09 查阅的官方页面，借鉴方向是项目设计判断；未下载或复制这些平台的美术。

- [Alchemy RPG](https://alchemyrpg.com/)：官方强调场景组织与沉浸叙事。借鉴叙事界面如何围绕场景形成焦点。
- [Owlbear Rodeo](https://docs.owlbear.rodeo/docs/getting-started/)：地图、棋子、图像、绘图与迷雾，浏览器桌面/手机使用。借鉴简洁的地图和棋子操作。
- [Foundry VTT](https://foundryvtt.com/article/canvas-layers/)：背景、角色、素材、天气、光照等画布层。借鉴表现数据与规则数据分离。
- [Roll20](https://help.roll20.net/hc/en-us/articles/360039734913-Tabletop-Overview)：背景、棋子、卡牌等通用桌面元素。借鉴素材类型与模组内容解耦。
