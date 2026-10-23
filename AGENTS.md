# AGENTS.md — AI 跑团平台项目档案

> 当前执行（2026-10-24，仅本地）：R0/R1有限验收已通过，R2的B05消除魔法已完成战场生物范围验收。逐法术实际环级、未知旧来源保留、目标侧结束、普通／两步／角色与敌方AI／准备施法、扣费与回执恢复已接通；前端显示费用风险及持久检定明细。最终后端21文件401项、前端230文件2159项、strict lint／build／OpenAPI113／types通过，契约无差异，证据见docs/dispel-magic-b05.md。物体／独立场景魔法／战外、独立来源时钟与额外可选检定仍为明确边界，不标RAW完整；下一步B06放逐，再B07目录与B08/B09。原完整战士及PHB／Xanathar／Tasha总目标未完成，Goal工具仍paused且无恢复操作；不部署、不改真人档/API配置。

> R1验收记录（2026-10-23，仅本地）：以docs/fighter-milestone-execution.md的R0→R1→R2→R3及B01–B09为有效清单。R0和R1本轮有限验收完成；B03/B04d/e逐能力证据见docs/fighter-r1-acceptance.md，70测试模块／1406项包含于全量通过部分。新增反击／指挥官突击巨武器逐骰选择、原请求／护卫／移动／传奇／主动未命中续行和最终回执；修复穿脱装备覆盖存档生命上限。后端同生产版本全量6500通过／1旧测试收集时钟失败／9 PostgreSQL环境跳过，修正测试后相关32项通过；生产未变，未再次整库重跑。前端230文件／2157项、strict lint/build/OpenAPI113/types通过，契约无差异。二维跳跃、感官差异与同名来源裁定仍为simplified；下一步B05驱散，再B06放逐、B07法术目录、B08/B09，不追随历史K尾项自动扩展。原完整战士Goal与PHB／Xanathar／Tasha总目标未完成，工具仍paused且无恢复操作；用户授权的本地工作继续，不虚报active，不部署或改真人档/API配置。

> 最新专项范围（2026-10-22用户确认）：PHB2014 + Xanathar + Tasha子职业与高环法术一起规划，共101子职业（40/31/30），含奇械师4专精。现有54选项仍需验收，缺47项；先继续当前Goal3.1及原Goal1–8，再按docs/dnd-complete-experience-program.md执行Goal9–13的可选规则、扩展职业、扩展法术和整体验收。当前Goal不能因范围扩大而提前完成；两书可选替代能力需独立保存，旧战役不自动改规则，仍仅本地工作。

> Goal 3.1增量K11b（2026-10-22，本地未部署）：机动攻击已接命中优势骰、伤害后受益角色持久移动/放弃、服务器路线预览、多人/AI控制交接和原回执恢复；最后一击延迟清理、斩击等待及哨兵跨移动方式停步接通。后端257及补验32（重叠）、前端194、strict lint/build/OpenAPI109/types通过。下一步佯攻攻击及其余4战技，了解敌人/AI主动战技与完整战士和后续子职高环仍待续，Goal active。

> Goal 3.1增量K11a（2026-10-22，本地未部署）：新增机动攻击所需独立半速反应移动执行器，逐格借机/危险/准备触发、停步、拖拽救援与事务回滚接通，普通移动池不变；修复显式0速度默认30。专项101及既有移动回归50通过，前端/契约未变沿用K10。尚未接机动攻击命中、同伴持久选择/HTTP/UI及多人回执，K11b必须继续；完整战士与后续子职高环Goal仍active。

> Goal 3.1增量K10（2026-10-22，本地未部署）：扰乱攻击绑定原命中/成长优势骰，其他攻击者一次优势、来源下一回合开始到期、武器/独立法术及特殊攻击消费接通。最终后端109、前端135/8及中文原因补验8、strict lint/build/OpenAPI108/types通过；原始夹具失败见专项文档。多束射线逐发、剩余6战技/了解敌人/AI主动战技及完整战士和后续子职高环仍待续，Goal active。

> Goal 3.1增量K9d（2026-10-22，本地未部署）：真人缴械绑定原命中/具体手持物品/力量豁免/成长优势骰，真实掉落与战斗地面拾取UI/HTTP接通；原请求恢复、双人豁免、绑定保护已验。后端最终147及修正后114/边界39、前端141/8、lint/build/OpenAPI108/types通过，原始失败见专项文档。AI/借机/准备战技、战后回收和完整战士/后续子职高环仍待续，Goal active。

> Goal 3.1增量K9c（2026-10-22，本地未部署）：敌人真实武器库存/攻击骰/换装成本/弹药、准备与借机触及接通；修正移动受伤被旧快照覆盖，保持原多重攻击槽位与断线资源。最终专项118、完整HTTP等174及身份补验62、前端39、OpenAPI107/types通过；原始失败见专项文档。缴械命中/地面UI、传奇等攻击依赖及完整战士/后续子职高环仍待续，Goal active。

> Goal 3.1增量K9b（2026-10-22，本地未部署）：角色攻击与预览按实际手持武器结算，普通徒手静态伤害、投掷身份及拿出/收起HTTP/UI/原请求恢复接通；物品交互不能经延迟刷新。最后HTTP193、路径132（重叠早期测试），前端67/4、lint/build/OpenAPI107/types通过，原始失败见专项文档。怪物武器映射、双手条件、缴械和完整战士/后续子职高环仍待续，Goal active。

> Goal 3.1增量K9a（2026-10-22，本地未部署）：新增物品独立编号/手持、拔出收起、落地拾取内部服务，召回地面绑定武器并同步战役版本，隐藏原始物品位置。后端相关104及最终68（重叠）、前端26、lint/build/OpenAPI/types通过；测试原始失败见专项文档。尚未接缴械伤害/豁免及物品UI/HTTP，真实手持攻击来源须先修正；完整战士及后续子职高环Goal active。

> Goal 3.1增量K8（2026-10-22，本地未部署）：推离绑定原武器攻击/力量豁免，0/5/10/15尺持久选择、棋盘碰撞、逐格危险、擒抱脱离和准备动作联动接通；声明二维取格与占位碰撞简化。后端相关109/100及最终40（重叠），前端123/6、lint/build/OpenAPI106/types通过；原始夹具失败见专项文档。环境不屈/怪物专注等通用缺口及AI主动战技仍待续，完整战士/后续子职高环Goal active。

> Goal 3.1增量K7（2026-10-22，本地未部署）：威吓绑定真实武器攻击/感知豁免/优势骰，恐惧独立来源、来源回合到期、视线内劣势及自然语言战技暂停接通。最终后端108及补验79（重叠），前端176/9、strict lint/build/OpenAPI106/types通过；原始夹具/文案失败保留于专项记录。完整感官/Fear再次豁免视线、AI主动战技及其余战士/后续子职高环仍待续，Goal active。

> Goal 3.1增量K6（2026-10-22，本地未部署）：挑衅真实武器命中/感知豁免/优势骰、按攻击目标施加劣势、来源回合到期与战后清理接通；同名效果最近有效来源是明确项目裁定。后端路径137、广回归188通过/5旧模拟失败并修正，最终相关63通过（重叠）；前端110/7、strict lint/build/OpenAPI106/types通过。AI主动战技及其余战士能力和后续子职高环仍待续，Goal active。

> Goal 3.1增量K5（2026-10-22，本地未部署）：绊摔接入原武器命中/伤害，非魔法豁免支持目标本人吟游激励→不屈的持久选择，原攻击回执同步与双人权限/提交恢复接通。修正测试夹具后后端121及最终104（重叠）、前端122/7、严格lint/build/OpenAPI106/types通过；AI主动战技、借机/准备及完整感官/多来源状态仍待续。完整战士及后续子职高环尚未完成，Goal active。

> Goal 3.1增量K4（本地未部署）：真人近战命中后横扫选择、单次优势骰/独立抗性/双目标HP和原回执恢复接通，命中待选择不可越过结算。后端139及最后20（重叠）、前端85/5、lint/build/OpenAPI106/types通过；隐形/盲选/自身及AI/借机/准备入口未纳入。完整战技/战士及后续子职业高环仍待续，Goal active。

> Goal 3.1增量K3a（本地未部署）：角色长柄武器触及接入AI同伴、准备攻击实际范围及玩家/同伴自动借机，预览显示触及与距离。后端89+HTTP34、前端68/3、lint/build通过，复用K3同schema契约。怪物不同攻击触及、准备条件固定5尺、借机武器选择及旧伤害表达式仍待续，Goal active。

> Goal 3.1增量K3（本地未部署）：攻击前精准/突刺绑定原两步攻击，单次触及、优势骰成长、暴击/抗性及弹药资源真实结算；UI选择与原请求恢复接通。修复首轮语法错误后后端136、前端70/5、lint/build/OpenAPI106/types通过。其他攻击/AI/借机/预览的触及距离及其余战技仍待续，Goal active。

> Goal 3.1增量K2（本地未部署）：振奋真实扣附赠动作/优势骰并赋予同伴临时HP；视觉或听觉条件、多人角色权限、战技绑定回执与刷新/战后重试接入。后端93及JSON补验25（重叠），前端77/8、lint/build/OpenAPI106/types通过。临时HP明确采用保留较高池、等值保留旧来源的游戏简化，目标自主选池及完整感官待续；不能标完整2014临时HP选择。K1追加动作如潮等待修复bbae453及90测试通过。其他战技与完整战士仍待推进，Goal active。

> Goal 3.1增量K1（本地未部署）：真人两步攻击未命中后可选择精准攻击，保留原d20，消耗一枚成长优势骰改判命中，不占反应；持久选择、原攻击回执更新、伤害继续、跨设备/丢响应恢复及角色权限已验。后端106及158（重叠）、前端111/8、严格lint/build/OpenAPI106/types通过。攻击前宣告、其他攻击入口及其余战技尚待后续K，Goal仍active。

> Goal 3.1增量J2（本地未部署）：16项战技目录、建角有限已学列表、7/10/15级一项替换、升级原选择幂等及战斗已学过滤已接入。后端207及最后HTTP6（重叠）、前端79/8、修复回调依赖后的严格lint/build/OpenAPI106/types通过。新maneuver_replacement缺省时从升级回执payload排除。旧独立战技入口未实现的9项暂时在扣费前拒绝，不能称16项真实执行完成；K必须按攻击/反应/移动事件接入并解除相应保护。完整战士及后续子职/高环仍待推进，Goal active。

> Goal 3.1增量J1（本地未部署）：战争学徒17种工匠工具在创建/升级选择并形成真实熟练；15级百折不挠在优势骰耗尽且掷新先攻时恢复1枚。开战、快照不重复恢复、工具别名/升级/休息相关后端148通过，前端19/2及lint通过，OpenAPI106无差异，复用I同实现build/types。战技执行和了解敌人仍待续，Goal保持active。

> Goal 3.1增量I（本地未部署）：已修正不屈优势/劣势下两骰一起重掷的错误，现在选择一颗、保留另一颗再比较；原选择断线恢复、唯一新骰动画和历史回执兼容已验。后端212、前端28、严格lint/build/OpenAPI106/types通过。准备动作、其他专注/环境豁免及完整战技/风格仍待续，Goal保持active。

> Goal 3.1增量H4（本地未部署）：共用受击流程的专注失败可等待不屈选择，保留已扣伤害并暂停AI后续攻击；防御反应→专注→伤后反应顺序、关联效果/准备法术清理、回执及事务恢复已接通。后端185及最终24（重叠）、前端61/4、lint/build/OpenAPI106/types通过。法术伤害、借机/移动等其他专注入口仍待接入。H4复核发现的两骰问题已由I纠正；Goal保持active。

> Goal 3.1增量H3（本地未部署）：AI主动伤害/控制法术保存已付费施法和逐目标豁免，在玩家选择不屈后继续原行动及回合末，不重新请求模型或再次扣费。反制放弃→不屈、多目标多人权限、两类提交故障和倒地后死亡豁免回合已验；敌方恢复信息及他人的不屈提示从快照隐藏。后端综合311通过/4测试预期失败，纠正倒地不能直接败北及快照字段预期后整份施法HTTP67通过；前端78/5通过。复用H2的lint/build和相同schema契约，无前端实现变化。准备动作、专注等豁免及完整战技仍待续，Goal保持active。

> Goal 3.1增量H2（本地未部署）：真人施法的首次豁免可持久等待目标玩家选择不屈，普通确认/快捷入口、瞬发付费快照、先吟游激励再不屈、多目标依次选择和自身范围豁免已接通。完成目标选择前不施加伤害/控制，施法资源只扣一次；独立角色回执、战后重放及事务失败恢复已验。最终后端239、前端58/4、严格lint/build/OpenAPI106/types通过。敌方AI主动施法、准备动作施法、专注等入口尚待接入；范围法术通用目标收集仍有只结算所选目标/AI侧别与数量限制，须后续修正。战士Goal仍active，不能标完整。

> Goal 3.1后续增量H1：AI队友/具战士等级敌人的法术豁免自动不屈接入普通/直接/两步/AI伤害及控制分支；范围AI保留各目标豁免，抵抗控制后的资源消耗也标记保存。后端141、前端56/3通过，schema无变更；真人首次法术豁免的暂停恢复尚待接入，不能据此称完整不屈或关闭Goal。未部署。

> 完整子职业/高环专项 Goal 3.1 已推进到增量G（2026-10-21，本地未部署）：A–E含冠军/额外动作、第三施法者学习、战争魔法/奥能打击/冲锋、真实物品武器绑定；F–G含不屈资源、死亡和回合末持续效果豁免的持久选择。回合末选择保存完整阶段与原请求，暂停倒计时和回合推进；资源/效果/回执同事务，支持连续选择和断线重放，AI自动使用。G后端258及最后76（重叠）、前端71/5、lint/build/OpenAPI106/types通过。法术首次豁免、专注、环境/特殊能力、完整战技及部分风格仍未完成；Goal保持active，子职业完整支持仍不可标记。详见docs/dnd-complete-experience-program.md。

> 完整子职业/高环专项 Goal 3.1 增量A（2026-10-21，本地未部署）：动作如潮前/中/后启用与额外动作排队，冠军7级检定/先攻、10级第二风格选择与数值合并、18级回合生存恢复及日志；旧缓存读取、重复请求、刷新与休息边界验证。后端344、前端179/7、lint/build/OpenAPI104/types通过。战士Goal仍active，不屈、跳跃、风格适用条件、完整战技和奥法骑士待续；不得据此标完整子职。详见docs/dnd-complete-experience-program.md。

> D&D 2014 核心体验五阶段完成（2026-10-21，本地未部署）：支持清单、核心法术、十二职业1–5级代表构筑、四种野性形态/两项超魔、救援撤离与原请求恢复完成；最终补齐原地移动版本一致和救援占手。后端串行全量2599通过/9个PG环境跳过，前端1766/213、lint/build/OpenAPI104/types通过；最后相关72与WS65（重叠），单人/两人连续HTTP、桌面/390px生产组件已验。真实模型4场景5次调用中1次截断、失败场景复测成功，保留原始失败及能力译名问题；一次全量WS握手1秒超时在整组及最终全量未复现，未放宽等待。无迁移、未改线上/真人档/API配置；完整长尾规则与发布PG/公网门禁仍在边界外。详见docs/dnd-experience-program.md及workspace outputs/dnd-experience-20261021/goal5。

> D&D 2014 核心体验 Goal 4（2026-10-21，本地未部署）：显式简化救援拖拽、空手/体型/动作/双倍移动及伤员路线/落点伤害、救援者倒地中断；稳定伤员可随同伴撤离。移动与救援原请求幂等/刷新恢复、最新快照优先、当前控制者校验。后端专项64及最后46（重叠）、前端99、lint/build/OpenAPI104/types通过；详情及限制 docs/dnd-experience-program.md。

> D&D 2014 核心体验 Goal 3（2026-10-21，本地未部署）：四种陆地野性变身的选择/生命/天生攻击/移动与施法约束；术士瞬发和延时、术法点确认消耗/长休恢复；职业能力幂等与前端原请求恢复。十二职业1–5级代表构筑实际创建升级/战斗及生产休息结算通过。后端最终221、前端83、lint/build/OpenAPI104/types通过，组件桌面/390px已验。长尾限制及原始失败见 docs/dnd-experience-program.md。

> D&D 2014 核心体验专项 Goal 2（2026-10-21，本地未部署）：睡眠生命池/敌我范围/免疫/唤醒、迷踪步选点和占位遮挡、救死扶伤稳定；玩家/AI 共用执行，控制结束回合再次豁免接入真实 DC，附赠施法限制、失效落点取消和基本动作回执。后端专项178、前端48、lint/build/OpenAPI104路径/types通过；生产组件桌面/390px选点已验。长尾/视野/材料及其他职业交互仍有限制，详见 docs/dnd-experience-program.md；未改线上或真人档。

> D&D 2014 核心体验专项 Goal 1（2026-10-21，本地未部署）：统一规则支持策略与类型契约；建角/备法/战斗说明简化、叙事和未支持范围，未实现法术在普通/直接/AI 入口扣费前拒绝，旧待处理请求可取消并重放。手机施法面板修复裁切。后端相关165通过，前端69及最终27（重叠）、lint/build/OpenAPI/types通过；生产组件桌面/390px夹具已验。后续四个 Goal 与验收标准见 docs/dnd-experience-program.md。未改真人存档或线上。

> AI 行为与提示词专项（2026-10-21，本地未部署）：增加最多12项服务器战术候选、六类可配置敌人动机及有限感知；模型仅选编号，超时沿用同池降级，紧急唯一候选免调用。修复倒地同伴上下文/救援、备法与移动预算、范围伤害几何、行动/附赠动作标记，脱离接战实际移动并重验准备动作。共享主持权威与真人决定权，按本地阶段调整写作重点，删除重复结算/职业冲突口令。后端全量2512通过/9 PostgreSQL环境跳过，专项65及最后候选/特殊能力26（重叠）；前端1755/211、lint/build/OpenAPI104路径/types通过。隔离单人/多人HTTP救援/退却/GET恢复/旧请求拒绝已验；15次真实模型调用13输出/2超时、另2次本地唯一候选，保留失败及叙事人工复核。无迁移/配置或真人存档修改，未承诺完整组合动作、寻路或2014全规则。详见docs/ai-behavior-specialization.md及workspace outputs/ai-behavior-20261021/。线上仍52a9cd7。

> 战斗体验专项（2026-10-21，本地未部署）：新增明确启用的坚守/撤离/先守后撤自动目标、成功失败/中止记录与奖励解锁防重；新增作者地形与四种棋盘主题、确认移动/路线成本和危险提示、短反馈、手机快捷栏，敌人同次决策考虑出口与地形。结果刷新和只读重试可恢复，移动 HTTP/WS 版本对齐。后端全量2486通过/9 PostgreSQL环境跳过，最后目标/地形/回合专项46；前端1755/211、最后布局专项12、strict lint/build/OpenAPI104路径/types通过。原始矿洞示例单人/双人规则模拟、隔离真实双WS重连及390px浏览器中断战后GET/重试/刷新一致已验；无模型调用、无迁移、未动线上/真人数据。目标失败不等于死亡，全队撤离要求原参与者清醒到位，危险仍沿用既有触发语义。报告 docs/combat-experience-specialization.md，证据 workspace outputs/combat-experience-20261020/。线上仍52a9cd7。

> 基础立绘全部上线（2026-10-19，`52a9cd7`，前版025971b）：新增半兽人、龙裔、提夫林72张，九种族×十二职业×男女共216张。后端外观201项、前端专项227/3、lint/build/OpenAPI104路径/types通过；服务器218项/1制作原稿审计留本地、独立PG seed/reset两次、结构校验通过。公网216图片哈希/尺寸/类型及全部新构建JS通过，本机另验新增72张；15音频哈希/分段、12音乐本机分段、test/test2登录及隔离QA双WSS通过。后端重启一次，无迁移/配置变更；12业务表切换前后摘要一致，8账号/4存档/7角色保留。备份before-portrait-52a9cd7，回退rollback-portrait-52a9cd7.sh；详见docs/portrait-release-20261019.md及workspace outputs/portrait-release-20261019/release-evidence.json。本轮无新生图/模型调用或浏览器视觉/真人跨设备复验。下方版本说明为历史记录。

> 配乐扩充已上线（2026-10-16，`025971b`，前版779d62b）：12首CC0配乐、三组随机轮播/手动换曲，媒体错误重试可重新加载；同步声音第一版、周末试玩准备及六种族144张基础立绘。后端2387/9本地PG跳过，前端1671/210、最终专项113/5、lint/build/契约通过；服务器258通过/1原稿审计留在本地（首轮失败保留），144运行图片/PG seed reset两次/结构/双WSS通过。公网登录、15音频完整哈希及分段/本机12音乐分段通过；12业务表切换前后摘要一致，8账号/4存档/7角色保留。初次切换前摘要字段错误自动恢复旧服务，修正后成功；共2次后端启停、无迁移/API配置变更。备份before-audio-025971b，回退rollback-audio-025971b.sh。公网大厅DOM可见新版，声音面板浏览器自动化超时；本地桌面/390px三场景播放切歌通过，无主观或真实手机验收。详见docs/audio-release-20261016.md及workspace outputs/audio-release-20261016/release-evidence.json；后续立绘提交未随本版发布。

> 游戏声音第一版（2026-10-16，本地未部署）：统一按钮音、确认后的攻击/暴击/挥空/法术/治疗和AI/多人实时战斗反馈，新增大厅/探索/战斗3首CC0配乐、淡变、独立音量/静音持久化、后台暂停。回执和revision缺口补日志静音，卸载后迟到声音丢弃，媒体错误/10秒超时可重试；不新增模型/API或更改规则状态。前端全量1568/210通过，最终专项180/13、strict lint/build/diff通过；IAB桌面/390px三场景配乐状态、设置保留与布局已验，未主观试听或跨设备音频实测。六素材4.24MiB，来源/许可见docs/audio-assets.md；实现和证据见docs/game-audio.md及workspace outputs/audio-20261016/。仅写隔离QA档，未改线上或真人数据。

