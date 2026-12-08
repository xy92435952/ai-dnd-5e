import { isBanished } from './banishment'
import { wildFireballTargetStates } from './wildMagicFireball'
import { isFireBolt, fireBoltObjectError } from './fireBolt'
import { isBlight, blightPlantError } from './blightPlants'
import { isArmorOfAgathys } from './armorOfAgathys'
import { DEFAULT_SKILL_BAR } from '../data/combat'
import { createSpellReferences } from './spellReferences'
import { spellMaterialReason } from './spellMaterials'
import { subtleMetamagicReason, supportsDistantSpell, supportsTwinnedSpell } from './metamagic'
import { requiresSpellConsent, spellConsentReason } from './spellConsent'
import { buildMovementPathCells, getTerrainOverlayDetails } from './movementCost'
import { hasIceStormCylinder, isWithinIceStormHeight, previewIceStormShape } from './iceStorm'
import { artificerInitiateSpellNames } from './artificerInitiate'

/**
 * utils/combat.js — 战斗场景下用到的纯工具函数。
 *
 * 原先散落在 pages/Combat.jsx 顶部和底部的 computeSkillStats /
 * aoeRadiusCells / applyHpUpdate 三个纯函数抽到这里，Combat.jsx 只管
 * render + state。
 */

function formatPercent(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const number = Number(value)
  return `${Math.round((number <= 1 ? number * 100 : number))}%`
}

function formatSigned(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) return '—'
  const number = Number(value)
  return number >= 0 ? `+${number}` : `${number}`
}

function formatDamagePreview(prediction = {}) {
  const dice = prediction.damage_dice && prediction.damage_dice !== '—' ? prediction.damage_dice : ''
  const expected = prediction.expected_damage ?? null
  const type = prediction.damage_type || ''
  if (dice && expected !== null) return `${dice} · 期望 ${expected}${type ? ` ${type}` : ''}`
  if (expected !== null) return `期望 ${expected}${type ? ` ${type}` : ''}`
  return dice || '—'
}

function formatDamageRange(prediction = {}) {
  const min = prediction.damage_min
  const max = prediction.damage_max
  if (min === null || min === undefined || max === null || max === undefined) return null
  const type = prediction.damage_type || ''
  return `${min}-${max}${type ? ` ${type}` : ''}`
}

function normalizeModifierTags(prediction = {}) {
  const tags = Array.isArray(prediction.modifiers) ? [...prediction.modifiers] : []
  if (prediction.advantage && !tags.includes('优势')) tags.unshift('优势')
  if (prediction.disadvantage && !tags.includes('劣势')) tags.unshift('劣势')
  return tags
}

export function buildCombatPreviewRows({ prediction = null, skill = null, player = null, target = null } = {}) {
  const rows = []

  if (prediction) {
    if (prediction.weapon_name) rows.push({ label: '武器', value: prediction.weapon_name })
    if (prediction.weapon_range) rows.push({ label: '武器射程', value: `${prediction.weapon_range.normal} / ${prediction.weapon_range.long} 尺` })
    if (prediction.melee_reach_ft !== undefined) rows.push({ label: '武器触及', value: `${prediction.melee_reach_ft} 尺` })
    if (prediction.distance_ft !== undefined) rows.push({ label: '目标距离', value: `${prediction.distance_ft} 尺`, tone: prediction.in_range === false ? 'bad' : 'neutral' })
    rows.push({ label: '命中率', value: prediction.in_range === false ? (prediction.weapon_range ? '超出武器射程' : '超出武器触及') : formatPercent(prediction.hit_rate), tone: prediction.in_range === false ? 'bad' : prediction.advantage ? 'good' : prediction.disadvantage ? 'bad' : 'neutral' })
    if (prediction.crit_rate !== undefined) rows.push({ label: '暴击率', value: formatPercent(prediction.crit_rate) })
    rows.push({ label: '伤害', value: formatDamagePreview(prediction) })
    const damageRange = formatDamageRange(prediction)
    if (damageRange) rows.push({ label: '伤害范围', value: damageRange })
    if (prediction.preview_note) rows.push({ label: '预览范围', value: prediction.preview_note })

    const targetAc = prediction.target_ac ?? prediction.target?.ac ?? target?.ac
    const effectiveAc = prediction.effective_target_ac ?? targetAc
    if (effectiveAc !== undefined) {
      rows.push({
        label: '目标AC',
        value: prediction.cover_bonus > 0 && targetAc !== effectiveAc
          ? `${targetAc} -> ${effectiveAc}`
          : `${effectiveAc}`,
      })
    }
    if (prediction.cover_bonus > 0) rows.push({ label: '掩护', value: `+${prediction.cover_bonus} AC` })
    if (prediction.attack_bonus !== undefined) rows.push({ label: '攻击加值', value: formatSigned(prediction.attack_bonus) })

    const tags = normalizeModifierTags(prediction)
    if (tags.length) rows.push({ label: '态势', value: tags.join(' / ') })
  } else if (skill) {
    rows.push(...computeSkillStats(skill, player, target))
  }

  if (skill?.cost) rows.push({ label: '资源', value: skill.cost })
  return rows
}

/**
 * 根据玩家角色 + 目标估算某技能的命中率 / 伤害。
 * 用于技能栏 hover tooltip。
 *
 * @param {object} skill        - skillBar entry，含 kind ('attack' | 'spell' | 'move' | 'action' | 'bonus' | 'item')
 * @param {object} player       - 当前玩家 Character（derived 字段会被读）
 * @param {object|null} target  - 锁定目标实体（有 ac 字段）
 * @param {object|null} hover   - 鼠标悬停的临时目标
 * @returns {Array<{label:string, value:string|number}>|null}
 */
export function computeSkillStats(skill, player, target, hoverTarget) {
  if (!player) return null
  const d = player.derived || {}
  const atkBonus = d.attack_bonus ?? (d.proficiency_bonus || 2) + (d.ability_modifiers?.str || 0)
  const targetAc = (hoverTarget || target)?.ac ?? target?.ac ?? null

  const stats = []
  if (skill.kind === 'attack') {
    if (targetAc != null) {
      // 命中率 = P(d20 + atkBonus >= targetAc)
      const needed = targetAc - atkBonus
      const pct = needed <= 1 ? 95 : needed >= 20 ? 5 : Math.max(5, Math.min(95, (21 - needed) * 5))
      stats.push({ label: '命中率', value: `${pct}%` })
      stats.push({ label: '攻击加值', value: `+${atkBonus}` })
    } else {
      stats.push({ label: '命中率', value: '需选目标' })
      stats.push({ label: '攻击加值', value: `+${atkBonus}` })
    }
  } else if (skill.k === 'spell') {
    stats.push({ label: '施法数值', value: '选定法术后按学习来源显示' })
  } else if (skill.kind === 'spell') {
    stats.push({ label: '法术 DC', value: d.spell_save_dc ?? '—' })
    stats.push({ label: '施法加值', value: `+${(d.proficiency_bonus || 2) + (d.ability_modifiers?.cha || 0)}` })
  } else if (skill.kind === 'move') {
    stats.push({ label: '移动力', value: `${d.speed ?? 30} 尺` })
  } else if (skill.k === 'pot' || skill.k === 'pot_heal') {
    stats.push({ label: '恢复', value: '2d4+2' })
  }
  return stats
}

/**
 * 粗略估算 AoE 法术的格子半径：从描述里抓 "N尺"，5尺/格。
 *
 * @param {object} spell
 * @returns {number} 格子数；非 AoE 法术返回 0；抓不到描述则默认 3（15ft）
 */
export function aoeRadiusCells(spell) {
  if (!spell || !spell.aoe) return 0
  if (Number(spell.radius) > 0) return Number(spell.radius)
  if (Number(spell.aoe_radius_tiles) > 0) return Number(spell.aoe_radius_tiles)
  const m = (spell.desc || '').match(/(\d+)\s*尺/)
  if (m) return Math.max(1, Math.round(parseInt(m[1]) / 5))
  return 3
}

export function getAoeTemplateType(spell = {}) {
  if (hasIceStormCylinder(spell)) return 'cylinder'
  if (spellNameMatches(spell, 'Lightning Bolt')) return 'line'
  const text = `${spell.template || ''} ${spell.shape || ''} ${spell.name || ''} ${spell.name_en || ''} ${spell.desc || ''}`.toLowerCase()
  if (/cone|锥/.test(text)) return 'cone'
  if (/line|直线/.test(text)) return 'line'
  if (/cube|立方/.test(text)) return 'cube'
  if (/aura|self|自身|以你为中心|内敌人|within .* feet of you/.test(text)) return 'aura'
  return 'sphere'
}

export function buildSpellAoePreview(spell, castLevel = spell?.level) {
  if (!spell?.aoe) return null
  const template = getAoeTemplateType(spell)
  const radius = aoeRadiusCells(spell)
  const preview = {
    radius,
    template,
    spellName: spell.name,
  }
  if (fireballSpreadRule(spell)) {
    preview.radius = 4
    preview.template = 'sphere'
    preview.fireballSpreadRule = fireballSpreadRule(spell)
  }
  if (spellNameMatches(spell, 'Slow')) {
    return { ...preview, template: 'cube', slow: true, includeOrigin: spell.area_include_origin === true }
  }
  if (spellNameMatches(spell, 'Confusion')) {
    preview.template = 'sphere'
    preview.sphere = true
    preview.radius = 2 + Math.max(0, Number(castLevel || 4) - 4)
  }
  if (spellNameMatches(spell, 'Sleep')) {
    preview.template = 'sphere'
    preview.sphere = true
    preview.radius = 4
  }
  if (spellNameMatches(spell, 'Shatter')) {
    preview.radius = 2
    preview.shatter = true
  }
  if (spellNameMatches(spell, 'Burning Hands')) {
    preview.radius = 3
    preview.template = 'cone'
    preview.burningHands = true
    preview.includeOrigin = spell.area_include_origin === true
  }
  if (spellNameMatches(spell, 'Color Spray')) {
    preview.radius = 3
    preview.template = 'cone'
    preview.colorSpray = true
    preview.includeOrigin = spell.area_include_origin === true
  }
  if (spellNameMatches(spell, 'Thunderwave')) {
    preview.radius = 3
    preview.template = 'cube'
    preview.thunderwave = true
    preview.includeOrigin = spell.area_include_origin === true
    preview.faceOffsetFt = spell.area_face_offset_ft ?? 0
  }
  if (spellNameMatches(spell, 'Lightning Bolt')) {
    preview.radius = 20
    preview.template = 'line'
    preview.lightningBolt = true
    preview.includeOrigin = spell.area_include_origin === true
  }
  if (hasIceStormCylinder(spell)) {
    preview.radius = 4
    preview.originHeight = spell.ice_storm_origin_height === 40 ? 40 : 0
  }
  if (spell.type) preview.spellType = String(spell.type).toLowerCase()
  if (template === 'cube') preview.size = Math.max(1, radius)
  return preview
}

