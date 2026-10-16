# 游戏声音素材与配乐清单

2026-10-16：配乐扩充为 **12 首不同作品，每组 4 首**，合计约 **22 分 42 秒、21.80 MB（20.79 MiB）**。加上三个采样音效，总体积 **21,813,718 字节**。原来的 `hub.mp3`、`explore.mp3`、`combat.mp3` 和三个音效保持原哈希；新增九首曲目，没有重复转码同一曲凑数量。

所有入库素材均从作者发布页或 Kenney 官方站取得，并逐项核对为 **CC0 1.0**。音频由项目本地托管，没有播放时的外站依赖，也没有增加音频生成 API。中文曲名是游戏内展示名，原作标题和作者保留如下。

## 配乐

以下文件均在 `frontend/public/audio/music/`。

| 分组 | 展示名 | 文件 | 时长 | 作者 | 原作与授权页面 |
| --- | --- | --- | --- | --- | --- |
| 城镇与酒馆 | 旅途的起点 | `hub.mp3` | 01:37 | cynicmusic | [Town Theme RPG](https://opengameart.org/content/town-theme-rpg) |
| 城镇与酒馆 | 古塔旅店 | `hub-old-tower-inn.mp3` | 01:45 | RandomMind | [The Old Tower Inn](https://opengameart.org/content/medieval-the-old-tower-inn) |
| 城镇与酒馆 | 热闹的酒馆 | `hub-crowded-pub.mp3` | 00:34 | Bobjt | [Crowded Pub (2025)](https://opengameart.org/content/crowded-pub) |
| 城镇与酒馆 | 魔瓶小镇 | `hub-magic-bottle-town.mp3` | 01:44 | Ragnar Random | [The Town Where I Got the Magic Bottle](https://opengameart.org/content/orchestral-and-world-music-pack) |
| 旅途与地下城 | 踏上冒险 | `explore.mp3` | 01:49 | Ragnar Random | [Youthful Elf Seeking Adventure](https://opengameart.org/content/orchestral-and-world-music-pack) |
| 旅途与地下城 | 古道远行 | `explore-medieval-road.mp3` | 03:56 | RandomMind | [Medieval: Exploration](https://opengameart.org/content/medieval-exploration) |
| 旅途与地下城 | 迷宫深处 | `explore-great-labyrinth.mp3` | 02:12 | MintoDog | [Great Labyrinth (Orchestral dungeon music)](https://opengameart.org/content/great-labyrinthorchestral-dungeon-music) |
| 旅途与地下城 | 遗迹回响 | `explore-qetzyl-dungeon.mp3` | 03:02 | Ragnar Random | [Dungeon of Qetzyl](https://opengameart.org/content/orchestral-and-world-music-pack) |
| 交锋与决战 | 希望之战 | `combat.mp3` | 01:09 | MintoDog | [Hope (Orchestral battle music)](https://opengameart.org/content/hopeorchestral-battle-music) |
| 交锋与决战 | 迎敌 | `combat-battle-theme-a.mp3` | 01:35 | cynicmusic | [Battle Theme A](https://opengameart.org/content/battle-theme-a) |
| 交锋与决战 | 背水一战 | `combat-final-battle.mp3` | 02:25 | skrjablin | [The Final Battle](https://opengameart.org/content/the-final-battle) |
| 交锋与决战 | 刀锋交错 | `combat-samurai-clash.mp3` | 00:48 | Ragnar Random | [Samurai Eats Ninja for Breakfast](https://opengameart.org/content/orchestral-and-world-music-pack) |

分组依据作者作品描述、标签与原作主题：大厅组包含民谣旅店、酒馆舞曲和城镇音乐；探索组包含行旅民谣、管弦地下城和世界音乐；战斗组包含明亮管弦、弦乐与号角、戏剧性决战及东方题材世界音乐。它们是不同创作者的不同作品，不能据此称为一套原创统一配器的游戏原声；完整主观试听与场景适配仍可依据试玩反馈继续调整。

## 采样音效

| 用途 | 本地文件 | 原文件 / 作者 | 授权页面 |
| --- | --- | --- | --- |
| 按钮点击 | `audio/sfx/click.mp3` | Interface Sounds：`Audio/click_001.ogg` / Kenney | [官方素材页](https://kenney.nl/assets/interface-sounds) |
| 命中 | `audio/sfx/hit.mp3` | RPG Audio：`Audio/chop.ogg` / Kenney Vleugels | [官方素材页](https://kenney.nl/assets/rpg-audio) |
| 挥空 | `audio/sfx/miss.mp3` | RPG Audio：`Audio/knifeSlice.ogg` / Kenney Vleugels | [官方素材页](https://kenney.nl/assets/rpg-audio) |

## 授权与处理证据

- [`manifest.json`](../frontend/public/audio/manifest.json) 保存全部 15 个文件的作者、精确下载地址、原文件名、源/产物 SHA256、大小、声道、响度和处理参数。
- [`music-source-evidence.json`](../frontend/public/audio/music-source-evidence.json) 记录新增九首曲目所依据的七个作者页面、许可检查与 HTML 快照哈希；[`music-credits.txt`](../frontend/public/audio/music-credits.txt) 为可随站点访问的署名清单。
- [CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/) 完整文本及 Kenney 原包许可随素材保存。本清单不改变此前骰子音频的来源或授权。
- 原文件、来源 HTML、完整解码日志、首尾波形数据与图表保存在工作区 `work/audio-assets-20261016/` 及其 `expansion/` 子目录；没有整包加入仓库。

BGM 保留完整曲长，转为 44.1 kHz、128 kbps、双声道 MP3；短音效为 44.1 kHz、64 kbps、单声道 MP3。只做转码、固定增益和音效声道转换，没有剪掉乐段或添加音乐，也没有压平动态。转换工具是工作区隔离安装的 imageio-ffmpeg 0.6.0 所带 FFmpeg 7.1，没有修改项目依赖。

## 响度与文件校验

12 首音乐成品综合响度在 **-22.4 至 -22.5 LUFS**。播放音量再由用户设置控制。FFmpeg 对成品完整解码所得真峰值如下：

| 文件 | 综合响度 | 真峰值 |
| --- | --- | --- |
| `hub.mp3` | -22.4 LUFS | -9.4 dBFS |
| `hub-old-tower-inn.mp3` | -22.4 LUFS | -7.3 dBFS |
| `hub-crowded-pub.mp3` | -22.5 LUFS | -8.7 dBFS |
| `hub-magic-bottle-town.mp3` | -22.4 LUFS | -9.2 dBFS |
| `explore.mp3` | -22.5 LUFS | -9.0 dBFS |
| `explore-medieval-road.mp3` | -22.5 LUFS | -4.0 dBFS |
| `explore-great-labyrinth.mp3` | -22.5 LUFS | -11.4 dBFS |
| `explore-qetzyl-dungeon.mp3` | -22.5 LUFS | -1.9 dBFS |
| `combat.mp3` | -22.4 LUFS | -13.0 dBFS |
| `combat-battle-theme-a.mp3` | -22.4 LUFS | -12.2 dBFS |
| `combat-final-battle.mp3` | -22.4 LUFS | -8.6 dBFS |
| `combat-samurai-clash.mp3` | -22.4 LUFS | -9.1 dBFS |

《遗迹回响》保留较宽动态，最大真峰值为 -1.9 dBFS；所有成品峰值均低于 0 dBFS。三个音效峰值分别为 -7.9、-7.6、-7.3 dBFS。文件容器时长包含 MP3 编码延迟或填充，不用于精确节拍同步。

新增九首全部完成：完整解码、唯一源/产物哈希检查、响度/峰值检查，以及源文件与成品的前两秒/后两秒波形比对。比对图为工作区 `work/audio-assets-20261016/expansion/boundary-waveforms.png`；原始统计在同目录 `verification.json`。波形显示首尾形状随固定增益保留，不代表已完成主观音质试听。

## 换曲与循环边界

- 原 `combat`（Hope）、《迷宫深处》《热闹的酒馆》的作者描述为可循环。
- 《背水一战》的作者明确说明循环有可听停顿。
- 《古塔旅店》采用完整歌曲版本，保留引入与安静结尾；没有采用另一个短循环 WAV。
- 其余曲目保留原曲结构和尾部。它们可以作为歌单曲目正常切换，不宣传所有浏览器中的无缝循环。MP3 转码与浏览器本身也可能带来短间隙。
- 音乐播放、换曲、淡变、前后台恢复和浏览器兼容属于播放器验收；本文件只记录素材核验，不将解码通过当成浏览器或线上发布成功。

以后换曲或扩充音效，继续逐项保存作者、作品页、下载链接、授权、处理参数与产物哈希，不以“免费网站”的站点名称替代具体素材许可。