> 周末试玩准备（2026-10-16，本地未部署）：优先项完成主响应同伴台词/缺答校验/日志可见性及私人入门冒险、战士/游荡者/牧师预设；三个长期方向增量为作者开局检查与未完成配图描述修订、只读目标进度、精灵战士男女立绘及背景技能别名修复。目标不自动结算；成功图片候选与完整规则覆盖仍待续作。后端全量2256通过/9本地PostgreSQL跳过，最终专项72；前端全量1520/207、最后专项47，lint/build/OpenAPI104路径/types通过。隔离浏览器空账号领取模板、预设保存到开局确认及两张精灵图裁切已验；两次真实模型探测含一次空输出、一次格式兼容后离线通过，不宣称服务商稳定或整局完成。无迁移、未改线上/真人档/API配置；线上仍以上次779d62b发布记录为准。本批详见 docs/weekend-prep-20261016.md、workspace outputs/weekend-prep-20261016/。用户安排周末真人试玩，问卷继续外部平台。

> 累计更新已上线（2026-10-16，`779d62b`，前版 `c87885d`）：包含主持编排、连续模拟修复及模型失败友好重试。最终后端2233通过/9 PostgreSQL本地跳过，前端1513/207；服务器专项79（含PostgreSQL）、独立库seed/reset两次、结构匹配通过。公开首页及7入口/冒险资源哈希、test/test2登录、test存档25条对话及11完成回执、隔离QA双WSS通过。后端重启一次、无迁移/API配置更改；重启前后9业务表内容摘要一致，8用户/4存档/7角色保留。备份 before-gameplay-779d62b/playtest.dump；回退 rollback-gameplay-779d62b.sh。未自动重写旧模组天气/历史事实，未进行本轮新模型整局、浏览器视觉或真人跨设备弱网复验。详见 docs/gameplay-release-20261016.md、workspace outputs/gameplay-release-20261016/release-evidence.json。下方“本地未部署”为各阶段历史状态。

> 模型失败友好重试（2026-10-16，本地未部署）：冒险玩家行动及检定续写明确失败后保留完整原请求，显示「重试这次行动」/「继续生成检定结果」卡片；同标签页刷新保留，连续失败仍可重试，不把技术错误写入剧情。手动重试先查回执，再沿用原角色/来源/编号；重试途中断网转回结果核对，已完成只读恢复、不重新掷骰。前端全量1513/207、专项72（包含于全量）、服务端恢复相关54、strict lint/build/OpenAPI/types通过，契约产物无差异。可控故障测试不等于中转站故障/浏览器视觉/公网弱网实测；未改线上、真人档或模型配置。详见 docs/model-response-retry.md、workspace outputs/model-retry-20261016/。

> 连续模拟问题修复（2026-10-16，本地未部署）：新增地点范围休息条件/事件，NPC 新事实须摘录当前叙事，摘要不新增履约；奖励池提示待领取并同步已关联任务，已完成任务的临时建议在后续行动后过期。NPC 稳定 ID/地点/战斗 HP 与 current_scene 对齐，先攻调整值展示修正；补休息回执上下文及摘要过期拒绝。后端全量2231通过/9 PostgreSQL环境跳过，最后建议过期保护后相关114通过（不与全量累加）；前端1502/207、lint/build/OpenAPI/types通过，契约产物无差异。独立新存档8次唯一真实行动完成室内休息、救援、陪同解释、领取20金币与摘要，另有原请求失败重试和完成重放；保留一次 JSON 解析失败及修复前休息误读。上轮 mira 为玩家重复 NPC 的判断已纠正，原本即同名船长。旧模组/存档的全局天气与历史错误事实未自动改写，S05同伴超时仍待处理；未动线上、API配置或真人档。详见 docs/simulation-fixes-20261016.md、workspace outputs/simulation-fixes-20261016/。

> 全面模拟验收（2026-10-16，运行时 fc736d3，本地未部署）：独立 SQLite/记忆库、3 临时账号、4 存档，通过真实 API/WS 和 gpt-6.1-sol 完成《雾港最后的灯火》单人闭环及战斗、AI 同伴、双人分支，共21次唯一冒险行动。后端2210通过/9 PostgreSQL环境跳过，前端1502/207通过，lint/build/OpenAPI/types通过且产物无差异；失败换路、奖励/成长防重复、检定/攻击重放、双人同意/权限、三次WS重连、HTTP中断后找回、4存档进程重启前后哈希一致已验。人工复核发现室内休息被全局浓雾事件阻断、NPC普通事实提前写履约、奖励文字早于实际领取、人物/地点多份状态不一致及附属模型超时降级；均未在本轮修复，不宣称玩法全面通过。只新增报告与证据，未改线上/真人档/API配置，无浏览器/跨设备/公网弱网/矿洞整局复验。详见 docs/comprehensive-simulation-20261016.md，workspace outputs/comprehensive-sim-20261016/。

> 主持编排续作（2026-10-16，本地未部署）：补准备法术/生命骰与当前行动者资源、队伍休息待确认上下文；短休恢复函数提取到 character_rest_resources，预览用隔离副本运行同一恢复逻辑，五函数 AST 对照一致、10组职业/等级与实际结算一致。简报只选已触发且角色可见的事件；战后目标、低消耗办法、安全选项与承诺两阶段策略完善。真实模型仍会给新地点配旧编号，新增明确移动时的 ID/名称一致性修复，并验证保存重载。后端全量2208/9 PostgreSQL环境跳过，随后最终专项83及验收脚本6通过；18次真实调用覆盖11类合成场景，保留错误回应与人工复核，不把结构通过当质量通过。前端休息/备法11项、lint/build通过，OpenAPI/types无差异；无迁移、无额外每轮模型调用，未改线上/真人档/API配置。完整证据见 docs/dm-gameplay-orchestration.md 和 workspace outputs/dm-gameplay-20261016/。

> AI 主持游玩编排专项（2026-10-15，本地未部署）：新增纯本地 director_layer，整理当轮阶段/已结算检定/真人决定权/公开任务与相关已知事实，无新增每轮模型调用；完善创意行动、失败换路、选择差异及目标遭遇的主持策略。修复稀疏更新覆盖任务状态/NPC关系、同伴关系单独更新漏存、职业资源未进入快照；新增精确承诺履约记录及摘要保留。异常/空叙事/续接要求重新掷骰不再成功写入记忆。自动回归与真实模型结果见 docs/dm-gameplay-orchestration.md、workspace outputs/dm-gameplay/；实测发现过度检定和提前履约，迭代后完成带路样本语义已人工复核，但请求承诺场景异常、安全观察最终复测超时仍未通过。不将格式断言当作语义验收，不宣称提速或完整玩法完成；线上仍为 c87885d，未改真人存档或 API 配置。

> 战斗专项优化已上线（2026-10-15，`c87885d`，前版20e3dda；健康200/6入口资源通过、后端未重启、无迁移）：技能先查看再明确执行，目标/资源动态预览、回合切换清理选择与重复确认保护；统一资源条、结束回合未用资源提醒、日志折叠全记录与最近反馈、精简视野/手机布局、中文与自订延迟规则说明。前端1502/207、专项88/10、lint/build/diff通过；未做本轮浏览器画面/真人弱网复验。新Goal创建被旧blocked Goal限制，未虚报旧Goal完成；本轮单独见 docs/combat-ui-specialization.md、workspace outputs/combat-ui/。

> 网络恢复加固已上线（2026-10-15）：`20e3dda`（前版8e2f2fb），健康200/6入口资源校验通过，后台未重启、无迁移。最终恢复专项89项和lint/build通过。：WS 15秒握手超时、45秒无回应重建、online/前台唤醒；冒险/房间/战斗读取暂时失败3–30秒退避，15秒读取超时。终止权限/登录/页面接管重试；自动恢复只GET，战斗不额外驱动AI。完整前端1495/207通过；最终专项、发布证据见 docs/network-resilience.md 和 workspace outputs/network-resilience/。服务器公开域名独立双WSS及3次重连通过，不等于真人设备弱网现场验收。

> 对话修复已上线（2026-10-14）：`8e2f2fb`（前版43942b5）；“继续”来源修正、断线GET自动核对、失败草稿刷新恢复、直接采用已确认快照。前端1487/207及最后恢复组件6项、后端权威检定12项、lint/build通过；首页/6资源哈希、健康200，后台未重启，无迁移。原请求精确重放验收25日志/版本12不变。回退 rollback-chatfix-8e2f2fb.sh，详情 docs/dialogue-delivery-recovery.md 和 workspace outputs/chat-recovery/。不声称原设备网络断开根因或画面已复验。

> 对话恢复修复（2026-10-14 晚，发布检查中）：普通“继续”误传 system_action、缺 resolution_id 导致后端400，改为human_input，未放宽检定授权。失败后 GET 自动核对已完成回执；未记录请求仍由用户点击沿原请求重试，未知结果须核对，不自动重发。失败/拒绝文字按用户+存档保留同标签页草稿，确认直接使用已取得的权威快照，避免额外联网失败。线上原完成请求指纹精确重放200，25条日志/版本12不变，无新模型调用；后端权威检定12项、初步前端56项通过。最终全量与上线以 docs/dialogue-delivery-recovery.md、workspace outputs/chat-recovery/ 为准；未证明旧499或未到达请求的网络根因。

> 生图格式修正已上线（2026-10-14 晚）：`43942b5`（前版 a15e841），补 response_format=b64_json；24 项回归通过。发布后实际适配器生图成功54.91秒、1536×1024、359434字节WebP。三次独立真实请求共两次成功，未写玩家图库/存档，无自动重试。新版后端重启一次、健康200、无迁移；备份 before-image-format-43942b5，回退 rollback-image-format-43942b5.sh。详见 docs/art-network-recovery.md、workspace outputs/image-gateway-retest-20261014/。

> 中转生图参数修正（2026-10-14 晚）：原参数实测 19.84 秒返回不含可用 base64，显式 response_format=b64_json 后 HTTP200、23.82 秒成功返回 1536×1024 WebP（259160字节）。已补该参数，provider/portrait/module-art 24 项回归通过。复测图片使用独立提示词，不写玩家存档或图库，服务商用量仍真实发生；发布与适配器路径复测以 workspace outputs/image-gateway-retest-20261014 证据为准。不能将此问题直接当作此前浏览器 Failed to fetch 的已证实根因。

> 图片修复已上线（2026-10-14）：代码 `a15e841`，上一版 `7b40f92`；首页及 6 个入口资源哈希/健康检查通过，后端未重启，无迁移。首轮因 Nginx 平滑重载返回旧版本头而自动回退，加入有界校验等待后发布通过。QA 上传图已清理，原立绘、3 存档和 5 角色保留；回退 `/opt/ai-trpg-playtest/rollback-artfix-a15e841.sh`，证据 `outputs/art-fetch-fix/deployment.json`（workspace）。

> 图片连接与导入修复（2026-10-14）：test 报 Failed to fetch、选文件前变灰。日志未见新的生图/上传 POST，不能归因服务商。前端增加请求超时/中文错误、状态 GET 退避恢复（不自动重发生成），图库读取与导入锁分离、明确文件入口与上传取消。全量 1477/207、lint/build 通过；本地代理线上 API 的实际文件选择/上传/图库已验，已有生成请求幂等重放 200、账本仍 21，无新生图调用。修正前版 .env 属主复制隐患；发布脚本保留属主并验证可读。详情 `docs/art-network-recovery.md`，最终部署证据 workspace `outputs/art-fetch-fix/`；原设备断线根因仍未复现。

> 大厅增量已上线（2026-10-13）：线上版本 `7b40f92`，上一版 `0e9331f`；公开首页/6 个入口资源哈希及健康检查通过，后台 PID 保持不变。回退 `/opt/ai-trpg-playtest/rollback-home-7b40f92.sh`。本地新版页面代理真实 API 的 test2 登录、矿洞建角入口、21 项配图、加入房间和 390px 布局已验；发布后公网浏览器工具超时，未声称最终公网截图通过。详见 `docs/home-playtest-update.md`。

> 大厅与试玩准备（2026-10-13）：test2 已独立接入矿洞迷雾 `b45d1ca4-6c70-55fc-9ada-d7ce4d4ce037`，复制 21 项配图（逐项哈希一致）和 26 条检索内容，未重新生成；原 3 存档/5 角色保留。大厅突出冒险/最近存档/加入房间，加入入口直达房间码表单，素材与教程下移，移除卡片 setting 幕后文字，补加载失败提示和重试。已有配图可由非生图账号查看，生成权限保持原样。前端全量 1468/206 通过，最终相关 29 项通过（重叠不累加）；lint/build 与实际桌面、390px、test2 建角入口和配图已验。用户选定先准备外部问卷题目，见 `docs/playtest-questionnaire.md`；开发计划见 `docs/playtest-iteration-plan.md`，本次范围和部署结果见 `docs/home-playtest-update.md` 及 workspace `outputs/home-playtest/`。本次登录/API 验证不能计入真人试玩；前端增量发布无需重启后端，发布最终结果以证据为准。

> 内部不限量配图验收完成（2026-10-10）：线上最终代码 `0e9331f`。test 生图已开启不限量模式；当前 5 用户/3 存档/5 角色保留，legacy 服务未变。矿洞迷雾已 21/21 就绪（8 场景、6 NPC、7 敌人条目，18 张独立图，3 项复用），保留原 6 张图的哈希；本轮实际新增 13 次请求，含矿洞入口人工复核后重绘一次，总账本从 8 到 21。首张入口画出了暗坑：原因是 DM 场景名含“陷阱区”，已改为有环境描述时不发送场景标题，并用完整地面描述重绘；最终画面无外露坑洞/尖刺。手机关闭按钮不再挤压换行，进度条改为金色，大图与分类已浏览器实测。为这个无存档模组补稳定 NPC/敌人编号并同步资产源哈希，21 项在临时未保存的场景/已知 NPC/当前敌人状态下公开投影全部通过，不等于真实模型整局试玩。缓存权限与模型缓存已修复，26 条检索 chunks 入库，实查返回 3 条。后端全量 2164 通过/9 项 PostgreSQL 环境跳过，随后最终提示词专项 37 通过；最终服务器相关 42 项与含 PostgreSQL 迁移 18 项通过。前端全量首跑 1 项既有提示时序失败、独立复测通过，完整重跑 1462/206 文件通过，最后 CSS 专项 7 项与 build 通过；lint/OpenAPI/types 已过。备份 `/opt/ai-trpg-playtest/backups/before-art-0e9331f/playtest.dump`，回退 `/opt/ai-trpg-playtest/rollback-art-0e9331f.sh`。完整证据、图片和桌面/390px 截图见 workspace `outputs/internal-art/`。保留旧奥伦两张风格差异与灰岩镇规模偏宏大的已知画面问题，不声称所有生成图语义完美或新玩家整局已验。

> 内部版配图扩展（2026-10-10，发布验证中）：用户明确要求取消生成额度。新增 IMAGE_GENERATION_UNLIMITED；开启时取消每日次数、每模组张数、活跃模组数、手动重试次数及自设图库 100 张上限，保留请求账本、访问授权、单进程串行队列与未知结果不自动重发。旧任务可补全，保留成功图与正在生成的请求；工坊增加分类、整体进度和大图。新文字模组分配稳定 NPC/敌人编号，并只在唯一姓名和明确相同外貌时复用人物图；相同无外貌通用怪物提示词复用。身份变化、作者指定 visual 不合并，游戏公开投影仍严格校验源哈希与已知事实。相关后端 41 项、最后队列/角色 18 项、前端专项 19 项、lint/build 与 102 路径 OpenAPI/types 通过（重叠不累加）；前端全量 1461 通过、1 项既有治疗药水提示时序失败，独立 15 项复测通过。全量后端及线上补全结果待验，证据存 workspace outputs/internal-art/。不将此改动称为完整游戏或新玩家整局验收。

> 矿洞迷雾真实配图验收（2026-10-10）：线上代码 `3fa18e5`，模组 `d0869ae8-7141-44e9-8af3-eff06bf3f354` 来自用户原始 DOCX，未改原文件。最终 8 场景/6 NPC/7 敌人条目、等级 2–4；Flare 6 次请求全部成功（2 场景、艾拉、纳萨尔、奥伦两张），单张 23.513–39.333 秒，剩余 15 条受 6 张上限延后，用量 2→8/24，匿名图片访问拒绝，公网工坊已截图。过程并非首次完整上传通过：先修 CR=null 和 ability_scores 内 null 的默认值计算，再修空解析假成功、保留人物外貌/独立环境描述；检索生成遭上游 HTTP 524，后续重复抽取也等待过久，停止后按 SHA256 复用同一原文已经成功取得的真实抽取结果，从正常校验/检索/配图队列恢复，未手写替代 JSON。检索生成新增总计 90 秒上限，失败/空结果使用已抽取内容建立确定性 chunks；最终恢复运行得到 21 chunks，但向量上传因 `/opt/ai-trpg-playtest/.cache` 权限失败，未声称检索索引或整局可玩性通过。相关本地 61 项、服务器相关 31 项、PostgreSQL 迁移 18 项通过（重叠不累加）；前端未改，本轮未重新跑全量。实际不足：首批未覆盖矿洞核心场景、NPC/战斗条目重复耗额、文字模组缺稳定人物编号无法保证游戏自动绑定、灰岩镇画得过于宏伟、未生成密室的环境描述仍夹带胜利后状态，须增加配图清单审核与人物复用。旧账号/存档保留。证据、6 张 WebP、ZIP、源哈希与未通过项见 workspace `outputs/mine-art-test/test-evidence.json`；备份与回退路径见同目录 deployment.json。

> 矿洞迷雾 DOCX 实测修复（2026-10-10）：原始文档上传后出现空内容却显示完成，未消耗生图请求。真实模型输出复现：自订巫妖 cr=null，默认值计算触发 NoneType 异常，run_module_parser 又吞掉错误。修复保留未知 CR 与显式 HP/AC/攻击，只有缺省估算使用既有 fallback；解析错误向上传流程传播，空配图计划标失败。文本解析新增人物外貌/种族/性别与独立场景 art_description，生图不读取场景剧情描述；长文 NPC 合并保留外貌。抽取输出上限 16000，并拒绝截断结果。相关 55 项回归通过，同一旧模型输出重新校验恢复 9 场景/6 NPC/6 敌人；实际重新解析和线上图片结果见 workspace outputs/mine-art-test/，不得以此表示战斗平衡已验收。

> 线上配图试玩更新（2026-10-10）：已按用户授权将代码 `a33afff` 部署至 https://www.ai5edm.top/，前版 `684456b`、原 5 账号/3 存档/5 角色及 legacy 服务保留。数据库升级至 `20261010_0009_portrait_generation`；18 项含 PostgreSQL 的迁移测试与独立 PostgreSQL seed/reset 两次通过。备份 `/opt/ai-trpg-playtest/backups/before-art-a33afff/playtest.dump`，回退脚本 `/opt/ai-trpg-playtest/rollback-art-a33afff.sh` 只退代码和 Nginx，保留新增数据。生图仅 test 开通，Flare、每模组最多 6 张、角色与模组共用 UTC 每日 24 次。公网 API 实测精灵游侠 40.351 秒、雾港场景 48.578 秒；另复用 9 项内置素材，匿名图片访问被拒绝。新增独立配图体验示例，未修改已有试玩模组。公网浏览器已验 test 登录、自动配图勾选项、2/24 次额度和完成后的 10 项工坊素材，截图 online-module-art.jpg。服务端经公开域名双 WSS 消息/心跳/HTTP 刷新通过；Windows 公网连接偶发超时/10054 重置，未把它记为跨设备通过。普通 alembic check 因四张既有 LangGraph 自管表报告差异，逐项核对后限定应用元数据的比较通过，未删除这些表。本轮证据 workspace `outputs/art-release/release-evidence.json`，保留未通过与限制；非新玩家整局或完整 Stage 8 晋级认证。下方“仅本地/不部署”是上一阶段的历史记录。

> 角色立绘生成与配图发布准备（2026-10-10）：新增可保存的 appearance_description，创建角色与角色卡均可根据外貌、种族、职业和性别生成立绘，支持从背景故事复制后调整。生成只写入私人图库，明确采用再通过原 appearance revision / 会话广播保存；不会改角色数值。任务持久化，幂等请求、每账号一张进行中、手动重试最多一次，与模组共用 UTC 每日次数账本；刷新找回候选，采用后保留生成描述。新增迁移 `20261010_0009_portrait_generation`，旧客户端未传外貌描述时保留已有文字。真实本地 Flare 生成 1024×1536 女性战士耗时 26.609 秒，WebP 170,702 字节，刷新、采用与保存已验证。证据 workspace `outputs/art-release/`。最终本地后端 2,140 项通过、9 项 PostgreSQL 环境测试跳过；前端 206 文件/1,460 项、strict lint/build、101 路径 OpenAPI/types 通过。首次前端全量有一个战斗消耗品提示时序失败，独立复测与限制 4 workers 的完整重跑均通过。用户已授权同步线上试玩站，部署采用原库增量迁移与可回退 release，不重置存档；发布实际结果另记证据清单。


> 模组自动配图本地第一版（2026-10-10）：独立 IMAGE_* 配置接通用户提供的图像网关，实际模型 ID 为 `gpt-image-2-5-flare`。普通 backend/.env 的 IMAGE_GENERATION_ENABLED 保持 false，仅隔离 QA 进程开启；不修改叙事模型，不部署到线上。真实 API 两次生成成功：独立场景图 39.2 秒，模组上传队列 28.9 秒；后者生成雾港场景并复用 9 项内置资产，1536×1024 图片规范化为 287,632 字节 WebP。桌面/390px工坊与固定冒险场景已浏览器确认，重启后图片持久化可读；该固定场景没有调用叙事模型，不等于新整局试玩。证据在 workspace `outputs/module-art-api/`，含原始提示词、图像、截图及脱敏请求结果。后端全量 2136 项通过，9 项 PostgreSQL 迁移测试因未配置环境跳过；前端 1457 项/205 文件、lint/build 和 OpenAPI/types 已通过。git diff --check 与新增/修改文本密钥模式扫描通过。