export function fireballSpreadRule(spell) {
  return spellNameMatches(spell, 'Fireball') && ['radius_only', 'route_limit'].includes(spell?.fireball_spread_rule)
    ? spell.fireball_spread_rule : null
}

function readPositiveInteger(value) {
  const numeric = Number(value)
  return Number.isFinite(numeric) && numeric > 0 ? Math.floor(numeric) : null
}

export function getSpellMaxTargets(spell = {}, level = spell?.level ?? 0) {
  const targeting = spell.targeting && typeof spell.targeting === 'object' ? spell.targeting : {}
  const explicit = readPositiveInteger(
    spell.max_targets
    ?? spell.maxTargets
    ?? spell.target_count
    ?? spell.targetCount
    ?? targeting.max_targets
    ?? targeting.maxTargets
    ?? targeting.target_count
    ?? targeting.targetCount,
  )
  if (explicit) return explicit

  const text = `${spell.targets || ''} ${spell.target || ''} ${spell.desc || ''} ${spell.description || ''}`.toLowerCase()
  const targetLimit = String(spell.targets || spell.target || '').toLowerCase().match(/(?:up to|maximum|max|最多)\s*(\d+)$/)
  const explicitText = targetLimit
    || text.match(/\b(?:up to|maximum(?: of)?|max)\s*(\d+)\s*(?:different\s+)?(?:creatures?|targets?|allies|enemies|objects?)\b/)
    || text.match(/(?:最多|至多|不超过)\s*(\d+)\s*(?:个|名|只|位)?\s*(?:目标|生物|队友|盟友|敌人|物体)/)
  if (explicitText) return readPositiveInteger(explicitText[1])

  const baseLevel = readPositiveInteger(spell.level)
  if (baseLevel && level > baseLevel && /additional target|one extra target|多一个目标|额外目标/.test(text)) {
    return 1 + Math.max(0, level - baseLevel)
  }

  return null
}

function getSpellTargetSide(spell = {}) {
  if (requiresSpellConsent(spell)) return 'any'
  const targeting = spell.targeting && typeof spell.targeting === 'object' ? spell.targeting : {}
  const targetType = normalizeTargetHint(
    spell.target_type
    ?? spell.targetType
    ?? spell.target
    ?? targeting.target_type
    ?? targeting.targetType
    ?? targeting.type,
  )
  if (['self', 'self_only', 'self_target', 'selftarget'].includes(targetType)) return 'self'
  if (['ally', 'allies', 'friendly', 'friend', 'party', 'willing'].includes(targetType)) return 'ally'
  if (['enemy', 'enemies', 'hostile', 'foe'].includes(targetType)) return 'enemy'
  if (spell.identity?.spell_id === '5e_2014:spell:cure-wounds') return 'any'
  if (String(spell.type || '').toLowerCase() === 'heal') return 'ally'
  return 'any'
}

function getSelectedSpellTargetId({ spell, selectedTarget, playerId }) {
  if (!spell || spell.aoe) return null
  if (isArmorOfAgathys(spell)) return playerId || null
  if (String(spell.type || '').toLowerCase() === 'heal') return selectedTarget || playerId || null
  return selectedTarget || null
}

function getSpellTargetEntityIssue({ spell, targetId, entities = {}, playerId = null } = {}) {
  if (!spell || !targetId || !entities?.[targetId]) return ''
  const entity = entities[targetId]
  const targetSide = getSpellTargetSide(spell)
  const spellType = String(spell.type || '').toLowerCase()

  if (isCombatEntityDead(entity)) {
    return spellType === 'heal'
      ? '目标已死亡，普通治疗无法复活'
      : '目标已经无法作为法术目标'
  }
  if (targetSide === 'self' && playerId && targetId !== playerId) return '这个法术只能以自己为目标'
  if (targetSide === 'ally' && entity.is_enemy) return '请选择队友或自己作为法术目标'
  if (targetSide === 'enemy' && !entity.is_enemy) return '请选择敌人作为法术目标'
  if (spell.name_en === 'Mage Armor' || spell.name === '魔法护甲') {
    const raw = entity.equipment?.armor || []
    const armor = Array.isArray(raw) ? raw : [raw]
    if (!entity.class_resources?.wild_shape_active && armor.some(item => item && (typeof item !== 'object' || item.equipped !== false))) return '目标正在穿戴护甲，请先卸下护甲；盾牌可以保留'
  }
  return ''
}

export function slowTurnError(actor, state = {}, cost, makesAttack = false) {
  if (!actor?.conditions?.includes('slowed')) return ''
  if (cost === 'action' && state.bonus_action_used) return '迟缓限制：本回合已用附赠动作，不能再用动作。'
  if (cost === 'bonus' && (state.action_used || state.actions_completed || state.attacks_made)) {
    return '迟缓限制：本回合已用动作，不能再用附赠动作。'
  }
  const mainAttacks = Number(state.attacks_previous_actions || 0)
    + Math.max(0, Number(state.attacks_made || 0) - Number(state.attacks_forgone || 0))
  if (makesAttack && (state.other_attack_made || mainAttacks > 0)) return '迟缓限制：本回合已经进行过一次攻击。'
  return ''
}

export function getSpellCastDisabledReason({
  spell,
  level = 0,
  cantrips = [],
  available = null,
  selectedTarget = null,
  aoeHover = null,
  destination = null,
  playerId = null,
  combat = null,
  metamagic = '',
  spellResource = null,
} = {}) {
  if (!spell) return '请选择法术'
  if (spell.learning_error) return spell.learning_error
  if (spell.support?.combat_mode === 'long_casting') return '请打开修复术面板，选择破损并持续施法一分钟'
  const caster = combat?.entities?.[playerId] || combat?.player
  const selectedTargetId = getSelectedSpellTargetId({ spell, selectedTarget, playerId })
  if (isBanished(caster)) return '你已被放逐，当前只能等待或结束回合'
  if (isBanished(combat?.entities?.[isArmorOfAgathys(spell) ? selectedTargetId : selectedTarget])) return '目标已被放逐，不在当前战场'
  if (caster?.class_resources?.wild_shape_active && (caster.level || 1) < 18) return '野性变身中不能施法，请先恢复原形'

  if (spell.support?.combat_mode === 'unavailable') {
    return spell.support.summary || '此法术尚无可执行的战斗效果'
  }

  const isCantrip = spell.level === 0 || (cantrips || []).some(name => spellNameMatches(spell, name))
  const materialReason = (metamagic === 'subtle' ? subtleMetamagicReason(caster) : '') || spellMaterialReason(spell, caster, metamagic, spellResource)
  if (materialReason) return materialReason
  if (!isCantrip && typeof available === 'function' && available(level) <= 0) return `没有可用的 ${level} 环法术位`
  const turn = combat?.turn_states?.[playerId] || {}
  const castingTime = String(spell.casting_time || '').toLowerCase()
  const bonus = /bonus|附赠/.test(castingTime)
  const reaction = spell.support?.combat_mode === 'reaction' || /reaction|反应/.test(castingTime)
  if (reaction) return turn.reaction_used ? '本回合反应已使用' : '反应法术只能在触发时施放，请在反应窗口选择。'
  const attacks = !spell.aoe && spell.type === 'damage' && !spell.save && !spellNameMatches(spell, 'Magic Missile')
  const slowed = slowTurnError(caster, turn, bonus ? 'bonus' : 'action', attacks)
  if (slowed) return slowed
  if (bonus && turn.bonus_action_used) return '本回合附赠动作已使用'
  if (!bonus && turn.action_used) return '本回合动作已使用'
  if (bonus && turn.own_turn_reaction_spell_cast) return '本回合已施放反应法术，不能再施放附赠动作法术'
  if (bonus && turn.leveled_action_spell_cast) return '本回合已施放有环数的动作法术，不能再施放附赠动作法术'
  if (!bonus && !isCantrip && turn.bonus_spell_cast) return '施放附赠动作法术后，本回合只能再施放动作戏法'
  if (spell.teleport_range) return destination ? '' : '请先选择瞬移落点'

  const spellType = String(spell.type || '').toLowerCase()
  const isAoe = !!spell.aoe
  const template = isAoe ? getAoeTemplateType(spell) : null
  const needsSelectedTarget = !isAoe && (skillRequiresTarget(spell) || ['damage', 'control'].includes(spellType))
  if (needsSelectedTarget && !selectedTarget) return '请先选择一个目标再施法'

  const objectTarget = isFireBolt(spell) && selectedTargetId && !combat?.entities?.[selectedTargetId]
  const plantTarget = isBlight(spell) && selectedTargetId && !combat?.entities?.[selectedTargetId]
  const targetIssue = plantTarget ? blightPlantError({ combat, id: selectedTargetId, playerId })
    : objectTarget ? fireBoltObjectError({ combat, id: selectedTargetId, playerId }) : getSpellTargetEntityIssue({
    spell,
    targetId: selectedTargetId,
    entities: combat?.entities || {},
    playerId,
  })
  if (targetIssue) return targetIssue
  if (supportsDistantSpell(spell) && combat?.entity_positions && selectedTargetId) {
    const origin = combat.entity_positions[playerId]
    const target = combat.entity_positions[selectedTargetId]
    const distant = metamagic === 'distant'
    if (origin && target && Math.max(Math.abs(origin.x - target.x), Math.abs(origin.y - target.y),
      Math.abs((origin.z ?? 0) - (target.z ?? 0)) / 5) > (distant ? 6 : 1)) {
      return distant ? '目标超出远程治愈创伤的 30 尺射程' : '治愈创伤需要实际触及目标（5 尺内）'
    }
  }
  const firstCantripRange = spellNameMatches(spell, 'Poison Spray') || spellNameMatches(spell, '毒液喷射') ? 2
    : spellNameMatches(spell, 'Ray of Frost') || spellNameMatches(spell, '霜能射线') ? 12 : null
  if (firstCantripRange !== null && selectedTargetId) {
    const positions = combat?.entity_positions || {}
    const origin = positions[playerId]
    const target = positions[selectedTargetId]
    const planarPoint = point => point && !Array.isArray(point)
      && Number.isInteger(point.x) && Number.isInteger(point.y)
      && (point.z === undefined || point.z === 0)
    if (!planarPoint(origin) || !planarPoint(target)) return '缺少可用的二维战场位置，请刷新战场'
    if (Math.max(Math.abs(target.x - origin.x), Math.abs(target.y - origin.y)) > firstCantripRange) {
      return `${spell.name || spell.name_en}的目标必须在 ${firstCantripRange * 5} 尺内（${firstCantripRange} 格）`
    }
  }
  const consentReason = spellConsentReason(spell, combat, playerId, selectedTargetId)
  if (consentReason) return consentReason

  if (isAoe && template !== 'aura' && !aoeHover) {
    return '请先在战场上确认法术中心点'
  }

  if (isAoe && combat) {
    // Public creatures are only a preview: scene objects and their eligibility
    // are authoritative on the server, including objects not visible here.
    if (fireballSpreadRule(spell)) {
      const cells = buildAoeCells({ aoePreview: buildSpellAoePreview(spell), aoeHover,
        origin: combat.entity_positions?.[playerId], gridData: combat.grid_data })
      return cells.center ? '' : '缺少可用的二维战场位置，请重新选择火球术爆点'
    }
    if (spellNameMatches(spell, 'Slow')) {
      return slowCube(combat.entity_positions?.[playerId], aoeHover, combat.grid_data)
        ? '' : '请选择 120 尺内有效的缓慢术立方原点'
    }
    if (spellNameMatches(spell, 'Confusion') || spellNameMatches(spell, 'Sleep')) {
      return spellSphereCenter(combat.entity_positions?.[playerId], aoeHover, combat.grid_data)
        ? '' : '请选择 90 尺内的球心，并确认施法位置'
    }
    if (spellNameMatches(spell, 'Shatter')) {
      return shatterCenterIssue(combat, playerId, aoeHover)
    }
    if (hasIceStormCylinder(spell)) {
      return previewIceStormShape(aoeHover, combat.entity_positions?.[playerId], combat.grid_data)
        ? '' : '请选择 300 尺内有效的冰风暴圆心'
    }
    if (spellNameMatches(spell, 'Color Spray')) {
      return thunderwaveDirection(combat?.entity_positions?.[playerId], aoeHover)
        ? '' : '请选择七彩喷射的方向点'
    }
    if (spellNameMatches(spell, 'Burning Hands') || spellNameMatches(spell, 'Lightning Bolt')) {
      return burningHandsDirection(combat?.entity_positions?.[playerId], aoeHover)
        ? '' : '请选择不同于施法者所在格的有效方向点'
    }
    if (spellNameMatches(spell, 'Thunderwave')) {
      return thunderwaveAimIssue(combat?.entity_positions?.[playerId], aoeHover, spell.area_face_offset_ft ?? 0)
    }
    const targetIds = collectSpellCastTargetIds({ spell, selectedTarget, playerId, combat, aoeHover, level })
    if (!targetIds.length) return '法术范围内没有可结算目标'
  }

  return ''
}

