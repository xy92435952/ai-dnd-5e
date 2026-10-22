/**
 * data/combat.js — 战斗相关的静态数据表。
 *
 * 从 pages/Combat.jsx 抽出来，避免在一个大文件里混杂数据与 UI。
 */

// 技能描述查表（用于技能栏 tooltip），按 skillBar 条目的 k 键匹配。
export const SKILL_INFO = {
  atk:   { desc: '用主手武器发起一次近战或远程攻击。命中后掷伤害骰。' },
  spell: { desc: '打开法术列表选择法术；施法消耗对应环级法术位。' },
  shove: { desc: '推倒或推开对手。对方进行力量(运动) vs 力量/敏捷(特技)对抗。' },
  grapple: { desc: '尝试擒抱目标。双方进行力量(运动)对抗，成功后目标速度降为0。' },
  grapple_escape: { desc: '尝试摆脱擒抱。若你是 Lore Bard，可用 Cutting Words 削弱对手检定。' },
  help:  { desc: '辅助相邻盟友。其下一次攻击或检定获得优势。' },
  dash:  { desc: '冲刺——本回合移动力翻倍，但消耗你的动作。' },
  disg:  { desc: '脱离接战——移动时不触发敌方的借机攻击。' },
  dodge: { desc: '闪避——对你的攻击骰劣势；敏捷豁免优势。' },
  pot:   { desc: '服用治疗药剂（2d4+2 HP）。消耗一次动作。' },
  pot_heal: { desc: '服用治疗药剂（2d4+2 HP）。消耗一次动作。' },
  death: { desc: '濒死——每回合自动进行死亡豁免。无需手动触发。' },
}

// 默认技能栏：后端 /skill-bar 不可用或返回空列表时的本地兜底。
export const DEFAULT_SKILL_BAR = [
  { k: 'atk',   label: '攻击', glyph: '⚔', cost: '动作', key: '1', kind: 'attack', available: true },
  { k: 'spell', label: '法术', glyph: '✧', cost: '动作', key: '2', kind: 'spell', available: true },
  { k: 'shove', label: '推撞', glyph: '↦', cost: '动作', key: '3', kind: 'attack', available: true },
  { k: 'help',  label: '协助', glyph: '☉', cost: '动作', key: '4', kind: 'action', available: true },
  { k: 'dash',  label: '冲刺', glyph: '»', cost: '动作', key: '5', kind: 'move', available: true },
  { k: 'disg',  label: '脱离', glyph: '↶', cost: '动作', key: '6', kind: 'move', available: true },
  { k: 'dodge', label: '闪避', glyph: '⊙', cost: '动作', key: '7', kind: 'action', available: true },
  { k: 'death', label: '濒死', glyph: '☠', cost: '—', key: '8', kind: 'empty', available: false },
  { k: 'grapple', label: '擒抱', glyph: '⛓', cost: '动作', key: '9', kind: 'attack', available: true },
  { k: 'pot',   label: '药剂', glyph: '⚱', cost: '动作', key: '0', kind: 'item', available: true },
]

// 战斗宗师战技列表（Battle Master Maneuvers）
export const MANEUVERS = [
  { id: 'commanders', name: '指挥官突击', desc: '放弃攻击动作中的一次攻击，消耗附赠动作和优势骰；同伴可用反应攻击，命中加入你的优势骰伤害', icon: '📣', needsTarget: true },
  { id: 'precision', name: '精准攻击', desc: '以当前武器攻击所选目标，将优势骰加入本次攻击检定；也可普通攻击未命中后再决定', icon: '🎯', needsTarget: true, attackManeuver: true },
  { id: 'lunging', name: '突刺攻击', desc: '限自己回合的一次近战武器攻击，触及增加5尺；命中加优势骰伤害，未命中也消耗优势骰', icon: '🗡️', needsTarget: true, attackManeuver: true },
  { id: 'sweeping', name: '横扫攻击', desc: '近战命中后选择：以原检定横扫相邻且在武器触及内的另一目标，仅造成一枚优势骰伤害', icon: '⚔️', needsTarget: true, triggerOnly: true },
  { id: 'feinting', name: '佯攻攻击', desc: '附赠动作：选择5尺内目标，本回合对此目标的下一次攻击具有优势；命中追加优势骰，未命中也消耗机会', icon: '🎭', needsTarget: true },
  { id: 'evasive', name: '闪避步法', desc: '在移动模式或机动反应路线中勾选：移动时消耗1枚优势骰加入AC，停步即结束，不消耗额外动作', icon: '👣', triggerOnly: true },
  { id: 'parry', name: '招架', desc: '受到近战攻击伤害时，在反应提示中选择：消耗反应和1枚优势骰，以骰值＋敏捷调整值降低本次伤害', icon: '🛡️', triggerOnly: true },
  { id: 'rally', name: '振奋', desc: '附赠动作：同伴获得优势骰＋魅力调整值的临时生命值，不叠加、保留较高值', icon: '📯', needsTarget: true },
  { id: 'trip', name: '绊摔', desc: '武器命中后选择：优势骰加入伤害；大型及更小目标力量豁免失败倒地', icon: '🦶', triggerOnly: true },
  { id: 'maneuvering', name: '机动攻击', desc: '武器命中后加入优势骰伤害；受益角色可消耗反应移动至多半速，不引发原攻击目标的借机攻击', icon: '👣', triggerOnly: true },
  { id: 'distracting', name: '扰乱攻击', desc: '武器命中后加入优势骰伤害；其他角色的下一次攻击具有优势，至你下一回合开始。无需豁免，不消耗反应', icon: '✨', triggerOnly: true },
  { id: 'disarm', name: '缴械', desc: '武器命中后选择一件手持物品；优势骰加入伤害，力量豁免失败则物品落在目标脚下', icon: '🤚', triggerOnly: true },
  { id: 'riposte', name: '反击', desc: '近战攻击未命中你时，消耗反应和1枚优势骰还击；命中后加入优势骰伤害，未命中也消耗资源', icon: '⚔️', triggerOnly: true },
  { id: 'menacing', name: '威吓攻击', desc: '武器命中后选择：加入优势骰伤害；感知豁免失败后恐惧你，至你下一回合结束', icon: '😱', triggerOnly: true },
  { id: 'pushing', name: '推离攻击', desc: '武器命中后选择距离：优势骰加入伤害；大型及更小目标力量豁免失败时推开至多15尺', icon: '💨', triggerOnly: true },
  { id: 'goading', name: '挑衅攻击', desc: '武器命中后选择：加入优势骰伤害；感知豁免失败后攻击其他人具有劣势，至你下一回合结束', icon: '🤬', triggerOnly: true },
]