### 自动配图维护约束

- `POST /modules/upload` 的 `generate_art` 默认为 false；获准账号可通过首页勾选，或在“美术资产”面板发起。JSON 包就绪即规划，文本文档等待原解析流程完成。已有明确内置美术直接复用；没有指定美术的目标按场景、NPC、怪物轮流分配名额。遵守作者 none/neutral 设置。
- 迁移 `20261010_0008_module_art` 新增持久化任务、私有图片与独立请求次数账本。生图次数按 UTC 日记录，删除模组不清空记录。内部配置 `IMAGE_GENERATION_UNLIMITED=true` 时没有生成数量、每日次数、活跃模组数和手动重试上限；新任务 max_images=0 表示整套生成。关闭时保留原 6 张/24 次/两个模组的兼容策略。仅 IMAGE_ALLOWED_USERNAMES 指定账号可以发起生成，现为 test。
- 单应用 worker 后台串行生成，不占游戏会话锁；队列数据库操作与取消/删除共用短锁。不会自动重发付费请求；服务中断将未确认结果标为失败，由用户手动重试。停止仅取消尚未发出的请求；补全保留成功与进行中的图片。
- 私有图片规范化、去元数据，拒绝从服务商返回的任意 URL 下载图片；接口要求 b64_json。下载带登录认证，session_id 访问复用公开世界/角色事实权限，只投影当前场景、已知 NPC 和当前遭遇怪物；模组作者可在自己的工坊查看全套资产。源内容哈希变更后旧图不会继续自动绑定。
- 生图提示词仅选取名称、场景描述/人物外观等少量字段，不发送 plot_summary、secrets、动机或战斗数值。模型仍可能把描述中的人物画入背景；这是插画生成，不保证地图几何、绝对无剧透或人物跨图一致性。当前实测生成图也出现了前景人物，后续可完善专门的环境描述与人工复核。
- NPC 自动绑定依赖 entity_id，怪物依赖 id/source_monster_id；新文本导入会分配稳定编号，DM 公开人物时须复用编号。旧模组要显式补编号并同步对应图片源哈希，不在游戏中按名字猜测身份。已成功图不自动重绘；内部版有补全剩余配图入口。工坊入口目前只展示给开通生图的账号；游戏中已生成图片的读取不依赖生图开关。


> 冒险体验 Goal 工程验收（2026-10-10）：此前 UI/规则/美术工作已本地提交为 `b044899`，标签 `milestone/ui-completion-2026-10-10`。雾港扩为六场景短冒险，含点灯/岸钟/避风湾结局、失败继续推进、承诺记忆、全队20gp奖池和一致的2级成长；作者场景可提供严格校验的 combat_start，门廊采用近距离站位。新增匿名分阶段耗时，分类/同伴8秒、开场20秒回退；压缩主持输出、减少同伴重复和代替真人行动。奖池写入共用会话锁/revision并广播，前端增加收获与成长入口、中文分配及已打开面板刷新；检定玩家原话与内部联机上下文分离，旧公开投影清理内部后缀。真实模型通过单人点灯/领奖/升级、AI同伴岸钟救船/均分/接回再托管、双账号失败后改用风灯引船入湾/实时分配/刷新；另实测独行战斗攻击18+5、伤害9、洛伊HP7→0、返回探索继续独自修理。发现战后上下文丢失敌人结果，补 previous_encounter，不自行把HP0改成死亡或恢复。前端全量1450项/203文件、lint/build/OpenAPI/types/schema通过；后端全量2121通过、9项PostgreSQL环境缺失跳过，此后上下文等最终专项22项通过（重叠，不累加；未再全量）。26次探索阶段中位约34秒、最高64.7秒，模型等待仍是主要限制。独立测试库不改原存档；同机双账号不等于公网跨设备验收，战士弱敌样本不代表全职业平衡，尚无专门非致命攻击接口。真实新玩家试玩与45–60分钟目标未验证，Goal仍active等待参与安排；说明及证据见docs/adventure-experience-goal.md、workspace outputs/adventure-experience/。未推送或部署。

> UI 收尾 Goal（2026-10-09）：现有 60 张人物/生物立绘已接入角色选图、公开 NPC 卡/对话、敌人检视/先攻/棋子；作者使用 visual.asset_id、NPC entity_id 与怪物 id，真身可按 requires_fact 逐玩家放行，原始条件和来源 ID 不出现在公开快照。新增 /world-art 配置工作台、目录同步脚本及雾港示例绑定。建角增加逐步缺项、可改的职业推荐属性与键盘操作；地图增加定位/平移/缩放及手机内层滚动；路由按需加载，时钟只显示权威历时，旧 SQLite 同秒日志保持插入序；战斗日志只滚动自身，同账号新页接管后旧页停止抢回 WS 连接。全量前端 1,443 项/202 文件通过，后续素材专项 27 项/6 文件、最终同步专项 85 项/10 文件及定位微调 9 项/2 文件通过（各组重叠），后端相关 84 项、lint/build/OpenAPI/types/schema/目录检查通过。真实桌面/390px、独立固定单人/双账号训练场验证了保存、WS 外观更新、私有真身隔离及刷新；本轮无新增模型整局或新玩家研究。剩余 192 张种族立绘、26 类敌人与 NPC 变体保留美术 TODO。旧 PostgreSQL 同秒历史因果无法凭 UUID 恢复，未伪造历史。证据见 docs/ui-completion-goal.md、workspace outputs/ui-completion/；保留原有未提交工作，未提交、推送或部署。

> 枭熊造型修订（2026-10-09）：按用户要求，使用内置 image_gen 编辑项目自有旧稿，强化肩背、低头迈步、钩喙和长爪。替换 monster-owlbear-v1 的 PNG/WebP，保持稳定资源 ID，catalog 标记 revision 2 并重设头像裁切；prompts 保存初始提示词、编辑提示词及自有参考图哈希，旧稿在 workspace outputs/owlbear-revision/。总览、离线目录和 ZIP 已同步；现 36 张 WebP 合计 4,570,258 字节。72 个当前图片文件解码/尺寸/哈希、预览脚本语法和构建通过；浏览器确认新版大图及 88/56/32px 裁切。仅美术替换，未新增规则测试或正式游戏绑定。

> 怪物与 NPC 资产准备（2026-10-09）：新增 24 类常见遭遇与 12 种 NPC 身份，共 36 张内置 image_gen 独立生成立绘，800×1200 WebP 合计 4,579,690 字节；保留 1024×1536 PNG、逐张提示词、稳定 ID、来源/哈希和推荐头像裁切。目录 frontend/public/assets/world-library-v1/，scripts/build_world_art_preview.py 生成可筛选、搜索、查看 88/56/32px 头像及下载的总览；TokenArtLibrary 增加入口。本轮仅完成资产与预览，未绑定正式 NPC、敌人快照或战斗棋子，未扩展玩家 appearance API。实际检查 Wesnoth 六张原图 EXIF 作者/许可、哈希和画风，外部候选及许可证独立保留在 workspace outputs/wesnoth-art-review/，未输入生图、未混入默认包。36 张/72 文件解码、尺寸、哈希、提示词/目录覆盖通过；前端 TokenArtLibrary 1 项、lint/build 和预览脚本语法通过，浏览器已验分类搜索/空结果、三尺寸裁切、关系边框、Escape 关闭、390px。剩余实体绑定、26 类敌人与 NPC 变体见 docs/world-art-library.md，原种族职业 TODO 保留。未新增后端规则或模型整局测试，未提交、推送或部署。

> 人类基础立绘补齐（2026-10-09）：保留原四张并新增二十张内置 image_gen 原创图，十二职业男女各一张合计 24 张；800×1200 WebP 合计约 3.3 MB，原始 PNG 与提示词保留。建角/角色卡图库新增职业、男女筛选和每页 8 张翻页，默认当前职业；从角色与棋子页可进入完整立绘总览，生成脚本 scripts/build_character_art_preview.py。全种族按当前九基础种族列出 216 个逐张 TODO，已完成人类 24、剩余 192；当前 auto 仍按职业/性别用人类基础图，界面明确临时使用范围，未声称其他种族已覆盖。怪物来源调研记录 Wesnoth、OpenGameArt、FA、2-Minute Tabletop 的逐件许可条件，本轮未引入第三方图片。前端专项 18 项/4 文件、后端立绘 9 项、lint/build 通过；浏览器检查总览与头像加载、筛选、390px、角色卡分页选图/性别联动/保存刷新。未重跑全量规则或模型整局。见 docs/character-art-todo.md、docs/monster-art-sources.md、docs/character-art-library.md。未提交、推送或部署。

> 角色性别与立绘（2026-10-09）：新增 gender / gender_label / portrait / appearance_revision 与私有 portrait_assets，含迁移和旧本地库兼容。创建页和角色卡支持性别、自动职业匹配、内置选图、自设上传/图库、头像棋子共用裁切、保存/取消/版本冲突恢复；明确男女内置图与性别联动，自设不推断性别，旧角色保持未设定。首批内置 image_gen 生成战士/法师男女共四张人类样板，附 PNG 原稿、WebP 与提示词；24 张职业包、种族扩展和怪物插画尚未补齐。外观接入冒险/战斗/房间投影，提交后通过 revision 与 WS 刷新；图片仅上传者与关联存档/房间成员可读，当前控制者可改外观。DM 上下文加入明确性别，不发送私有图片引用。前端最终全量 1,435 项/198 文件通过，lint/build/OpenAPI/types 通过。后端全量 2,080 通过、9 项 PostgreSQL 环境缺失跳过，唯一失败为新增测试误用房间 URL；修正测试后相关 51 项通过，最终上下文/立绘 11 项通过（重叠，不累加；未声称第二次全量）。浏览器验了建角联动、旧角色补填、上传/裁切保存刷新、390px、固定训练场和双账号联机实时更新；本轮无叙事模型整局试玩。见 docs/character-art-library.md 和 workspace outputs/character-art-report.html。未提交、推送或部署。

> 角色与棋子视觉层（2026-10-09）：新增统一 EntityMedallion，复用十二职业纹章并补通用罗盘、7 个可下载 SVG 状态标记；接入冒险队伍/当前角色/角色卡和战斗先攻/目标/HUD。A/E 编号在当前公开战斗名单中共用，棋子增加敌友底座、当前/目标/濒死/稳定/倒下标记；未知职业与未知敌人保守回退。新增 `/token-art` 预览页，从「场景素材」进入。修复矮桌面棋盘裁切，手机目标卡与棋盘上下排列并提供操作栏跳转。全量前端 1,431 项 / 197 文件通过；后续可访问名称、手机布局与跳转相关最终回归 69 项 / 12 文件通过，lint/build 通过。浏览器实测桌面/390px、独立固定战斗夹具和旧真实单人存档；未改后端或新增模型整局试玩。现有敌人快照未投影 sprite，因此正式战斗保留通用徽章。用户询问美术是否需重设计，建议下一轮先做四组手绘半身像及对应棋子样板，本轮未声称已重绘人物。见 `docs/token-art-library.md` 和 workspace `outputs/token-art-report.html`。未提交、推送或部署。

> 场景美术第二批（2026-10-09）：新增酒馆、港口、普通室内、自然洞穴、地下通道、野外营地六张内置 image_gen 插画，合计九类，附原稿/640/1280 WebP/提示词/校验清单。主页新增「场景素材」预览与配置复制；作者 JSON 场景支持可选稳定 id 与 visual（指定内置插画 → 环境 → 保守地点匹配 → 中性），严格拒绝未知值及外部 URL。旧存档可重绑定作者元数据，玩家只收到当前节点 visual，叙事 RAG 排除 visual。全量前端 1,425 项 / 194 文件、后端相关 41 项、lint/build/OpenAPI/types/作者 schema 导出通过。浏览器验证桌面/390px、九图加载、复制和优先级、旧真实储物间存档及固定叙事的酒馆→洞穴切换；多人美术快照和未来场景隐藏由集成测试覆盖。本轮未新增模型整局试玩。详见 `docs/scene-art-library.md`、`docs/authored-modules.md` 和 workspace `outputs/scene-library-v2-report.html`。未提交、推送或部署。

> 场景美术接入（2026-10-09）：首批林地/聚落/石砌厅堂底图已接入冒险处境区，使用 640/1280 WebP、保守公开地点匹配和中性兜底，支持隐藏插画及加载失败降级。队伍增加职业/等级/控制者/生命卡片，当前角色高亮跟随选择；公开线索卡直接定位卷宗，线索与羁绊入口不再自动生成 AI 日志。桌面、390px 手机、已有真实单人存档和联机双方界面已验；固定森林叙事仅为独立视觉夹具。全量前端 1,406 项 / 193 文件通过，随后修复的最终相关回归 44 项 / 4 文件通过；lint/build 通过。本轮未修改后端规则，未重做完整模型试玩。详见 `docs/scene-art-library.md` 及 workspace `outputs/scene-art-integration-report.html`。未提交、推送或部署。

> 通用美术准备（2026-10-09）：新增三张内置 image_gen 生成的林地/聚落/石砌厅堂原始底图，以及素材清单、提示词和独立氛围预览，目录 `frontend/public/assets/scene-library-v1/`。参考 Alchemy / Owlbear / Foundry / Roll20 的官方设计资料，未复制其美术；尚未接入正式冒险页，素材不承担战术规则或未知信息推断。用法见 `docs/scene-art-library.md`，workspace outputs 下有离线副本。

> 前端专项优化（2026-10-09）：已落地目标/处境与最近叙事—行动双栏、移动端行动定位、历史和协作工具折叠、真实等待计时与载入重试、休息资格及结果反馈、多人等待草稿和控制者标识。武器预览使用选中装备，防止迟到响应串线；弹药显示同步选中武器；修正战士 1 级动作如潮的不可用原因。最终前端全量 1,394 项 / 192 文件通过，lint/build 通过；后端相关 176 项通过，OpenAPI/types 已同步。本轮浏览器验证包含旧真实单人/联机存档读取与独立编写的战斗夹具，不含新增真实模型整局试玩。详见 `docs/frontend-optimization.md`；用户报告在 workspace `outputs/frontend-optimization-report.html`。代码尚未提交、推送或部署。

> 当前交付（2026-10-09）：本次限定范围的核心重构与前端游戏设计评估已完成本地验收。最终后端全量2,056通过、8项PostgreSQL环境缺失跳过；前端全量1,379通过，后续CSS修复23项及构建通过。单人完成点灯/升2级/长短休；多人确认休息与事件打断、AI托管后真人接回同一检定并刷新均已实测。世界对象格式提示补全，严格校验保留。报告及三种交互草图在workspace outputs/core-refactor-report.html和frontend-game-design-report.html。下方“未完成”批次备注是历史状态，以docs/core-gameplay-refactor.md的Final acceptance为准；仍非全规则或公开发布认证，代码未提交/推送/部署。模型gpt-6.1-sol当前最小调用4.44秒成功，长请求延迟及前端P1问题见报告。

> 最后更新：2026-10-08（本次接手基于 `563c1a7`，加本地 P1 修复）
> 当前代码状态：战斗写接口强制登录、Python 3.12 依赖锁定、空库迁移与旧库接入已验证；公开发布证据仍待待发布提交重新生成
> 本次更新：新增 32 项鉴权回归和 16 项 SQLite/PostgreSQL 迁移回归；完整后端 1759 项通过后，补充的 2 项主键漂移测试也已通过（当前共 1761 项）；前端 1249 项、lint/build、OpenAPI/type、Stage 8 本地矩阵通过
> 项目路径：以当前 Git checkout 根目录为准，不依赖固定绝对路径
> 最新批次（17）：已接通单人/多人规则选择及存档展示、严格校验的 JSON 作者模组包导入，并添加「雾港最后的灯火」短冒险。实际浏览器验收发现并修复旧 WebSocket 事件引发重复重连的问题。最终全量后端 1,961 通过、8 个 PostgreSQL 配置缺失跳过；前端 1,314 项/187 文件通过，lint/build/OpenAPI/type 通过。真实本地 HTTP 导入与建房/刷新规则展示已验，未调用模型；辅助行动回执、整局实玩与用户要求的前端游戏设计专项评估仍未完成。各批次计数有重叠，详见核心重构记录。
> 最新增量（18）：结束/延后回合已要求请求 ID、战斗 ID、回合令牌，回执与回合效果原子提交；前端保留原始选择并通过最新快照恢复，不会应用旧回合状态。已验证多人权限、并发重试、战斗删除后重取、提交失败回滚及提交后响应丢失；验收脚本移除客户端固定骰值。后端相关回归分组 201/210/44 项通过，回执专测最终 18 项（含前述 15 项，勿累加），前端最终 115 项/7 文件及 lint/build/OpenAPI/type 通过。未重新运行全量、未进行本轮浏览器实玩；辅助行动回执、规则/写入边界审计、完整试玩和前端设计评估仍待完成。
> 最新增量（19）：擒抱/推撞/挣脱/检视已复用战斗回执，前端保存原始目标及恶言选择、刷新当前快照后再开放新动作。创建页面支持 1 人独行，先选择人数再显式生成 AI 队友；人数改变会清除旧队伍。全量前端 1,335 项/188 文件、lint/build 通过；后端相关回归 321 项和回执/导入组 67 项通过（有重叠），全量后端最终 1,985 项通过、8 项因 PostgreSQL 配置缺失跳过，日志 `work/core-check-solo-backend-full.log`。已建立 `docs/gameplay-authority-audit.md`，确认角色物品/资源写接口还存在绕过新战斗/休息规则的入口；这是下一个实现重点，整体 Goal 未完成。
> 最新增量（20）：战役角色物品、装备、商店、转交及备法写入共用会话队列、原子版本与回执。使用物品按实际战斗扣除动作；禁止战役内任意改金币/弹药/装备整表/力竭。前端保存原始角色操作并提供确认入口，回执后读取最新快照；快捷物品使用实际控制角色。针对性后端 87 项及最终回执组 16 项通过（重叠），前端重点组 78 项、页面集成最终 48 项通过（重叠）。全量后端 1,999 项通过、8 个 PostgreSQL 配置缺失跳过；随后新增的 2 个回执场景也在 16 项专项组通过。最终全量前端 1,352 项/189 文件、lint/build/OpenAPI/type 通过；完整证据见核心重构记录。备法时机、旧自然语言/副手执行分支、完整试玩及前端专项评估仍待完成。
> 最新增量（21）：每日备法遵守初始/有效长休窗口，消耗世界时间并响应打断；前端展示可用时机及恢复入口。副手按钮、旧攻击 API 和自然语言战斗改用统一命中/伤害/移动操作；复合指令和旧单步接口将效果、回执与版本原子保存，等待神圣斩击等选择时停止后续动作。补齐副手武器/负调整值及暗杀的突袭条件，移除模型直接决定创意伤害的 HTTP 入口。最终全量后端 2,019 通过、8 个 PostgreSQL 配置缺失跳过；全量前端 1,355 项/189 文件、lint/build/OpenAPI/type 通过。GPT6Luna 模型列表可读，但实际生成返回 500/get_channel_failed（当前分组无可用通道），尚未进行真实整局试玩。剩余范围：擒抱准入/来源及反应伤害顺序的既定审计、整局验收、前端游戏设计报告。评估协议见 `docs/frontend-game-design-acceptance.md`，Goal 仍未完成。
> 最新增量（22）：擒抱/推撞准入、多个擒抱来源及 incoming-hit 反应减伤顺序已修复；前端伤害预览采用实际防御后的数值。重点规则 88 项、全量前端 1,356 项通过。后端 DM 失败测试超时定位为测试未隔离真实 Chroma 检索；修正隔离后相关 115 项通过，最终全量 2,040 通过、8 个 PostgreSQL 配置缺失跳过。按用户指示将本地模型改为 `gpt-6.1-sol`，端点为 `https://downstream.jbbtoken.cn/v1`，实际客户端最小生成成功（15.38 秒）。
> 真实验收增量（23，进行中）：新单人存档通过真实模型开场；首次行动暴露提示词未明确耗时字段层级，已补全输出示例，严格校验仍保留。重试行动成功、耗时约 86 秒，刷新后地点/线索/选项保留。战斗界面已修正紧凑实体遗漏装备导致的空武器栏，相关前端 35 项、输出/世界后端 22 项通过。本批仍在验收；此前 01–08 截图包含明确标记的固定叙事，09 起为真实模型。完整试玩与前端专项评估仍未完成。
> 验收增量（23 续，2026-10-09）：探索行动新增按用户/存档保存原请求、只读回执查询和刷新恢复入口；确认完成后读取最新存档，未确认前锁住新行动，未知结果不自动重发。真实刷新恢复已验。修正调查/隐匿选项预览误用 WIS；真实调查掷骰为 16−1=15，对应 INT。后端相关 46 项、前端专项 63 项及最终全量 1,376 项/191 文件通过，lint/build/OpenAPI/type 通过。真实说服成功取回灯芯，灯火仍未点燃；调查续写连续两次触发 90 秒限制，成功检定已保留。模型可用不等于速度/稳定性验收完成，完整试玩及前端报告仍在推进。
> 验收增量（23 再续）：本地 `gpt-6.1-sol` 增加可选 `LLM_REASONING_EFFORT=low`，同一长提示只读探测 53.14 秒成功；真实调查续写 55.31 秒、点火行动 75.94 秒完成，灯火事实与 2 级里程碑已落库并通过 UI 升级。联机访客建角实测暴露私有模组 403，已增加仅房间成员可取的建角摘要与创建上下文校验，不开放完整剧本；真实双端已完成认领、准备和模型开场。全量前端 1,379 项/191 文件、lint/build、89 路径 OpenAPI/types 通过。并行全量测试曾引发资源竞争与 Windows WMI 异常，已恢复服务，后端全量单独重跑中。完整休息/混合/联机验收及前端设计报告仍待完成。
> 本轮收尾：另修复联机 1280×720 下对话区被网格压成 0px、点击发送无效的问题；改为按内容排列并允许整体滚动，实际对话区恢复 288px。真实房主感知 15+3=18（DC12）续写后发言权交给访客，两人确认短休后在世界第30分钟被事件中断（经过27分钟、无恢复收益）；固定叙事战斗的真实规则结算已获胜，轻弩弹药20→18。全量后端 2,055 通过、8 跳过，仅旧路由清单遗漏 action-receipt 失败；补齐清单后相关 43 项全部通过，未声称又跑了一次全量。CSS 后续相关23项与构建通过。单人储物间调查4−1=3失败，已完成真实后果续写，未冒充确认安全。混合队伍控制、完整休息恢复与最终前端专项报告仍未完成，Goal 保持 active。
> 进行中的核心重构：规则/世界时间/休息成长/控制者基础与探索检定已接入；两步武器攻击与法术现由服务端掷骰并保存可重取回执，刷新可继续结算；多人法术豁免选择与原施法绑定。其余战斗掷骰、完整规则选择窗口及模组/UI 验收仍在推进。完整批次、证据和未完成范围以 `docs/core-gameplay-refactor.md` 为准，不得将阶段通过视为完整游戏验收。