export function twinnedCureWoundsTargetError(options, ids) {
  if (!supportsTwinnedSpell(options.spell)) return '此法术尚未接入孪生超魔'
  if (!Array.isArray(ids) || ids.length !== 2 || !ids.every(Boolean) || ids[0] === ids[1]) {
    return '请选择两个不同的孪生目标'
  }
  for (const id of ids) {
    if (!options.combat?.entities?.[id] || !options.combat?.entity_positions?.[id]) return '目标缺少有效的战场位置'
    const reason = getSpellCastDisabledReason({ ...options, selectedTarget: id })
    if (reason) return reason
  }
  return ''
}

export function collectSpellCastTargetIds({
  spell,
  selectedTarget = null,
  playerId = null,
  combat = null,
  aoeHover = null,
  level = spell?.level ?? 0,
  ignoreTargetCap = false,
} = {}) {
  if (!spell) return []
  if (isArmorOfAgathys(spell)) return playerId ? [playerId] : []
  if (!spell.aoe) {
    const target = spell.type === 'heal' ? (selectedTarget || playerId) : selectedTarget
    return target ? [target] : []
  }

  const entityPositions = combat?.entity_positions || {}
  const entities = combat?.entities || {}
  const playerPos = playerId ? entityPositions[playerId] : null
  const centerKey = aoeHover || getAoePreviewCenterKey({
    selectedTarget,
    entityPositions,
    playerPos,
  })
  const cells = buildAoeCells({
    aoePreview: buildSpellAoePreview(spell, level),
    aoeHover: centerKey,
    origin: playerPos,
    gridData: combat?.grid_data,
  })
  if (!cells.ring.size) return []

  const thunderwave = spellNameMatches(spell, 'Thunderwave')
  const targetIds = Object.entries(entityPositions)
    .filter(([, pos]) => pos && cells.ring.has(`${pos.x}_${pos.y}`))
    .filter(([, pos]) => !cells.spellSphere || sphereContains(pos, cells.spellSphere))
    .filter(([, pos]) => !cells.colorSprayCone || inColorSprayCone(pos, cells.colorSprayCone))
    .filter(([, pos]) => !cells.slowCube || slowCubeContains(pos, cells.slowCube, spell.area_include_origin === true))
    .filter(([, pos]) => !hasIceStormCylinder(spell) || isWithinIceStormHeight(pos))
    .filter(([, pos]) => !thunderwave || (pos.z ?? 0) === (playerPos?.z ?? 0))
    .filter(([entityId]) => {
      const entity = entities[entityId]
      if (!entity || isCombatEntityDead(entity)) return false
      if ((cells.slowCube || cells.spellSphere || cells.colorSprayCone) && (isBanished(entity) || entity.present === false)) return false
      if (cells.colorSprayCone && (entity.hp_current === 0 || (entity.conditions || []).some(value =>
        ['unconscious', 'blinded', '昏迷', '失去意识', '失明'].includes(value)))) return false
      if (spell.type === 'heal') return !entity.is_enemy
      return true
    })
    .map(([entityId]) => entityId)
  const maxTargets = getSpellMaxTargets(spell, level)
  return maxTargets && !ignoreTargetCap ? targetIds.slice(0, maxTargets) : targetIds
}

function normalizeEntityStateUpdate(targetId, update = {}) {
  if (!targetId && !update?.target_id && !update?.entity_id) return null
  const resolvedTargetId = targetId || update.target_id || update.entity_id
  const rawHp = update.hp_current ?? update.new_hp ?? update.hp
  const normalized = { target_id: resolvedTargetId }
  if (update.target_kind === 'object' || update.target_kind === 'plant') {
    normalized.target_kind = update.target_kind
    if (Number.isFinite(update.hp_max)) normalized.hp_max = update.hp_max
    if (typeof update.burning === 'boolean') normalized.burning = update.burning
    if (typeof update.destroyed === 'boolean') normalized.destroyed = update.destroyed
    if (typeof update.withered === 'boolean') normalized.withered = update.withered
  }

  if (rawHp !== null && rawHp !== undefined) {
    normalized.hp_current = Math.max(0, rawHp)
  }
  if (update.derived && typeof update.derived === 'object') normalized.derived = update.derived
  if (Number.isFinite(update.ac)) normalized.ac = update.ac
  if ('death_saves' in update) normalized.death_saves = update.death_saves
  if ('conditions' in update) normalized.conditions = update.conditions || []
  if ('condition_durations' in update) normalized.condition_durations = update.condition_durations || {}
  if ('life_state' in update) normalized.life_state = update.life_state
  if ('concentration' in update) normalized.concentration = update.concentration
  if ('temporary_hp' in update) normalized.temporary_hp = update.temporary_hp || 0
  if ('wild_shape_hp' in update) normalized.wild_shape_hp = update.wild_shape_hp || 0
  if ('banishment' in update) normalized.banishment = update.banishment || null
  if ('class_resources' in update) normalized.class_resources = update.class_resources || {}
  if (Array.isArray(update.concentration_effect_updates)) normalized.concentration_effect_updates = update.concentration_effect_updates
  if (update.retaliation?.target_state) normalized.retaliation_target_state = update.retaliation.target_state
  if (Number.isInteger(update.position?.x) && Number.isInteger(update.position?.y)) normalized.position = update.position
  return normalized
}

/**
 * 不可变地更新 combat.entities[targetId] 的 HP / death_saves / conditions / life_state。
 * 兼容旧调用 applyHpUpdate(combat, targetId, newHp) 和新调用 applyEntityStateUpdate(combat, update)。
 */
