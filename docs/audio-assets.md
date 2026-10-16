# 第一批游戏声音素材

2026-10-16：为按钮、战斗反馈和奇幻 RPG 配乐准备的本地素材。全部从作者发布页或 Kenney 官方站取得，核对页面标注为 CC0 1.0；保留作者署名及来源。没有使用第三方热链，也没有增加音频生成 API。

## 文件与来源

| 游戏用途 | 本地路径（相对于 `frontend/public`） | 原作品 / 作者 | 来源 |
| --- | --- | --- | --- |
| 大厅、准备冒险 | `audio/music/hub.mp3` | Town Theme RPG / cynicmusic | [作品页](https://opengameart.org/content/town-theme-rpg) |
| 探索 | `audio/music/explore.mp3` | Youthful Elf Seeking Adventure / Ragnar Random | [Orchestral and World Music Pack](https://opengameart.org/content/orchestral-and-world-music-pack) |
| 战斗 | `audio/music/combat.mp3` | Hope (Orchestral battle music) / MintoDog | [作品页](https://opengameart.org/content/hopeorchestral-battle-music) |
| 按钮点击 | `audio/sfx/click.mp3` | Interface Sounds：`Audio/click_001.ogg` / Kenney | [官方素材页](https://kenney.nl/assets/interface-sounds) |
| 命中 | `audio/sfx/hit.mp3` | RPG Audio：`Audio/chop.ogg` / Kenney Vleugels | [官方素材页](https://kenney.nl/assets/rpg-audio) |
| 挥空 | `audio/sfx/miss.mp3` | RPG Audio：`Audio/knifeSlice.ogg` / Kenney Vleugels | [官方素材页](https://kenney.nl/assets/rpg-audio) |

精确下载链接、源文件和产物 SHA256、大小、处理参数见 [`frontend/public/audio/manifest.json`](../frontend/public/audio/manifest.json)。完整 CC0 文本及 Kenney 原包许可随素材保存；许可来源为 [CC0 1.0 Universal](https://creativecommons.org/publicdomain/zero/1.0/)。此清单只覆盖上表六个新文件，不改变已有骰子音频的来源或授权记录。

## 处理与体积

三首 BGM 保留整曲，统一转为 44.1 kHz、128 kbps、双声道 MP3；音效转为 44.1 kHz、64 kbps、单声道 MP3。只做转码、声道转换和固定增益调整，没有剪掉乐段或合成新的音乐。六个文件合计 **4,443,787 字节（约 4.24 MiB）**。原包、HTML 来源快照和检查日志保存在工作区 `work/audio-assets-20261016/`，未整包加入仓库。

原曲响度差异较大，因此先按约 -22 LUFS 对齐，再由播放器的音乐音量控制最终输出。FFmpeg 对成品完整解码的测量如下；短音效不以整曲 LUFS 评价：

| 文件 | 文件容器时长 | 成品综合响度 | 成品真峰值 |
| --- | --- | --- | --- |
| hub | 97.49 秒 | -22.4 LUFS | -9.4 dBFS |
| explore | 109.74 秒 | -22.5 LUFS | -9.0 dBFS |
| combat | 69.85 秒 | -22.4 LUFS | -13.0 dBFS |
| click | 0.13 秒 | 不适用 | -7.9 dBFS |
| hit | 0.29 秒 | 不适用 | -7.6 dBFS |
| miss | 0.63 秒 | 不适用 | -7.3 dBFS |

转换工具为工作区隔离安装的 imageio-ffmpeg 0.6.0 所带 FFmpeg 7.1，没有修改项目依赖。容器时长包含 MP3 编码延迟或填充，不用于精确节拍同步。

## 循环与验收边界

- `combat` 的作者明确标注可循环；转为 MP3 后，实际浏览器循环仍可能有短间隙。
- `hub` 保留原曲的引入和尾部淡出，重复时会有自然停顿。
- `explore` 保留整曲，来源没有明确的无缝循环保证。
- 音乐切换应由播放器淡入淡出。素材端没有强行拼接乐句，不将上述文件宣传为所有浏览器无缝循环。
- 六个成品均通过完整 FFmpeg 解码和响度、峰值检查；这不代替浏览器播放验收或最终主观听感调整。

后续如换曲或增添武器、法术音效，继续逐项记录作者、作品页、直接下载链接、授权、改动与产物哈希，不以“免费网站”的站点名替代具体素材许可。