---

## 1. 产品定位

这是一个基于 DnD 5e 规则、运行在浏览器中的 AI 跑团平台。

当前代码已经不再只是“本地单人 MVP”，而是同时覆盖：

- 模组上传与解析
- 玩家角色创建与养成
- AI 地下城主叙事
- AI 队友人格化陪跑
- 网格战斗与规则结算
- 登录鉴权
- 多人房间与 WebSocket 同步

一句话概括：

> 本地规则引擎负责数学与状态，LangGraph 负责叙事与生成，前端负责单人/多人体验承接。

---

## 2. 技术栈

### 后端

- FastAPI
- SQLAlchemy 2.0 + async session
- SQLite（本地开发默认）
- Pydantic v2 / pydantic-settings
- LangGraph StateGraph
- langchain-openai
- ChromaDB
- JWT + bcrypt
- Alembic

### 前端

- React 19
- Vite
- React Router DOM 7
- Zustand
- Axios
- 原生 CSS
- Vitest / Testing Library

### AI 层

- `module_parser` graph：模组解析 + RAG chunk 生成
- `party_generator` graph：AI 队友生成
- `dm_agent` graph：输入安全、预掷骰、规则上下文、记忆上下文、探索/战斗叙事和输出归一化
- `multiplayer_dm_agent` graph：复杂分队、切镜头、等待和可见性等多人桌面裁决

#### 当前 DM Agent 特点

`backend/services/graphs/dm_agent.py` 当前公开链路为：

- `input_layer` → `pre_roll_dice` → `rules_layer` → `memory_layer`
- 按模式进入 `explore_dm` 或 `combat_dm`
- `parse_validate` 负责输出归一化与降级修复
- 同伴台词由探索主响应生成并在 `parse_validate` 校验，之后直接结束；`generate_companion_reactions` 旧辅助函数保留兼容但不在运行图中调用。

AI 负责叙事和意图组织；规则数学、状态写入、权限与可见性仍由本地后端负责。

---

## 3. 当前目录结构

```text
ai-dnd-5e/
├── AGENTS.md
├── README.md
├── PRD.md
├── start.bat
├── backend/
│   ├── main.py
│   ├── config.py
│   ├── database.py
│   ├── requirements.txt
│   ├── openapi.json
│   ├── api/
│   │   ├── auth.py
│   │   ├── modules.py
│   │   ├── characters.py
│   │   ├── game.py
│   │   ├── rooms.py
│   │   ├── ws.py
│   │   └── combat/
│   │       ├── __init__.py
│   │       ├── info.py
│   │       ├── attacks.py
│   │       ├── turns.py
│   │       ├── movement.py
│   │       ├── reactions.py
│   │       ├── spellcasting.py
│   │       ├── conditions.py
│   │       ├── deathsaves.py
│   │       └── ai_turn.py
│   ├── models/
│   ├── schemas/
│   ├── services/
│   │   ├── dnd_rules.py
│   │   ├── combat_service.py
│   │   ├── spell_service.py
│   │   ├── context_builder.py
│   │   ├── state_applicator.py
│   │   ├── character_roster.py
│   │   ├── rag_service.py
│   │   ├── local_rag_service.py
│   │   ├── local_rag_uploader.py
│   │   ├── llm.py
│   │   ├── langgraph_client.py
│   │   └── graphs/
│   │       ├── module_parser.py
│   │       ├── party_generator.py
│   │       └── dm_agent.py
│   └── tests/
├── frontend/
│   ├── package.json
│   ├── vite.config.js
│   ├── src/
│   │   ├── App.jsx
│   │   ├── api/client.js
│   │   ├── hooks/
│   │   ├── pages/
│   │   ├── components/
│   │   ├── store/gameStore.js
│   │   ├── utils/
│   │   └── data/
│   └── public/
└── docs/
```

---

## 4. 后端主链路

### 4.1 模组上传

`/modules/upload`

流程：

1. 解析原始文件
2. 调用 `module_parser` graph
3. 产出结构化模组数据
4. 写入本地 RAG（ChromaDB）

### 4.2 角色创建

`/characters/*`

包含：

- 玩家角色创建
- 角色选项查询
- AI 队友生成
- 法术准备与角色养成辅助操作

### 4.3 主叙事动作

`/game/action`

主流程：

1. `ContextBuilder` 组装输入
2. `LangGraphClient.call_dm_agent()`
3. `StateApplicator` 解析并落库
4. 如有需要触发战斗初始化
5. 多人模式下通过 WS 广播

### 4.4 战斗动作

战斗接口按功能拆到了 `backend/api/combat/` 子包内，外部路径不变，仍然挂在：

- `/game/combat/{session_id}`
- `/game/combat/{session_id}/action`
- `/game/combat/{session_id}/attack-roll`
- `/game/combat/{session_id}/damage-roll`
- `/game/combat/{session_id}/move`
- `/game/combat/{session_id}/spell`
- `/game/combat/{session_id}/end-turn`
- `/game/combat/{session_id}/ai-turn`
- `/game/combat/{session_id}/reaction`
- `/game/combat/{session_id}/death-save`

---

## 5. 当前数据模型要点

### Session

`backend/models/session.py`

除单人会话字段外，已包含多人字段：

- `is_multiplayer`
- `room_code`
- `host_user_id`
- `max_players`
- `session_revision`
- `combat_revision`

两个 revision 都由 `Session` 持有并单调递增：`session_revision` 覆盖房间、成员、发言权和探索/叙事协作状态，`combat_revision` 覆盖战斗初始化、动作、移动、反应、回合和结束。业务状态与选中的 revision 在同一事务中提交。

### Character

角色模型除了基础职业/属性外，还承担：

- 玩家角色
- AI 队友
- 多职业信息
- 法术位 / 已知法术 / 准备法术
- 条件与持续时间
- 死亡豁免
- 个性字段：
  - `personality`
  - `speech_style`
  - `combat_preference`
  - `catchphrase`
  - `backstory`

这些人格字段现在会被 DM/队友反应链路消费。

### CombatState

当前战斗状态除位置、先攻、日志外，还包含：

- `turn_states`

用于追踪：

- `action_used`
- `bonus_action_used`
- `reaction_used`
- `movement_used`
- `movement_max`
- `disengaged`
- `being_helped`

---

## 6. 前端架构要点

### 当前页面

- `Login.jsx`
- `Home.jsx`
- `CharacterCreate.jsx`
- `Adventure.jsx`
- `Combat.jsx`
- `CharacterSheet.jsx`
- `RoomLobby.jsx`
- `Room.jsx`

### 当前特点

- `Adventure.jsx` 和 `Combat.jsx` 仍然是高复杂度页面
- 但已经拆出不少 hooks / components / utils
- WS 连接逻辑集中在 `src/hooks/useWebSocket.js`
- API 调用集中在 `src/api/client.js`
- revision 顺序、去重和 gap buffer 的纯逻辑集中在 `src/utils/revisionOrdering.js`
- Room / Adventure / Combat 的 snapshot 接受、缺口恢复和同步阻断由 `src/hooks/useRevisionedSync.js` 协调

### 设计方向

当前前端不是单纯原型，而是偏“沉浸式桌游风格 + CRPG 感”的混合体验，已经有：

- 3D 骰子动画
- 战斗网格地图
- 角色头像/精灵资源
- 冒险与战斗的分屏 UI
- 多人回合提示与房间同步

---

## 7. 多人联机现状

当前代码已支持：

- 注册 / 登录
- 创建房间
- 通过房间码加入
- 分配角色
- WebSocket 在线状态同步
- 发言权轮转
- DM 思考中广播
- 联机战斗状态刷新
- 带 `event_id` 和已提交 revision 的状态型事件
- 旧事件/旧 HTTP 响应拒绝与 revision gap 的 HTTP snapshot 恢复

相关文件：

- `backend/api/rooms.py`
- `backend/api/ws.py`
- `backend/models/session_member.py`
- `backend/services/ws_manager.py`
- `frontend/src/hooks/useWebSocket.js`
- `frontend/src/pages/RoomLobby.jsx`
- `frontend/src/pages/Room.jsx`

---

## 8. 规则引擎现状

核心规则仍在本地后端处理，而不是交给 LLM：

- 掷骰
- 命中判定
- 伤害 / 治疗
- 豁免
- 先攻
- 条件效果
- 集中检定
- 死亡豁免
- 部分职业特性
- 借机攻击
- 双持攻击

主要文件：

- `backend/services/dnd_rules.py`
- `backend/services/combat_service.py`
- `backend/services/spell_service.py`

原则保持不变：

> AI 负责叙事与意图组织，本地代码负责规则与数值可信度。

---

## 9. 当前已知现实情况

这份文档刻意以**代码实际状态**为准，而不是历史设计稿。

需要特别记住的几点：

1. 仓库已经不是单人 MVP
2. combat 路由已经拆包，不再是单文件巨型实现
3. 前端实际依赖不是 React 18 / Router v6 / fetch，而是：
   - React 19
   - Router 7
   - Axios
4. `dm_agent` 已经开始做内部职责解耦，避免队友反应抢占主叙事
5. P2 探索体验已经开始落地：
   - `location_graph` 会随会话初始化和场景推进维护当前地点、已访问地点与出口上下文
   - encounter template 会从模组场景与怪物中生成，可在当前地点预览和选择，并被战斗初始化优先消费
   - 敌人检视已支持按角色私有揭示，避免一个玩家的成功检视直接泄漏给全队客户端
6. 战利品循环已有第一批可用能力：
   - `backend/services/loot_service.py` 从 `key_rewards` / `magic_items` 生成 `game_state.loot_pool`
   - `/game/sessions/{session_id}/loot` 和 `/game/sessions/{session_id}/loot/claim` 支持查看、领取、金币队伍均分、非金币共享入队伍池、非金币队伍掷骰分配
   - `frontend/src/components/adventure/LootModal.jsx` 已提供 Claim / Split / Share / Roll 入口
   - 商店价格和可售库存会根据角色所在 session 的地点上下文浮动；`/characters/shop/inventory?character_id=...` 会返回当前 pricing，实际 buy/sell 也使用同一套后端定价与库存校验
   - DM 输入包含 `reward_context`；奖励池中的金币、物品统一经 `loot_discoveries` 与 `/loot/claim`，未领取不得写成入账。仅奖励池外的普通金币收支使用 `state_delta.gold_changes`。
7. State Reliability Batch 3 已在本地落地：
   - `Session` 持有独立、单调的 `session_revision` / `combat_revision`，新战斗不会重置 combat counter
   - 状态型 WS 事件携带稳定 `event_id` 和对应已提交 revision；广播发生在事务提交之后
   - 前端拒绝 stale/duplicate 事件与 stale HTTP 响应，检测到 revision gap 时 single-flight 刷新权威 snapshot，并在恢复失败时阻断相关多人 mutation
   - WS 发送失败不会回滚已经成功的 HTTP 动作；后续 revision gap 驱动客户端恢复
   - 上线 heartbeat 只更新 `SessionMember.last_seen_at` 与 presence revision，不再清理并整列回写 `Session.game_state`；旧离线时间标记不会让在线成员被清理，下一次离线会覆盖该标记
   - 自动废弃等候房清理在每个房间的 presence 锁内完成最终在线/成员复查，以一次 `session_revision` 提交解散并标记 `room_dissolved`，提交前、提交后投递失败都按房间隔离
   - HTTP join/rejoin 与最终 start 提交使用同一房间锁并在取锁后重新读取权威状态；开场生成发生在锁外，历史房间的无持有者锁通过弱引用注册表回收

### 9.1 Batch 3 与维护基线本地证据（2026-07-16，`c8b2c86`）

- Batch 3 focused backend：`374 passed`
- Batch 3 focused frontend：`10 files / 235 tests passed`
- abandoned cleanup / revision 单测：`28 passed`
- multiplayer WS / flow 集成：`119 passed`
- full backend：`1713 passed`
- full frontend：`184 files / 1249 tests passed`
- strict frontend lint：`npm run lint -- --max-warnings 0` 成功，`0 errors / 0 warnings`
- Vite build：成功，`292 modules transformed`；既有 `vendor-dice` 体积 warning 仍存在（`4,337.17 kB` 超过 `3,000 kB` warning threshold）
- OpenAPI/TypeScript 再生成：成功，生成契约 diff 为零
- Alembic heads：仅 `20260713_0005_state_revisions` 一个 head；这不等价于真实数据迁移或 PostgreSQL seed/reset 验证
- Stage 8 local：`matrix_ok=true`、`deployment_ws_proxy_ok=true`
- 本次 Stage 8 未要求 Stage 7.5 artifact、未加载 suite evidence manifest，因此不能据此宣称公开环境或发布门禁完成

---

## 10. 启动方式

### 后端

```bash
cd backend
pip install -r requirements.txt
python -m uvicorn main:app --host 127.0.0.1 --port 8002
```

### 前端

```bash
cd frontend
npm install
npm run dev
```

默认访问：

- 前端：`http://localhost:3000` 或 Vite 当前端口
- 后端健康检查：`http://127.0.0.1:8002/health`
- 后端文档：`http://127.0.0.1:8002/docs`

端口以实际 `.env`、Vite proxy、nginx 和 systemd 配置为准；当前本地 Vite 默认代理到 `8002`。

---

## 11. 维护建议

如果后续继续演进，优先保持这几个约束：

1. **前后端接口稳定**
   - 内部 graph 怎么拆都行，外部字段尽量别抖

2. **规则结算留在本地**
   - 不把核心数学交给模型

3. **AI prompt 职责分层**
   - DM 主叙事
   - 队友人格化反应
   - 不让附属输出挤压主体验

4. **多人逻辑单独审视**
   - 单人可行不代表多人也可行
   - 发言权、当前行动者、WS 重连都要单独验证

5. **文档以代码为准**
   - 每次结构变化后同步这里，避免档案继续漂移

6. **JSON 字段修改必须显式持久化**
   - 修改 `game_state`、`campaign_state`、`turn_states`、`derived` 等 JSON 列时，遵守 `docs/json-field-convention.md`
   - 浅拷贝、重新赋值，并在嵌套修改后调用 `flag_modified`

7. **发布结论必须绑定证据**
   - 本地门禁：后端 pytest、前端 Vitest、Vite build、OpenAPI/type 同步
   - 发布门禁：Stage 8 evidence manifest、公开健康检查、公开烟测和 PostgreSQL seed/reset
   - `--allow-blockers` 只表示审计可交接，不表示可以晋级发布

---

## 12. TODO / 已知问题

Goal 3.1增量K16a已接指挥官突击基础链：战士放弃攻击名额、支付附赠动作/成长优势骰，同伴本人选择近战/远程或放弃；反应武器攻击不占本人攻击动作。attacks_forgone不得计入实际攻击历史；pending_commanders_resolution私有帧持久等待防御/反击/斥责及双方专注，父战技与原反应回执在单次事务中刷新，控制交接与提交故障可恢复。后端8文件157通过，末次身份隔离/专项36通过（重叠），前端6文件141、strict lint/build/OpenAPI109/types/diff通过，证据见专项文档K16a。仍须修正回合外偷袭与灵巧/劣势条件，并接武器攻击命中后的职业可选附伤（如神圣斩击）、AI主动指挥/同伴选择；敌人通用伤害和武器选择边界继续，不能标指挥官突击完整完成。完整战士及后续子职业/高环Goal active，未部署。

Goal 3.1增量K15b接通普通移动中角色准备近战未命中后的反击。准备攻击者已付反应；反击原始类型伤害走共用受击流程，支持临时HP/抗性/免疫、Armor of Agathys反伤及双方专注不屈。riposte_origin关联原反击回执，两人任意顺序完成选择后才恢复原移动，重试/控制交接不重复扣费；内部移动帧不出现在回执和WS。专项及相关81通过，最终8文件321通过（含双人WS新增测试）；旧WS夹具修正和原始失败证据见专项文档K15b。前端78、strict lint/build/OpenAPI109/types通过。一般角色普通攻击/近战法术、AI主动反击、反应及强制移动嵌套仍待续，完整战士及后续子职高环Goal active，未部署。

Goal 3.1增量K15a接通敌人普通/传奇近战未命中后的反击，以及普通移动中敌人借机/准备攻击未命中后的反击暂停与续行。pending_riposte绑定原攻击者、未命中和回合，验证已学战技/反应/优势骰/实际触及；消耗反应与成长优势骰后进行真实近战攻击，命中加入同类型伤害并统一抗性，暴击翻倍，未中也付费。移除旧独立假反击按钮，刷新/多人当前控制者/WS私有提示/原回执和父子移动事务已验。共用反应攻击不再重写普通攻击上限。扩大后端374通过，最终预算及既有角色反伤/准备路径110通过（重叠）；前端114、strict lint/build/OpenAPI109/types/diff通过。角色来源、近战法术、AI主动反击、反应/强制移动嵌套及敌人临时HP/专注等通用伤害缺口仍待扩展，不能标反击全部入口完成；指挥官突击/了解敌人及完整战士/后续子职高环继续，Goal active，未部署。证据见专项文档K15a。

Goal 3.1增量K14b5已接角色准备攻击后的地狱斥责：绑定实际攻击者，保存伤害原骰和原始请求；目标本人可选择吟游激励→不屈→伤后专注，已用反应不阻止豁免选择。火伤、闪避、临时HP/免疫/倒地和跨角色移动续行接通，原斥责回执随豁免/专注刷新且不重复扣法术位。多人控制交接、WS私有提示、提交前后故障已验。后端扩大10文件316通过，最后日志与放弃激励分支17通过（重叠）；前端75、strict lint/build/OpenAPI109/types/diff通过。首轮缺事务参数8失败、次轮原始请求被服务器目标补全改变导致5失败均已修正并保留日志。仍限普通移动的角色准备攻击、既有1环斥责入口；升环/种族与契约资源、未用反应的其他伤害入口、AI主动反应和其余战士/职业高环继续，完整标记不变，Goal active，未部署。

Goal 3.1增量K14b4已接普通移动中角色准备武器攻击的伤前防御与跨角色Armor of Agathys专注恢复。攻击源先付反应；吸收元素待附伤和奥能打击仅最终命中后支付/应用。movement_owner_id绑定原移动，另一操作者完成子豁免可续行既有请求，但不能获得新移动权；父/子回执各归本人，控制交接/提交前后故障/双人待选已验。HTTP/回放/嵌套结果/WS按角色过滤私有选择，同时保留公开敌人准备意图。专项13及边界62通过；扩大后端561通过/7失败后修正公开意图过度过滤和WS在线用户夹具，最终整份战斗HTTP/WS/双人3文件200通过。前端94、strict lint/build/OpenAPI109/types/compile/diff通过，日志见专项文档K14b4。角色目标地狱斥责豁免、近战法术、AI主动反应、其他移动嵌套与全部战士/后续子职高环仍待续；非准备攻击源的反伤前吸收元素窗口也须扩展，不能称全量受伤机制完成。Goal active，未部署。

Goal 3.1增量K14b3完成角色准备攻击接入反应前的伤害基础修正：prepare_direct_attack保存raw_damage/原始类型分量，武器与Hunter's Mark/Hex/Divine Favor/Absorb Elements附伤合并同类后再抗性，补角色目标/条件/狂暴防御；准备结果和日志保留原始分量，damage仍为最终值。共用分组规范化类型别名，不重复取整。最终17文件后端513通过；首轮504通过/9失败为旧FakeCombat类级坐标被远程测试污染，改为实例独立拷贝后整组通过。OpenAPI109/types无变化、compile/diff通过，前端未修改沿用K14b2的91项与lint/build。本增量未接角色来源伤前窗口；跨角色反伤/地狱斥责/专注嵌套恢复及K14b2剩余边界仍需继续。神圣狂怒等扩展能力类型/每回合审计未完成。完整战士和后续子职高环Goal active，未部署，证据见专项文档K14b3。

Goal 3.1增量K14b2已接普通移动触发的敌人准备武器攻击伤前暂停：保存触发后实际位置/已付移动成本、原攻击/伤害骰及闪避步法，完成防御、专注不屈和伤后反应再续行；原移动与反应回执同步，刷新/重复请求不再扣费。删除准备近战的旧位置回退，准备动作按触发完成后实际射程结算；角色准备攻击只消费反应，不受本人普通攻击次数已用完阻挡。敌人准备攻击的持续附伤先合并同类伤害再抗性，反应提示保留捕获时AC。最终后端467、前端91、strict lint/build/OpenAPI109/types/compile及diff检查通过，证据和旧夹具修正在专项文档K14b2。角色来源准备攻击的目标防御、近战法术、AI主动反应、跨角色/反应移动的嵌套恢复和普通逐格移动尚待接入；固定5尺准备触发模板/忽略触发选择也待完善。完整战士及后续子职高环Goal仍active，未部署。