export function applyEntityStateUpdate(combat, targetIdOrUpdate, maybeUpdate) {
  if (!combat) return combat
  const update = typeof targetIdOrUpdate === 'object'
    ? normalizeEntityStateUpdate(null, targetIdOrUpdate)
    : normalizeEntityStateUpdate(targetIdOrUpdate, typeof maybeUpdate === 'object'
      ? maybeUpdate
      : { hp_current: maybeUpdate })
  if (!update?.target_id) return combat

  if (update.target_kind === 'plant') {
    if (!combat.plants?.some(plant => plant.id === update.target_id)) return combat
    const plants = combat.plants.map(plant => {
      if (plant.id !== update.target_id) return plant
      const next = { ...plant }
      for (const key of ['hp_current', 'hp_max', 'withered', 'position']) {
        if (key in update) next[key] = update[key]
      }
      return next
    })
    // A plant/object is one world identity and has one authoritative HP pool.
    const objects = 'hp_current' in update && combat.objects?.some(object => object.id === update.target_id)
      ? combat.objects.map(object => object.id === update.target_id ? { ...object,
        hp_current: update.hp_current, destroyed: update.hp_current === 0,
        ...('hp_max' in update ? { hp_max: update.hp_max } : {}),
      } : object) : combat.objects
    return { ...combat, plants, ...(objects ? { objects } : {}) }
  }

  if (update.target_kind === 'object') {
    if (!combat.objects?.some(object => object.id === update.target_id)) return combat
    return { ...combat, objects: combat.objects.map(object => {
      if (object.id !== update.target_id) return object
      const next = { ...object }
      for (const key of ['hp_current', 'hp_max', 'burning', 'destroyed']) {
        if (key in update) next[key] = update[key]
      }
      return next
    }) }
  }

  const current = combat.entities?.[update.target_id]
  if (!current) return combat

  const entities = { ...(combat.entities || {}) }
  const nextEntity = { ...current }
  if ('hp_current' in update) nextEntity.hp_current = update.hp_current
  if ('death_saves' in update) nextEntity.death_saves = update.death_saves
  if ('derived' in update) nextEntity.derived = { ...current.derived, ...update.derived }
  if ('ac' in update) nextEntity.ac = update.ac
  if ('conditions' in update) nextEntity.conditions = update.conditions
  if ('condition_durations' in update) nextEntity.condition_durations = update.condition_durations
  if ('life_state' in update) nextEntity.life_state = update.life_state
  if ('concentration' in update) nextEntity.concentration = update.concentration
  if ('temporary_hp' in update) nextEntity.temporary_hp = update.temporary_hp
  if ('wild_shape_hp' in update) nextEntity.wild_shape_hp = update.wild_shape_hp
  if ('banishment' in update) nextEntity.banishment = update.banishment
  if ('class_resources' in update) nextEntity.class_resources = update.class_resources
  entities[update.target_id] = nextEntity
  let updated = { ...combat, entities, ...(update.position ? {
    entity_positions: { ...(combat.entity_positions || {}), [update.target_id]: { ...update.position } },
  } : {}) }
  for (const linked of update.concentration_effect_updates || []) {
    updated = applyEntityStateUpdate(updated, linked)
  }
  if (update.retaliation_target_state) updated = applyEntityStateUpdate(updated, update.retaliation_target_state)
  return updated
}

export function applyHpUpdate(combat, targetId, newHp) {
  return applyEntityStateUpdate(combat, targetId, newHp)
}

/**
 * 不可变地更新指定玩家 HP。
 */
export function applyPlayerHpUpdate(combat, playerId, hpCurrent) {
  if (!combat || !playerId) return combat
  const updated = { ...combat, entities: { ...combat.entities } }
  if (updated.entities[playerId]) {
    updated.entities[playerId] = {
      ...updated.entities[playerId],
      hp_current: hpCurrent,
    }
  }
  return updated
}

/**
 * 批量应用 AoE HP 结果。后端有的返回 new_hp，有的返回 hp，这里统一。
 */
export function applyAoeHpUpdates(combat, aoeResults = []) {
  if (!combat || !aoeResults?.length) return combat

  let updated = combat
  for (const aoe of aoeResults) {
    updated = applyEntityStateUpdate(updated, aoe)
  }
  return updated
}

export function applyEntityStateUpdates(combat, updates = []) {
  if (!combat || !updates?.length) return combat
  return updates.reduce((updated, update) => applyEntityStateUpdate(updated, update), combat)
}

export function applyActionResultEntityStates(combat, result = {}) {
  if (!combat || !result) return combat

  let updated = combat
  if (result.target_state) {
    updated = applyEntityStateUpdate(updated, result.target_state)
  } else if (result.target_id && result.target_new_hp !== null && result.target_new_hp !== undefined) {
    updated = applyEntityStateUpdate(updated, result.target_id, result.target_new_hp)
  }
  updated = applyEntityStateUpdates(updated, result.aoe_results || [])
  updated = applyEntityStateUpdates(updated, result.target_results || [])
  updated = applyEntityStateUpdates(updated, result.resurrection_results || [])
  updated = applyEntityStateUpdates(updated, wildFireballTargetStates(result))
  if (result.actor_state) updated = applyEntityStateUpdate(updated, result.actor_state)
  if (result.caster_state && result.caster_state !== result.actor_state) {
    updated = applyEntityStateUpdate(updated, result.caster_state)
  }
  return updated
}

export function formatWeaponResourceLog(resource = null) {
  if (!resource?.consumed || !resource.weapon) return ''
  if (resource.resource_type === 'ammunition') {
    const remaining = resource.ammo_remaining ?? resource.ammo
    return remaining !== null && remaining !== undefined
      ? `${resource.weapon} 弹药 -1，剩余 ${remaining}`
      : `${resource.weapon} 弹药 -1`
  }
  if (resource.resource_type === 'thrown_weapon') {
    return resource.weapon_removed
      ? `投出 ${resource.weapon}，背包中移除 1 件`
      : `投出 ${resource.weapon}`
  }
  return ''
}

export function applyWeaponResourceToCombat(combat, entityId, resource = null) {
  if (!combat || !entityId || !resource?.consumed || !resource.weapon) return combat
  const entity = combat.entities?.[entityId]
  const weapons = entity?.equipment?.weapons
  if (!entity || !Array.isArray(weapons)) return combat

  let nextWeapons = weapons
  let changed = false

  if (resource.resource_type === 'ammunition' && resource.ammo_remaining !== undefined) {
    let updatedOne = false
    nextWeapons = weapons.map(weapon => {
      if (!updatedOne && weapon?.name === resource.weapon) {
        updatedOne = true
        changed = true
        return { ...weapon, ammo: resource.ammo_remaining }
      }
      return weapon
    })
  } else if (resource.resource_type === 'thrown_weapon' && resource.weapon_removed) {
    const equippedIndex = weapons.findIndex(weapon => weapon?.name === resource.weapon && weapon?.equipped)
    const fallbackIndex = weapons.findIndex(weapon => weapon?.name === resource.weapon)
    const removeIndex = equippedIndex >= 0 ? equippedIndex : fallbackIndex
    if (removeIndex >= 0) {
      const removedWasEquipped = !!weapons[removeIndex]?.equipped
      nextWeapons = weapons.filter((_, index) => index !== removeIndex)
      if (removedWasEquipped && !nextWeapons.some(weapon => weapon?.equipped)) {
        const replacementIndex = nextWeapons.findIndex(weapon => weapon?.name === resource.weapon)
        if (replacementIndex >= 0) {
          nextWeapons = nextWeapons.map((weapon, index) => (
            index === replacementIndex ? { ...weapon, equipped: true } : weapon
          ))
        }
      }
      changed = true
    }
  }

  if (!changed) return combat

  return {
    ...combat,
    entities: {
      ...combat.entities,
      [entityId]: {
        ...entity,
        equipment: {
          ...(entity.equipment || {}),
          weapons: nextWeapons,
        },
      },
    },
  }
}

export function getEquippedWeaponResourceSummary(character = null, selectedWeaponName = '') {
  const weapons = character?.equipment?.weapons || []
  if (!Array.isArray(weapons) || weapons.length === 0) return null

  if (selectedWeaponName) {
    const selected = weapons.find(weapon => weapon?.name === selectedWeaponName)
    if (!selected) return null
    const label = selected.zh || selected.name
    if (selected.ammo !== undefined) return { label, value: `弹药 ${selected.ammo}` }
    if (hasThrownProperty(selected)) {
      const remaining = weapons.filter(weapon => weapon?.name === selectedWeaponName)
        .reduce((sum, weapon) => sum + Number(weapon.quantity ?? 1), 0)
      return { label, value: `投掷 ${remaining}` }
    }
    return null
  }

  const ammoWeapon = weapons.find(weapon => weapon?.equipped && weapon?.ammo !== undefined)
    || weapons.find(weapon => weapon?.ammo !== undefined)
  if (ammoWeapon) {
    return { label: ammoWeapon.name, value: `弹药 ${ammoWeapon.ammo}` }
  }

  const thrownWeapon = weapons.find(weapon => weapon?.equipped && hasThrownProperty(weapon))
    || weapons.find(hasThrownProperty)
  if (!thrownWeapon?.name) return null

  const remaining = weapons.filter(weapon => weapon?.name === thrownWeapon.name).length
  return { label: thrownWeapon.name, value: `投掷 ${remaining}` }
}

function hasThrownProperty(weapon = {}) {
  const properties = weapon.properties || []
  if (typeof properties === 'string') return properties.toLowerCase().includes('thrown')
  return properties.some(prop => String(prop || '').toLowerCase().includes('thrown'))
}

export function getCombatLifeState(ent) {
  if (!ent) return 'alive'
  if (ent.life_state) return ent.life_state
  if (ent.surrendered) return 'surrendered'
  const hp = ent.hp_current ?? 0
  const saves = ent.death_saves || {}
  if (hp > 0) return 'alive'
  if ((saves.failures || 0) >= 3) return 'dead'
  if (saves.stable) return 'stable'
  if ('death_saves' in ent || ent.is_enemy === false || ent.is_player) return 'dying'
  return hp <= 0 ? 'dead' : 'alive'
}

export function isCombatEntityDead(ent) {
  return getCombatLifeState(ent) === 'dead'
}

export function isMagicallyAsleep(entity) {
  return Boolean(entity?.condition_durations?.magical_sleep
    && entity.conditions?.includes('unconscious') && !isCombatEntityDead(entity))
}

/**
 * 生成威胁区：每个存活敌人相邻 8 格都算威胁格。
 *
 * @param {{ showThreat:boolean, entityPositions:object, entities:object }} args
 * @returns {Set<string>}
 */
export function buildThreatCells({ showThreat, entityPositions = {}, entities = {} }) {
  const set = new Set()
  if (!showThreat) return set

  for (const [id, pos] of Object.entries(entityPositions)) {
    const ent = entities[id]
    if (!ent || !ent.is_enemy || (ent.hp_current ?? 0) <= 0 || getCombatLifeState(ent) === 'surrendered') continue
    for (let dy = -1; dy <= 1; dy++) {
      for (let dx = -1; dx <= 1; dx++) {
        if (dx === 0 && dy === 0) continue
        set.add(`${pos.x + dx}_${pos.y + dy}`)
      }
    }
  }
  return set
}

/**
 * 生成 AoE 预览格：支持 sphere/cone/line/cube/aura 等模板。
 *
 * @param {{ aoePreview: { radius?: number, template?: string, size?: number } | null, aoeHover: string | null, origin?: {x:number,y:number} | null }} args
 * @returns {{ center:string|null, ring:Set<string>, template:string|null }}
 */
