import { isTollTheDead, tollDamagePreview } from './tollTheDead'
import {
  aoeRadiusCells,
  buildAoeCells,
  buildSpellAoePreview,
  collectSpellCastTargetIds,
  confusionPoint,
  getAoeTemplateType,
  getMagicInitiateSpellCastInfo,
  getSpellMaxTargets,
  fireballSpreadRule,
  spellNameMatches,
} from './combat'
import { buildConditionImpactTags } from './conditionRules'
import { spellDamageDice } from './cantripScaling'
import { isBanishment } from './banishment'
import { isAcidSplash } from './acidSplash'
import { isArmorOfAgathys } from './armorOfAgathys'
import { ARTIFICER_INITIATE_FREE, ARTIFICER_INITIATE_SLOT } from './artificerInitiate'
import { isFireBolt, fireBoltObject } from './fireBolt'
import { isBlight, blightPlant } from './blightPlants'
import { hasIceStormCylinder, parseIceStormCenter } from './iceStorm'
import { requiresSpellConsent } from './spellConsent'
import { MASK_OF_MANY_FACES } from './disguise'

const SLOT_LABELS = ['1st', '2nd', '3rd', '4th', '5th', '6th', '7th', '8th', '9th']

function slotKey(level) {
  return SLOT_LABELS[level - 1] || `${level}th`
}

function asLevel(value, fallback = 0) {
  const level = Number(value)
  return Number.isFinite(level) && level > 0 ? Math.floor(level) : fallback
}

function isCantripSpell(spell, cantrips = []) {
  return asLevel(spell?.level, 0) === 0 || cantrips.some(name => spellNameMatches(spell, name))
}

function entityName(combat, entityId) {
  const entity = combat?.entities?.[entityId]
  return entity?.name || entityId || '未选择'
}

function entityById(combat, entityId) {
  return entityId ? combat?.entities?.[entityId] || null : null
}

function entityGroup(combat, entityId, playerId) {
  if (String(entityId) === String(playerId)) return 'self'
  const entity = combat?.entities?.[entityId]
  return entity?.is_enemy ? 'enemy' : 'ally'
}

function namesTitle(names) {
  return names.length ? names.join(' / ') : ''
}

function buildAoeBreakdown({ spell, combat, targetIds, playerId }) {
  const groups = { enemy: [], ally: [], self: [] }
  for (const id of targetIds) {
    const group = entityGroup(combat, id, playerId)
    groups[group].push(entityName(combat, id))
  }
  const isDamage = String(spell?.type || '').toLowerCase() === 'damage'
  const friendlyRisk = isDamage && (groups.ally.length > 0 || groups.self.length > 0)
  const chips = []
  if (groups.enemy.length) {
    chips.push({ key: 'enemy', label: `敌方 ${groups.enemy.length}`, tone: 'danger', title: namesTitle(groups.enemy) })
  }
  if (groups.ally.length) {
    chips.push({ key: 'ally', label: `友方 ${groups.ally.length}`, tone: friendlyRisk ? 'warning' : 'good', title: namesTitle(groups.ally) })
  }
  if (groups.self.length) {
    chips.push({ key: 'self', label: '自身', tone: friendlyRisk ? 'warning' : 'good', title: namesTitle(groups.self) })
  }
  if (friendlyRisk) {
    chips.push({ key: 'friendly-fire', label: '误伤风险', tone: 'warning', title: '伤害范围包含友方或施法者。' })
  }
  return {
    total: targetIds.length,
    enemies: groups.enemy.length,
    allies: groups.ally.length,
    self: groups.self.length,
    groups,
    risk: friendlyRisk ? 'friendly_fire' : '',
    chips,
  }
}

function buildTargetImpactChips(combat, targetId) {
  const entity = entityById(combat, targetId)
  return buildConditionImpactTags(entity?.conditions || [], entity?.condition_durations || {})
    .slice(0, 4)
    .map(tag => ({
      key: `condition-${tag.key}`,
      label: tag.label,
      tone: tag.tone,
      title: tag.title,
    }))
}

function casterDerived(combat, playerId) {
  const caster = combat?.entities?.[playerId] || combat?.player || combat?.actor || {}
  return caster?.derived || caster || {}
}