Goal 3.1增量K14b1已接普通移动中的借机攻击持久伤前反应：pending_movement_continuation保存原位置/回合/请求、攻击原骰、起身成本、移动计划和已付闪避步法骰；公开快照不暴露内部帧。选择/续行/移动及反应回执单事务，当前控制者可接手，防御→专注不屈→伤后反应逐阶段恢复，哨兵/倒地/最后敌人反伤和重复请求已验。最终后端201、前端90、strict lint/build/OpenAPI109/types/compile通过，原始失败日志保留于专项文档K14b1。下一步准备攻击及其触发位置阶段、近战法术/AI主动反应；普通移动仍起终点处理，逐格与环境豁免待续。准备/机动移动已消费反应，不能另送一次招架。反击、指挥官突击、了解敌人和完整战士/后续子职高环Goal仍active，未部署。

Goal 3.1增量K14a已接招架的普通敌人/传奇近战攻击入口：combat_parry_service只接raw_v1的before_damage单次命中，校验本人已学、资源、非远程/非自身、可反应及真实伤害；支付反应+成长优势骰后先减伤再抗性/HP/专注，不取消命中。幂等、故障回滚和当前控制者回执恢复已验，87及目录/佯攻69后端通过，前端95、lint/build/OpenAPI109无差异/types通过。K14b必须继续持久化移动中借机/准备攻击的伤害前暂停与续行，且保留已付闪避步法骰/剩余路线/原移动回执，不能暂停后重新扣骰或让AC窗口丢失。近战法术和AI同伴主动选择、混合伤害减免类型分配、反击/指挥官突击等仍未完成，Goal 3.1仍active。完整边界见专项文档K14a。

Goal 3.1增量K13a/b已接闪避步法的普通、机动反应和角色准备移动：真实移动才扣骰，请求局部AC窗口停步/异常清除，旧请求指纹兼容。角色准备移动复用逐格执行器，独立全速预算不扣普通池、不借Dash；声明不扣优势骰，触发重验，失效不支付。敌人准备移动修正实际速度/独立池但仍沿用旧起终点结算。K13b修复K13a把选项传给错误组件及原有readyAction API缺失，新增真实页面入口/整页测试。最终相关后端86通过；大回归331通过/1旧断言失败，已在86组修正验证；前端163及最终页面/hook107（重叠），lint/build/OpenAPI109/types通过。当前准备动作仍是预选目标移动后自动执行，非完整自由触发/临时忽略流程。AI主动战技、招架/反击/指挥官突击、了解敌人及完整战士/后续子职高环Goal继续active，详见专项文档K13b。

Goal 3.1增量K12已接入佯攻：附赠动作支付优势骰，condition_durations.feinting_attack绑定本回合/指定目标，在下一次攻击检定消耗，命中才掷追加伤害，回合/战斗结束清除。共用武器与法术入口须传真实combat以防漏结算；普通攻击pending.maneuver保留已支付骰型，禁止同一攻击叠第二战技。Rally/独立战技的maneuver字符串响应与命中战技对象均为有效契约，不要收窄回对象类型。AI法术dice_detail须保留服务器原骰。远程法术近身劣势已按敌对阵营/视线/位面补齐；多束攻击、戏法等级伤害成长、混合伤害类型选择、AI主动战技和其余4战技仍待完成，战士Goal不得提前关闭。证据及明确自订边界见完整专项文档K12。

Goal 3.1增量A–E已接入额外动作排队、冠军成长、第三施法者学习、战争魔法、奥能打击、奥能冲锋及武器绑定。`class_resources.third_caster_unrestricted_spells`保存不限学派名额身份，升级替换继承，休息保留；奥能打击在施法者condition_durations中按战斗和目标保存，普通/AI/持续豁免共同消耗。绑定武器以装备instance_id定位，不能从绑定记录复制物品；weapon_bonds/pending_weapon_bond/current_plane须跨长休保留。新字段和目录已生成API类型。低环目录不足、不屈、全部战技、部分战斗风格及职业AI决策仍未验收完成；详见专项文档，不得把当前战士Goal标成完成。

Goal 3.1增量I纠正不屈优势/劣势规则：仅重掷选定的一颗d20，保留另一颗再取高/低。新ReactionRequest.indomitable_die可选used/other；统一reaction_command_payload在未指定时排除该字段，保持历史回执指纹。动画使用indomitable.rolled_result而非最终采用骰点。原骰缺失不能补造，旧客户端默认重掷较低原骰。相关后端212、前端28、严格lint/build/OpenAPI106/types通过；未完成全部豁免入口或战士Goal。详见专项增量I，后续不得恢复“两颗一起重掷”。

2026-10-21 完整职业与高环专项已启动，执行计划见 `docs/dnd-complete-experience-program.md`。Goal 1新增独立的子职业审计目录（40 PHB + 14扩展；不是执行能力证明），修正新derived的子职业等级门槛及7项高环法术元数据。Mass Heal、Delayed Blast Fireball、Regenerate、Resurrection在专用执行流程落地前拒绝错误的通用结算。后续维护必须同步目录状态、执行路径和生成的API类型；不得仅加标记即称完整支持。

Goal 2已接入服务器子职业选择目录、创建/升级 `feature_choices` 与表单，持久选择放 `class_resources.feature_choices`，长休保留已学战技与选择。动作如潮/引导神力有独立剩余次数并兼容旧布尔值；自然恢复在长休周期内只恢复一次。`get_effective_derived` 按实际身份重新校验子职业能力，不改写掷骰HP；基础吟游激励/气不依赖子职选择。第三施法者仅先校正法术位、智力施法和戏法数量，完整学习及各能力仍由Goal 3后续验收。详细边界及测试证据见专项文档。

2026-10-08 接手评估发现的三项 P1 已在本地修复：五个战斗写接口的匿名分支、后端 greenlet 缺失与未锁定依赖、Alembic 空基线无法建表。迁移同时修复 PostgreSQL 版本列长度和 room-code 索引差异，旧库必须经 `adopt_database.py` 校验后显式接入。具体迁移流程见 `backend/alembic/README.md`。

仍有待处理事项：bcrypt 长密码边界、WebSocket 查询参数中的令牌、依赖漏洞逐项评估、进程内锁/广播对单 worker 的约束，以及 RAG/前端复杂度。不得将依赖锁定或本地迁移通过解释为上述风险或 Stage 8 发布门禁已关闭。

当前维护重点：

1. 生成并验证无 blocker 的 Stage 8 完整证据 manifest。
2. 在公开部署上复验确定性多人战斗同步。
3. 验证 PostgreSQL seed/reset 与部署脚本、nginx WebSocket proxy 一致。

已清理的旧问题：

1. **探索模式下，带技能检定的选项点击无反应**
   - 状态：已修复。
   - 当前代码已经将 `KIND_TO_SKILL_ZH`、`computeChoicePreview` 等技能检定元数据逻辑收敛到 `frontend/src/utils/skillCheck.js`，并由 Adventure 点击路径复用。
   - 回归覆盖：`frontend/src/pages/__tests__/Adventure.smoke.test.jsx` 已覆盖点击 `skill_check=true` 选项、进入掷骰流程、成功/失败结算、调用 `/game/skill-check`，以及将结果作为 `system_action` 回传 `/game/action`。
   - 后续 TODO 以 `docs/rules-coverage-and-experience-todo.md` 为准。

Goal 3.1增量K16b统一偷袭规则：combat_sneak_attack_service按combat_id+战场turn_token记class_resources.sneak_attack_turn，资格冻结实际武器及d20_selection/优势劣势，不得回退attacks_made或第一击判断。普通/直接/AI/角色借机攻击共用，指挥等角色目标命中记录延后至伤前反应完成；Shield取消命中不耗次数。角色借机按离开前位置判定，武器与偷袭合并抗性。新增HTTP含副手、指挥、护盾、AI、借机及提交故障；扩大233通过，最终专项21通过，前端88及lint/build/OpenAPI/types通过，集合有重叠。旧进行中战斗无使用标记的迁移、主动保留偷袭、其他职业指挥附伤及其余战士要求仍待完成；Goal3.1保持active。详细边界和失败/成功证据见专项文档K16b，不代表游荡者或战士完整验收。

Goal 3.1增量K17接入7级战斗大师了解敌人：角色表选择当前在场目标、观察/互动和七选二，经世界时钟1分钟只返回相对比较。原角色指令事务负责版本、重试和当前控制权；结果存角色私有WorldFact。WorldEntity.statistics是私有作者数值，public_gameplay_state必须移除；WorldPatch只合并非空统计字段/属性键，不能被位置或HP补丁清空。世界事件可中断观察，每次事件后检查连续在场，目标离场再返回不算完成。导入作者说明见docs/authored-modules.md。扩大后端161通过，最终导入/观察54通过，前端36及lint/build/OpenAPI110/types通过，集合重叠。特殊感官、NPC世界/战斗数值自动同步、AI能力使用及其他战士要求继续；Goal3.1保持active，未部署。

Goal3.1增量K18a：决斗风格由实际武器+发起攻击前equipment计算，weapon_profile.dueling_bonus冻结；禁止凭当前derived标记补算旧攻击。单手单近战武器可持盾/投掷，双持/双手/远程武器/自然/徒手不获加成；直接/指挥/AI/角色借机共享基础加成且固定2不随暴击翻倍，负修正先合并再取0下限。预览同源。扩大后端244通过、最后65通过（重叠），前端37、lint/build/OpenAPI110/types通过；证据和首次失败详见专项K18a。巨武器战斗两步重掷、双手持握切换/占用、护卫等继续，旧pending无快照保守0的迁移需发布前处理。Goal3.1仍active；之后按已确认PHB/Xanathar/Tasha规划Goal1–13推进，未部署。

Goal 3.1增量K18b：weapon_grip_service提供攻击时双手校验和双用武器持握选择；weapon-grip角色指令绑定装备快照/操作者/版本/回合/幂等，免费切换可在额外攻击之间使用。预览/普通/直接共用入口、角色借机/AI核验盾牌、其他手持物品及擒抱/救援，天然形态不受原形装备限制。weapon_profile冻结实际双手及GWF资格；普通与暴击武器骰的1/2只重掷一次，保留原/新骰，不重掷职业附伤；前端明确当前自动政策。最终后端18文件314、前端4文件51通过，lint/build/OpenAPI111/types/diff通过，失败与最终证据见专项文档K18b。玩家逐骰选择、敌人/装填/其他反应的完整手部规则、AI主动换握和旧pending迁移仍待完成，不能标全部风格完成。护卫反应及其余战士/后续职业高环继续，Goal active；未部署。

Goal 3.1增量K19a已接平面立定/助跑跳远：jump_mode绑定原移动指令，running包含本次前10尺助跑，冠军7级只增助跑长度；5尺格/真实移动预算/困难落地DC10杂技倒地/反应前后续行与原骰持久回放已验。char_brief/entity_snapshot与角色表共用jump和weapon_grip_options，补K18b战斗快照缺选项。后端10文件133、最终移动续行3文件60（重叠），前端7文件149与lint/build/OpenAPI111/types/diff通过。完整逐段移动触发、助跑中断/空中坠落、高低差/抓边/低障碍、任意既有助跑、距离增益、AI/探索/反应跳跃及指导术等完整可选检定仍待完成，不能标完整冠军/战士。详见专项文档K19a；Goal active，未部署。

Goal 3.1增量K19b已接带request_id角色普通移动及跳远助跑的地面逐格结算：途中借机/准备/危险地形按实际位置触发，断线与子反应续行保存整条原请求和已完成路段，闪避/起身不重复付费，停步只记已走成本。哨兵当回合额度归零，救援/拖拽结果汇总，危险助跑不再一律拒绝，HTTP显示沿途多次伤害。旧无route待处理帧按旧语义恢复。最终后端15文件227、前端7文件151及strict lint/build/OpenAPI111/types/diff通过；初始路径引用/旧预期/清理时序/旧夹具失败及复验完整记录于docs/dnd-complete-experience-program.md K19b。空中段仍整段结算，途中拦截/坠落/高度、既有助跑、距离增益、AI/探索/反应跳跃、环境可选豁免和完整感官等继续；无编号旧入口/非角色实体尚未迁移，不能标完整冠军或战士。Goal3.1保持active，后续3.2–3.5、4、5、6–7、8及Xanathar/Tasha的9–13计划不变；仅本地，未部署/推送/改真人档。

Goal 3.1增量K19c：空中长跳按投影格结算借机/准备反应，公开jump_in_flight用于刷新提示，原路线/已付骰/回执原子恢复；中断按平面地图实际位置落地，只计已走距离，困难落地与接触危险仅结算一次，昏迷落地倒地。推动/共用地形入口在掷骰前排除空中接触；起跳后长度冻结为项目时序裁定，旧K19b粗空中段和无route帧兼容。最终后端16文件248、前端7文件152通过，lint/build/OpenAPI111/types/diff通过；初始失败与修正见专项文档K19c。当前没有高度，不能称完整坠落/跳高/三维推动；特殊感官、距离增益、可选检定、通用环境反应、护卫、巨武器逐骰选择和其余战士缺口继续。Goal3.1及后续PHB/高环/Xanathar/Tasha规划保持，未部署/推送/改真人存档。

Goal3.1增量K20a：普通敌人AI武器攻击已接持盾护卫的before_attack选择，真实盾牌/风格等级/5尺被保护目标/看见攻击者/反应核验；不提前掷骰或扣弹药，原AI次数和目标恢复，护卫只影响一击，后续目标护盾术可独立结算。pending_protection私有，按当前控制者投影/回执/提交恢复；AI同伴采用首个合法机会自动使用。共用resolve_melee_attack补状态优劣势合并与倒地距离，抵消只掷一骰。后端扩大223、共用137、最终专项37（重叠），前端158与lint/build/OpenAPI111/types/diff通过；失败修正及证据见专项K20a。传奇/借机/准备/角色/法术攻击护卫入口、完整感官与AI资源策略继续，不标完整风格；Goal3.1及后续范围保持active，未部署/推送/改真人存档。

Goal3.1增量K20b接通传奇攻击前护卫及原窗口续行：pending_legendary_resolution私有父流程保存已付动作、原目标和子反应身份，护卫→护盾/招架→专注不屈/斥责或未中反击统一事务，原窗口和已完成选择回执同步，源骰不重掷、次数不重扣。父流程未结束不得清理战斗，快照/WS必须隐藏内部帧。扩大后端224通过/1新测试断言失败（纯豁免不应创建敌人状态），修正后最终3文件57通过，包含新增22项；前端106、strict lint/build/OpenAPI111/types/diff通过，原始失败及边界见专项文档K20b。尚未接移动/借机/准备等其他攻击前护卫入口，不能标风格或完整战士完成；Goal3.1及后续PHB、高环、Xanathar/Tasha仍继续，本地未部署。

Goal3.1增量K20c接入普通移动的敌方借机、敌方/角色准备武器攻击前护卫：pending_movement_attack私有父流程绑定源/目标/回合，真实触发位置判断资格，选择前不掷骰或扣源反应/弹药/帮助；原路线、已付移动及闪避步法保留。护卫→防御/反伤专注链与此前回执同步，当前控制者投影及提交前后恢复已验；无效源攻击清帧防卡死。前端等待日志明确尚未掷骰，选择后只展示实际源攻击骰。后端扩大254、专项最终31（重叠），前端228及lint/build/OpenAPI111/types/diff通过；首次测试夹具失败和边界见专项文档K20c。主动/指挥/反击/法术等攻击护卫及其他战士缺口继续，不标完整；Goal3.1及后续PHB、高环、Xanathar/Tasha计划不变，仅本地未部署。

Goal3.1增量K20d接入普通两步攻击的攻击前护卫：pending_attack_declaration私有保存原请求，验证范围/持握/弹药和可选资源后暂停，护卫完成仅恢复命中、伤害仍由原攻击者确认。pending_attack_intent只给当前攻击操作者恢复，awaiting_attack不冒充未中/虚构骰，attack_roll_resumed阻止提前AI推进；旧/action等待及重试保留。双方控制转移、并发/两阶段提交故障、单revision、副手/战争魔法/动作如潮/精准已验。最终后端302、专项26（重叠），前端258与修复Hook依赖后58（重叠）、strict lint/build/OpenAPI111/types/diff通过；首次夹具/监听器失败与边界见专项文档K20d。普通角色受击伤害反应链、指挥/反击/法术护卫及其他战士缺口仍继续，Goal3.1及后续PHB、高环、Xanathar/Tasha保持，仅本地未部署。

Goal3.1增量K20e接入指挥官突击攻击前护卫：同伴接受支付反应后保存原选择，护卫后再掷骰/耗弹药，指挥资源与同伴攻击池不重复消费。commanders_owner_id区分指挥者/攻击者，父流程写回前重读状态，支持指挥者兼护卫。护卫→护盾/反击/双方专注与旧回执同步；失效攻击清理且不自动换目标，响应返回当前反应者资源。扩大后端219、最终两文件57含新增21（重叠），前端260及strict lint/build/OpenAPI111/types/diff通过；首次NPC夹具身份失败及边界见专项文档K20e。反击自身护卫、普通角色伤害反应链、法术护卫及其他战士缺口继续，Goal3.1及后续PHB/高环/Xanathar/Tasha不变，仅本地未部署。

Goal3.1增量K20f接入角色准备／指挥未命中后的反击攻击前护卫：pending_riposte_resolution私有保存原请求／目标／已支付战技，原父事务内护卫后再掷骰，继续双方专注并恢复移动或指挥。资源不重复支付，旧回执同步，当前控制者／WS私有投影／提交前后故障已验；失效反击明确取消，不自动改打其他目标。后端最终11文件267通过含新增22，前端262及strict lint/build/OpenAPI111/types/diff通过；首轮私有提示和Bless夹具失败及证据见专项文档K20f。普通角色主动受击完整反应链、法术与其他移动护卫、敌人阵营／完整感官／AI策略及其他战士缺口继续，Goal3.1与后续PHB／高环／Xanathar／Tasha计划不变，仅本地未部署。

Goal3.1增量K21a修正普通两步攻击的原始伤害基础：武器／战技／偷袭及持续／吸收元素附伤先保留分量，按同型合并后统一角色／敌人抗性，避免重复取整与角色防御漏算。HTTP/日志/WS新增raw_damage、damage_components和damage_resolution_components，UI显示分类型结算；原目标移除在伤害骰／附伤消费前取消，原回执可恢复，已付攻击保留。后端13文件432、前端181及lint/build/OpenAPI111/types/diff通过，详见专项文档K21a。普通主动攻击的护盾／招架／反击父流程仍须接入，尤其命中战技／奥能打击／偷袭／吸收元素提交时序不能提前结算；神圣狂怒等既有扩展缺口及完整战士／后续Goal继续，仅本地未部署。

Goal3.1增量K21b第一步：普通两步攻击及精准改中在命中效果前暂停护盾术，pending_active_hit私有帧固定原骰／目标／回执；挡下不登记新奥能打击、不开放命中战技／伤害，成功命中后交还当前攻击操作者。护卫→护盾、资源失效放弃、控制转移／WS投影／提交恢复、动作如潮交接已验。共用Shield保留自然与强制暴击区别且不叠加已有护盾；AI战争魔法敌人命中保留奥能打击。后端扩大441通过／10个旧装备夹具失败后，修正equipped，最终四文件119通过含新增25，前端五文件130及lint/build/OpenAPI111/types/diff通过；完整失败与复验证据见专项文档K21b。普通伤害阶段招架／闪避／吸收元素、反击／反伤／双方专注／斥责父流程仍未接完；护盾升环／契约位／手部／反制、AI及其他入口继续。Goal3.1及后续范围保持active，未部署／推送／改真人档。

Goal3.1增量K21c：普通两步攻击保存完整原始伤害，等待招架／灵巧闪避／吸收元素／伤害切割选择后才扣HP；原骰、一次性附伤、根伤害回执／双人控制转移及事务恢复已接入，混合元素与分类型减免日志／等待UI／最终WS字段已验。十三文件429通过／4个新d6点数夹具失败，修正后最终三文件56、WS补验新增整文件22通过；前端181及strict lint/build/OpenAPI111/types/diff通过，详见专项文档K21c。后续仍需普通伤害父流程的专注不屈／反伤来源防御／斥责／未命中反击；吸收元素下一回合时机、混合类型自主选择、等待参与者异常移除清理未完成。完整战士及PHB高环与Xanathar/Tasha后续Goal继续，仅本地未部署／推送／改真人档。

Goal3.1增量K21d：普通主目标伤害／寒冰护甲反伤接持久专注不屈，冷冻抗性、双方任意顺序选择、原HP与伤害回执、招架后选择、准备法术／关联效果清理和双人控制交接已验。动作如潮与机动移动／战斗结束延后到专注完成。后端扩大303及最终72、机动联动58（重叠，新增26项）通过，原夹具失败见专项文档；前端最终98及strict lint/build/OpenAPI111/types通过，记录见K21d。横扫额外目标／环境等专注、反伤前来源防御、伤后斥责／未命中反击、异常参与者清理和完整战士及后续范围继续，Goal active，仅本地未部署／推送／改真人档。

Goal3.1增量K21e接通普通两步攻击寒冰护甲反伤前的吸收元素／放弃，固定反伤标is_attack=false，不开放护盾／招架／灵巧闪避／切割伤害或再次护甲反伤。pending_active_aftermath同时等待反伤防御与双方专注；refresh_aftermath同步原伤害及各子回执、dice_result、HP和等待标记，全部选择结束后才后续移动／斩击／结战。新增25项HTTP，扩大328通过，最后元数据／回执日志修正后四文件103通过（重叠）；前端128、strict lint/build/OpenAPI111/types/diff通过。吸收元素下一回合附伤时机、普通伤后斥责／未中反击、其他伤害入口、管理操作移除角色恢复及更早移动子回执标志仍未全覆盖；详见专项文档K21e。Goal3.1与后续PHB／高环／Xanathar／Tasha保持进行中，不标完整，仅本地，未部署。