export function buildAoeCells({ aoePreview, aoeHover, origin = null, gridData = {} }) {
  const out = { center: null, ring: new Set(), template: null }
  if (!aoePreview || !aoeHover) return out

  const template = aoePreview.template || 'sphere'
  out.template = template
  if (aoePreview.slow) {
    const cube = slowCube(origin, aoeHover, gridData)
    if (!cube) return out
    for (let x = 0; x < 20; x++) {
      for (let y = 0; y < 12; y++) {
        if (slowCubeContains({ x, y, z: cube.point.z }, cube, true)
          && !shatterPathBlocked(gridData, cube.point, { x, y })) out.ring.add(`${x}_${y}`)
      }
    }
    return { ...out, center: `${cube.point.x}_${cube.point.y}`, slowCube: cube }
  }
  if (template === 'cylinder') {
    const key = aoePreview.originHeight === 40 && /^\d+_\d+$/.test(aoeHover) ? `${aoeHover}_40` : aoeHover
    const shape = previewIceStormShape(key, origin, gridData)
    return shape ? { ...out, center: `${shape.center.x}_${shape.center.y}`, ring: shape.cells } : out
  }
  const [hx, hy] = aoeHover.split('_').map(Number)
  const originPos = origin && Number.isFinite(origin.x) && Number.isFinite(origin.y)
    ? { x: Number(origin.x), y: Number(origin.y) }
    : null
  const sphereCenter = aoePreview.sphere ? spellSphereCenter(origin, aoeHover, gridData) : null
  if (aoePreview.sphere && !sphereCenter) return out
  const center = sphereCenter || (template === 'aura' && originPos ? originPos : { x: hx, y: hy })
  const cx = center.x
  const cy = center.y
  const radius = aoePreview.radius || 1

  out.center = `${cx}_${cy}`
  if (aoePreview.lightningBolt) {
    const direction = burningHandsDirection(origin, aoeHover)
    if (!direction) return out
    const [dx, dy] = direction.split('_').map(Number)
    const normSquared = dx * dx + dy * dy
    out.center = `${originPos.x}_${originPos.y}`
    for (let x = 0; x < 20; x++) {
      for (let y = 0; y < 12; y++) {
        const vx = x - originPos.x, vy = y - originPos.y
        const forward = vx * dx + vy * dy, lateral = vx * dy - vy * dx
        const member = vx === 0 && vy === 0 ? aoePreview.includeOrigin === true
          : forward > 0 && forward * forward <= 400 * normSquared && 4 * lateral * lateral <= normSquared
        if (member && !lightningBoltPathBlocked(gridData, originPos, { x, y })) out.ring.add(`${x}_${y}`)
      }
    }
    return out
  }
  if (['radius_only', 'route_limit'].includes(aoePreview.fireballSpreadRule)) {
    return fireballPreviewCells({ origin, point: { x: hx, y: hy }, gridData, rule: aoePreview.fireballSpreadRule })
  }
  if (aoePreview.thunderwave) {
    if (thunderwaveAimIssue(origin, aoeHover, aoePreview.faceOffsetFt ?? 0)) return out
    const [dx, dy] = thunderwaveDirection(origin, aoeHover).split('_').map(Number)
    const norm = Math.hypot(dx, dy)
    out.center = `${originPos.x}_${originPos.y}`
    for (let y = originPos.y - 5; y <= originPos.y + 5; y++) {
      for (let x = originPos.x - 5; x <= originPos.x + 5; x++) {
        if (x < 0 || x >= 20 || y < 0 || y >= 12) continue
        const vx = x - originPos.x, vy = y - originPos.y
        const forward = (vx * dx + vy * dy) / norm
        const side = (vy * dx - vx * dy) / norm
        const member = vx === 0 && vy === 0 ? aoePreview.includeOrigin === true
          : forward >= -1e-9 && forward <= 3 + 1e-9 && Math.abs(side - (aoePreview.faceOffsetFt ?? 0) / 5) <= 1.5 + 1e-9
        if (member && !shatterBlockingTerrain(gridData?.[`${x}_${y}`])
          && !shatterPathBlocked(gridData, originPos, { x, y })) out.ring.add(`${x}_${y}`)
      }
    }
    return out
  }
  if (aoePreview.burningHands || aoePreview.colorSpray) {
    const direction = aoePreview.colorSpray ? thunderwaveDirection(origin, aoeHover) : burningHandsDirection(origin, aoeHover)
    if (!direction) return out
    const [dx, dy] = direction.split('_').map(Number)
    const cone = { origin, dx, dy, includeOrigin: aoePreview.includeOrigin === true }
    if (aoePreview.colorSpray) out.colorSprayCone = cone
    out.center = `${originPos.x}_${originPos.y}`
    for (let y = originPos.y - 3; y <= originPos.y + 3; y++) {
      for (let x = originPos.x - 3; x <= originPos.x + 3; x++) {
        if (x < 0 || x >= 20 || y < 0 || y >= 12) continue
        const point = { x, y, z: origin.z ?? 0 }
        if (inColorSprayCone(point, cone) && !shatterBlockingTerrain(gridData?.[`${x}_${y}`])
          && !shatterPathBlocked(gridData, originPos, point)) out.ring.add(`${x}_${y}`)
      }
    }
    return out
  }
  if (sphereCenter) out.spellSphere = { point: sphereCenter, radiusFt: radius * 5 }
  if (aoePreview.shatter || aoePreview.sphere) {
    if (!Number.isInteger(cx) || !Number.isInteger(cy) || cx < 0 || cx >= 20 || cy < 0 || cy >= 12
      || shatterBlockingTerrain(gridData?.[out.center])) return out
    // Sample cell centers at the sphere's elevation; occupants are checked in three dimensions.
    for (let dy = -radius; dy <= radius; dy++) {
      for (let dx = -radius; dx <= radius; dx++) {
        const x = cx + dx, y = cy + dy
        if (dx * dx + dy * dy > radius * radius || x < 0 || x >= 20 || y < 0 || y >= 12) continue
        if (!shatterPathBlocked(gridData, center, { x, y })) out.ring.add(`${x}_${y}`)
      }
    }
    return out
  }
  if (template === 'cube') {
    const half = Math.max(0, Math.floor(((aoePreview.size || radius || 1) - 1) / 2))
    for (let dy = -half; dy <= half; dy++) {
      for (let dx = -half; dx <= half; dx++) out.ring.add(`${cx + dx}_${cy + dy}`)
    }
    return out
  }

  if ((template === 'cone' || template === 'line') && originPos) {
    const dir = normalizeTemplateDirection({ from: originPos, to: { x: hx, y: hy } })
    if (!dir) return out
    for (let y = originPos.y - radius; y <= originPos.y + radius; y++) {
      for (let x = originPos.x - radius; x <= originPos.x + radius; x++) {
        if (x === originPos.x && y === originPos.y) continue
        if (template === 'line' && isPointOnLineTemplate({ x, y, origin: originPos, dir, length: radius })) {
          out.ring.add(`${x}_${y}`)
        }
        if (template === 'cone' && isPointInConeTemplate({ x, y, origin: originPos, dir, length: radius })) {
          out.ring.add(`${x}_${y}`)
        }
      }
    }
    return out
  }

  for (let dy = -radius; dy <= radius; dy++) {
    for (let dx = -radius; dx <= radius; dx++) {
      const d = Math.sqrt(dx * dx + dy * dy)
      if (d <= radius + 0.5) out.ring.add(`${cx + dx}_${cy + dy}`)
    }
  }
  return out
}

function shatterBlockingTerrain(value) {
  return ['wall', 'blocking', 'blocker', 'opaque', 'total_cover'].includes(getGridTerrainKind(value))
}

function fireballStepBlocked(gridData, from, to) {
  if (shatterBlockingTerrain(gridData?.[`${to.x}_${to.y}`])) return true
  return from.x !== to.x && from.y !== to.y
    && shatterBlockingTerrain(gridData?.[`${to.x}_${from.y}`])
    && shatterBlockingTerrain(gridData?.[`${from.x}_${to.y}`])
}

function fireballPreviewCells({ origin, point, gridData, rule }) {
  const out = { center: null, ring: new Set(), template: 'sphere' }
  const planar = p => Number.isInteger(p?.x) && Number.isInteger(p?.y)
    && p.x >= 0 && p.x < 20 && p.y >= 0 && p.y < 12 && (p.z === undefined || p.z === 0)
  if (!planar(origin) || !planar(point)) return out
  const dx = point.x - origin.x, dy = point.y - origin.y
  const steps = Math.max(Math.abs(dx), Math.abs(dy))
  if (steps > 30) return out
  let center = { x: origin.x, y: origin.y }
  // Match the saved server flight path: JS rounding, stop on the near side.
  for (let index = 1; index <= steps; index++) {
    const next = { x: origin.x + Math.round(dx * index / steps), y: origin.y + Math.round(dy * index / steps) }
    if (fireballStepBlocked(gridData, center, next)) break
    center = next
  }
  out.center = `${center.x}_${center.y}`
  const queue = [{ ...center, distance: 0 }]
  const visited = new Set([out.center])
  for (let index = 0; index < queue.length; index++) {
    const current = queue[index]
    if (rule === 'radius_only' || current.distance <= 4) out.ring.add(`${current.x}_${current.y}`)
    for (let x = Math.max(0, current.x - 1); x < Math.min(20, current.x + 2); x++) {
      for (let y = Math.max(0, current.y - 1); y < Math.min(12, current.y + 2); y++) {
        const key = `${x}_${y}`
        if (visited.has(key) || (x - center.x) ** 2 + (y - center.y) ** 2 > 16
          || fireballStepBlocked(gridData, current, { x, y })) continue
        visited.add(key)
        queue.push({ x, y, distance: current.distance + 1 })
      }
    }
  }
  return out
}

export function confusionPoint(centerKey) {
  if (typeof centerKey !== 'string' || !/^\d+_\d+(?:_\d+)?$/.test(centerKey)) return null
  const [x, y, z = 0] = centerKey.split('_').map(Number)
  return x < 20 && y < 12 && z <= 10000 ? { x, y, z } : null
}

export function sphereAim(point, height) {
  if (!point || !/^\d+$/.test(height)) return null
  const planar = point.split('_').slice(0, 2).join('_')
  const aim = Number(height) ? planar + '_' + Number(height) : planar
  return confusionPoint(aim) ? aim : null
}