function readFiniteNumber(value) {
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function slotRemaining(slots, level) {
  const value = readFiniteNumber(slots?.[slotKey(level)])
  return value === null ? 0 : Math.max(0, value)
}

function slotAfterCast(slots, level) {
  return Math.max(0, slotRemaining(slots, level) - 1)
}

function slotCostLabel(slots, level) {
  return `${level} 环法术位（剩余 ${slotRemaining(slots, level)} -> ${slotAfterCast(slots, level)}）`
}

function slotPreflightLabel(slots, level) {
  return `${level} 环 · ${slotRemaining(slots, level)} -> ${slotAfterCast(slots, level)}`
}

function magicInitiateCostLabel(remaining) {
  return `Magic Initiate (${remaining} -> ${Math.max(0, remaining - 1)})`
}

function formatSignedNumber(value) {
  const number = readFiniteNumber(value)
  if (number === null) return ''
  return number >= 0 ? `+${number}` : `${number}`
}

function targetArmorClass(entity = null) {
  return readFiniteNumber(entity?.ac ?? entity?.derived?.ac)
}

function spellAttackBonusValue(spell = {}, combat = null, playerId = null) {
  const derived = casterDerived(combat, playerId)
  return readFiniteNumber(spell.spell_attack_bonus ?? spell.attack_bonus ?? derived.spell_attack_bonus)
}

function spellSaveDcValue(spell = {}, combat = null, playerId = null) {
  const derived = casterDerived(combat, playerId)
  return readFiniteNumber(spell.save_dc ?? spell.dc ?? derived.spell_save_dc)
}

function abilityKey(value) {
  const key = String(value || '').trim().toLowerCase()
  return ({
    strength: 'str',
    dexterity: 'dex',
    constitution: 'con',
    intelligence: 'int',
    wisdom: 'wis',
    charisma: 'cha',
  })[key] || key
}

function targetSavingThrowBonus(entity = null, ability = '') {
  if (!entity || !ability) return null
  const key = abilityKey(ability)
  const derived = entity.derived || {}
  const saves = derived.saving_throws || entity.saving_throws || {}
  const abilityMods = derived.ability_modifiers || entity.ability_modifiers || {}
  return readFiniteNumber(saves[key] ?? abilityMods[key])
}

const SAVE_DISADVANTAGE_BY_ABILITY = {
  dex: new Set(['restrained']),
}

const SAVE_AUTO_FAIL_BY_ABILITY = {
  str: new Set(['paralyzed', 'stunned', 'unconscious', 'petrified']),
  dex: new Set(['paralyzed', 'stunned', 'unconscious', 'petrified']),
}

const CONDITION_ALIASES = {
  '束缚': 'restrained',
  '束缚状态': 'restrained',
  '受束缚': 'restrained',
  '震慑': 'stunned',
  '震慑状态': 'stunned',
  '麻痹': 'paralyzed',
  '麻痹状态': 'paralyzed',
  '昏迷': 'unconscious',
  '昏厥': 'unconscious',
  '失去意识': 'unconscious',
  '石化': 'petrified',
}

function conditionToken(condition) {
  const raw = typeof condition === 'string'
    ? condition
    : condition?.name || condition?.condition || condition?.type || condition?.id || ''
  const value = String(raw || '').trim().toLowerCase().replace(/[-\s]+/g, '_')
  return CONDITION_ALIASES[value] || value
}

function exhaustionLevel(entity = null) {
  const durations = entity?.condition_durations || entity?.conditionDurations || {}
  const raw = durations.exhaustion_level
    ?? durations.exhaustionLevel
    ?? entity?.exhaustion_level
    ?? entity?.exhaustionLevel
  const level = Number(raw)
  return Number.isFinite(level) ? Math.max(0, Math.min(6, Math.floor(level))) : 0
}

function targetSaveConditionContext(entity = null, ability = '') {
  const key = abilityKey(ability)
  const conditions = Array.isArray(entity?.conditions)
    ? entity.conditions.map(conditionToken).filter(Boolean)
    : []
  const autoFail = SAVE_AUTO_FAIL_BY_ABILITY[key] || new Set()
  const disadvantage = SAVE_DISADVANTAGE_BY_ABILITY[key] || new Set()
  const disadvantageReasons = conditions.filter(condition => disadvantage.has(condition))
  if (exhaustionLevel(entity) >= 3) disadvantageReasons.push('exhaustion')
  return {
    autoFailReasons: conditions.filter(condition => autoFail.has(condition)),
    disadvantageReasons,
  }
}

function d20SuccessChance(needed, { disadvantage = false } = {}) {
  const singleRollChance = Math.max(0, Math.min(20, 21 - needed)) / 20
  const chance = disadvantage ? singleRollChance * singleRollChance : singleRollChance
  return Math.round(chance * 100)
}

export function buildSpellAttackDefenseSummary({ spell, combat, playerId, targetId }) {
  if (!spellRequiresAttackRoll(spell)) return null
  const target = entityById(combat, targetId)
  const ac = targetArmorClass(target)
  if (ac === null) return null

  const parts = [`AC ${ac}`]
  const compactParts = [`AC ${ac}`]
  const attackBonus = spellAttackBonusValue(spell, combat, playerId)
  let hitChance = null
  if (attackBonus !== null) {
    const needed = ac - attackBonus
    const displayedNeeded = needed > 20 ? '自然20' : `${Math.max(2, needed)}+`
    const successRolls = Math.max(1, Math.min(19, 21 - needed))
    hitChance = Math.round((successRolls / 20) * 100)
    parts.push(`d20 需 ${displayedNeeded}`)
    parts.push(`约 ${hitChance}%`)
    compactParts.push(displayedNeeded)
    compactParts.push(`${hitChance}%`)
  }

  const value = parts.join(' · ')
  return {
    value,
    compactLabel: compactParts.join(' · '),
    hitChance,
    tone: hitChance !== null && hitChance < 50 ? 'warning' : 'good',
    title: `法术攻击基础估算：${value}。未包含临时掩护、优势/劣势或反应修正。`,
  }
}

export function buildSpellSaveDefenseSummary({ spell, combat, playerId, targetId }) {
  const save = spellSaveAbility(spell)
  if (!save) return null
  const dc = spellSaveDcValue(spell, combat, playerId)
  if (dc === null) return null
  const target = entityById(combat, targetId)
  const saveBonus = targetSavingThrowBonus(target, save)
  if (saveBonus === null) return null

  const needed = dc - saveBonus
  const conditionContext = targetSaveConditionContext(target, save)
  const autoFail = conditionContext.autoFailReasons.length > 0
  const disadvantage = !autoFail && conditionContext.disadvantageReasons.length > 0
  const passChance = autoFail ? 0 : d20SuccessChance(needed, { disadvantage })
  const displayedNeeded = autoFail
    ? '自动失败'
    : needed <= 1
      ? '自动通过'
      : needed > 20
        ? '无法通过'
        : `${needed}+`
  const conditionNote = disadvantage ? '劣势' : ''
  const value = [
    `${abilityLabel(save)}豁免 ${formatSignedNumber(saveBonus)}`,
    autoFail ? displayedNeeded : `d20 需 ${displayedNeeded}`,
    conditionNote,
    `约 ${passChance}%通过`,
  ].filter(Boolean).join(' · ')
  return {
    value,
    compactLabel: [displayedNeeded, conditionNote, `${passChance}%通过`].filter(Boolean).join(' · '),
    passChance,
    tone: passChance >= 60 ? 'warning' : 'good',
    title: `目标豁免预估：${value}。实际结算仍以后端骰子、条件和临时修正为准。`,
  }
}

function buildSpellSaveDefenseGroupSummary({ spell, combat, playerId, targetIds = [] }) {
  const summaries = targetIds
    .map(targetId => ({
      targetId,
      name: entityName(combat, targetId),
      summary: buildSpellSaveDefenseSummary({ spell, combat, playerId, targetId }),
    }))
    .filter(item => item.summary)

  if (!summaries.length) return null

  const chances = summaries.map(item => item.summary.passChance)
  const average = Math.round(chances.reduce((sum, value) => sum + value, 0) / chances.length)
  const highest = Math.max(...chances)
  const lowest = Math.min(...chances)
  const countLabel = targetIds.length && summaries.length !== targetIds.length
    ? `${summaries.length}/${targetIds.length} 个目标`
    : `${summaries.length} 个目标`

  return {
    value: `${countLabel} · 平均 ${average}%通过 · 最高 ${highest}% / 最低 ${lowest}%`,
    compactLabel: `${summaries.length < targetIds.length ? `已知 ${summaries.length}/${targetIds.length} · ` : ''}均 ${average}%通过`,
    passChance: average,
    tone: highest >= 60 ? 'warning' : 'ready',
    title: `所选目标豁免预估：${summaries.map(item => `${item.name}: ${item.summary.value}`).join(' / ')}。实际结算仍以后端骰子、条件和临时修正为准。`,
  }
}

function spellAttackDefenseRow({ spell, combat, playerId, targetId }) {
  const summary = buildSpellAttackDefenseSummary({ spell, combat, playerId, targetId })
  if (!summary) return null

  return {
    label: '目标防御',
    value: summary.value,
  }
}

function spellSaveDefenseRow({ spell, combat, playerId, targetId }) {
  const summary = buildSpellSaveDefenseSummary({ spell, combat, playerId, targetId })
  if (!summary) return null

  return {
    label: '目标豁免',
    value: summary.value,
    tone: summary.tone,
  }
}

function spellSaveDefenseGroupRow({ spell, combat, playerId, targetIds }) {
  const summary = buildSpellSaveDefenseGroupSummary({ spell, combat, playerId, targetIds })
  if (!summary) return null

  return {
    label: '目标豁免',
    value: summary.value,
    tone: summary.tone,
  }
}

function spellRulePreflight({ spell, combat, playerId, targetId, defenseSummary = null }) {
  if (isBlight(spell) && blightPlant(combat, targetId)) return {
    key: 'rule', label: '植物判定', tone: 'ready',
    value: '非魔法植物自动枯死；魔法植物体质劣势豁免、最大坏死伤害，成功减半',
    title: '按服务器保存的植物性质结算，不从名称或材质推断。',
  }
  const save = spellSaveAbility(spell)
  if (save) {
    const dc = spellSaveDcValue(spell, combat, playerId)
    const saveResult = spellHasHalfOnSave(spell) ? '成功减半'
      : isFirstSaveCantrip(spell) ? '成功不受伤害'
      : spellNameMatches(spell, 'Confusion') ? '成功免受困惑' : '成功规避/减轻'
    const defense = defenseSummary || buildSpellSaveDefenseSummary({ spell, combat, playerId, targetId })
    return {
      key: 'rule',
      label: '判定',
      value: [
        `${abilityLabel(save)}豁免`,
        dc !== null ? `DC ${dc}` : '',
        defense?.compactLabel || '',
        saveResult,
      ].filter(Boolean).join(' · '),
      tone: defense?.tone === 'warning' || defense?.passChance >= 60 ? 'warning' : 'ready',
      title: defense?.title || '目标按此豁免或 DC 规则结算本次法术。',
    }
  }

  if (spellRequiresAttackRoll(spell)) {
    const attackBonus = formatSignedNumber(
      spell.spell_attack_bonus ?? spell.attack_bonus ?? casterDerived(combat, playerId).spell_attack_bonus,
    )
    const defense = buildSpellAttackDefenseSummary({ spell, combat, playerId, targetId })
    return {
      key: 'rule',
      label: '判定',
      value: [
        `法攻${attackBonus ? ` ${attackBonus}` : ''}`,
        defense?.compactLabel || '',
      ].filter(Boolean).join(' · '),
      tone: defense?.hitChance !== null && defense?.hitChance < 50 ? 'warning' : 'ready',
      title: defense?.title || '本次法术需要进行法术攻击检定。',
    }
  }

  return null
}

function spellSaveAbility(spell = {}) {
  return spell.save || spell.saving_throw || spell.save_ability || ''
}

function spellHasHalfOnSave(spell = {}) {
  if (spell.half_on_save || spell.halfOnSave) return true
  return /half on save|success.*half|\u8c41\u514d\u6210\u529f.*\u51cf\u534a|\u6210\u529f.*\u51cf\u534a/i.test(`${spell.desc || ''} ${spell.description || ''}`)
}

function isFirstSaveCantrip(spell) {
  return isTollTheDead(spell) || isAcidSplash(spell) || spellNameMatches(spell, 'Poison Spray') || spellNameMatches(spell, '毒液喷射')
}

function spellRequiresAttackRoll(spell = {}) {
  if (isArmorOfAgathys(spell)) return false
  if (spell.attack_roll || spell.requires_attack_roll || spell.spell_attack) return true
  return /spell attack|ranged spell attack|melee spell attack|\u6cd5\u672f\u653b\u51fb|\u6cd5\u672f\u653b\u51fb\u68c0\u5b9a/i.test(`${spell.name || ''} ${spell.name_en || ''} ${spell.desc || ''} ${spell.description || ''}`)
}

function spellRequiresConcentration(spell = {}) {
  return !!spell.concentration || /concentration|\u4e13\u6ce8/i.test(`${spell.desc || ''} ${spell.description || ''}`)
}

function upcastDiceLabel(spell = {}) {
  return spell.upcast_dice || spell.upcastDice || spell.upcast || spell.higher_level || ''
}

function abilityLabel(value) {
  const key = String(value || '').trim().toLowerCase()
  return ({
    str: '力量',
    strength: '力量',
    dex: '敏捷',
    dexterity: '敏捷',
    con: '体质',
    constitution: '体质',
    int: '智力',
    intelligence: '智力',
    wis: '感知',
    wisdom: '感知',
    cha: '魅力',
    charisma: '魅力',
  })[key] || String(value || '').toUpperCase()
}

function buildRuleRows({ spell, combat, playerId, castLevel, baseLevel }) {
  const rows = []
  if (isArmorOfAgathys(spell)) rows.push({ label: '判定', value: '无需攻击或豁免' })
  if (spell.level === 0 && spell.cantrip_scale && spell.type === 'damage') {
    const caster = combat?.entities?.[playerId] || combat?.player || combat?.actor || {}
    rows.push({ label: '伤害', value: `${isTollTheDead(spell) ? tollDamagePreview(spell, caster) : spellDamageDice(spell, caster)} · 按角色等级成长` })
  }
  const derived = casterDerived(combat, playerId)
  const save = spellSaveAbility(spell)
  if (save) {
    const dc = spellSaveDcValue(spell, combat, playerId)
    rows.push({
      label: '判定',
      value: [
        `${abilityLabel(save)}豁免`,
        dc !== null ? `DC ${dc}` : '',
        spellHasHalfOnSave(spell) ? '成功减半' : isFirstSaveCantrip(spell) ? '成功不受伤害'
          : spellNameMatches(spell, 'Confusion') ? '成功免受困惑' : '成功避免/减轻效果',
      ].filter(Boolean).join(' · '),
    })
  } else if (spellRequiresAttackRoll(spell)) {
    const attackBonus = formatSignedNumber(spell.spell_attack_bonus ?? spell.attack_bonus ?? derived.spell_attack_bonus)
    rows.push({
      label: '判定',
      value: `法术攻击${attackBonus ? ` ${attackBonus}` : ''}`,
    })
  }

  if (spellRequiresConcentration(spell)) {
    rows.push({
      label: '维持',
      value: '专注；受到伤害可能触发专注检定',
    })
  }

  const levelsUp = Math.max(0, asLevel(castLevel, 0) - asLevel(baseLevel, 0))
  if (levelsUp > 0) {
    const upcast = upcastDiceLabel(spell)
    rows.push({
      label: '升环',
      value: isBanishment(spell) ? `+${levelsUp} 环 · 最多 ${castLevel - 3} 个目标，每个目标独立豁免`
        : spellNameMatches(spell, 'Confusion') ? `+${levelsUp} 环 · 半径增加 ${levelsUp * 5} 尺`
        : spellNameMatches(spell, 'Color Spray') ? `+${levelsUp} 环 · 生命池增加 ${2 * levelsUp}d10`
        : upcast ? `+${levelsUp} 环 · 每环 ${upcast}` : `+${levelsUp} 环 · 未记录额外成长`,
    })
  }

  return rows
}

function targetKindLabel(spell = {}) {
  if (requiresSpellConsent(spell)) return '自愿生物（含自己）'
  const target = String(spell.target_type || spell.targetType || spell.target || spell.targets || '').toLowerCase()
  if (/self|自身/.test(target)) return '自身'
  if (/ally|friend|willing|队友|友方/.test(target)) return '队友或自己'
  if (/enemy|hostile|foe|敌/.test(target)) return '敌方目标'
  if (String(spell.type || '').toLowerCase() === 'heal') return '队友或自己'
  return '目标'
}

function templateLabel(template) {
  return ({
    sphere: '球形区域',
    cone: '锥形区域',
    line: '直线区域',
    cube: '立方区域',
    cylinder: '圆柱区域',
    aura: '自身光环',
  })[template] || '区域'
}

function centerLabel(aoeHover, template) {
  if (template === 'aura') return '自身'
  if (!aoeHover) return '待确认'
  const [x, y] = String(aoeHover).split('_')
  return x !== undefined && y !== undefined ? `${x}, ${y}` : String(aoeHover)
}

function areaAnchorLabel(aoeHover, template) {
  const label = centerLabel(aoeHover, template)
  if (template === 'aura') return label
  if (template === 'cone' || template === 'line') return `方向点 ${label}`
  if (template === 'cylinder') return `圆心 ${label} · 高度 ${parseIceStormCenter(aoeHover)?.z ?? 0} 尺`
  const center = template === 'sphere' ? confusionPoint(aoeHover) : null
  return center?.z ? `中心 ${label} · 高度 ${center.z} 尺` : `中心 ${label}`
}

function readGridPoint(keyOrPoint) {
  if (!keyOrPoint) return null
  if (typeof keyOrPoint === 'object' && Number.isFinite(Number(keyOrPoint.x)) && Number.isFinite(Number(keyOrPoint.y))) {
    return { x: Number(keyOrPoint.x), y: Number(keyOrPoint.y) }
  }
  const [x, y] = String(keyOrPoint).split('_').map(Number)
  return Number.isFinite(x) && Number.isFinite(y) ? { x, y } : null
}

function directionName(from, to) {
  const dx = Math.sign((to?.x ?? from?.x) - from.x)
  const dy = Math.sign((to?.y ?? from?.y) - from.y)
  if (!dx && !dy) return ''
  const vertical = dy < 0 ? '北' : dy > 0 ? '南' : ''
  const horizontal = dx < 0 ? '西' : dx > 0 ? '东' : ''
  return `${vertical}${horizontal}` || ''
}

function areaDirectionLabel({ template, aoeHover, combat, playerId }) {
  if (template !== 'cone' && template !== 'line') return ''
  const from = readGridPoint(combat?.entity_positions?.[playerId])
  const to = readGridPoint(aoeHover)
  if (!from || !to) return ''
  const direction = directionName(from, to)
  if (!direction) return ''
  return `${direction} · 从 ${entityName(combat, playerId) || '施法者'} 指向 ${to.x}, ${to.y}`
}

function placementLabel({ template, aoeHover, aoeLockedCenter }) {
  if (template === 'aura') return '自身光环'
  if (aoeLockedCenter) return `已锁定 · ${areaAnchorLabel(aoeLockedCenter, template)}`
  if (aoeHover) return `预览中 · ${areaAnchorLabel(aoeHover, template)}；点击格子可锁定`
  return '待确认'
}

function effectLabel(spell = {}) {
  if (spellNameMatches(spell, 'Confusion')) return '感知豁免失败时陷入困惑'
  if (isArmorOfAgathys(spell)) return '自身临时生命；已有临时生命时选择保留或替换'
  const parts = []
  if (spell.damage) parts.push(`伤害 ${spell.damage}`)
  if (spell.heal) parts.push(`治疗 ${spell.heal}`)
  if (spell.save || spell.saving_throw || spell.save_ability) {
    parts.push(`${abilityLabel(spell.save || spell.saving_throw || spell.save_ability)}豁免`)
  }
  if (spell.condition || spell.conditions) {
    const value = Array.isArray(spell.conditions) ? spell.conditions.join('/') : spell.condition || spell.conditions
    parts.push(`状态 ${value}`)
  }
  if (spellNameMatches(spell, 'Color Spray')) return '七彩喷射按当前生命值从低到高分配共享骰'
  if (spell.hp_pool_dice) return `睡眠生命池 ${spell.hp_pool_dice}，按低生命值优先结算`
  if (spell.teleport_range) return '瞬移至可见空位，不触发借机攻击'
  return parts.join(' · ') || spell.effect || spell.school || '效果见法术描述'
}

function nonAoeTargetId(spell, selectedTarget, playerId) {
  if (!spell) return null
  if (isArmorOfAgathys(spell)) return playerId || null
  const spellType = String(spell.type || '').toLowerCase()
  if (spellType === 'heal') return selectedTarget || playerId || null
  if (/self|自身/.test(String(spell.target_type || spell.target || '').toLowerCase())) return playerId || selectedTarget
  return selectedTarget || null
}

function aoePreflightTarget({ aoeBreakdown, maxTargets, hasPlacement, visibleOnly = false, directional = false }) {
  if (!hasPlacement) {
    return {
      key: 'target',
      label: '目标',
      value: directional ? '待确认方向点' : '待确认落点',
      tone: 'warning',
      title: directional ? '先选择或锁定相对施法者的方向点。' : '先在战场上选择或锁定范围落点。',
    }
  }
  if (visibleOnly) {
    return { key: 'target', label: '预估', value: `当前可见生物 ${aoeBreakdown?.total || 0}`,
      tone: aoeBreakdown?.risk ? 'warning' : 'ready', title: '场景物体由施法结算确认。' }
  }
  if (!aoeBreakdown?.total) {
    return {
      key: 'target',
      label: '目标',
      value: '影响 0 个',
      tone: 'warning',
      title: '当前范围内没有可结算目标。',
    }
  }

  const groups = []
  if (aoeBreakdown.enemies) groups.push(`敌方 ${aoeBreakdown.enemies}`)
  if (aoeBreakdown.allies) groups.push(`友方 ${aoeBreakdown.allies}`)
  if (aoeBreakdown.self) groups.push('自身')
  const total = `影响 ${aoeBreakdown.total}${maxTargets ? `/${maxTargets}` : ''} 个`
  return {
    key: 'target',
    label: '目标',
    value: groups.length ? `${total}：${groups.join(' / ')}` : total,
    tone: aoeBreakdown.risk ? 'warning' : 'ready',
    title: aoeBreakdown.risk ? '伤害范围包含友方或施法者。' : '当前范围目标已可结算。',
  }
}

function aoePlacementPreflight({ aoePlacement, hasPlacement }) {
  const directional = aoePlacement?.directional
  return {
    key: 'placement',
    label: directional ? '方向点' : '落点',
    value: aoePlacement?.label || (directional ? '待确认方向点' : '待确认落点'),
    tone: hasPlacement ? 'ready' : 'warning',
    title: hasPlacement
      ? '当前范围落点或方向点已经可用于预览结算。'
      : directional ? '先选择或锁定相对施法者的方向点。' : '先在战场上选择或锁定范围落点。',
  }
}

function buildAoeWarnings({ spell, aoeBreakdown, hasPlacement, excludedNames = [] }) {
  const warnings = []
  const thunderwave = spellNameMatches(spell, 'Thunderwave')
  const lightningBolt = spellNameMatches(spell, 'Lightning Bolt')
  const iceStorm = hasIceStormCylinder(spell)
  if (!hasPlacement) {
    warnings.push({
      key: 'placement',
      label: thunderwave || lightningBolt ? '方向点' : '落点',
      detail: thunderwave || lightningBolt ? '先选择相对施法者的方向点。' : '先在战场上选择范围中心或方向点。',
      tone: 'warning',
    })
    return warnings
  }

  if (thunderwave) {
    warnings.push({ key: 'scene-objects', label: aoeBreakdown?.total ? '场景物体与声响' : '未见范围内生物',
      detail: '合格物体由服务器结算；施法仍会产生 300 尺内可闻的雷鸣声。', tone: 'info' })
  } else if (lightningBolt) {
    warnings.push({ key: 'scene-objects', label: aoeBreakdown?.total ? '场景物体' : '未见范围内生物',
      detail: '场景物体由施法结算确认；合格可燃物只点燃，不造成物体伤害。', tone: 'info' })
  } else if (iceStorm) {
    warnings.push({ key: 'terrain', label: '困难地形',
      detail: '冰雹持续至原施法者下回合结束，空范围同样生效。', tone: 'info' })
  } else if (spellNameMatches(spell, 'Fireball')) {
    warnings.push({ key: 'server-area', label: '范围预估',
      detail: '实际爆点、受影响生物与可燃物体以服务器结算为准。', tone: 'info' })
  } else if (spellNameMatches(spell, 'Shatter') || spellNameMatches(spell, 'Burning Hands')) {
    warnings.push({ key: 'scene-objects', label: '场景物体', detail: '场景物体由施法结算确认。', tone: 'warning' })
  } else if (!aoeBreakdown?.total) {
    warnings.push({
      key: 'empty',
      label: '空范围',
      detail: '当前范围内没有可结算目标。',
      tone: 'warning',
    })
  }

  const isDamage = String(spell?.type || '').toLowerCase() === 'damage'
  if (isDamage && aoeBreakdown?.risk === 'friendly_fire') {
    const affected = [
      ...aoeBreakdown.groups.ally,
      ...aoeBreakdown.groups.self,
    ].filter(Boolean).join('、')
    warnings.push({
      key: 'friendly-fire',
      label: '误伤',
      detail: affected ? `伤害范围包含友方或施法者：${affected}` : '伤害范围包含友方或施法者。',
      tone: 'warning',
    })
  }

  if (spell.hp_pool_dice && (aoeBreakdown?.groups?.ally?.length || aoeBreakdown?.groups?.self?.length)) {
    const spray = spellNameMatches(spell, 'Color Spray')
    warnings.push({ key: spray ? 'spray-allies' : 'sleep-allies', label: spray ? '友方失明' : '友方睡眠', tone: 'warning',
      detail: `范围内的友方也可能${spray ? '失明' : '入睡'}。按当前生命值从低到高扣减生命池。` })
  }

  if (excludedNames.length) {
    warnings.push({
      key: 'target-limit',
      label: '上限',
      detail: `超过目标上限，${excludedNames.join('、')} 不会结算。`,
      tone: 'warning',
    })
  }

  return warnings
}

export function buildSpellCastPlan({
  spell,
  level = 0,
  cantrips = [],
  slots = {},
  selectedTarget = null,
  selectedTargetIds = [],
  metamagic = '',
  playerId = null,
  combat = null,
  aoeHover = null,
  destination = null,
  aoeLockedCenter = null,
  disguiseResource,
  actionResource,
  disabledReason = '',
} = {}) {
  if (!spell) {
    return {
      tone: 'empty',
      status: '等待选择',
      preflight: [
        { key: 'next', label: '下一步', value: '选择法术', tone: 'warning' },
      ],
      rows: [
        { label: '下一步', value: '先从列表选择一个法术' },
        { label: '目标', value: '选择后会显示消耗、目标与影响范围' },
      ],
    }
  }

  if (spell.support?.combat_mode === 'long_casting') {
    return {
      tone: 'ready', status: '持续施法',
      preflight: [{ key: 'cost', label: '施法时间', value: '1 分钟 · 每轮一个动作 · 期间专注', tone: 'ready' }],
      rows: [{ label: '下一步', value: '打开修复术面板，选择可触及的具体破损' },
        { label: '消耗', value: '无需法术位；打开面板不会开始施法或推进时间' }],
    }
  }
  if (spell.support?.combat_mode === 'unavailable') {
    return {
      tone: 'blocked',
      status: '暂不可施放',
      preflight: [{ key: 'cost', label: '消耗', value: '本次不会消耗动作或法术位', tone: 'ready' }],
      rows: [{ label: '原因', value: spell.support.summary, tone: 'blocked' }],
    }
  }

  const cantrip = isCantripSpell(spell, cantrips)
  const baseLevel = asLevel(spell.level, 0)
  const castLevel = cantrip ? 0 : Math.max(asLevel(level, baseLevel || 1), baseLevel || 1)
  const caster = (playerId ? combat?.entities?.[playerId] : null) || combat?.player || null
  const magicInitiate = getMagicInitiateSpellCastInfo({ spell, character: caster, castLevel })
  const payment = actionResource === undefined ? disguiseResource : actionResource
  const paymentSlots = ['slot', ARTIFICER_INITIATE_SLOT].includes(payment?.resource)
    ? { [slotKey(castLevel)]: payment.remaining } : slots
  const specialPayment = payment === null ? (actionResource === null ? '尚未选定施法资源' : '尚未选定易容术资源')
    : payment?.resource === MASK_OF_MANY_FACES ? '万面大师 · 随意施法'
    : payment?.resource === 'magic_initiate' ? magicInitiateCostLabel(payment.remaining)
    : payment?.resource === ARTIFICER_INITIATE_FREE ? `奇械师入门免费次数（剩 ${payment.remaining}）`
    : payment === undefined && !cantrip && magicInitiate.canUse
      ? magicInitiateCostLabel(magicInitiate.remaining) : null
  const canPay = payment !== null && (cantrip || Boolean(specialPayment) || slotRemaining(paymentSlots, castLevel) > 0)
  const selectedPlant = isBlight(spell) && blightPlant(combat, selectedTarget)
  const rows = [
    {
      label: '消耗',
      value: cantrip
        ? '戏法，无需法术位'
        : specialPayment ?? slotCostLabel(paymentSlots, castLevel),
    },
    { label: '效果', value: selectedPlant ? '植物枯萎；具体性质由施法结算确认' : effectLabel(spell) },
  ]
  if (selectedPlant) rows.push({ label: '植物判定',
    value: '非魔法植物自动枯死；魔法植物体质劣势豁免、最大坏死伤害，成功减半' })
  else rows.push(...buildRuleRows({ spell, combat, playerId, castLevel, baseLevel }))

  let aoeBreakdown = null
  let aoePlacement = null
  let targetPreflight = null
  let rulePreflight = null
  let placementPreflight = null
  let targetImpactChips = []
  let warnings = []

  if (spellNameMatches(spell, 'Dispel Magic') || spellNameMatches(spell, '消除魔法')) {
    rows.push({ label: '驱散', value: `目标上的 ${castLevel} 环及以下法术自动结束；更高环级逐个进行施法属性检定，DC 为 10＋实际环级` })
    rows.push({ label: '范围', value: '120 尺内一名战场生物；只结束该目标上的法术效果' })
    warnings.push({ key: 'dispel-benefits', label: '有益法术', tone: 'warning',
      detail: '也会驱散祝福、魔法护甲等有益法术。检定失败或没有持续法术时，仍消耗动作与法术位。' })
    warnings.push({ key: 'dispel-legacy', label: '来源', tone: 'warning',
      detail: '旧效果缺少实际环级时会保留并提示；物体与独立场景魔法暂未接入。' })
  }

  if (metamagic === 'twinned') {
    const ids = [...new Set(selectedTargetIds)]
    const value = ids.length ? `${ids.length}/2 个：${ids.map(id => entityName(combat, id)).join('、')}` : '请选择两个不同的生物'
    const tone = ids.length === 2 ? 'ready' : 'warning'
    targetPreflight = { key: 'target', label: '目标', value, tone }
    rows.push({ label: '目标', value, tone })
  } else if (isBanishment(spell)) {
    const ids = [...new Set(selectedTargetIds)]
    const maximum = Math.max(1, castLevel - 3)
    const value = ids.length ? `${ids.length}/${maximum} 个：${ids.map(id => entityName(combat, id)).join('、')}` : `请选择 1–${maximum} 个不同目标`
    const defense = buildSpellSaveDefenseGroupSummary({ spell, combat, playerId, targetIds: ids })
    targetPreflight = { key: 'target', label: '目标', value, tone: ids.length ? 'ready' : 'warning' }
    rulePreflight = spellRulePreflight({ spell, combat, playerId, targetId: ids[0], defenseSummary: defense })
    rows.push({ label: '目标', value, tone: targetPreflight.tone })
    rows.push({ label: '范围', value: '每个目标都须在 60 尺内且可见；不会影响未勾选的生物' })
    const saveRow = spellSaveDefenseGroupRow({ spell, combat, playerId, targetIds: ids })
    if (saveRow) rows.push(saveRow)
  } else if (spellNameMatches(spell, 'Slow')) {
    const ids = selectedTargetIds
    const value = ids.length ? ids.length + '/6 个：' + ids.map(id => entityName(combat, id)).join('、') : '选择立方内 1–6 个不同的生物'
    const defense = buildSpellSaveDefenseGroupSummary({ spell, combat, playerId, targetIds: ids })
    targetPreflight = { key: 'target', label: '目标', value, tone: ids.length ? 'ready' : 'warning' }
    rulePreflight = spellRulePreflight({ spell, combat, playerId, targetId: ids[0], defenseSummary: defense })
    rows.push({ label: '目标', value, tone: targetPreflight.tone })
    rows.push({ label: '范围', value: '40 尺立方 · 所选生物分别作感知豁免' })
    const saveRow = spellSaveDefenseGroupRow({ spell, combat, playerId, targetIds: ids })
    if (saveRow) rows.push(saveRow)
  } else if (isAcidSplash(spell)) {
    const ids = selectedTargetIds.length ? selectedTargetIds : selectedTarget ? [selectedTarget] : []
    const value = ids.length ? `${ids.length}/2 个：${ids.map(id => entityName(combat, id)).join('、')}` : '请选择 1–2 个不同的生物目标'
    const defense = buildSpellSaveDefenseGroupSummary({ spell, combat, playerId, targetIds: ids })
    targetPreflight = { key: 'target', label: '目标', value, tone: ids.length ? 'ready' : 'warning' }
    rulePreflight = spellRulePreflight({ spell, combat, playerId, targetId: ids[0], defenseSummary: defense })
    rows.push({ label: '目标', value, tone: targetPreflight.tone })
    rows.push({ label: '范围', value: '每个目标须在 60 尺内且可见；两个目标须彼此相距不超过 5 尺' })
    rows.push({ label: '结算', value: '伤害只掷一次；所选目标各自进行敏捷豁免，成功则不受伤害' })
    const saveRow = spellSaveDefenseGroupRow({ spell, combat, playerId, targetIds: ids })
    if (saveRow) rows.push(saveRow)
  } else if (spell.teleport_range) {
    rows.push({ label: '落点', value: destination ? `(${destination.replace('_', ', ')}) · 附赠动作` : '请选择可见空格' })
    rows.push({ label: '移动', value: '不消耗移动力，不触发借机攻击' })
  } else if (spell.aoe) {
    const shatter = spellNameMatches(spell, 'Shatter')
    const confusion = spellNameMatches(spell, 'Confusion')
    const fireball = spellNameMatches(spell, 'Fireball')
    const burningHands = spellNameMatches(spell, 'Burning Hands')
    const colorSpray = spellNameMatches(spell, 'Color Spray')
    const thunderwave = spellNameMatches(spell, 'Thunderwave')
    const lightningBolt = spellNameMatches(spell, 'Lightning Bolt')
    const iceStorm = hasIceStormCylinder(spell)
    const template = getAoeTemplateType(spell)
    const targetIds = collectSpellCastTargetIds({
      spell,
      selectedTarget,
      playerId,
      combat,
      aoeHover,
      level: castLevel || baseLevel,
    })
    const uncappedTargetIds = collectSpellCastTargetIds({
      spell,
      selectedTarget,
      playerId,
      combat,
      aoeHover,
      level: castLevel || baseLevel,
      ignoreTargetCap: true,
    })
    const maxTargets = getSpellMaxTargets(spell, castLevel || baseLevel)
    const names = targetIds.map(id => entityName(combat, id))
    const excludedTargetIds = uncappedTargetIds.slice(targetIds.length)
    const excludedNames = excludedTargetIds.map(id => entityName(combat, id))
    const direction = areaDirectionLabel({ template: thunderwave ? 'cone' : template, aoeHover, combat, playerId })
    const hasPlacement = Boolean(aoeHover) || template === 'aura'
    aoePlacement = {
      locked: Boolean(aoeLockedCenter),
      canReset: Boolean(aoeLockedCenter),
      directional: thunderwave || lightningBolt || colorSpray,
      label: placementLabel({ template: thunderwave ? 'cone' : template, aoeHover, aoeLockedCenter }),
    }
    placementPreflight = aoePlacementPreflight({ aoePlacement, hasPlacement })
    aoeBreakdown = buildAoeBreakdown({ spell, combat, targetIds, playerId })
    targetPreflight = aoePreflightTarget({ aoeBreakdown, maxTargets, hasPlacement,
      visibleOnly: shatter || confusion || fireball || burningHands || thunderwave || lightningBolt || iceStorm || colorSpray,
      directional: aoePlacement.directional })
    const saveDefenseSummary = buildSpellSaveDefenseGroupSummary({ spell, combat, playerId, targetIds })
    rulePreflight = spellRulePreflight({
      spell,
      combat,
      playerId,
      targetId: null,
      defenseSummary: saveDefenseSummary,
    })
    if (maxTargets) {
      aoeBreakdown.limit = maxTargets
      aoeBreakdown.excluded = excludedTargetIds.length
      aoeBreakdown.chips.push({
        key: 'target-limit',
        label: `上限 ${targetIds.length}/${maxTargets}`,
        tone: excludedTargetIds.length ? 'warning' : 'good',
        title: excludedTargetIds.length
          ? `超过上限的目标不会结算：${namesTitle(excludedNames)}`
          : '当前目标未超过法术上限。',
      })
    }
    warnings = buildAoeWarnings({ spell, aoeBreakdown, hasPlacement, excludedNames })
    rows.push({
      label: '区域',
      value: lightningBolt ? '100 尺长、5 尺宽直线 · 从施法者所在格向所选方向延伸'
        : thunderwave ? `15 尺立方 · 从施法者所在格向所选方向延伸 · 侧向偏移 ${spell.area_face_offset_ft ?? 0} 尺`
        : iceStorm ? `半径 20 尺、高 40 尺圆柱 · ${areaAnchorLabel(aoeHover, template)}`
        : confusion ? `球形 · 半径 ${10 + 5 * Math.max(0, (castLevel || baseLevel) - 4)} 尺 · ${areaAnchorLabel(aoeHover, template)}`
        : `${templateLabel(template)} · ${aoeRadiusCells(spell) * 5} 尺 · ${areaAnchorLabel(aoeHover, template)}`,
    })
    rows.push({
      label: '放置',
      value: placementLabel({ template: thunderwave ? 'cone' : template, aoeHover, aoeLockedCenter }),
      tone: aoeHover || template === 'aura' ? 'ready' : 'warning',
    })
    if (fireballSpreadRule(spell) && aoeHover) {
      const actual = buildAoeCells({ aoePreview: buildSpellAoePreview(spell), aoeHover,
        origin: combat?.entity_positions?.[playerId], gridData: combat?.grid_data }).center
      rows.push({ label: '预计爆点', value: actual
        ? `(${actual.replace('_', ', ')}) · 实际以服务器结算为准` : '缺少可用的二维战场位置' })
    }
    if (confusion && aoeHover) {
      const { center } = buildAoeCells({ aoePreview: buildSpellAoePreview(spell, castLevel || baseLevel), aoeHover,
        origin: combat?.entity_positions?.[playerId], gridData: combat?.grid_data })
      if (center && center !== aoeHover.split('_').slice(0, 2).join('_')) {
        rows.push({ label: '预计球心', value: `(${center.replace('_', ', ')}) · 完全掩护挡住所选点` })
      }
    }
    if (direction) {
      rows.push({
        label: '方向',
        value: direction,
      })
    }
    rows.push({
      label: fireball ? '预估生物' : shatter || confusion || burningHands || thunderwave || lightningBolt ? '可见生物' : '命中单位',
      value: targetIds.length
        ? `${targetIds.length}${maxTargets ? `/${maxTargets}` : ''} 个：${names.join('、')}`
        : (aoeHover ? '0 个' : '待确认'),
      tone: targetIds.length ? 'ready' : 'warning',
    })
    const saveDefenseRow = spellSaveDefenseGroupRow({ spell, combat, playerId, targetIds })
    if (saveDefenseRow) rows.push(saveDefenseRow)
    if (aoeBreakdown.groups.enemy.length) {
      rows.push({
        label: '敌方',
        value: aoeBreakdown.groups.enemy.join('、'),
        tone: 'ready',
      })
    }
    if (aoeBreakdown.groups.ally.length) {
      rows.push({
        label: '友方',
        value: aoeBreakdown.groups.ally.join('、'),
        tone: String(spell.type || '').toLowerCase() === 'damage' ? 'warning' : 'ready',
      })
    }
    if (aoeBreakdown.groups.self.length) {
      rows.push({
        label: '自身',
        value: aoeBreakdown.groups.self.join('、'),
        tone: String(spell.type || '').toLowerCase() === 'damage' ? 'warning' : 'ready',
      })
    }
    if (maxTargets) {
      rows.push({
        label: '目标上限',
        value: excludedTargetIds.length
          ? `最多 ${maxTargets} 个；排除 ${excludedNames.join('、')}`
          : `最多 ${maxTargets} 个；当前 ${targetIds.length}`,
        tone: excludedTargetIds.length ? 'warning' : 'ready',
      })
    }
  } else {
    const targetId = nonAoeTargetId(spell, selectedTarget, playerId)
    const object = isFireBolt(spell) ? fireBoltObject(combat, targetId) : null
    const plant = isBlight(spell) ? blightPlant(combat, targetId) : null
    const targetLabel = targetId ? (plant ? `${plant.name || '植物'}（植物）` : object ? `${object.name || '物体'}（物体）` : isArmorOfAgathys(spell) ? `自身（${entityName(combat, targetId)}）` : entityName(combat, targetId))
      : `需要选择${targetKindLabel(spell)}`
    targetImpactChips = buildTargetImpactChips(combat, targetId)
    rulePreflight = spellRulePreflight({ spell, combat, playerId, targetId })
    targetPreflight = {
      key: 'target',
      label: '目标',
      value: targetLabel,
      tone: targetId ? 'ready' : 'warning',
    }
    rows.push({
      label: '目标',
      value: targetLabel,
      tone: targetId ? 'ready' : 'warning',
    })
    const saveDefenseRow = spellSaveDefenseRow({ spell, combat, playerId, targetId })
    if (saveDefenseRow) rows.push(saveDefenseRow)
    const attackDefenseRow = spellAttackDefenseRow({ spell, combat, playerId, targetId })
    if (attackDefenseRow) rows.push(attackDefenseRow)
  }

  rows.push({
    label: '状态',
    value: disabledReason || '可施放',
    tone: disabledReason ? 'blocked' : 'ready',
  })

  return {
    tone: disabledReason ? 'blocked' : 'ready',
    status: disabledReason ? '无法施放' : '可施放',
    preflight: [
      {
        key: 'status',
        label: '状态',
        value: disabledReason || '可施放',
        tone: disabledReason ? 'blocked' : 'ready',
      },
      {
        key: 'cost',
        label: '消耗',
        value: cantrip
          ? '戏法'
          : specialPayment ?? slotPreflightLabel(paymentSlots, castLevel),
        tone: canPay ? 'ready' : 'blocked',
      },
      rulePreflight,
      placementPreflight,
      targetPreflight,
    ].filter(Boolean),
    rows,
    aoeBreakdown,
    aoePlacement,
    targetImpactChips,
    warnings,
  }
}