Goal3.1增量K21f接通普通两步近战未命中后的反击，精准选择结束后才判定。pending_active_miss私有帧持久原攻击和回执，公开恢复请求／pending_riposte；完整等待护卫、反击受击防御、双方反伤专注、伤后斥责及反击的反击，未结束前不晋级动作如潮／结战。后续专注仅刷新对应触发的记录，不能覆盖前次反伤豁免。新增37项HTTP，扩大219通过；末次四文件105通过（含37，重叠），整份combat_endpoints此前通过，新夹具失败与修正记录见专项文档K21f。前端130、strict lint/build/OpenAPI111/types/diff通过。普通命中伤后斥责、近战法术／其他入口、AI／敌人目标、武器选择与完整施法规则、管理操作移除旧档恢复仍待续；Goal3.1与后续PHB／高环／扩展保持active，仅本地，未部署。

Goal3.1增量K21g接通普通武器主目标及护甲反伤来源的伤后斥责，pending_active_aftermath持久队列在原防御／双方专注完成后逐项继续；反应法术的激励、不屈、火伤减免、专注和反向斥责不覆盖原事件。原骰／各自专注记录和根／子回执、当前控制权、事务重试保留；活状态必须显式清零耗尽临时HP与空持续效果，切割原火伤骰后再豁免／抗性。新请求分派须要求非空pending_reaction_id，旧pending伤害来源使用已验证实际攻击者。扩大399通过／4失败经路由兼容和夹具修正，完整combat_endpoints等四文件246通过，末次四文件114通过含新增41（重叠）；前端121、strict lint/build/OpenAPI111/types/compile/diff通过，完整失败证据及限制见专项文档K21g。仍需其他伤害入口／命中战技时序、吸收元素下一回合附伤、完整施法资源／成分／AI、异常移除及旧档迁移；Goal3.1与后续PHB／高环／Xanathar／Tasha保持active，仅本地未部署。

Goal3.1增量K22a（2026-10-22，本地未部署）：吸收元素改为独立施放／战斗／回合记录，抗性下一本人回合开始到期，附伤仅该回合首次近战武器／徒手命中且回合末到期。普通／直接反应／副手共用真实战斗身份，保留独立抗性来源与新旧施法，旧无时钟附伤不再无限期触发；回合末待选、读档／重复请求、提交故障、开始地形、AI同伴、结束战斗／时间清理已验。paths159，lifecycle34，boundaries33；扩大315通过／1旧传奇回执断言失败后修正既有已完成语义，完整WS等final92通过，最后独立来源到期expiry70通过（集合重叠）。前端121、strict lint/build/OpenAPI111/types通过，日志见docs/dnd-complete-experience-program.md K22a。近战法术附伤／完整受伤入口／AI主动策略、成分及资源选择仍待K22继续；完整战士与后续PHB/Xanathar/Tasha Goals保持active，未推送、未部署、未改真人档。

Goal3.1增量K22b接通吸收元素的真人／准备共用确认与AI角色近战法术附伤，按真实本人回合和命中消费；分类型伤害先合并再豁免／抗性，保留未知类型基础伤害及暴击／原骰。刷新／并发／提交恢复和双人控制交接、0HP法术暴击已验，历史日志和真人动画显示附伤骰。扩大后端243通过／1新夹具参数失败，修正后final49通过含新增45项（重叠），前端94及strict lint/build/OpenAPI111/types/compile/diff通过，原始失败和限制见专项文档K22b。发现戏法等级成长尚未进入实际掷骰／预览，K22c必须优先补；完整法术反应窗口、施法成分／资源／AI策略及完整战士与后续PHB高环／Xanathar／Tasha仍继续。Goal active，仅本地，未部署／推送／改真人档。

Goal3.1增量K22c：伤害戏法按真实角色等级的5／11／17分界成长，预览／真人确认／直接与准备施法／AI共用，暴击增加成长后骰组。pending、ready及AI豁免续行保存施法时等级，旧pending回退真实角色；前端列表和计划按当前角色显示。贯通检查发现并修复entity_snapshot遗漏level，不能只依赖前端夹具。魔能爆独立beam_count_scale仍仅单束，明确标注未完成。扩大后端385通过；随后新增快照断言出现16失败并修复生产字段，最终五文件285通过含新增56项及完整WS／战斗HTTP（重叠）。前端59、strict lint/build/OpenAPI111/types/compile/diff通过，初始夹具失败及证据见专项文档K22c。特殊戏法／多束、怪物施法等级导入、法术完整防御／反应与回执续行及完整战士／后续PHB高环／Xanathar／Tasha保持待续，Goal active；仅本地未部署／推送／改真人档。

Goal3.1增量K23a：真人攻击型法术角色目标在确认后支付施法资源、等待护盾／放弃，保存原命中骰与私有续算帧，随后一次结算伤害／动作／战争魔法。挡下不消费吸收元素附伤，原施法和反应回执原子恢复；双人接管、资源失效、自身目标及施法者删除清理已验。修复已有护盾状态未进入法术命中，统一中文／英文护盾识别。最终完整HTTP／WS251通过，补故障与反应服务66通过含新增34（重叠），路径74／法术回归133，前端91和strict lint/build/OpenAPI111/types/compile/diff通过；初始夹具失败与实际缺陷见专项文档K23a。仍需魔法飞弹专用触发、AI／准备法术、护卫／伤害防御／后续反应与专注不屈、完整施法资源／成分／同回合限制；Goal3.1及后续PHB高环／Xanathar／Tasha继续active，支持保持simplified，仅本地未推送／部署／改真人档。

Goal3.1增量K23b：普通真人魔法飞弹接独立护盾／放弃触发，无攻击骰或AC比较；共用效果层和AI伤害执行器识别已有shield_spell，免疫时不掷伤害／扣HP／触发专注或濒死失败。准备施法按释放时状态判定；机械免疫文案用于真人／AI／准备日志。修复单体伤害多目标请求忽略后续目标并跳过防御的问题，提前拒绝、旧pending安全取消。新增22项HTTP和2项前端，最终完整HTTP／WS及相关单元285通过，扩大186／路径106（重叠），前端93及strict lint/build/OpenAPI111/types/compile/diff通过；原始AI重放夹具错误见专项文档K23b。AI过期回合409后刷新，不承诺原回执重放。AI／准备新的护盾选择续行、逐弹分配与伤害事件、其他法术防御／后续反应及完整施法规则仍待续；Goal3.1及PHB高环／Xanathar／Tasha继续active，支持保持simplified，仅本地未推送／部署／改真人档。

> Goal3.1 K23c（2026-10-22，本地未部署）：AI攻击型法术命中或魔法飞弹指向角色后可等待护盾／放弃；冻结原决策／命中／施法上下文，共用原子恢复，反应费用／伤害／回合推进／回执共同提交。新增30项HTTP含并发、提交前后故障、初次响应丢失、原上下文冻结、双人控制转移／私有WS；发现并修复防御者紧接下一回合时响应仍带已到期护盾。regression五文件182、前端108、strict lint/build/OpenAPI111/types通过；完整HTTP／WS／遭遇目标以专项文档追加结果为准。护盾和飞弹仍simplified，准备法术、怪物护盾决策、其他防御与资源／逐弹结算未完成。Goal3.1保持active，后续PHB及Xanathar／Tasha规划不变；无线上／真人档／API变更。详见docs/dnd-complete-experience-program.md K23c及workspace outputs/dnd-complete-20261021/goal31-k23c-*.log。
> K23c最终门禁：final-http四文件259项全部通过（146.01秒），包含新增30项、完整战斗HTTP／联机WS／遭遇目标；与182项重叠。Python编译、diff及schema／types无差异检查通过。仍仅本地，Goal3.1未完成。

> Goal3.1 K23d（2026-10-22，本地未部署）：普通移动触发的准备攻击法术／魔法飞弹可等待护盾，私有续算帧接入原移动事务，保留原命中／施法属性／已付费资源；角色与怪物攻击戏法、服务端已有预付记录的怪物有环法术均覆盖。新AI准备宣告／支付入口未实现。修正释放重复消费动作／开启战争魔法，并提前校验准备宣告的第三施法者已知法术、支持状态、野性变身与附赠施法冲突。新增43项HTTP；regression六文件115、前端108、strict lint/build/OpenAPI111/types通过，完整HTTP／WS门禁见专项文档追加结果。普通移动后的陷阱、倒地停步、连续法术、提交故障、控制交接／私有投影已验；AI自主移动／反应移动及其他施法防御仍待续作。Goal3.1 active，仅本地，无线上／真人档／API改动。详见docs/dnd-complete-experience-program.md K23d及workspace outputs/dnd-complete-20261021/goal31-k23d-*.log。
> K23d最终门禁：final-http七文件318项全部通过（157.10秒），含新增43项、完整战斗HTTP／联机WS及施法相关单元；与115、132项重叠。前端108、build3.34秒、编译／diff／schema类型同步通过。仅本地，Goal3.1继续active。

> Goal3.1 K23e（2026-10-22，本地未部署）：现有战斗反应施法与附赠动作施法按同一本人回合双向互斥，其他人的回合不误用旧记录；动作如潮保留施法历史并仍可连续两个有环动作法术。真实支付后保存反应施法标记，提示／快照／提交共用校验；旧待确认冲突无新增消耗取消，失效反制保留放弃，前端显示不可用原因。新增26项HTTP及4项单元／2项前端；最终十四文件后端501、前端153、strict lint/build/OpenAPI111/types/compile/diff通过，初始瞬移测试夹具缺落点及完整证据见专项文档K23e。嵌套反制现场父流程、战斗羽落、怪物决策、AI自主／反应移动准备法术防御和完整施法资源／成分及后续PHB高环／Xanathar／Tasha继续，Goal3.1 active；仅本地，未推送／部署／改真人档。

> Goal3.1 K23f（2026-10-22，本地未部署）：AI同伴接近攻击改用逐格普通移动，准备法术／借机攻击可等待防御并恢复剩余路线和原AI决策；保存移动阶段、原目标／攻击数，倒地停攻、操作者交接及真人接管后取消AI攻击已验。AI回合外层统一提交和广播，修复客人提示提前被过滤、AI内部帧对其操作者泄漏；非AI无ID请求不会生成AI续算。新增29项专项；主回归351、交接69、末次专项29、规则8及前端153、strict lint/build/OpenAPI111/types/compile/diff通过，集合重叠及原始失败见专项文档K23f。AI冲刺／脱离／怪物移动、拖拽第三者和完整战士／后续PHB高环／Xanathar／Tasha继续，Goal active；仅本地，未推送／部署／改真人档。


> Goal3.1增量K23g（2026-10-22，本地未部署）：AI同伴冲刺／脱离接战接普通逐格移动与持久防御选择，动作／冲刺额度／起身成本只付一次，按原行动收尾而不再攻击或请求模型；真人接管保留已付动作，多人AI操作者转交及借机／准备区别已验。后端最终十文件406通过（含43新增）和简单动作单元4通过；前端153、strict lint/build/OpenAPI111/types、编译与diff通过。首轮缺参数和新增测试断言时机／遗漏导入已修正，原始证据见专项文档K23g。怪物自主移动、拖拽第三者反应、完整施法与战士验收仍待续，Goal active；后续PHB职业／高环与Xanathar／Tasha Goal9–13不变。仅本地提交，未推送、部署或修改真人档。


> Goal3.1增量K23h（2026-10-22，本地未部署）：怪物接近、冲刺、脱离及攻击后游击撤步改用普通逐格路线，途中准备／借机／危险、飞掠／哨兵、致死停步与最后敌人清理接通；每格重读怪物HP／状态，撤步保存已完成攻击摘要。修正怪物最低20尺速度、范围外取消真人准备攻击和规划器斜穿墙角／占位问题，删除旧粗粒度脱离移动实现。最终十七文件514通过（含43新增），前端153及strict lint/build/OpenAPI111/types/compile/diff通过；原始失败与阶段性集合见专项文档K23h。怪物护盾决策、普通拖拽第三者触发／防御及反应移动父流程、完整施法与战士验收仍待继续，Goal active；后续PHB高环与Xanathar／Tasha Goal9–13不变。仅本地提交，未推送／部署／改真人档。


> Goal3.1增量K23i（2026-10-22，本地未部署）：普通及AI拖拽逐个触发准备动作，保存参与者／位置／进度；护卫、准备武器／法术护盾及后续专注／报复区分移动所属实体与受击者，原路线／资源／回执持续恢复。普通擒抱对象补危险伤害，被强制拖拽者不额外借机；修正怪物准备伤害法术误排除0HP未死亡原目标。新增30HTTP＋6单元，最终二十文件660与前端153、strict lint/build/OpenAPI111/types/compile/diff通过；夹具失败和真实救援遗漏的原始证据见专项文档K23i。反应移动第三者防御及嵌套父链、怪物护盾决策、完整施法／战士验收仍待续；同格准备先于危险的现有顺序未改。Goal3.1 active，后续PHB高环和Xanathar／Tasha Goal9–13不变。仅本地提交，未推送／部署／改真人档。


> Goal3.1增量K23j（2026-10-22，本地未部署）：机动攻击的独立半速移动可持久等待借机护卫／专注不屈、乘员准备攻击／法术护盾及反击，保存路线／参与者进度／已付反应和闪避骰，普通移动池不变。初次与子选择原子提交原伤害／机动／子回执，延后结束清理，支持多人私有投影和控制转交；护卫后攻击骰返回前端。新增27HTTP＋2前端，扩大十六文件643、末次三文件80（重叠）、前端155及lint/build/OpenAPI111/types/compile/diff通过；首次夹具成本／施法属性失败见专项K23j。准备移动及其嵌套父链仍未接第三者防御，怪物护盾／完整施法与战士验收继续；Goal3.1 active，后续PHB高环和Xanathar／Tasha Goal9–13不变。仅本地，未推送／部署／改真人档。


> Goal3.1增量K23k（2026-10-22，本地未部署）：角色准备移动接入持久防御与嵌套父链，按深度保存同一角色的多个移动帧；子移动完成后逐层恢复普通／机动移动，已支付反应、路线进度和防御回执保留。私有pending_movement_continuation内的outer_frames不得直接投影给客户端；读取父帧必须按depth，不能假设当前顶帧就是普通路线。合法子移动改变父角色位置时先验证整条父链，再更新恢复位置并让原路线按displaced停步；不可重复施加内层终点危险。所有子回执要随最终父结果更新位置及快照，支持后续再次暂停。角色Ready的返回摘要可pending；怪物Ready仍是旧分支。验收、失败原始证据和当前限制见专项文档K23k；Goal3.1保持active，PHB高环及Xanathar／Tasha规划不变。仅本地，未推送／部署／改真人档。

> K23k验收补充：扩大回归684通过／1旧借机日志字段失败，补回attack骰子字段后最终46（37新增HTTP＋旧失败＋8规则）通过；前端155、lint/build/OpenAPI111/types/compile/diff通过。集合重叠，原始失败保留在专项证据中。Goal3.1仍active。


> Goal3.1增量K24：护盾术各现有入口共用available_shield_slots／apply_shield_spell支持1–9环选择，新增可选ReactionRequest.spell_slot_level（严格整数，仅shield）。原请求省略字段时按最低可用环级，指纹须继续排除None；显式选择失效不得自动换环级。护盾效果不随环级增益，持续元数据保存spell_level，回执effect返回slot_used／slot_level。前端相同类型的选项按环级配对费用，重连保存原选环。地狱斥责等其他反应仍保持原资源规则，勿混入本字段。支持仍simplified，独立契约／免费次数／完整成分等未完。当前战士缺口复核及验收证据见专项文档K24，优先补不屈环境豁免、战斗大师跨入口主动战技和奥法施法依赖。Goal3.1 active；本地未部署。


> K24验收补充：扩大632通过／4旧进程地狱斥责提示异常，修复后受影响移动／多人WS及单元110全过；合法19级EK单个4环位夹具的最终专项52全过。前端168、strict lint/build3.61秒/OpenAPI111/types/14文件compile/diff通过；集合重叠及原始日志见专项文档。Goal3.1 active，仅本地提交未部署。


> Goal3.1增量K25a：普通移动新增hazard阶段，在进入格子并付移动力后保存逐受害者危险队列；hazard_save的source为ordinary_move，原伤害骰／save／position在私有continuation中保留，resume_hazard_save只结算一次并回填depth0移动帧hazard_results，最终由finish_movement_reaction原子提交原移动及所有子回执。hazard阶段不可重跑Ready／落地／移动成本，也不可把已到len的ready_trigger_index当作待处理Ready索引；refresh_movement_hit_state需跳过该阶段。HTTP／快照／WS隐藏hazard continuation。共用hazard伤害支持传入已完成save，AI可自动使用不屈。19项新HTTP、早期失败和完整门禁见专项文档K25a。真人回合开始／推离／反应移动／瞬移／中断跳跃及环境专注等仍待接入；完整战士及后续Goal继续，不能标完整支持。仅本地未部署。


> K25a最终门禁：扩大533通过／3失败，2项旧AI路线夹具已纠正，另修复paused_normal_move继承累计hazard_results导致摘要重复；只清当前段摘要再合并已完成路线，不丢真实多受害者记录。最后七文件129（含19新HTTP）通过；前端168及strict lint/build3.78秒/OpenAPI111/types/9文件compile/diff通过。原始日志及未完成环境入口见专项文档，Goal3.1继续active，仅本地未部署。


> Goal3.1增量K25b：结束／延迟／AI回合切换的危险豁免以source=turn_start保存原骰／位置及后续窗口上下文，选择完成后只结算危险，不重跑推进、冠军恢复或准备到期；巢穴／传奇延迟构建。新服务负责原子提交并按危险事件刷新结束回合和前置反应回执，原操作者若也是受害者必须同步turn_state清除旧等待标记。AI法术／特殊／反制响应须保留advance_result的新提示；多人私有投影和AI窗口权限沿用共用入口。新增27HTTP，扩大372通过／2旧缺HP的AI夹具失败，修正后最终七文件114通过；前端六文件148及strict lint/build3.54秒/OpenAPI111/types通过，原始失败与边界见专项文档K25b。环境专注／伤害防御、推离／反应移动／瞬移／中断跳跃等真人入口与完整战士／后续PHB高环／Xanathar／Tasha继续，Goal3.1保持active，仅本地未部署。


> Goal3.1增量K25c：持久机动／角色准备移动在进入格并付费后保存hazard阶段，source=reaction_move绑定所属者／depth／participant_index；选择只结算该参与者，再从本格准备触发继续，不重走格、不重付反应／闪避骰。新增伤害回调保留旧专注／抗性处理，准确原父帧及子回执同步；同角色嵌套帧与拖拽第三者、提交前后故障、多人的私有提示／控制转交已验。新增26HTTP＋1前端，最终十二文件337、前端149及strict lint/build/OpenAPI111/types/7文件compile/diff通过，夹具失败和详细证据见专项文档K25c。真人推离／瞬移／中断跳跃、旧无持久父帧／怪物准备移动及完整环境专注／伤害防御继续；完整战士及后续PHB高环／Xanathar／Tasha保持active，仅本地未部署。


> Goal3.1增量K25d：奥能冲锋以source=arcane_charge保存已完成瞬移和原职业特性请求，危险豁免完成后原子刷新feature／reaction回执，公共职业特性日志移除pending_indomitable；HTTP响应及重放走当前控制者投影。普通持久跳跃被打断时先结束飞行并完成一次落地检定，再以phase=hazard及terminal_move_response保存终止路线，恢复绕过路线段／落地检定，沿用原移动和全部子回执事务。新增31HTTP＋2前端，最终后端十二文件267、前端三文件60、strict lint/build3.41秒/OpenAPI111/types/10文件compile/diff通过；阶段证据见专项文档K25d。真人推离、其他瞬移、环境伤后专注／反应链及完整战技／奥法施法与战士终验仍待续。Goal3.1 active，后续PHB高环与Xanathar／Tasha Goal9–13不变；仅本地，未推送／部署／改真人档或API配置。


> Goal3.1增量K25e：推离进度保存于pending_active_aftermath.pushing（原路线／cursor／enter-hazard-ready阶段），hazard_save.source=pushing按原攻击／目标／位置／cursor续算。已有武器专注提示先完成，避免被环境不屈覆盖；原武器伤害／优势骰／攻击次数／叙述只执行一次，所有damage和先前招架／专注／环境回执更新位置与状态。新增pending_pushing供前端持久恢复及明确等待；实际位置改变则停止旧路线，动态障碍按现位置重查。新增25HTTP＋4前端，扩大492及最终相关91（集合重叠）、前端134、strict lint/build3.41秒/OpenAPI111/types/8文件compile/diff通过，原始失败见专项K25e。推离Ready防御／嵌套移动仍走旧同步分支，环境伤后完整反应链、其他瞬移／旧移动、跨入口主动战技和完整奥法施法／战士终验继续。Goal3.1 active，后续PHB高环及Xanathar／Tasha Goal9–13不变；仅本地未推送／部署／改真人档或API配置。


> Goal3.1增量K25f（2026-10-22，本地）：推离Ready接持久护卫／护盾／招架／不屈／反击与嵌套角色准备移动；kind=pushing的depth0帧以被推目标为owner，按深度恢复到原攻击。环境选择继续K25e帧，原伤害／资源不重复；内层合法位移停止旧路线。仅经父链和原攻击验证的子选择作用域可越过pending_attack；保留原req指纹。第三者／敌人状态及旧子回执同步，movement_hit关联刷新后续专注日志。新增25HTTP＋3前端，扩大334通过、末次相关75通过（重叠）；前端四文件170、strict lint/build3.70秒/OpenAPI111/types/9文件compile/diff通过。首次指纹失败、夹具修正及第三者汇总遗漏见专项K25f原始证据。怪物Ready移动仍旧分支，环境伤后完整防御、跨入口主动战技、完整奥法施法／战士终验继续；Goal3.1 active，后续PHB高环及Xanathar／Tasha Goal9–13不变。仅本地，未推送／部署／改真人档或API配置。