export function spellSphereCenter(origin, centerKey, gridData, range = 90) {
  const center = confusionPoint(centerKey)
  if (!center || !origin || !confusionPoint(`${origin.x}_${origin.y}`)) return null
  const elevation = origin.z ?? 0
  if (!Number.isFinite(elevation) || elevation < 0 || elevation > 10000) return null
  const distance = Math.max(5 * Math.abs(center.x - origin.x), 5 * Math.abs(center.y - origin.y),
    Math.abs(center.z - elevation))
  if (distance > range || shatterBlockingTerrain(gridData?.[`${origin.x}_${origin.y}`])) return null
  let lastClear = { x: origin.x, y: origin.y, z: center.z }
  for (const { x, y } of buildMovementPathCells(origin, center)) {
    if (shatterBlockingTerrain(gridData?.[`${x}_${y}`])) break
    lastClear = { x, y, z: center.z }
  }
  return lastClear
}

export const slowCubeFaces = Object.freeze({
  bottom: { direction: [0, 0, 1], label: '底面（向上）' },
  top: { direction: [0, 0, -1], label: '顶面（向下）' },
  west: { direction: [1, 0, 0], label: '西面（向东）' },
  east: { direction: [-1, 0, 0], label: '东面（向西）' },
  north: { direction: [0, 1, 0], label: '北面（向南）' },
  south: { direction: [0, -1, 0], label: '南面（向北）' },
})

export function slowCubeAim(point, { height, face }) {
  if (!point || !/^\d+$/.test(height) || Number(height) > 10000) return null
  const cell = point.split('_').slice(0, 2).join('_').split(':')[0]
  return `${cell}_${Number(height)}:${face}`
}

function slowCube(origin, placement, grid) {
  const [key, face = 'bottom', extra] = String(placement || '').split(':')
  if (extra !== undefined || !Object.hasOwn(slowCubeFaces, face)) return null
  const point = spellSphereCenter(origin, key, grid, 120)
  return point ? { point, direction: slowCubeFaces[face].direction } : null
}

function slowCubeContains(position, { point, direction }, includeOrigin) {
  const offsets = [5 * (position.x - point.x), 5 * (position.y - point.y), (position.z ?? 0) - point.z]
  return (includeOrigin || offsets.some(offset => offset !== 0))
    && offsets.every((offset, axis) => direction[axis]
      ? offset * direction[axis] >= 0 && offset * direction[axis] <= 40
      : Math.abs(offset) <= 20)
}

export function slowTargetError({ spell, ids, playerId, combat, aoeHover }) {
  if (!aoeHover) return '请先选择缓慢术立方原点'
  if (!Array.isArray(ids) || ids.length < 1 || ids.length > 6 || ids.length !== new Set(ids).size) {
    return '请选择 1–6 个不同的生物'
  }
  const eligible = new Set(collectSpellCastTargetIds({ spell, playerId, combat, aoeHover, ignoreTargetCap: true }))
  return ids.every(id => eligible.has(id)) ? '' : '所选生物须在缓慢术立方范围内，且未被完全掩护阻断'
}

export function sphereContains(position, sphere) {
  const { point, radiusFt } = sphere
  return (5 * (position.x - point.x)) ** 2 + (5 * (position.y - point.y)) ** 2
    + ((position.z ?? 0) - point.z) ** 2 <= radiusFt ** 2
}

function shatterCenterIssue(combat, playerId, centerKey) {
  const parts = typeof centerKey === 'string' && /^\d+_\d+$/.test(centerKey) ? centerKey.split('_').map(Number) : []
  const [x, y] = parts
  if (!Number.isInteger(x) || !Number.isInteger(y) || x < 0 || x >= 20 || y < 0 || y >= 12) return '请选择战场内有效的碎裂术中心'
  const origin = combat.entity_positions?.[playerId]
  if (!Number.isInteger(origin?.x) || !Number.isInteger(origin?.y) || (origin.z !== undefined && origin.z !== 0)) {
    return '缺少可用的二维战场位置，请刷新战场'
  }
  if (Math.max(Math.abs(x - origin.x), Math.abs(y - origin.y)) > 12) return '碎裂术中心必须位于 60 尺内'
  if (shatterBlockingTerrain(combat.grid_data?.[centerKey]) || shatterPathBlocked(combat.grid_data, origin, { x, y })) {
    return '碎裂术中心被墙体阻断，请重新选择'
  }
  return ''
}

function shatterPathBlocked(gridData, origin, point) {
  const dx = point.x - origin.x, dy = point.y - origin.y
  const steps = Math.max(Math.abs(dx), Math.abs(dy))
  // Match the server path: exclude origin, include endpoint, JS rounding.
  for (let index = 1; index <= steps; index++) {
    const key = `${origin.x + Math.round(dx * index / steps)}_${origin.y + Math.round(dy * index / steps)}`
    if (shatterBlockingTerrain(gridData?.[key])) return true
  }
  return false
}

function lightningBoltPathBlocked(gridData, origin, point) {
  const dx = point.x - origin.x, dy = point.y - origin.y
  const steps = Math.max(Math.abs(dx), Math.abs(dy))
  const solid = (x, y) => shatterBlockingTerrain(gridData?.[`${x}_${y}`])
  let previous = origin
  for (let index = 1; index <= steps; index++) {
    const x = origin.x + Math.round(dx * index / steps), y = origin.y + Math.round(dy * index / steps)
    if (solid(x, y) || (x !== previous.x && y !== previous.y && solid(x, previous.y) && solid(previous.x, y))) return true
    previous = { x, y }
  }
  return false
}

function normalizeTemplateDirection({ from, to }) {
  const dx = Math.sign((to?.x ?? from.x) - from.x)
  const dy = Math.sign((to?.y ?? from.y) - from.y)
  if (dx === 0 && dy === 0) return null
  return { x: dx, y: dy }
}

export function thunderwaveAimIssue(origin, pointKey, faceOffsetFt = 0) {
  if (typeof faceOffsetFt !== 'number' || !Number.isFinite(faceOffsetFt) || Math.abs(faceOffsetFt) > 7.5) {
    return '范围侧向偏移必须是 -7.5 至 7.5 尺之间的数值'
  }
  return thunderwaveDirection(origin, pointKey) ? '' : '请选择不同于施法者所在格的有效方向点'
}

export function inColorSprayCone(point, cone) {
  const { origin, dx, dy, includeOrigin } = cone
  const vx = point.x - origin.x, vy = point.y - origin.y
  const vertical = ((point.z ?? 0) - (origin.z ?? 0)) / 5
  if (vx === 0 && vy === 0) return includeOrigin && vertical === 0
  const magnitude = Math.hypot(dx, dy)
  const forward = (vx * dx + vy * dy) / magnitude
  const lateral = Math.abs(vx * dy - vy * dx) / magnitude
  return forward > 0 && forward <= 3 + 1e-9 && Math.hypot(lateral, vertical) <= forward / 2 + 1e-9
}

export function thunderwaveDirection(origin, pointKey) {
  if (!origin || (origin.z !== undefined && !Number.isFinite(origin.z))) return null
  return planarDirection(origin, pointKey)
}

export function burningHandsDirection(origin, pointKey) {
  if (!origin || (origin.z !== undefined && origin.z !== 0)) return null
  return planarDirection(origin, pointKey)
}

function planarDirection(origin, pointKey) {
  if (!Number.isInteger(origin.x) || !Number.isInteger(origin.y)
    || typeof pointKey !== 'string'
    || !/^\d+_\d+$/.test(pointKey)) return null
  const [x, y] = pointKey.split('_').map(Number)
  if (x < 0 || x >= 20 || y < 0 || y >= 12 || origin.x < 0 || origin.x >= 20 || origin.y < 0 || origin.y >= 12) return null
  const dir = normalizeTemplateDirection({ from: origin, to: { x, y } })
  return dir ? `${dir.x}_${dir.y}` : null
}

function templateProjection({ x, y, origin, dir }) {
  const dx = x - origin.x
  const dy = y - origin.y
  const dirLength = Math.sqrt(dir.x * dir.x + dir.y * dir.y)
  const distance = Math.sqrt(dx * dx + dy * dy)
  const forward = (dx * dir.x + dy * dir.y) / dirLength
  const alignment = distance ? forward / distance : 0
  const lateral = Math.sqrt(Math.max(0, distance * distance - forward * forward))
  return { distance, forward, alignment, lateral }
}

function isPointOnLineTemplate({ x, y, origin, dir, length }) {
  const { forward, lateral } = templateProjection({ x, y, origin, dir })
  return forward > 0 && forward <= length + 0.5 && lateral <= 0.55
}

function isPointInConeTemplate({ x, y, origin, dir, length }) {
  const { distance, forward, alignment } = templateProjection({ x, y, origin, dir })
  return forward > 0 && distance <= length + 0.5 && alignment >= 0.55
}

/**
 * 构建固定尺寸战斗格子矩阵，并把实体挂到对应格上。
 *
 * @param {{ rows:number, cols:number, entityPositions:object, entities:object }} args
 * @returns {Array<Array<{x:number, y:number, entityId:string|null, entity:object|null}>>}
 */
export function buildCombatGrid({ rows, cols, entityPositions = {}, entities = {} }) {
  return Array.from({ length: rows }, (_, row) =>
    Array.from({ length: cols }, (_, col) => {
      const entry = Object.entries(entityPositions).find(([, p]) => p.x === col && p.y === row)
      return { x: col, y: row, entityId: entry?.[0] || null, entity: entry ? entities[entry[0]] : null }
    })
  )
}

/**
 * 计算 iso 相机窗口左上角，保证窗口不越界。
 */
export function getCameraWindow({
  playerPos,
  totalWidth,
  totalHeight,
  viewWidth,
  viewHeight,
  fallbackX = 10,
  fallbackY = 6,
}) {
  const cx = Math.max(0, Math.min(totalWidth - viewWidth, (playerPos?.x ?? fallbackX) - viewWidth / 2))
  const cy = Math.max(0, Math.min(totalHeight - viewHeight, (playerPos?.y ?? fallbackY) - viewHeight / 2))
  return { x0: Math.floor(cx), y0: Math.floor(cy) }
}

/**
 * 从 grid_data 中拆出墙体和危险/困难地形集合。
 */
