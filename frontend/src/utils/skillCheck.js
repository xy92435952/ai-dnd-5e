/**
 * utils/skillCheck.js - static skill-check mappings and choice preview helpers.
 *
 * Adventure choice buttons use this to show the likely check, DC, ability,
 * modifier, success chance, and risk before the player clicks.
 */

export const KIND_TO_ABILITY = {
  insight: 'wis', perception: 'wis', wisdom: 'wis',
  persuade: 'cha', intim: 'cha', deception: 'cha', performance: 'cha', charisma: 'cha',
  athletic: 'str', strength: 'str',
  acrobat: 'dex', stealth: 'dex', sleight: 'dex', dex: 'dex',
  arcana: 'int', investigate: 'int', history: 'int', nature: 'int', religion: 'int',
  洞察: 'wis', 察觉: 'wis', 洞悉: 'wis', 感知: 'wis', 求生: 'wis', 医药: 'wis', 驯兽: 'wis',
  劝说: 'cha', 威吓: 'cha', 欺瞒: 'cha', 表演: 'cha',
  运动: 'str',
  特技: 'dex', 杂技: 'dex', 隐匿: 'dex', 巧手: 'dex', 说服: 'cha', 恐吓: 'cha',
  奥秘: 'int', 调查: 'int', 历史: 'int', 自然: 'int', 宗教: 'int',
  医疗: 'wis', str: 'str', con: 'con', int: 'int', wis: 'wis', cha: 'cha',
}

const ABILITY_LABELS = {
  str: 'STR',
  dex: 'DEX',
  con: 'CON',
  int: 'INT',
  wis: 'WIS',
  cha: 'CHA',
}

export const KIND_TO_SKILL_ZH = {
  insight: '洞察', persuade: '劝说', intim: '威吓',
  perception: '察觉', athletic: '运动', acrobat: '特技',
  stealth: '隐匿', arcana: '奥秘', investigate: '调查',
  history: '历史', nature: '自然', religion: '宗教',
  deception: '欺瞒', performance: '表演', sleight: '巧手',
}

const SKILL_ALIASES = {
  athletics: '运动', acrobatics: '杂技', 'sleight of hand': '巧手', stealth: '隐匿',
  arcana: '奥秘', history: '历史', investigation: '调查', nature: '自然', religion: '宗教',
  'animal handling': '驯兽', insight: '洞悉', medicine: '医疗', perception: '感知', survival: '求生',
  deception: '欺瞒', intimidation: '恐吓', performance: '表演', persuasion: '说服',
  洞察: '洞悉', 察觉: '感知', 劝说: '说服', 威吓: '恐吓', 特技: '杂技',
}
const canonicalSkill = name => SKILL_ALIASES[String(name || '').trim().toLowerCase()] || String(name || '').trim()

export function getChoiceCheckTag(choice = {}) {
  if (!choice?.skill_check) return null
  const taggedCheck = Array.isArray(choice.tags)
    ? choice.tags.find(tag => tag?.dc != null)
    : null
  const dc = taggedCheck?.dc ?? choice.dc
  if (dc === null || dc === undefined) return null

  return {
    ...(taggedCheck || {}),
    dc,
    kind: taggedCheck?.kind || choice.kind || choice.check_type || 'check',
    label: taggedCheck?.label || choice.label || choice.check_type || null,
  }
}

/**
 * Estimate the check preview for a generated dialogue choice.
 *
 * Choices without `skill_check` or a usable DC return null.
 */
export function computeChoicePreview(choice, player, rules = {}) {
  const tag = getChoiceCheckTag(choice)
  if (!tag || !player) return null

  const dc = Number(tag.dc)
  if (!Number.isFinite(dc)) return null

  const kind = String(tag.kind || 'check').toLowerCase()
  // Match the server's known choice-kind mapping, then its localized label.
  // Unknown metadata must not invent a WIS check or a misleading success rate.
  const abilityKinds = { strength: 'str', dex: 'dex', wisdom: 'wis', charisma: 'cha' }
  const skillZh = KIND_TO_SKILL_ZH[kind] || abilityKinds[kind] || tag.label || kind
  const canonical = canonicalSkill(skillZh)
  const ability = KIND_TO_ABILITY[canonical] || KIND_TO_ABILITY[kind]
  if (!ability) return null
  const abilityLabel = ABILITY_LABELS[ability] || ability.toUpperCase()

  const mods = player.derived?.ability_modifiers || {}
  const abilMod = mods[ability] ?? 0
  const profBonus = player.derived?.proficiency_bonus ?? 2
  const proficient = (player.proficient_skills || []).some(skill => canonicalSkill(skill) === canonical)
  const totalMod = abilMod + (proficient ? profBonus : 0)

  const needed = dc - totalMod
  const criticalOutcomes = Boolean(rules.house_rules?.ability_check_critical_outcomes)
  let chance = Math.max(criticalOutcomes ? 0.05 : 0, Math.min(criticalOutcomes ? 0.95 : 1, (21 - needed) / 20))
  const disadvantage = Boolean(choice.disadvantage || player.condition_durations?.exhaustion_level >= 1)
  if (Boolean(choice.advantage) !== disadvantage) {
    chance = choice.advantage ? 1 - (1 - chance) ** 2 : chance ** 2
  }
  const successPct = Math.round(chance * 10000) / 100

  const sign = totalMod >= 0 ? '+' : ''
  const riskTone = successPct >= 80 ? 'low' : successPct <= 30 ? 'high' : 'medium'
  const riskLabel = riskTone === 'low' ? '低风险' : riskTone === 'high' ? '高风险' : '中风险'
  const summary = {
    skill: skillZh,
    ability: abilityLabel,
    dc,
    modifier: `${sign}${totalMod}`,
    success: `${successPct}%`,
    successPct,
    risk: riskLabel,
    riskTone,
  }
  const rows = [
    { label: '目标难度', value: `DC ${dc}` },
    { label: '对应属性', value: abilityLabel },
    { label: `${skillZh}修正`, value: `${sign}${totalMod}${proficient ? ' (熟练)' : ''}` },
    { label: '成功率', value: `${successPct}%` },
    { label: '风险', value: `${riskLabel} · ${successPct}%` },
  ]

  let hint = null
  if (choice.ended) hint = '此选项将结束当前场景'
  else if (choice.action) hint = '攻击性行动，可能触发战斗'
  else if (successPct >= 80) hint = '胜券在握'
  else if (successPct <= 30) hint = '九死一生'

  return { rows, hint, summary }
}