> Goal3.1增量K25g（2026-10-22，本地）：持久角色环境入口统一伤后专注／不屈。hazard_concentration＋completed_hazard存在私有concentration continuation，完成选择后沿原普通／反应／推离／回合开始／奥能冲锋／落地父流程续算，严禁再次扣环境HP或重掷首骰。清关联效果和准备法术，临时HP仍检查、零伤害不检查、昏迷自动中断；旧环境选择回执同步专注结果。新增57HTTP＋3前端，扩大298及最终57通过（重叠），规则单元45、前端149、strict lint/build3.86秒/OpenAPI111/types/13文件compile/diff通过；旧即时专注预期、夹具及历史指纹测试修正详见专项K25g证据。吸收元素等伤前反应／旧入口／怪物专注、跨入口主动战技、完整奥法施法与战士终验继续；Goal3.1 active，后续PHB高环及Xanathar／Tasha Goal9–13不变。仅本地未推送／部署／改真人档或API配置。


### Goal 3.1 K26a 接续（2026-10-23，本地未部署）

准备攻击入口可预用精准，合法触发/护卫完成后才扣骰；成长骰、原d20/暴击/伤害、资源耗尽普通攻击、原请求恢复、多人控制交接接通。新增Ready可选稳定ID及刷新后已准备状态，旧准备法术/移动兼容。最终新增后端36、旧Ready40、前端145及状态补验31（重叠），strict lint/build/OpenAPI111/types及9个Python文件编译通过；回归169/1新增单测预期失败与修正见专项文档，非后端全量通过。日志goal31-k26a-*。Goal3.1仍active：Ready触发接受/放弃、掷骰后精准/命中后战技、借机/AI主动战技、EK施法与完整战士验收继续；PHB后续职业/高环及Xanathar/Tasha Goal9–13不变。未部署、未改真人存档/模型配置，无真实API、浏览器或公网验收。


### Goal 3.1 K26b 接续（2026-10-23，本地未部署）

真人准备攻击触发改为接受/忽略：忽略保留准备和反应，同一触发不重复询问；普通/AI路线、机动、角色准备移动嵌套及推离接入原父动作续行。护卫/招架/反伤/专注链、原回执、提交故障、私有投影及真人/AI控制交接已验，内部ready_trigger_decision不公开且完成攻击后清理。新专项27，最终含旧精准/护卫共86通过；旧准备/AI回归156/3旧自动触发断言失败后3复验通过（重叠），前端75、strict lint/build/OpenAPI111/types、12Python编译通过；初始失败与证据见专项文档/goal31-k26b-*日志。Goal仍active：准备法术/移动自主发动、怪物准备移动旧分支、掷骰后/命中后跨攻击战技、AI主动战技及EK完整施法待续。后续PHB/扩展子职业/高环Goal范围不变，未部署或修改真人档。


### Goal 3.1 K26c 接续（2026-10-23，本地未部署）

真人准备法术/移动已接K26b的持久发动/忽略选择，保留法术能量与专注、独立移动预算、嵌套父动作和当前操作者权限；before_ready_action等待阶段覆盖普通/机动/推离续行。专注消散时已有提示可忽略解锁，已忽略的旧内部记录清理；接受后护盾、借机、不屈及原回执不重复扣费。新增32HTTP，最终含旧攻击/AI/预算143通过、父链105通过，旧端点/跨玩家/专注77通过及四项广播修正后4通过（各组重叠）；前端77、strict lint/build4.22s/OpenAPI111/types、18Python编译/diff通过。旧自动执行预期、测试helper导入及广播私有投影断言的原始失败见专项文档和k26c-*证据，非全量/公网验收。Goal3.1 active：怪物Ready移动旧分支、跨入口后掷骰/命中战技、AI主动战技、完整EK施法和战士终验仍继续；PHB及Xanathar/Tasha后续Goals不变。仅本地，未推送/部署/改真人档、API配置或调用真实模型。


### Goal 3.1 K26d 接续（2026-10-23，本地未部署）

真人准备武器攻击未命中后可持久选择精准；原d20/武器数据保存，反应、帮助与弹药在原攻击时支付，选择只扣一次优势骰。movement_attack_continuation为私有帧，pending_movement_maneuver按当前操作者投影；父移动负责续行/原子提交，清理后不得从旧turn_state恢复私有帧。公共resolve_rolled_attack_damage与finish_direct_attack只结算保存的攻击，不再次调用准备/掷骰/消耗武器。普通/嵌套反应移动、推离、AI原决策、多人与护盾/招架已验。新增37HTTP，扩大372通过/1测试阶段断言失败后最终7文件145通过（重叠），前端81、strict lint/build3.81s/OpenAPI111/types/12Python编译/diff通过；阶段误用与原始证据见专项K26d及goal31-k26d-*日志。Goal3.1 active：借机掷骰后精准、跨入口命中战技、AI主动战技、完整EK与战士终验继续；PHB及Xanathar/Tasha后续Goals不变。仅本地，未推送/部署/改真人档、API配置或调用真实模型。


### Goal 3.1 K26e 接续（2026-10-23，本地未部署）

借机攻击可使用K26d的保存骰后精准，source=opportunity归原敌人普通/AI移动父流程提交；原位置/武器/优势/哨兵停步保留，不能重掷或退还已用反应。角色候选必须用完整party去重，不能只遍历主角色与AI同伴；检查实际触及、可见目标和位面。连续借机暂停更新前一子回执，哨兵或死亡停止后续攻击。旧准备帧缺source/通用父元数据继续按ready恢复。新增40借机HTTP＋1兼容，扩大316与撤步补验2通过，前端81及strict lint/build3.56s/OpenAPI111/types/5Python编译/diff通过；夹具/撤步布局失败和全部证据见专项K26e及goal31-k26e-*日志。完整借机自主发动、攻击前/命中后战技、AI主动战技/怪物防御及完整EK和战士终验仍待续；Goal3.1 active，后续PHB和Xanathar/Tasha Goals不变。仅本地未推送/部署/改真人档或API配置。


Goal3.1增量K26f（2026-10-23，本地未部署）：人工控制角色对移动敌人可在掷骰前发动／忽略借机攻击，接受后接既有精准；私有决定帧保持同一步已忽略结果，其他角色等待时不重复询问，下一敌人仍可触发。原移动父事务统一回执／付费，控制交接、HTTP/WS隔离、并发与提交故障覆盖。借机与AI路径101通过，追加后续敌人后选择专项19通过；扩大回归324通过／32旧Ready确认缺失，补真实选择后两文件57通过（中间漏导入失败保留）。前端97、strict lint/build/OpenAPI111/types通过，Python编译和diff检查留证。详情docs/dnd-complete-experience-program.md K26f及workspace outputs/dnd-complete-20261021/goal31-k26f-*.log。旧同步怪物准备移动、攻击前与命中后战技完整入口、AI策略、完整EK及战士终验仍待续，Goal active；不得标完整职业或扩展书完成。


Goal3.1增量K26g（2026-10-23，本地未部署）：准备／借机武器攻击发动时可选择普通攻击或预先精准，准备声明可在触发时改选；实际攻击才扣优势骰，护卫等待不付费，普通攻击仍可进入掷骰后精准。可选attack_maneuver绑定反应回执和前端刷新恢复，缺省保留旧请求，旧提示恢复声明默认。新28项HTTP覆盖等级骰、自然1／20、近远程、资源／佯攻互斥、护卫、并发／故障与多人交接。扩大后端179、最终相关69通过（重叠），前端108、strict lint/build/OpenAPI111/types通过；仅契约可选字段变化。详情专项文档K26g及workspace outputs/dnd-complete-20261021/goal31-k26g-*.log。命中后战技全入口、突刺、AI策略、旧同步怪物准备移动、完整EK和战士终验仍待续，Goal active。


### Goal 3.1 K26h 接续（2026-10-23，本地未部署）

人工角色对敌人的持久借机攻击在命中后可选择绊摔、挑衅、威吓、缴械、扰乱或放弃。pending_movement_maneuver以maneuver_stage=hit区分，私有movement_attack_continuation保存原攻击与武器伤害骰；不得恢复时重掷，也不得与精准／佯攻叠加同次战技。选择、成长优势骰、敌人豁免、原伤害／效果及移动回执由原移动事务一次提交。绊摔新倒地沿既有路线中断策略停在原格；借机结果必须立即携带movement_stop，避免向第二名角色发出已取消移动步的借机机会。普通放弃／非停步战技仍允许下一名角色响应。新增34项HTTP；最终四文件121通过，之前移动／跳跃／绊摔／缴械回归129通过（集合重叠），前端112、strict lint/build/OpenAPI111/types/7文件compile/diff通过。多角色夹具位置变化409及实际绊摔提示错误的原始失败保留于专项证据。准备攻击命中后战技、横扫／推离／机动等多目标或移动父链、真人目标豁免、AI主动战技及完整EK／战士终验仍待续；Goal3.1 active，后续PHB和Xanathar/Tasha规划不变。仅本地，无推送部署或真人档改动。


### Goal 3.1 K26i 接续（2026-10-23，本地未部署）

准备武器攻击接入与借机共用的五种直接命中战技：save_movement_hit_offer保存原武器骰、ready声明、movement_owner_id与depth。人工目标的Shield先以before_hit_confirmation确认命中，挡下不花优势骰；命中后选择战技／等待目标吟游激励与不屈，最后才进行伤害防御、伤害及条件结算。hit_confirmed阻止同一命中重复询问Shield，原反应与弹药只付一次。movement_attack来源的战技豁免从私有movement_attack_continuation恢复，不写普通pending_attack、不独立提交；所有选择归普通／推离／嵌套反应移动父事务提交。新增34HTTP与1前端，最终八文件266和前端113通过，strict lint/build/OpenAPI111/types/12文件compile/diff通过；原始夹具失败和范围见专项K26i。推离／机动／横扫等在反应攻击入口、突刺、AI战技与完整EK／战士终验继续，Goal3.1 active；仅本地，未部署推送或改真人档。


### Goal 3.1 K26j 接续（2026-10-23，本地未部署）
- 准备近战／借机横扫接入持久第二目标选择，复用原攻击检定和单次优势骰；原目标防御完成后，第二目标可护盾／格挡／专注不屈。新增私有aftermath及准确父移动深度，嵌套移动、最后敌人、故障重发及双人权限已验，公共快照隐藏恢复帧。
- 新增26项HTTP；最终七文件196通过（97.05s），前端113、strict lint/build/OpenAPI111/types及12文件编译通过。原夹具失败及完整证据见专项文档，批次不累加；无线上、PG、浏览器画面或真实模型验收。
- 普通横扫仅复用数学，第二目标完整防御仍待续；反应推离／机动与其危险豁免父链、突刺、AI主动战技、旧怪物准备入口及完整EK／战士终验尚未完成。Goal3.1 active，后续PHB及Xanathar／Tasha范围不变。


### Goal 3.1 K26k 接续（2026-10-23，本地未部署）
- 准备近战／远程及借机推离接通原命中／优势骰／豁免，原目标防御完成后才位移。强制位移复用原执行器，movement_hit来源与准确父深度支持危险／专注、途中准备攻击、拖拽分离及同一角色两层推离恢复；借机推离取消未走出的一步，原AI决策、资源与父子回执不重复。
- 新增25项HTTP；最终八文件229通过（119.95s）及最后同一角色嵌套危险1通过（5.54s），前端113、strict lint/build/OpenAPI111/types和14文件编译通过。原实现错误和夹具失败均保留于专项记录；仅本地SQLite／模拟／组件验证，无线上、PG、浏览器或真实模型验收。
- 机动反应攻击的同伴移动、普通横扫第二目标防御、突刺、AI主动战技、旧怪物准备移动及完整EK／战士终验仍待续。Goal3.1 active，PHB及Xanathar／Tasha后续范围不变。


### Goal 3.1 K26l 接续（2026-10-23，本地未部署）
- 准备近战／远程及借机命中后的机动攻击接通同伴半速移动／放弃。原目标防御完成后才授予移动，受益者失能不遗留提示；movement_hit父链复用真实机动移动，环境／准备动作、原移动者两层移动及原推离均可恢复，由原移动统一事务／回执／战斗收尾。
- 新增20项HTTP；最终八文件226通过（124.54s），前端113、strict lint/build/OpenAPI111/types及13文件编译通过。事务嵌套错误与两项夹具失败、原始证据均记入专项文档；仅本地SQLite／模拟／组件验证，未上线或调用真实模型。
- 普通横扫第二目标防御、突刺、AI主动战技、旧怪物准备移动及完整EK／战士终验尚待续。Goal3.1 active，后续PHB与Xanathar／Tasha范围不变。


### Goal 3.1 K26m 接续（2026-10-23，本地未部署）

- 普通主动横扫第二目标改为原攻击 aftermath 内的独立受击：先完成原目标选择，再处理第二目标护盾／格挡、专注不屈、地狱叱喝及寒冰护甲反伤。原检定与一次优势骰保存，双目标状态、反伤与专注结果同步原伤害及子回执；敌人主目标也可作为原攻击上下文，最后敌人倒下等待后续选择才清理。
- 新增17项HTTP，含并发重发、提交前后故障、双人控制权限和跨角色反伤／豁免。最终七文件174通过（74.40s），前端三文件113通过，strict lint/build（3.49s）/OpenAPI111/types及7文件编译通过。首轮4个等待标志缺陷及夹具／旧行为断言失败、随后两项低等级不屈夹具失败均修正，原日志保留，见专项文档。
- 仅本地模拟验证，未部署、推送或修改真人存档／API配置。完整2014规则文字核对、突刺适用时点、AI主动战技、旧同步怪物准备移动和完整EK／战士终验仍待续，Goal3.1 active；PHB后续及Xanathar／Tasha规划不变。


### Goal 3.1 K26n 接续（2026-10-23，本地未部署）

- 突刺统一验证本人回合／近战／已学／优势骰与一次攻击一项战技；准备攻击可在实际发动时选突刺，只为这一击增加5尺触及。修复两层普通触及预检提前挡住突刺选择的问题，选项按真实可及性过滤；声明时不预扣，触发后扣一次，跨到其他角色回合则不能突刺。前端准备控制、实际选择、原请求恢复与API枚举同步。
- 借机结算器接入突刺伤害且不扩大常驻威胁范围；自身回合借机命中／暴击／未命中本轮是服务层验证，旧同步怪物准备移动的完整HTTP链仍待迁移，未称全部入口验收。
- 最终后端八文件183通过（69.87s），前端六文件178通过（4.71s），strict lint/build（3.59s）/OpenAPI111/types及14文件编译通过。新增9项HTTP、3项借机服务场景与4项时点单测；原始范围预检、旧夹具／契约预期和故障注入位置错误保留于专项证据。Goal3.1 active，AI主动战技、旧怪物准备移动、完整EK和战士终验继续；仅本地，未推送部署或改真人存档／API配置。


### Goal 3.1 K26o 接续（2026-10-23，本地未部署）

- 怪物准备移动迁移到角色共用持久反应执行器，按阵营、独立速度、起身／拖拽／危险逐格执行；实时重新读取敌人JSON，避免父流程覆盖起身或伤害。借机触发／精准／命中战技携带准确父深度，兼容旧普通帧；第二层准备移动、机动父链、同怪物推离和被拖拽角色不屈可恢复，推离不会误记为Sentinel定身。
- 新增19项怪物HTTP和1项旧帧恢复；最终六文件125通过（63.49s），前端三文件68、strict lint/build3.76秒/OpenAPI111/types及11文件compile/diff通过。扩大九文件325通过／1旧AI接口断言失败，改走玩家确认和AI续算后该项通过；其他原始缺陷与夹具失败完整记录于专项K26o，不称全库通过。
- Goal3.1继续active：AI主动战技、防御策略、普通AI移动的Disengage／Sentinel组合复核、完整EK和战士终验尚待续；PHB后续与Xanathar／Tasha规划不变。仅本地SQLite／模拟和组件，未推送部署或修改真人档／API配置。


### Goal 3.1 K26p 接续（2026-10-23，本地未部署）

- AI同伴的服务器候选可选择精准、突刺、绊摔、挑衅、威吓、缴械、扰乱七种攻击战技；使用共用成长骰、豁免和状态服务。本次选定攻击方案最多支付1枚优势骰，保留普通攻击节省资源候选；模型只选候选编号，不能指定伤害或伪造战技。精准保留原d20，突刺只扩大一次攻击触及，AI实际消耗弹药／投掷物并记录战后回收。
- 普通移动及借机发动／接受统一按每个攻击者校验Disengage和Sentinel，遵循2014官方Sage Advice的Mobile组合解释。新增36项AI HTTP、9项借机HTTP、2项候选单测。最终HTTP两文件45通过，前一相关五文件62通过、扩大七文件257通过（118.85s），集合重叠；前端68、strict lint/build3.87s/OpenAPI111/types、10文件compile及diff通过，契约无差异。原始失败和修复见专项文档K26p与goal31-k26p-*日志。
- Goal3.1保持active。其余AI战技／防御策略、常规投掷武器的距离择法、怪物临时HP／专注通用伤害、完整EK和战士终验继续；未将七项AI方案称为全部战技或完整战士。PHB后续和Xanathar／Tasha规划不变，仅本地SQLite／模拟模型和组件验证，无推送部署、真实模型调用或真人存档／API配置修改。


### Goal 3.1 K26q 接续（2026-10-23，本地未部署）

- AI战斗大师接入振奋＋攻击／闪避／撤离的组合方案和佯攻攻击；沿既有本地服务支付附赠动作／成长优势骰，振奋付费摘要随原AI决策保存，跨准备动作暂停和AI驱动权交接后不重复支付。广播target_results取最终角色状态，避免旧临时HP快照覆盖后续伤害。候选保留普通行动，拒绝模型伪造受益者或已支付标记。
- AI托管角色接入共用受击流程的自动招架：反应可用、合法近战单次命中且有可减少伤害，按可见伤害／濒倒／专注策略决定；小伤通常保留资源。自动策略优先于AI驱动者的招架提示，真人手动流程不变；支付反应和1骰后再抗性／临时HP／专注，写日志。未自动选择时移除AI的招架提示，其他现有手动防御提示继续保留。
- 新增33HTTP与11候选单测；最终四文件82、扩大十一文件181（56.99s）通过，集合重叠；前端69、strict lint/build3.37s/OpenAPI111/types、10Python compile及diff通过，契约无差异。原始4项AI控制分派失败和2项测试插入位置错误保留于goal31-k26q-*日志／专项文档。Goal3.1保持active，其余AI推离／横扫／机动／指挥官／闪避步法／反击、完整EK和战士终验继续；PHB及Xanathar／Tasha计划不变，仅本地未部署。


### Goal 3.1 K26r 接续（2026-10-23，本地未部署）

- AI普通路线接入闪避步法可见威胁策略，原AC骰跨借机／反击暂停保持且停步结束。服务器标记自动反击／放弃，由当前获授权客户端通过原持久反应命令提交；实时校验控制／资源／目标，保留真人护卫等选择。新增automatic_reaction可选字段缺省不影响旧请求指纹，前端原请求最多两次退避重试，online／刷新可恢复，仍有手动入口；无人连接时等待客户端。
- 修复旧Ready测试未确认发动的helper，以及反击等待护卫时目标被移除导致普通／嵌套移动刷新子回执空对象报错。新增23HTTP＋15前端，最终后端十文件206、兼容35、前端四文件110通过；strict lint/build4.13s/OpenAPI111/types/10Python compile/diff通过。初始18个旧测试及1个真实缺陷失败保留于goal31-k26r-*日志，完整范围与证据见专项文档。
- Goal3.1仍active，AI推离／横扫／机动／指挥官、通用怪物伤害与投掷择法、完整EK及战士终验继续。PHB及Xanathar／Tasha后续规划不变。仅本地，未推送部署、改真人存档／API配置或调用真实模型。


### Goal 3.1 K26s 接续（2026-10-23，本地未部署）

- AI横扫候选绑定可见第二敌人、接近落点与实际武器触及，模型不能改服务器目标；命中时复核，失效则普通攻击且不花骰。共用横扫结算原检定／一枚成长骰／第二目标抗性，主目标不加该骰，双目标倒下正常收尾。原AI计划跨准备攻击暂停及驱动权交接保存；并发／提交故障不重复伤害。
- 实时第二目标状态、独立横扫摘要和历史日志／前端详情已接。新增27HTTP＋11候选单元＋1前端，最终十一文件211通过，前端四文件157通过，strict lint/build4.80s/OpenAPI111/types/6Python compile/diff通过；契约无差异，本批无测试失败，原始证据goal31-k26s-*及专项文档。
- Goal3.1 active：AI推离／机动／指挥官的持久父流程、共用怪物临时HP／专注、普通投掷择法、完整EK和战士终验继续。PHB及Xanathar／Tasha规划不变，仅本地未部署，无真人档或API配置修改。


### Goal 3.1 K26t 接续（2026-10-23，本地未部署）

- AI同伴战斗大师新增推离候选：服务器按接近落点和真实路线生成，模型仅选择方案；最后一次武器攻击命中时使用一枚成长优势骰，沿用力量豁免、碰撞、危险格和准备动作。推离中等待真人选择时，已付费攻击交给共用持久后续流程，回合恢复不重新决策、攻击或扣资源。
- 共享原攻击回执跟随子反应刷新，完成后明确允许前端恢复AI回合；多人驱动交接、准备移动嵌套不屈、最后敌人倒下及原请求重放已验。修复施动者在恢复前昏迷／震慑导致已完成攻击被误记为跳过回合、漏掉胜负收尾的问题；原始失败及修复证据见专项文档。
- 新增29项HTTP、8项候选单测、3项前端测试；最终相关十一文件240通过（88.64s），前端四文件125通过，strict lint/build4.32s/OpenAPI111/types/10Python compile通过，契约无差异。旧准备移动测试补齐参战先攻名单，并改验实际位置／反应消耗，移除对已迁移旧包装函数的调用次数假设。
- Goal3.1继续active：AI机动／指挥官突击、共用怪物临时HP／专注伤害、普通投掷择法、完整EK和战士终验仍待推进。PHB及Xanathar／Tasha规划不变；仅本地，无推送部署、真实模型调用、真人档或API配置修改。