export function buildGridTerrainSets(gridData = {}) {
  const walls = new Set()
  const hazards = new Set()
  const objectives = new Set()
  const terrainDetails = {}
  for (const [key, value] of Object.entries(gridData)) {
    const terrain = getGridTerrainKind(value)
    if (['wall', 'cover', 'half_cover', 'three_quarters_cover', 'total_cover', 'blocking', 'blocker', 'opaque'].includes(terrain)) {
      walls.add(key)
    } else if (['drop', 'hazard', 'difficult', 'difficult_terrain'].includes(terrain)) {
      hazards.add(key)
    } else if (terrain === 'objective') {
      objectives.add(key)
    }
    if (value?.prop_fire && terrain !== 'hazard') hazards.add(key)
    if (terrain || (/^\d+_\d+$/.test(key) && GRID_HEIGHT_FIELDS.some(field => value?.[field] != null))) {
      terrainDetails[key] = buildGridTerrainDetail(key, value, terrain)
    }
  }
  for (const [key, layers] of Object.entries(getTerrainOverlayDetails(gridData))) {
    const base = terrainDetails[key]
    terrainDetails[key] = { ...(base || { key, terrain: 'difficult', label: '冰雹', overlayOnly: true }),
      difficultOverlays: layers }
    if (!walls.has(key)) hazards.add(key)
  }
  return { walls, hazards, objectives, terrainDetails }
}

const GRID_HEIGHT_FIELDS = ['z', 'z_ft', 'elevation_ft', 'height_ft', 'fall_from_z_ft', 'landing_z_ft']

export function buildGridTerrainDetail(key, value, terrain = getGridTerrainKind(value)) {
  const data = value && typeof value === 'object' ? value : {}
  const label = data.name || data.label || data.title || terrainLabel(terrain)
  return {
    key,
    terrain,
    label,
    damageDice: data.damage_dice || data.damage || '',
    saveDc: data.save_dc || data.dc || '',
    saveAbility: data.save_ability || data.ability || '',
    coverLevel: data.cover_level || data.cover || '',
    ...Object.fromEntries(GRID_HEIGHT_FIELDS.filter(field => data[field] != null).map(field => [field, data[field]])),
  }
}

export function getGridTerrainKind(value) {
  if (typeof value === 'string') return normalizeGridTerrainKind(value)
  if (!value || typeof value !== 'object') return ''
  if (value.hazard === true) return 'hazard'
  if (value.objective === true) return 'objective'
  const raw = value.terrain || value.type || value.kind || value.category || ''
  if (raw) return normalizeGridTerrainKind(raw)
  if (value.cover || value.cover_bonus || value.cover_level) return 'cover'
  return ''
}

function normalizeGridTerrainKind(value) {
  return String(value || '').trim().toLowerCase().replace(/[-\s]+/g, '_')
}

function terrainLabel(terrain) {
  if (terrain === 'total_cover') return '全掩护'
  if (['wall', 'blocking', 'blocker', 'opaque'].includes(terrain)) return '阻挡'
  if (['cover', 'half_cover', 'three_quarters_cover'].includes(terrain)) return '掩护'
  if (['difficult', 'difficult_terrain'].includes(terrain)) return '困难地形'
  if (terrain === 'hazard') return '危险'
  if (terrain === 'drop') return '落差'
  if (terrain === 'objective') return '目标点'
  return terrain || '地形'
}

/**
 * 战斗实体到 sprite key 的兜底映射。
 */
export function getSpriteKind(ent) {
  if (!ent) return 'paladin'
  if (ent.sprite) return ent.sprite
  if (ent.is_enemy) return 'cultist'
  return (ent.char_class || 'fighter').toLowerCase()
}

/**
 * 先攻条展示数据派生：把 turn_order 与实体 HP 合并成 UI chip。
 */
export function buildInitiativeChips({ turnOrder = [], currentTurnIndex = 0, entities = {} }) {
  return (turnOrder || []).map((t, i) => {
    const ent = entities[t.character_id]
    const hp = ent?.hp_current ?? 0
    const hpMax = ent?.hp_max ?? 1
    const pct = Math.max(0, Math.min(100, (hp / hpMax) * 100))
    const isCur = i === (currentTurnIndex ?? 0)
    const lifeState = getCombatLifeState(ent)
    const dead = lifeState === 'dead'
    return { ent, t, i, pct, isCur, dead, lifeState, low: pct < 34 }
  })
}

/**
 * 当前回合是否为玩家回合。
 */
export function isPlayerCombatTurn(combat) {
  if (!combat) return false
  return combat.turn_order?.[combat.current_turn_index]?.is_player === true
}

/**
 * 从 combat.turn_states 中取指定玩家的回合状态。
 */
export function getPlayerTurnState(combat, playerId) {
  if (!combat || !playerId) return null
  return combat.turn_states?.[playerId] || null
}

/**
 * 多人战斗中判断当前回合是否归当前用户控制的角色。
 */
export function isMyCombatTurn({ room, combat, myCharacterId, controlledCharacterIds }) {
  if (Array.isArray(controlledCharacterIds)) {
    const current = combat?.turn_order?.[combat.current_turn_index ?? 0]
    return current?.is_player === true && controlledCharacterIds.includes(current.character_id)
  }
  if (!room) return true
  if (!combat?.turn_order?.length) return false
  const cur = combat.turn_order[combat.current_turn_index || 0]
  return cur?.character_id === myCharacterId
}

/**
 * 当前登录用户是否能主动操作本回合。
 */
export function canActInCombatTurn({ room, combat, myCharacterId, controlledCharacterIds, actorId }) {
  if (combat?.reaction_pending) return false
  if (Array.isArray(controlledCharacterIds)) {
    const current = combat?.turn_order?.[combat.current_turn_index ?? 0]
    return isMyCombatTurn({ combat, controlledCharacterIds }) && current.character_id === actorId
  }
  if (!room) return isPlayerCombatTurn(combat)
  return isMyCombatTurn({ room, combat, myCharacterId })
}

export function getAiCombatTurnDriverUserId(room) {
  if (!room) return null
  if (Object.hasOwn(room, 'ai_driver_user_id')) return room.ai_driver_user_id
  const members = Array.isArray(room.members)
    ? room.members.filter(member => member?.user_id)
    : []
  const onlineMembers = members.filter(member => member.is_online !== false)
  const candidates = onlineMembers.length ? onlineMembers : members
  const host = candidates.find(member => member.user_id === room.host_user_id)
  return host?.user_id || candidates[0]?.user_id || room.host_user_id || null
}

export function canDriveAiCombatTurns({ room, myUserId }) {
  if (!room) return true
  if (!myUserId) return false
  return getAiCombatTurnDriverUserId(room) === myUserId
}

export function getCombatTurnToken(combat) {
  if (!combat?.turn_order?.length) return null
  const turnIndex = combat.current_turn_index ?? 0
  const current = combat.turn_order[turnIndex]
  const actorId = current?.character_id || current?.id
  if (!actorId) return null
  return `${combat.round_number || 1}:${turnIndex}:${actorId}`
}

/**
 * 多人战斗顶部当前回合标签。
 */
export function getCurrentTurnLabel({ room, combat }) {
  if (!room || !combat?.turn_order?.length) return ''
  const cur = combat.turn_order[combat.current_turn_index || 0]
  if (!cur) return ''
  const controller = combat.entities?.[cur.character_id]?.controller
  if (controller?.kind === 'ai') return `当前回合：${cur.name}（AI 托管）`
  const member = (room.members || []).find(mb => controller?.user_id
    ? mb.user_id === controller.user_id : mb.character_id === cur.character_id)
  if (member) return `当前回合：${member.display_name}（${cur.name}）`
  return `当前回合：${cur.name}（AI 托管）`
}

/**
 * 用玩家职业推导 /predict 的 action_key。
 */
export function getCombatPredictionActionKey(playerClass = '') {
  if (playerClass?.includes('Paladin') || playerClass?.includes('圣武')) return 'smite'
  if (playerClass?.includes('Rogue') || playerClass?.includes('游荡')) return 'sneak'
  if (playerClass?.includes('Wizard') || playerClass?.includes('法师')) return 'firebolt'
  if (playerClass?.includes('Cleric') || playerClass?.includes('牧师')) return 'sacred_flame'
  return 'atk'
}

const CLASS_SPELL_MAP = {
  Fighter: 'Fighter',
  战士: 'Fighter',
  Wizard: 'Wizard',
  法师: 'Wizard',
  Sorcerer: 'Sorcerer',
  术士: 'Sorcerer',
  Cleric: 'Cleric',
  牧师: 'Cleric',
  Bard: 'Bard',
  吟游诗人: 'Bard',
  Druid: 'Druid',
  德鲁伊: 'Druid',
  Warlock: 'Warlock',
  邪术师: 'Warlock',
  Paladin: 'Paladin',
  圣武士: 'Paladin',
  Ranger: 'Ranger',
  游侠: 'Ranger',
}

/**
 * 玩家实际可用法术：优先使用角色已知法术/戏法；没有列表时按职业过滤。
 */
export function getPlayerAvailableSpells({
  spells = [],
  knownSpells = [],
  cantrips = [],
  playerClass = '',
  feats = [],
  identityRecord = null,
  racialCantrip = null,
  cantripCasting = {},
  tome = null,
  maskOfManyFaces = false,
}) {
  const references = createSpellReferences({ spells, record: identityRecord })
  if (references.error) return []
  const magicInitiateNames = getMagicInitiateSpellNames(feats)
  const [initiateCantrip, initiateSpell] = artificerInitiateSpellNames(feats)
  const initiateNames = [initiateCantrip].filter(Boolean)
  if (initiateSpell && ['Disguise Self', 'Cure Wounds'].some(name => references.canonical(initiateSpell) === references.canonical(name))) {
    initiateNames.push(initiateSpell)
  }
  const known = new Set([
    ...(knownSpells || []),
    ...(cantrips || []),
    ...magicInitiateNames,
    ...initiateNames,
    ...(maskOfManyFaces ? ['Disguise Self'] : []),
    ...(tome?.selected || []),
    ...(racialCantrip?.version === 1 && racialCantrip?.origin === 'high_elf' ? [racialCantrip.spell_id] : []),
  ].map(references.canonical).map(normalizeSpellKey))
  if (known.size > 0) {
    return spells.filter(s => known.has(normalizeSpellKey(s.name)) || known.has(normalizeSpellKey(s.name_en)))
      .map(spell => {
        const preview = spell.level === 0 && cantripCasting?.[references.canonical(spell.name)]
        const isTome = (tome?.selected || []).some(name => references.canonical(name) === references.canonical(spell.name))
        if (isTome && !tome.book_present && !preview) return { ...spell, learning_error: '影之书不在身边，书契戏法暂不可用' }
        return preview ? { ...spell, ...preview, save_dc: preview.spell_save_dc } : spell
      })
  }
  if (playerClass) {
    const mappedClass = CLASS_SPELL_MAP[playerClass] || playerClass.replace(/[\u4e00-\u9fff]/g, '') || playerClass
    return spells.filter(s => s.classes?.includes(mappedClass))
  }
  return spells
}