- K26t收尾补验：AI敌人移动、既有攻击后撤步（含死亡后恢复）、AI行为及回合工具三个文件52通过（22.20s），证据goal31-k26t-ai-compat.log。


### Goal 3.1 K26u 接续（2026-10-23，本地未部署）

- AI机动攻击已接服务器受益者候选、末次武器命中支付一枚成长优势骰和原攻击后续回执。真人选择半速路线／放弃；AI受益者自动撤退、接敌或起身，避开已知危险格，逐条路线仍由共用移动规则验证，不能改善位置则保留反应。只豁免原攻击目标的借机，其他敌人的借机／准备动作／危险照常执行。
- 嵌套选择后回到原AI回合，不重新决策、掷攻击或扣资源；多人受益者权限与驱动交接、途中倒地、最后敌人死亡、提交前后故障及原回执重放已验。机动与推离复用已付费AI后续保存，回执同步当前施动者HP，防止旧快照覆盖途中伤害；前端显示等待／移动／放弃。
- 新增34HTTP＋11候选单元＋3前端；相关十一文件最终260通过（87.45s），最后HP快照修复后四文件103通过（39.04s），集合重叠。前端127/4、strict lint、build3.78s、OpenAPI111/types、12Python编译／diff通过，契约无差异。首轮失败、旧准备确认测试适配和HP问题复现均保留于goal31-k26u-*及专项文档。
- Goal3.1 active：AI指挥官突击及其持久攻击父流程、共用怪物临时HP／专注伤害、普通投掷择法、完整EK和战士终验继续。PHB与Xanathar／Tasha后续顺序不变。仅本地，无部署／推送、真实模型调用、真人档／API配置修改。


### Goal3.1 K26v（2026-10-23，本地未部署）
- AI指挥官突击绑定服务器同伴／目标／攻击方式，实际牺牲一次攻击并花附赠动作和优势骰；真人反应攻击／放弃、AI自动攻击复用共用攻击和子反应，原决策及剩余攻击持久恢复。支持护盾／专注、最后敌人、源倒下／震慑、随后移动准备攻击、提交前后故障和多人控制／驱动交接；私有状态按GET／WS操作者投影。
- 同伴结果与源攻击分开显示，补齐无剩余攻击及WebSocket未中路径，公共实体HP刷新；自动完成不再显示等待。新增35HTTP／16候选／7前端；最终十文件279通过，追加WS断言后51通过（重叠），前端142、strict lint/build/OpenAPI111/types/7Python编译/diff通过。原始夹具失败与边界详见专项文档K26v及workspace outputs/dnd-complete-20261021/goal31-k26v-*。
- 仍是AI攻击动作开头的保守指挥策略，普通移动沿用既有恢复字段；怪物临时HP／专注、普通投掷距离、完整奥法骑士及战士终验待续，需核对真人已行动后改AI控制的状态继承。Goal3.1及PHB后续／Xanathar／Tasha计划保持active；无推送、部署、真人档或API配置变更。


### Goal3.1 K27a（2026-10-23，本地未部署）
- 怪物共用受伤接入临时HP、完整抗性后伤害的专注、不屈／传奇抗性、关联条件与准备法术清理。原调用者负责事务；同步危险／寒甲反伤传已扣HP凭据，不能二次扣血。清理用当前敌人工作列表，角色JSON显式标记；旧借机专注成功不再清掉关联效果。
- AI范围施法先固定同次法术豁免，再结算独立伤害／专注；观察副本映射真实敌人以保存资源。保留旧hp_after／不屈资源响应。GET和前端同步临时HP清零、专注null、关联条件及反伤状态。
- 新增18单元＋12HTTP＋2旧借机数据库场景／1前端；扩大十六文件476通过／2旧精确快照预期失败，修正并保留旧响应字段后最终六文件110通过，前端160、strict lint/build/OpenAPI111/types/compile/diff通过。全部早期失败和边界见专项K27a／goal31-k27a-*证据；不是全库／线上／PG或真实模型验收。
- Goal3.1 active：普通投掷距离、真人已行动后AI接管、完整EK和战士终验继续；未接旧同步非生产工具，未称完整范围法术／同次命中斩击合并／怪物寒甲防御。PHB及Xanathar／Tasha后续规划不变，仅本地未部署。


### Goal3.1 K27b（2026-10-23，本地未部署）
- AI角色候选／执行按手持武器、当前距离及目录正常／最远射程选择近战或投掷，远距劣势支持神射手；移动后和每次投出后重验，不免费拿出背包的第二把。准备中断／多人驱动恢复沿原决策事务；突刺仍用近战。日志／规则标签显示实际射程。未知自定义射程暂沿原120尺兜底。
- 新增24单元／20HTTP／2前端，最终十一文件270、前端121、strict lint/build/OpenAPI111/types/5Python编译/diff通过；首轮库存夹具预期失败及全部边界见专项K27b和goal31-k27b-*。仅本地，未推送部署或改真人档／API配置。
- Goal3.1仍active。真人／准备／指挥官等射程需统一，近身远程／装填仍需核查；ai_turn.py在没有续行帧时_reset_ts会重置真人已用预算，必须继续修复中途AI接管。完整EK／战士及后续PHB／Xanathar／Tasha计划不变，不能以此标整体验收。


### Goal3.1 K27c（2026-10-23，本地未部署）
- 真人两段／直接攻击、准备攻击、指挥官突击及候选、AI统一实际武器正常／最远射程。超最远无资源消费，远距劣势可被优势抵消，预览同步射程并修正远处倒地目标的错误优势；自定义缺省仍120尺，未据此宣称近身远程／装填或完整专长规则覆盖。
- 新增27HTTP＋2前端。最终后端十一文件234、前端四文件158通过，strict lint/build3.81s/OpenAPI111/types/14Python编译/diff通过，契约无差异。初始夹具断言与无equipment兼容缺陷已修复，原始证据goal31-k27c-*与专项文档保留。
- Goal3.1 active，真人中途AI接管、完整EK／战士终验继续；PHB后续与Xanathar／Tasha范围不变。仅本地未部署，无真实模型／真人档／API配置变更。


### Goal3.1 K27d（2026-10-23，本地未部署）
- AI接管保留真人已用动作／攻击／移动／附赠／反应和已支付动作如潮；候选与执行校验部分攻击和施法时序，失败附赠法术不能回落成免费攻击。额外动作等整次攻击及反应完成后晋级，同一事务继续；真正回合末才递减状态。指挥官帧用实际已完成序号，GET／WS隐藏内部预算标记；快速角色首回合按真实基础速度修正并保留冲刺增量。自动狂暴支付附赠动作。
- 新增26HTTP＋7候选测试，最终相关五文件112通过（32.42s）；此前扩大九文件229通过／2新夹具断言失败，已修正并由四文件91和最终112覆盖。前端162、strict lint/build4.74s/OpenAPI111/types/13Python编译/diff通过，契约无差异。原始测试失败与范围见专项文档K27d和goal31-k27d-*证据。
- Goal3.1 active，完整EK／战士终验和共享规则边界待续；不把既付动作如潮的执行等同于AI主动资源策略或战争魔法附赠攻击已验。PHB后续与Xanathar／Tasha规划不变，仅本地，无部署／推送、真实模型或真人档／API配置变更。


### Goal3.1 K28a（2026-10-23，本地未部署）
- AI战争魔法由旧独立伤害分支改用共用持久攻击流程，动作戏法／18级动作法术后进行一次附赠武器攻击；支持真人施法后接管、真实射程／消耗、移动准备反应和多人驱动恢复，保留主动作计数及动作如潮剩余动作。资格按真实等级复核，隐形／魅惑来源／异位面／死亡目标不作为该自动攻击目标。HTTP、WS、历史和驱动端日志保留战争魔法摘要与独立附赠伤害。
- 新增26HTTP＋4前端，最终十文件226、前端四文件147通过；strict lint/build4.07s/OpenAPI111/types/8Python编译/diff通过，契约无差异。首轮两项测试用错戏法施法入口，改为真实两段施法后通过，详见专项文档和goal31-k28a-*证据。
- 目录审计确认EK受限学派1–2环目前仅7条且Mage Armor未支持，完整升级仍有选法缺口；下一步补真实低环选项并继续Dispel Magic／Banishment等缺口核查。Goal3.1及PHB后续／Xanathar／Tasha规划继续，不标完整职业已完成。仅本地，未部署推送或改真人档／API配置，无真实模型调用。


### Goal 3.1 K28b 接续（2026-10-23，本地未部署）

- 魔法护甲接入两段／快捷／AI队伍施法和有效AC：单个本队伍未着甲目标、触及／阻隔／位面校验，13＋敏捷的基础公式、盾牌、无甲防御取高、兽形敏捷与穿甲终止；4800轮随回合／探索休息递减，战后与重连保留，重复刷新不叠加。库存第一件已卸下护甲不再误算穿戴，已知装备dict的无甲基础AC与Defense／龙族韧性／武僧持盾联动修正。
- 玩家support仍明确simplified：默认队伍接受增益，非队伍NPC／怪物、主动解除、战外施法、成分／延时超魔待续。旧自定义AC未批量迁移，多同名来源恢复系统未称完整。UI友方选择、穿甲预检、中文持续时间与实时AC更新已接。
- 最终八文件298后端通过（53.16s），前端四文件71通过（3.62s），strict lint/build3.39s/OpenAPI111/types/17Python编译及diff通过；原始缺caster_id／race／hp_current夹具失败与AI局部deepcopy导入缺陷、修复均记录于专项K28b及goal31-k28b-*日志，不称全库通过。
- 下一步主动解除、战外准备施法及低环防护／塑能选项，随后完整EK／战士终验；Goal3.1 active，PHB及Xanathar／Tasha后续范围不变。仅本地SQLite和模拟／组件，未推送部署、调用真实模型或改真人档／API配置。


### Goal 3.1 K28c 接续（2026-10-23，本地未部署）

- 角色卡魔法护甲战外施放／主动解除接通GET／POST同一角色路径，复用原角色命令锁、版本、回执、客户端原请求恢复。施法校验已学／准备、资源、在场触及与位面；解除仅原施法者、具体effect_id和一个完整动作，兼容旧效果，无施法距离限制。动作如潮后续攻击、多人受益者不能取消他人法术、失效旧请求及提交前后故障已验。
- 本入口战外行动按6秒递减状态，WorldClock新增subminute_rounds余数，满10轮运行一分钟事件；新护甲从完成后计8小时，旧存档缺省0，初始模组须为0。仍明确同场景可触及／队伍默认自愿的简化，NPC怪物、完整成分、延时与多来源恢复未称完整。
- 最终十文件168后端（48.60s）、五文件56前端（5.22s）全部通过，strict lint/build3.60s/OpenAPI112/types/11Python编译及diff通过；证据goal31-k28c-*及专项文档，本批无测试失败。仅本地未部署，下一步受限学派低环实际选项（灼热射线等）、驱散／放逐及完整EK／战士终验，Goal3.1 active；PHB与Xanathar／Tasha后续范围不变。


### Goal 3.1 K28d 接续（2026-10-23，本地未部署）

- 灼热射线新增目录与战斗逐束目标分配，服务器独立攻击／伤害／暴击，升环增加数量；持久保存整次施法，多个护盾选择后继续剩余射线，法术位／超魔只付一次。原确认和先前反应回执随后续结算更新，GET／WS隐藏内部计划回执；最新HP、累计目标伤害和逐束日志同步。动作、动作如潮、战争魔法与胜负在整次完成后处理。
- 共用两段法术攻击修正远处倒地劣势、近处麻痹／昏迷命中暴击、武器暴击阈值不扩展法术；瞬发已付费时立即限制自身反应法术。修复快捷选法重置升环，以及射线间专注效果变化后的敌人状态刷新。
- 当前明确为simplified，预先确定所有目标。AI／准备射线在成本前拒绝，完整伤后反应／专注不屈、逐束临时改选与完整成分／感官待接；未称完整EK。最终15文件359后端、6文件131前端通过，strict lint/build3.48s/OpenAPI112/types/17Python编译/diff通过；原始缺导入／私有投影／夹具／旧Ready确认／quickPick失败均见专项K28d和goal31-k28d-*证据。
- Goal3.1 active，下一步K28e射线AI／准备父流程及伤害反应，再推进驱散／放逐和完整战士终验。PHB后续与Xanathar／Tasha范围不变，仅本地未部署，无真实模型、真人档或API配置变更。


### Goal 3.1 K28e 接续（2026-10-23，本地未部署）

- AI灼热射线接入一次付费／逐束攻击伤害、持久护盾等待与恢复，多角色反应和先前回执跟随最终结果，GET／WS隐藏内部计划。反制整次施法、10／18级奥法骑士战争魔法、当前AC／专注／濒死／临时HP与伤害日志已验；AI默认集火，执行器支持有序分配，暂未增加AI分散策略或逐束改选。
- AI共用攻击修正远处倒地劣势、近处麻痹昏迷命中暴击、武器专属暴击阈值；射线间实时刷新近身对手状态，被打倒者不再造成远程劣势。非法目标／数量／范围／障碍／沉默／位面／魅惑／其他存档／缺槽在费用前阻断。
- 最终15文件372后端（94.52s）、4文件88前端通过，strict lint/build3.57s/OpenAPI112/types/10Python编译/diff通过；两处夹具期望失败及一次测试文件名误写见专项文档和goal31-k28e-*原始证据。仅本地未部署，无真实模型、真人档或API配置变更。
- Goal3.1 active，下一步K28f准备法术射线与移动父流程，再接完整伤害反应、驱散／放逐和完整战士终验；PHB及Xanathar／Tasha后续范围不变。准备动作保护仍保留，未把射线或EK标为完整实现。


### Goal 3.1 K28f 接续（2026-10-23，本地未部署）

- 准备灼热射线接通角色真实声明及敌人既存Ready数据释放，动作／法术位声明时支付，触发一次反应后逐束处理护盾；连续选择、旧回执、正常／嵌套／重入／战技移动与AI原计划恢复已验。释放区分已持有法术与重新施法，声明后沉默不重复拒绝；失效／失去专注／到期清理持有标记，不退款。敌人仍无自主准备声明入口，Ready仍限一个移动触发目标并全部射线集火。
- 前端新增准备法术按钮和动作／槽／专注／反应说明，使用原请求保存／刷新恢复；不重读后续角色和环级选择。完整伤害反应、专注不屈、逐束改选、完整成分感官与怪物护盾策略继续，support保持simplified。
- 14文件367通过／1项AI同伴到期夹具用错接口失败，改用ai-turn后完整新文件40通过（22.68s）；前端9文件217、strict lint/build3.64s/OpenAPI112/types/10Python编译/diff通过，契约无差异。先前专注标记／patch位置／陈旧ORM夹具失败保留于goal31-k28f-*与专项文档。仅本地SQLite／固定骰／模拟意图和组件，未做本批浏览器／真实模型／PG／公网验收。
- Goal3.1 active：下一步K28g完整射线伤害反应，然后驱散／放逐及完整EK／战士终验；PHB和Xanathar／Tasha后续规划不变。无推送部署、真人档或API配置变更。


### Goal 3.1 K28g1 接续（2026-10-23，本地未部署）

- 真人／AI／角色及敌人Ready射线新增命中后的吸收元素、灵巧闪避、切割之语伤害减免窗口；保留原伤害骰／暴击／施法费用，先减伤后抗性，后续射线读取持续抗性。共用原施法／AI／嵌套移动恢复与旧回执，目标槽及临时HP清零同步，内部ray_damage不公开。UI说明当前第几束和尚未扣血。
- 新增51后端场景及2前端。最终15文件402通过（124.96s），追加多目标／自身／瞬发边界两文件78通过（35.24s），集合重叠；前端7文件176、strict lint/build5.31s/OpenAPI112/types/17Python编译/diff通过，契约无差异。初轮Ready包装层断言与按钮label夹具失败保留于goal31-k28g-*和专项文档。
- K28g2仍须接专注不屈／伤后反应，后续逐束改选、驱散／放逐及完整EK／战士终验继续；当前只接灼热射线减伤，其他法术通用窗口、第三方吟游援护、完整感官成分和怪物策略未称完成。Goal3.1 active，PHB及Xanathar／Tasha范围不变；仅本地SQLite／固定骰／模拟意图与组件，未做本批浏览器／真实模型／PG／公网或部署，无真人档／API配置变更。


### Goal3.1 K28g2 接续（2026-10-23，本地未部署）

- 真人／AI／角色及敌人Ready射线接通逐束专注不屈；检查点保存已扣HP／临时HP及原骰，完成选择后继续，不重扣成本或重复AI决定。关联状态／Ready失去专注清理、单骰重掷、连续选择、原施法／嵌套移动回执、多人控制交接和提交恢复已验。旧回执更新当前资源而保留本次骰子；WS发送边界清除内部专注恢复数据。UI说明当前束伤害已结算，支持仍simplified。
- 新增63HTTP＋1前端。扩大17文件556通过／1新增null字段断言失败，修正断言后新增完整63通过（33.32s）；此前专注三文件101通过。前端最终8文件191、strict lint/build3.60s/OpenAPI112/types/19Python编译/diff通过，契约无差异。初轮WS缺口、夹具失败、误写测试文件名及完整原始证据见专项K28g2和goal31-k28g2-*日志，不称全库通过。
- Goal3.1 active。K28g3仍需地狱斥责等伤后反应及跨角色豁免／专注恢复，再推进逐束改选、驱散／放逐与完整EK／战士终验；未称通用法术反应／感官成分／怪物策略完成。PHB与Xanathar／Tasha后续范围不变，仅本地，无部署推送、真实模型、真人档或API配置变更。


> Goal3.1增量K28g3（2026-10-23，本地未部署）：灼热射线四入口已接伤后地狱斥责及其子豁免／不屈／专注／减伤与再次反击，原施法／移动／AI回合和旧回执恢复；修正Ready释放后的蓄能专注、敌人旧对象回写、跨角色回执目标与身份。项目明确裁定来源失能时停止未结算射线，已支付伤害和法术位保留。最终新增47通过（25.74s），前端221／8、strict lint/build/OpenAPI112/types及23个Python编译通过；扩大475通过／23失败及后续168通过／2夹具失败的修复详情见专项文档，不冒充全量重跑。射线仍simplified；地狱斥责升环／契约／种族及完整反制未齐。下一步逐束改选、驱散／放逐和完整EK／战士验收，Goal3.1仍active；PHB3.2–8及用户确认Xanathar／Tasha9–13继续原范围，未部署或改真人存档。


### Goal3.1 K28h（2026-10-23，本地未部署）
- 普通角色及角色Ready的灼热射线支持上一束结算后选择下一束，前端默认逐束、保留预分配／旧请求兼容；持久选择不再扣动作、反应或法术位。实时验证目标、停止剩余、护盾／反击后恢复、嵌套移动、控制交接和原回执重放已验。修复新射线继承旧护盾完成标记、Ready改选后的目标姓名／HP与历史反应资源归属。
- 新增27HTTP；扩大11文件383通过／3夹具失败（AI控制自动集火），修正控制权后23通过；最终含新边界的3文件118通过（63.13s），前端10文件256通过，strict lint/build3.80s/OpenAPI112/types/17Python编译/diff通过。首轮辅助函数／分派／HP夹具失败及护盾缺陷见专项K28h与goal31-k28h-*日志；集合重叠，不称全库通过。
- 支持仍simplified：Ready第一束是触发目标、AI／敌人Ready默认集火，完整感官成分／任意触发等待续。Goal3.1 active，下一步驱散／放逐及完整EK／战士验收；PHB和Xanathar／Tasha后续规划不变。仅本地，未部署推送或修改真人档／API配置。


### Goal3.1 K29a（2026-10-23，本地未部署）
- 持续控制法术的普通／准备／AI入口、魔法护甲战斗／战外／AI及睡眠保存实际施法环级，普通时长复用duration_rounds对象，重复豁免元数据保留；旧来源未知环级不猜测。驱散目录纠正为逐法术施法属性检定，放逐纠正异位面来源满一分钟才不带回，两者仍unsupported，执行器待续。
- 新增18后端／1前端。扩大11文件165通过；后续6文件100通过／1旧Hex整数时长快照失败，更新元数据断言后101通过（22.90s）；前端71、strict lint/build4.07s/OpenAPI112/types/12Python编译/diff通过，契约无变化。首轮英文目录键错误、Hold Person缺目录发现、全部证据在专项K29a与goal31-k29a-*，集合重叠不累计。
- Goal3.1 active：下一步按来源分组驱散执行／检查旧环级、放逐位面与返场、遗漏选法及完整EK／战士验收。未新增多人驱散入口或称其已验；PHB／Xanathar／Tasha后续范围不变。仅本地未部署，无真实模型、真人档或API配置变化。


### 2026-10-23 Goal进度复核（规划评估，未恢复开发）

- 基线e24342f，get_goal返回paused；历史active记录不是当前状态。本次仅评估进度和提出R0–R3收口建议，未改工具Goal objective、退出条件或状态。详细证据及建议见docs/dnd-goal-review-2026-10-23.md。
- 当前目录101项法术：64简化／6叙事／31未支持；高环14项中9未支持。原完整战士尚未验收，后续PHB及Xanathar／Tasha范围保留。建议用户确认继续后优先建立当前能力矩阵及固定阻塞清单，不直接自动扩展新法术。不得为更新Goal文案将旧目标虚报完成。