export function normalizeSpellKey(value) {
  return String(value || '')
    .trim()
    .toLowerCase()
    .replace(/[\s_-]+/g, '')
}

export function spellNameMatches(spell, targetName, identityRecord = null) {
  const references = createSpellReferences({ spells: spell ? [spell] : [], record: identityRecord })
  if (references.error) return false
  const target = normalizeSpellKey(references.canonical(targetName))
  return !!target && [spell?.name, spell?.name_en].some(name => normalizeSpellKey(name) === target)
}

export function getPlayerSpellIssues({ spells = [], knownSpells = [], cantrips = [], feats = [], identityRecord = null }) {
  const references = createSpellReferences({ spells, record: identityRecord })
  // Known and prepared lists deliberately overlap; only report unresolved
  // identities here. Learning handles duplicate entries within its own lists.
  const names = [...(knownSpells || []), ...(cantrips || []), ...getMagicInitiateSpellNames(feats), ...artificerInitiateSpellNames(feats)]
  return references.issues([...new Map(names.map(name => [references.canonical(name), name])).values()])
}

export const MAGIC_INITIATE_RESOURCE_KEY = 'magic_initiate_spell_uses_remaining'

export function getMagicInitiateSpellNames(feats = []) {
  const names = []
  for (const feat of feats || []) {
    if (!isMagicInitiateFeat(feat)) continue
    const cantrips = Array.isArray(feat?.cantrips)
      ? feat.cantrips
      : Array.isArray(feat?.learned_cantrips)
        ? feat.learned_cantrips
        : []
    names.push(...cantrips)
    const spell = feat?.spell
      || feat?.first_level_spell
      || feat?.known_spell
      || feat?.learned_spell
      || feat?.magic_initiate_spell
      || ''
    if (spell) names.push(spell)
  }
  return names.filter(Boolean)
}

export function getMagicInitiateSpellCastInfo({
  spell,
  character = null,
  feats = null,
  classResources = null,
  castLevel = spell?.level ?? 0,
} = {}) {
  const effectiveFeats = feats || character?.feats || []
  const resources = classResources || character?.class_resources || {}
  const matches = isMagicInitiateLeveledSpell(spell, effectiveFeats, castLevel, resources.spell_identity_record)
  const rawRemaining = Number(resources?.[MAGIC_INITIATE_RESOURCE_KEY] || 0)
  const remaining = Number.isFinite(rawRemaining) ? Math.max(0, rawRemaining) : 0
  return {
    matches,
    remaining,
    canUse: matches && remaining > 0,
  }
}

export function isMagicInitiateLeveledSpell(spell, feats = [], castLevel = spell?.level ?? 0, identityRecord = null) {
  if (!spell || Number(spell.level || 0) !== 1 || Number(castLevel || 0) !== 1) return false
  return (feats || []).some(feat => {
    if (!isMagicInitiateFeat(feat)) return false
    const chosenSpell = feat?.spell
      || feat?.first_level_spell
      || feat?.known_spell
      || feat?.learned_spell
      || feat?.magic_initiate_spell
      || ''
    return spellNameMatches(spell, chosenSpell, identityRecord)
  })
}

function isMagicInitiateFeat(feat) {
  const name = typeof feat === 'string' ? feat : feat?.name
  const key = String(name || '').trim().toLowerCase()
  return key === 'magic initiate' || key === '魔法学徒'
}

const AUTO_HIT_DAMAGE_SPELL_KEYS = new Set([
  normalizeSpellKey('Magic Missile'),
  normalizeSpellKey('魔法飞弹'),
  normalizeSpellKey('榄旀硶椋炲脊'),
])

export function spellRequiresAttackRoll(spell = {}) {
  if (String(spell?.type || '').toLowerCase() !== 'damage') return false
  if (spell?.save) return false
  const keys = [spell?.name, spell?.name_en].map(normalizeSpellKey).filter(Boolean)
  return !keys.some(key => AUTO_HIT_DAMAGE_SPELL_KEYS.has(key))
}

/**
 * 后端技能栏为空时使用本地兜底。
 */
export function getCombatSkillBar(skillBar) {
  return skillBar && skillBar.length ? skillBar : DEFAULT_SKILL_BAR
}

const TARGET_REQUIRED_SKILL_KEYS = new Set(['atk', 'sneak', 'shove', 'grapple', 'off_attack', 'firebolt', 'sacred_flame'])
const TARGET_REQUIRED_TYPES = new Set(['ally', 'enemy', 'creature', 'character', 'object', 'entity', 'token', 'target'])
const TARGET_NOT_REQUIRED_TYPES = new Set(['self', 'self_only', 'self-target', 'self_target', 'selftarget', 'aura', 'none'])

function normalizeTargetHint(value) {
  return String(value || '')
    .trim()
    .toLowerCase()
    .replace(/[\s-]+/g, '_')
}

function parseBooleanishTargetRequirement(value) {
  if (value === undefined || value === null || value === '') return null
  if (typeof value === 'boolean') return value
  if (typeof value === 'number') return value !== 0

  const normalized = normalizeTargetHint(value)
  if ([
    'true',
    'yes',
    'required',
    'require',
    'needs_target',
    'need_target',
    'target_required',
    'target_needed',
    'target_selection_required',
  ].includes(normalized)) return true
  if ([
    'false',
    'no',
    'optional',
    'self',
    'self_only',
    'self_target',
    'selftarget',
    'aura',
    'none',
  ].includes(normalized)) return false
  return null
}

export function skillRequiresTarget(skill = {}) {
  if (isArmorOfAgathys(skill)) return false
  const targeting = skill.targeting && typeof skill.targeting === 'object' ? skill.targeting : {}
  const explicit = parseBooleanishTargetRequirement(
    skill.requires_target
    ?? skill.requiresTarget
    ?? skill.target_required
    ?? skill.targetRequired
    ?? skill.needs_target
    ?? skill.needsTarget
    ?? targeting.requires_target
    ?? targeting.requiresTarget
    ?? targeting.target_required
    ?? targeting.targetRequired
    ?? targeting.needs_target
    ?? targeting.needsTarget,
  )
  if (explicit !== null) return explicit

  const targetType = normalizeTargetHint(
    skill.target_type
    ?? skill.targetType
    ?? skill.target
    ?? targeting.target_type
    ?? targeting.targetType
    ?? targeting.type,
  )
  if (TARGET_NOT_REQUIRED_TYPES.has(targetType)) return false
  if (TARGET_REQUIRED_TYPES.has(targetType)) return true
  return TARGET_REQUIRED_SKILL_KEYS.has(skill.k)
}

export function getSkillUnavailableReason({
  skill,
  turnState,
  actor,
  isPlayerTurn = true,
  syncBlocked = false,
  isProcessing = false,
  selectedTarget = null,
} = {}) {
  if (!skill) return ''
  if (syncBlocked) return '等待战斗同步恢复'
  if (!isPlayerTurn) return '等待你的回合'
  if (isProcessing) return '正在结算上一项动作'
  if (skill.available === false) return skill.reason || '当前不可用'

  const key = skill.k
  const kind = skill.kind
  if (key === 'war_magic' && !turnState?.war_magic_ready) return '先用动作施放戏法；18级后动作法术也可触发'
  if (key === 'arcane_charge') {
    if (!turnState?.action_surge_used_this_turn) return '先在本回合使用动作如潮'
    if (turnState?.arcane_charge_used) return '本次动作如潮的瞬移已使用'
    if (!turnState?.additional_actions_remaining && turnState?.actions_completed && turnState?.attacks_made && !turnState?.action_used) return '先完成额外攻击动作，再进行瞬移'
  }

  const bonus = kind === 'bonus' || key === 'off_attack'
  const consumesAction = key !== 'spell' && (['attack', 'spell', 'action', 'item'].includes(kind) || ['dash', 'disg', 'dodge', 'help'].includes(key))
  const attack = kind === 'attack' || ['off_attack', 'war_magic', 'grapple', 'shove', 'firebolt'].includes(key)
  if (bonus || consumesAction) {
    const slowed = slowTurnError(actor, turnState, bonus ? 'bonus' : 'action', attack)
    if (slowed) return slowed
  }
  if (bonus) {
    if (actor?.conditions?.includes('slowed') && ['commanders_strike', 'ki_flurry'].includes(key)) {
      return '迟缓限制：这项能力需要同回合使用动作和附赠动作。'
    }
    if (turnState?.bonus_action_used) return '本回合附赠动作已使用'
    if (key === 'off_attack' && Number(turnState?.attacks_made ?? 0) + Number(turnState?.attacks_previous_actions ?? 0) <= 0) return '需要先完成主手攻击'
  }

  if (key === 'action_surge' && turnState?.action_surge_used_this_turn) return '每回合只能使用一次动作如潮'
  if (consumesAction && turnState?.action_used) return '本回合动作已使用'
  if (kind === 'move' && key !== 'dash' && (turnState?.movement_max ?? 0) - (turnState?.movement_used ?? 0) <= 0) {
    return '本回合移动力已用尽'
  }
  if (kind === 'reaction' && turnState?.reaction_used) return '本回合反应已使用'

  const needsTarget = skillRequiresTarget(skill)
  if (needsTarget && !selectedTarget) return '需要先选择目标'
  return ''
}

/**
 * 解析 "NdM" / "dM" 掷骰表达式。
 */
export function parseDiceNotation(
  diceText,
  { defaultCount = 1, defaultFaces = 8 } = {},
) {
  const diceMatch = String(diceText || '').match(/(\d*)d(\d+)/)
  return {
    count: diceMatch ? parseInt(diceMatch[1] || '1') : defaultCount,
    faces: diceMatch ? parseInt(diceMatch[2]) : defaultFaces,
  }
}

export function getAoePreviewCenterKey({
  selectedTarget,
  entityPositions = {},
  playerPos,
}) {
  if (selectedTarget && entityPositions[selectedTarget]) {
    const pos = entityPositions[selectedTarget]
    return `${pos.x}_${pos.y}`
  }
  return playerPos ? `${playerPos.x}_${playerPos.y}` : null
}
