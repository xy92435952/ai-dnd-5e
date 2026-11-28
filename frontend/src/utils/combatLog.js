import { savedTollRoll } from './tollTheDead'
import { buildHazardDiceResult, localizedDamageType, localizedSaveAbility } from './combatHazards'
import { buildCombatRuleTags } from './combatRuleTags'
import { formatCounterspellCheckResult } from './combatReactionPrompt'
import { damageOriginWarnings } from './damageOrigin'
import { savedWildFireball, wildFireballApplied, wildFireballReadyAlias, wildFireballRolls, wildFireballTargetStates } from './wildMagicFireball'

export function appendEndSaveLogs(addLog, result) {
  if (!Array.isArray(result?.end_save_logs)) return false
  result.end_save_logs.forEach(log => addLog?.(log))
  return true
}

const ROLE_LABELS = {
  player: '玩家',
  enemy: '敌人',
  system: '系统',
}

const SLOT_LABELS = {
  '1st': '1环',
  '2nd': '2环',
  '3rd': '3环',
  '4th': '4环',
  '5th': '5环',
  '6th': '6环',
  '7th': '7环',
  '8th': '8环',
  '9th': '9环',
}

function isFiniteNumber(value) {
  return Number.isFinite(Number(value))
}

function asNumber(value) {
  return isFiniteNumber(value) ? Number(value) : null
}

function compact(items) {
  return items.filter(item => item !== null && item !== undefined && item !== '')
}

function formatSigned(value) {
  const number = asNumber(value)
  if (number === null) return ''
  return number >= 0 ? `+${number}` : `${number}`
}

function resolveRoleLabel(role = '') {
  if (role?.startsWith('companion_')) return '队友'
  return ROLE_LABELS[role] || '日志'
}

function formatAttackRule(attack = {}) {
  if (!attack || typeof attack !== 'object') return null
  const total = asNumber(attack.attack_total ?? attack.total)
  const targetAc = asNumber(attack.target_ac ?? attack.ac)
  const hasOutcome = attack.is_crit || attack.is_fumble || attack.hit === true || attack.hit === false
  if (!hasOutcome && total === null && targetAc === null) return null
  const outcome = attack.is_crit
    ? '暴击命中'
    : attack.is_fumble
      ? '大失手'
      : attack.hit === true
        ? '命中'
        : attack.hit === false
          ? '未命中'
          : null
  const compare = total !== null && targetAc !== null ? `${total} vs AC${targetAc}` : ''
  return compact([outcome, compare]).join(' · ')
}

function formatAttackModifierRules(attack = {}) {
  if (!attack || typeof attack !== 'object') return []
  const rollState = String(attack.roll_state || attack.rollState || '').trim().toLowerCase()
  const advantageSources = attack.advantage_sources ?? attack.advantageSources
  const disadvantageSources = attack.disadvantage_sources ?? attack.disadvantageSources
  const prediction = {
    advantage: Boolean(attack.advantage) || rollState === 'advantage',
    disadvantage: Boolean(attack.disadvantage) || rollState === 'disadvantage',
    advantage_sources: advantageSources,
    disadvantage_sources: disadvantageSources,
  }
  const hasModifier = (
    prediction.advantage
    || prediction.disadvantage
    || (Array.isArray(advantageSources) ? advantageSources.length > 0 : Boolean(advantageSources))
    || (Array.isArray(disadvantageSources) ? disadvantageSources.length > 0 : Boolean(disadvantageSources))
  )
  if (!hasModifier) return []

  const visibleRuleKeys = new Set([
    'flat-roll',
    'advantage',
    'disadvantage',
    'advantage-source',
    'disadvantage-source',
  ])
  return buildCombatRuleTags(prediction)
    .filter(tag => visibleRuleKeys.has(tag.key))
    .map(tag => tag.label)
}

function formatDefenderInterception(interception = null) {
  if (!interception || typeof interception !== 'object') return null
  const defenderName = interception.defender_name || interception.defender_id || '敌方护卫'
  const protectedName = interception.protected_target_name || interception.protected_target_id
  const targetText = protectedName ? `保护 ${protectedName}，` : ''
  return `${defenderName} 护卫干扰：${targetText}本次攻击劣势`
}

function formatCuttingWordsRule(source = null) {
  if (!source || typeof source !== 'object') return null
  const effect = source
  const cutting = effect.cutting_words || effect
  const hasCuttingWords = (
    cutting?.type === 'cutting_words'
    || cutting?.die !== undefined
    || cutting?.roll !== undefined
    || effect.attack_total_before !== undefined
    || effect.damage_roll_before !== undefined
    || effect.check_total_before !== undefined
  )
  if (!hasCuttingWords) return null

  const die = cutting?.die
  const roll = cutting?.roll
  const rollText = die && roll !== undefined
    ? `${die}=${roll}`
    : roll !== undefined
      ? `roll ${roll}`
      : 'applied'
  const prefix = `Cutting Words ${rollText}:`

  const attackBefore = asNumber(effect.attack_total_before)
  const attackAfter = asNumber(effect.attack_total_after)
  if (attackBefore !== null && attackAfter !== null) {
    const targetAc = asNumber(effect.target_ac)
    const blocked = effect.blocked_attack ? '; hit blocked' : effect.hit_after === false ? '; now misses' : ''
    return `${prefix} attack ${attackBefore} -> ${attackAfter}${targetAc !== null ? ` vs AC${targetAc}` : ''}${blocked}`
  }

  const damageBefore = asNumber(effect.damage_roll_before ?? effect.original_damage)
  const damageAfter = asNumber(effect.damage_roll_after ?? effect.reduced_damage)
  if (damageBefore !== null && damageAfter !== null) {
    const prevented = asNumber(effect.damage_prevented)
    return `${prefix} damage ${damageBefore} -> ${damageAfter}${prevented !== null ? `; prevented ${prevented}` : ''}`
  }

  const checkBefore = asNumber(effect.check_total_before)
  const checkAfter = asNumber(effect.check_total_after)
  if (checkBefore !== null && checkAfter !== null) {
    const prevented = asNumber(effect.check_prevented)
    return `${prefix} check ${checkBefore} -> ${checkAfter}${prevented !== null ? `; prevented ${prevented}` : ''}`
  }

  return null
}

function formatCounterspellRule(effect = null) {
  if (!effect || typeof effect !== 'object') return null
  if (['commanders_melee', 'commanders_ranged'].includes(effect.reaction_type)) {
    if (effect.awaiting_damage) return '指挥官突击命中，等待目标完成防御裁定'
    return effect.attack?.hit ? `指挥官突击：${effect.damage}点${localizedDamageType(effect.damage_type) || ''}伤害` : '指挥官突击未命中，已消耗反应'
  }
  const reactionType = String(effect.reaction_type || '').toLowerCase()
  const hasCounterspell = (
    reactionType === 'counterspell'
    || effect.spell_cancelled !== undefined
    || effect.countered_spell !== undefined
    || effect.countered_spell_level !== undefined
  )
  if (!hasCounterspell) return null

  const spell = effect.countered_spell || 'spell'
  const cancelled = effect.spell_cancelled === true
    ? 'cancelled'
    : effect.spell_cancelled === false
      ? 'not cancelled'
      : 'resolved'
  const slot = effect.slot_used || effect.slot
  const counteredLevel = asNumber(effect.countered_spell_level ?? effect.spell_level)
  const slotLevel = asNumber(effect.slot_level ?? effect.counterspell_slot_level)
  const check = effect.check && typeof effect.check === 'object' ? effect.check : null
  const checkTotal = asNumber(check?.total)
  const checkDc = asNumber(check?.dc)
  const checkText = check?.automatic
    ? 'automatic'
    : checkTotal !== null && checkDc !== null
      ? `check ${checkTotal} vs DC${checkDc}${check?.success === true ? ' success' : check?.success === false ? ' failed' : ''}`
      : null

  return compact([
    `Counterspell: ${spell} ${cancelled}`,
    counteredLevel !== null ? `spell Lv${counteredLevel}` : null,
    slot ? `slot ${slot}` : null,
    slotLevel !== null ? `slot Lv${slotLevel}` : null,
    checkText,
  ]).join('; ')
}

function formatReactionPreventionRule(effect = null) {
  if (!effect || typeof effect !== 'object') return null
  if (effect.protection) return effect.protection.used
    ? `护卫 ${effect.protection.protected_name}：已消耗反应，本次攻击加入劣势`
    : '放弃护卫，保留反应'
  if (effect.reaction_type === 'riposte') return effect.attack?.hit ? `反击命中：${effect.damage}点${localizedDamageType(effect.damage_type) || ''}伤害` : '反击未命中，已消耗反应和优势骰'
  if (effect.parry) return `招架：伤害 ${effect.damage_before_reaction} → ${effect.damage_after_reaction}（实际减少${effect.actual_damage_prevented}）`
  const cutting = formatCuttingWordsRule(effect)
  if (cutting) return cutting
  const counterspell = formatCounterspellRule(effect)
  if (counterspell) return counterspell
  const prevented = asNumber(effect.damage_prevented)
  const restored = asNumber(effect.hp_restored)
  if (prevented === null) return null
  return compact([
    `prevented ${prevented} damage`,
    restored !== null && restored > 0 ? `restored ${restored} HP` : null,
  ]).join('; ').replace(/^/, 'Reaction: ')
}

function formatContestRule(dice = {}) {
  if (!dice || typeof dice !== 'object') return null
  if (!['grapple', 'shove', 'grapple_escape'].includes(dice.type)) return null
  const attackRoll = dice.type === 'grapple_escape'
    ? asNumber(dice.actor_roll?.total)
    : asNumber(dice.attacker_roll?.total)
  const targetRoll = dice.type === 'grapple_escape'
    ? asNumber(dice.source_roll?.total)
    : asNumber(dice.target_roll?.total)
  if (attackRoll === null || targetRoll === null) return null
  const label = dice.type === 'shove'
    ? 'Shove'
    : dice.type === 'grapple_escape'
      ? 'Grapple escape'
      : 'Grapple'
  const outcome = dice.success === true ? 'success' : dice.success === false ? 'failure' : ''
  const actorLabel = dice.type === 'grapple_escape' ? 'actor' : 'attacker'
  const targetLabel = dice.type === 'grapple_escape' ? 'source' : 'target'
  return compact([`${label} contest: ${actorLabel} ${attackRoll} vs ${targetLabel} ${targetRoll}`, outcome]).join('; ')
}

function normalizeHazardTrigger(trigger = '') {
  const key = String(trigger || '').trim().toLowerCase()
  if (['turn_start', 'turn-start', 'turn_start_hazard', 'start_of_turn', 'start-of-turn'].includes(key)) {
    return 'turn_start_hazard'
  }
  if (['movement_hazard', 'enter', 'enter_hazard', 'movement', 'move'].includes(key)) {
    return 'movement_hazard'
  }
  return key || 'movement_hazard'
}

function hazardTriggerLabel(trigger = '') {
  if (trigger === 'feather_fall_expiration') return '羽落术到期'
  if (normalizeHazardTrigger(trigger) === 'banishment_return') return '放逐返场触发'
  return normalizeHazardTrigger(trigger) === 'turn_start_hazard'
    ? '回合开始触发'
    : '进入触发'
}

function normalizeHazardDice(dice = null) {
  if (!dice || typeof dice !== 'object') return null
  if (dice.type === 'hazard') return dice
  if (!dice.hazard || typeof dice.hazard !== 'object') return null
  return buildHazardDiceResult(dice.hazard)
}

function formatHazardDcRule(dice = null) {
  const hazard = normalizeHazardDice(dice)
  if (!hazard) return null
  const source = hazard.dc_source || {}
  const save = hazard.saving_throw || {}
  const dc = asNumber(source.dc ?? save.dc)
  if (dc === null) return null
  const label = source.label || hazard.label || '危险地形'
  const ability = localizedSaveAbility(source.ability || save.ability || hazard.save_ability)
  return compact([
    '环境DC',
    label,
    ability ? `${ability}豁免` : '豁免',
    `DC${dc}`,
    hazardTriggerLabel(source.trigger || hazard.trigger),
  ]).join(' · ')
}

function formatHazardDamageAdjustmentRule(dice = null) {
  const hazard = normalizeHazardDice(dice)
  if (!hazard?.resistance_applied) return null
  const before = asNumber(hazard.damage_before_resistance)
  const after = asNumber(hazard.damage_after_resistance ?? hazard.total_damage)
  if (before === null || after === null || before === after) return null
  const damageType = localizedDamageType(hazard.damage_type) || '伤害'
  const label = after === 0 && before > after
    ? `${damageType}免疫伤害`
    : after < before
      ? `${damageType}抗性减伤`
      : `${damageType}易伤增伤`
  return compact([label, damageType, `${before} -> ${after}`]).join(' · ')
}

function formatHazardRules(dice = null) {
  return compact([
    formatHazardDamageAdjustmentRule(dice),
    formatHazardDcRule(dice),
  ])
}

function formatHazardSaveDice(dice = null) {
  const hazard = normalizeHazardDice(dice)
  const save = hazard?.saving_throw
  if (!save || typeof save !== 'object') return null
  const target = hazard.target_state?.target_name || hazard.target_name || hazard.target_id || '目标'
  const ability = localizedSaveAbility(save.ability || hazard.save_ability)
  const d20 = asNumber(save.d20)
  const total = asNumber(save.total)
  const explicitModifier = asNumber(save.modifier ?? save.bonus)
  const modifier = explicitModifier !== null
    ? explicitModifier
    : d20 !== null && total !== null
      ? total - d20
      : null
  const dc = asNumber(save.dc ?? hazard.dc_source?.dc)
  const rollText = d20 !== null && total !== null
    ? `d20 ${d20}${modifier !== null ? ` ${formatSigned(modifier)}` : ''} = ${total}`
    : total !== null
      ? `${total}`
      : null
  const outcome = save.success === true
    ? '成功'
    : save.success === false
      ? '失败'
      : ''
  return compact([
    target,
    ability ? `${ability}豁免` : '豁免',
    rollText,
    dc !== null ? `vs DC${dc}` : null,
    outcome ? `→ ${outcome}` : null,
  ]).join(' ')
}

function formatHazardDamageRollDice(dice = null) {
  const hazard = normalizeHazardDice(dice)
  const roll = hazard?.damage_roll
  if (!roll || typeof roll !== 'object') return null
  const total = asNumber(roll.total)
  if (total === null) return null
  const notation = roll.notation || hazard.damage_dice || '伤害骰'
  const damageType = localizedDamageType(hazard.damage_type)
  return `伤害骰 ${notation} = ${total}${damageType ? ` ${damageType}` : ''}`
}

function formatAttackDice(attack = {}) {
  if (!attack || typeof attack !== 'object') return null
  const d20 = asNumber(attack.d20 ?? attack.roll)
  const total = asNumber(attack.attack_total ?? attack.total)
  const explicitBonus = asNumber(attack.attack_bonus ?? attack.bonus)
  const precision = attack.maneuver?.name === 'precision' ? asNumber(attack.maneuver.roll) : null
  const inferredBonus = d20 !== null && total !== null ? total - d20 - (precision || 0) : null
  const bonus = explicitBonus !== null ? explicitBonus : inferredBonus
  const pair = attack.d20_rolls
  const selection = attack.d20_selection || attack.roll_state
  const pairText = Array.isArray(pair) && pair.length === 2 && pair.every(value => Number.isInteger(value) && value >= 1 && value <= 20)
    && ['advantage', 'disadvantage'].includes(selection)
    ? ` [${pair.join(' / ')}] ${selection === 'advantage' ? '取高' : '取低'} ${d20}`
    : ` ${d20}`

  if (d20 === null && total === null) return null
  if (d20 !== null && total !== null && bonus !== null) {
    return `d20${pairText} ${formatSigned(bonus)}${precision !== null ? ` +精准 ${precision}` : ''} = ${total}`
  }
  if (d20 !== null) return `d20${pairText}`
  return `攻击总值 ${total}`
}

function formatDamageValue(value) {
  if (value === null || value === undefined) return null
  if (typeof value === 'object') {
    const total = value.total ?? value.damage ?? value.amount
    return total !== null && total !== undefined ? `${total}` : null
  }
  return `${value}`
}

function formatDeathSaveDice(dice = {}) {
  if (dice?.type !== 'death_save') return null
  const d20 = asNumber(dice.d20)
  return d20 !== null ? `死亡豁免 d20 ${d20}` : null
}

function formatGenericDice(dice = {}) {
  if (!dice || typeof dice !== 'object') return []
  const entries = []

  if (dice.type === 'maneuver' && dice.value !== undefined) {
    entries.push(`战技骰 ${dice.value}${dice.die ? ` (${dice.die})` : ''}`)
  }

  if (dice.type === 'wild_magic_surge' && dice.d20 !== undefined) {
    entries.push(`野蛮魔法 d20 ${dice.d20}`)
  }

  const deathSave = formatDeathSaveDice(dice)
  if (deathSave) entries.push(deathSave)

  if (!entries.length && dice.d20 !== undefined && !dice.attack) {
    entries.push(`d20 ${dice.d20}`)
  }
  if (!entries.length && dice.total !== undefined && !dice.attack) {
    entries.push(`总计 ${dice.total}`)
  }

  return entries
}

function savedTargetSaves(dice = {}, minimum = savedLineDetail(dice) || savedIceStormResult(dice) || dice?.special?.displacement_only ? 1 : 2) {
  const targets = dice?.target_results ?? dice?.dice?.target_results ?? dice?.dice_detail?.target_results
    ?? (dice?.special?.displacement_only ? dice.special.targets : undefined)
  if (!Array.isArray(targets) || targets.length < minimum) return []
  return targets.some(target => typeof target?.save?.success === 'boolean') ? targets : []
}

function formatTargetSaveResults(dice = {}, minimum) {
  const iceStorm = savedIceStormResult(dice)
  return savedTargetSaves(dice, minimum).flatMap(target => {
    const save = target?.save
    if (typeof save?.success !== 'boolean') return []
    const details = [
      `${target.target_name || target.target_id || '目标'}：${localizedSaveAbility(save.ability)}豁免 ${save.total ?? '?'} / DC ${save.dc ?? '?'}，${save.success ? '成功' : '失败'}`,
    ]
    if (Number.isFinite(save.cover_bonus) && save.cover_bonus > 0) details.push(`掩护 +${save.cover_bonus}`)
    if (Number.isFinite(target.damage) && !dice.special?.displacement_only) {
      const breakdown = iceStorm ? formatIceStormTargetDamage(target) : ''
      details.push(`伤害 ${target.damage}${breakdown}`)
    }
    return [details.join('；')]
  })
}

function formatSavedCreaturePushes(dice = {}) {
  const targets = dice.target_results || dice.dice?.target_results || dice.dice_detail?.target_results
  return (Array.isArray(targets) ? targets : []).flatMap(target => {
    const push = target?.forced_movement
    if (push?.effect !== 'forced_movement' || !Number.isFinite(push.distance_ft)) return []
    const details = [`${target.target_name || target.target_id || '目标'}：${push.distance_ft > 0 ? `推移 ${push.distance_ft} 尺` : '未推移'}`]
    if (push.distance_ft > 0 && [push.from?.x, push.from?.y, push.to?.x, push.to?.y].every(Number.isFinite)) {
      details.push(`(${push.from.x}, ${push.from.y}) → (${push.to.x}, ${push.to.y})`)
    }
    const reason = { no_direction: '没有推离方向', obstacle: '路径受阻', occupied: '前方被占据',
      boundary: '到达地图边界', interrupted: '推移已中断', participant_absent: '目标已离场' }[push.blocked_by]
    if (reason) details.push(reason)
    if (push.pending_movement === true) details.push('等待后续结算')
    return [details.join('；')]
  })
}

function formatRechargeDisplacements(dice) {
  const targets = dice.target_results ?? dice.special.targets ?? []
  return targets.flatMap(target => {
    const move = target.forced_movement
    if (!move) return []
    const name = target.target_name || target.target_id || '目标'
    const details = []
    if (move.applied && move.distance_ft > 0) {
      details.push(`${name}：${move.type === 'pull' ? '拉近' : '推离'} ${move.distance_ft} 尺`)
    } else if (move.blocked_reason) {
      details.push(`${name}：推拉路线受阻`)
    }
    if (move.fall?.protected) details.push(`${name}：羽落术缓降`)
    if (move.fall?.applied && Number.isFinite(move.fall.final_damage)) {
      details.push(`${name}：坠落伤害 ${move.fall.final_damage}`)
    }
    return details
  })
}

function formatSavedCuttingWords(dice = {}) {
  const source = [dice, dice.dice, dice.dice_detail].find(value => Array.isArray(value?.cutting_words_choices))
  if (!source) return []
  const entries = []
  for (const choice of source.cutting_words_choices) {
    if (!choice || typeof choice !== 'object') continue
    const name = choice.reactor_name || '诗人'
    if (choice.reaction_type === 'decline') {
      entries.push(`${name}：放弃切割之语${choice.spent === false && choice.reaction_spent === false ? '；未消耗反应或吟游激励' : ''}`)
      continue
    }
    if (choice.reaction_type !== 'cutting_words_damage' || !Number.isFinite(choice.roll)) continue
    const facts = [`切割之语 · ${name}：${choice.die ? `${choice.die} = ` : '原骰 '}${choice.roll}`]
    if (choice.reaction_spent === true) facts.push('消耗反应')
    if (choice.spent === true) facts.push('消耗 1 次吟游激励')
    if (Number.isFinite(choice.uses_remaining)) facts.push(`当时剩余 ${choice.uses_remaining} 次`)
    entries.push(facts.join('；'))
  }
  if (source.cutting_words_aggregation === 'max' && Number.isFinite(source.shared_damage_reduction)) {
    entries.push(`共享伤害：各诗人原骰取最大值，不累加；实际减值 ${source.shared_damage_reduction}`)
  }
  return entries
}

function savedLineDetail(dice) {
  return [dice, dice?.dice, dice?.dice_detail].find(layer => {
    const origin = layer?.area_origin, direction = layer?.area_direction
    return Number.isInteger(origin?.x) && Number.isInteger(origin?.y)
      && Number.isInteger(direction?.x) && Number.isInteger(direction?.y)
      && Math.abs(direction.x) <= 1 && Math.abs(direction.y) <= 1 && Boolean(direction.x || direction.y)
  })
}

function savedIceStormResult(dice) {
  return [dice, dice?.dice, dice?.dice_detail].find(layer =>
    layer?.terrain_effect?.effect === 'ice_storm' && Array.isArray(layer.terrain_effect.cells))
}

function formatIceStormTargetDamage(target) {
  const components = target.damage_components
  if (!Array.isArray(components) || !components.length
    || !components.every(part => ['bludgeoning', 'cold'].includes(part?.damage_type) && Number.isFinite(part.damage))
    || components.reduce((sum, part) => sum + part.damage, 0) !== target.damage) return ''
  const types = components.map(part =>
    `${localizedDamageType(part.damage_type)} ${part.damage}${part.resistance_applied ? ' · 抗性' : ''}`)
  return `（${types.join('，')}）`
}

function savedAreaCenter(dice) {
  const center = dice?.area_center || dice?.dice?.area_center || dice?.dice_detail?.area_center
  return Number.isInteger(center?.x) && Number.isInteger(center?.y)
    && center.x >= 0 && center.x < 20 && center.y >= 0 && center.y < 12 ? center : null
}

function isPureAreaEffect(dice) {
  if (!dice || dice.type === 'ready_trigger') return false
  const spell = String(dice.spell_name || '').trim().toLowerCase()
  const objects = dice.object_results || dice.dice?.object_results || dice.dice_detail?.object_results
  const sound = dice.sound_effect || dice.dice?.sound_effect || dice.dice_detail?.sound_effect
  // Ordinary saved area receipts may omit the spell name inside dice_result.
  // An explicit saved center plus ignition-only facts still identifies an effect;
  // real creature/save/damage facts below always preserve the dice display.
  const ignition = (['burning hands', '灼热之手', '燃烧之手', 'lightning bolt', '闪电箭', 'fireball', '火球术'].includes(spell)
      || (!spell && (savedLineDetail(dice) || savedAreaCenter(dice))))
    && Array.isArray(objects) && objects.length > 0 && objects.every(object => object?.effect === 'ignition')
  const thunderwave = ['thunderwave', '雷鸣波'].includes(spell)
    && sound?.effect === 'thunderous_boom' && sound.range_ft === 300
    && (!objects || Array.isArray(objects) && objects.every(object => object?.effect === 'forced_movement'))
  const wither = Array.isArray(objects) && objects.length > 0
    && objects.every(object => object?.target_kind === 'plant' && object.effect === 'wither'
      && object.withered === true && object.damage == null && object.save == null && object.hp_current == null)
  const iceStorm = savedIceStormResult(dice)
  if (!ignition && !thunderwave && !wither && !iceStorm) return false
  const hasFacts = value => Array.isArray(value) ? value.length > 0 : value != null && value !== false
  // A pure area-effect receipt has no creature event or roll. Zero aggregates are
  // transport defaults, not damage; retain them whenever actual roll facts exist.
  return [dice, dice.dice, dice.dice_detail].filter(Boolean).every(layer => (
    !['target_results', 'aoe_results', 'aoe', 'targets', 'attack', 'attack_roll',
      'save_result', 'saving_throw', 'save', 'damage_roll', 'base_roll', 'rolls', 'd20',
      'damage_components', 'damage_resolution_components', 'cutting_words_choices']
      .some(key => hasFacts(layer[key]) && !((wither || iceStorm) && ['attack', 'attack_roll'].includes(key)
        && typeof layer[key] === 'object' && Object.keys(layer[key]).length === 0))
    && !hasFacts(layer.special?.targets)
    && ['damage', 'total_damage', 'total'].every(key => layer[key] == null || layer[key] === 0)
  ))
}

function buildDiceSections(dice = null) {
  if (!dice || typeof dice !== 'object') return []
  const displayDice = normalizeHazardDice(dice) || dice
  const pureAreaEffect = isPureAreaEffect(displayDice)
  const pureDisplacement = displayDice.special?.displacement_only === true
  const displacements = pureDisplacement ? formatRechargeDisplacements(displayDice) : formatSavedCreaturePushes(displayDice)
  const entries = [...formatTargetSaveResults(displayDice), ...displacements, ...formatSavedCuttingWords(displayDice)]
  const tollRoll = savedTollRoll(displayDice)
  if (tollRoll) entries.push(`原伤害骰 ${tollRoll.notation} (${tollRoll.rolls.join(' + ')}) = ${tollRoll.total}`)
  const line = savedLineDetail(displayDice)
  if (line) {
    entries.push(`直线原点 (${line.area_origin.x}, ${line.area_origin.y}) · 方向 (${line.area_direction.x}, ${line.area_direction.y})`)
    for (const roll of [line.base_roll, ...(line.extra_rolls || [])].filter(Boolean)) {
      if (roll.notation && Array.isArray(roll.rolls) && Number.isFinite(roll.total)) {
        entries.push(`原共享骰 ${roll.notation} (${roll.rolls.join(' + ')}) = ${roll.total}`)
      }
    }
  }
  const center = savedAreaCenter(displayDice)
  if (center) {
    entries.push(`实际爆点：(${center.x}, ${center.y})`)
  }
  const sound = displayDice.sound_effect || displayDice.dice?.sound_effect || displayDice.dice_detail?.sound_effect
  if (sound?.effect === 'thunderous_boom' && Number.isFinite(sound.range_ft)) {
    entries.push(`雷鸣巨响：可在 ${sound.range_ft} 尺内听见`)
  }
  const iceStormResult = savedIceStormResult(displayDice)
  const sharedRolls = iceStormResult?.damage_components
  for (const part of Array.isArray(sharedRolls) ? sharedRolls : []) {
    if (!part?.notation || !Array.isArray(part.rolls) || !part.rolls.length || !Number.isFinite(part.damage)) continue
    const label = part.source === 'upcast' ? '升环共享骰' : '原共享骰'
    entries.push(`${label} · ${localizedDamageType(part.damage_type)} ${part.notation} (${part.rolls.join(' + ')}) = ${part.damage}`)
  }
  const iceStorm = iceStormResult?.terrain_effect
  if (iceStorm?.cells.length) {
    const height = [iceStorm.min_z, iceStorm.max_z].every(Number.isFinite)
      ? `，高度 ${iceStorm.min_z}–${iceStorm.max_z} 尺` : ''
    const expiry = iceStorm.expires_on === 'caster_turn_end' ? '，持续至原施法者下回合结束' : ''
    entries.push(`冰雹困难地形：${iceStorm.cells.length} 格${height}${expiry}`)
  }
  const objects = displayDice.object_results || displayDice.dice?.object_results || displayDice.dice_detail?.object_results
  for (const object of Array.isArray(objects) ? objects : []) {
    if (object.target_kind === 'plant') {
      if (object.effect === 'wither') entries.push(`植物 ${object.name || '未命名植物'}：${object.withered ? '已枯死' : '未枯死'}`)
      else if (object.effect === 'damage') {
        const save = object.save
        if (save) entries.push(`植物 ${object.name || '未命名植物'}：体质豁免 ${save.total ?? '?'} / DC ${save.dc ?? '?'}：${save.success ? '成功' : '失败'}`)
        entries.push(`植物 ${object.name || '未命名植物'}：坏死伤害 ${object.damage ?? '?'}；剩余 HP ${object.hp_current ?? '?'}/${object.hp_max ?? '?'}`)
      }
      continue
    }
    if (object.effect === 'ignition') {
      entries.push(`物体 ${object.name || '未命名物体'}：${object.ignited ? '已点燃' : object.burning ? '保持燃烧' : '未燃烧'}；HP ${object.hp_current ?? '?'}/${object.hp_max ?? '?'}（未受物体伤害）`)
      continue
    }
    if (object.effect === 'forced_movement') {
      const name = object.name || '未命名物体'
      if (object.status === 'cancelled') entries.push(`物体 ${name}：原位置已变，未重新推移`)
      else if (object.distance_ft === 0) entries.push(`物体 ${name}：未移动（路径受阻）`)
      else entries.push(`物体 ${name}：推移 ${object.distance_ft ?? '?'} 尺；(${object.from?.x ?? '?'}, ${object.from?.y ?? '?'}) → (${object.to?.x ?? '?'}, ${object.to?.y ?? '?'})`)
      continue
    }
    entries.push(`物体 ${object.name || '未命名物体'}：${localizedDamageType(object.damage_type) || ''}伤害 ${object.damage ?? '?'}；剩余 HP ${object.hp_current ?? '?'}/${object.hp_max ?? '?'}`)
  }
  const banished = displayDice.banishment_results || displayDice.dice?.banishment_results || displayDice.dice_detail?.banishment_results
  const banishmentLabels = { active: '暂时离场', returned: '已返场', return_pending: '等待返场空格', departed: '已完整放逐离场', saved: '未被放逐' }
  for (const target of banished || []) {
    const save = target.save
    entries.push(`${target.target_name || target.target_id}：魅力豁免 ${save?.total ?? '?'} / DC ${save?.dc ?? '?'}，${save?.success ? '成功' : '失败'}；${banishmentLabels[target.banishment_status] || ''}${target.native_plane_assumed ? '（按当前位面原生处理）' : ''}`)
  }
  for (const cast of displayDice.banishment_events || []) {
    for (const target of cast.targets || []) entries.push(`放逐目标 ${target.target_id}：${banishmentLabels[target.status] || target.status}`)
  }
  const dispel = displayDice.dispel_results || displayDice.dice?.dispel_results || displayDice.dice_detail?.dispel_results
  for (const effect of dispel || []) {
    const name = effect.spell_name || '持续法术'
    if (effect.status === 'unknown_level') {
      entries.push(`${name}：来源环级未知，保留效果`)
    } else if (!effect.check) {
      entries.push(`${name}（${effect.spell_level}环）：自动解除`)
    } else {
      const check = effect.check
      const extra = (check.feature_bonus || 0) + (check.guidance || 0)
      const rolls = Array.isArray(check.rolls) ? check.rolls.join(' / ') : check.d20
      entries.push(`${name}（${effect.spell_level}环）：d20 [${rolls}]${check.rolls?.length > 1 ? ' 取低值' : ''} ${formatSigned(check.modifier)}${extra ? ` ${formatSigned(extra)}额外加值` : ''} = ${check.total} / DC ${check.dc}，${effect.status === 'ended' ? '已解除' : '未解除'}`)
    }
  }
  if (Array.isArray(dispel) && dispel.length === 0) entries.push('没有已记录来源的持续法术；动作与法术位已消耗')
  for (const ray of displayDice.rays || displayDice.dice?.rays || []) {
    const target = ray.target_state?.target_name || ray.target_id
    entries.push(`第${ray.index}束 → ${target}：${formatAttackRule(ray.attack_roll) || ''}；${ray.damage || 0}点火焰伤害`)
    const roll = formatAttackDice(ray.attack_roll)
    if (roll) entries.push(`第${ray.index}束 ${roll}`)
  }
  const evasive = displayDice.evasive_footwork || displayDice.movement?.evasive_footwork
  if (evasive) entries.push(`闪避步法 1d${evasive.faces} (${evasive.rolls.join('+')}) = ${evasive.total}；移动期间AC+${evasive.ac_bonus}${evasive.ended ? '，停步后已结束' : ''}`)
  const parry = displayDice.parry || displayDice.reaction_effect?.parry
  const riposte = displayDice.riposte || displayDice.reaction_effect?.riposte
  if (riposte) entries.push(`反击 ${riposte.count}d${riposte.faces} (${riposte.rolls.join('+')}) = ${riposte.total}`)
  if (parry) entries.push(`招架 1d${parry.faces} (${parry.rolls.join('+')}) ${formatSigned(parry.dex_modifier)} = 减伤${parry.reduction}`)
  const hazardSave = formatHazardSaveDice(displayDice)
  if (hazardSave) entries.push(hazardSave)

  const hazardDamageRoll = formatHazardDamageRollDice(displayDice)
  if (hazardDamageRoll) entries.push(hazardDamageRoll)

  const attackDice = formatAttackDice(displayDice.attack)
  if (attackDice) entries.push(attackDice)
  const weaponRange = displayDice.attack?.weapon_range
  if ([weaponRange?.distance, weaponRange?.normal, weaponRange?.long].every(Number.isFinite)) {
    entries.push(`武器射程：距离 ${weaponRange.distance} 尺，正常 ${weaponRange.normal} / 最远 ${weaponRange.long} 尺${weaponRange.disadvantage ? '（远距劣势）' : ''}`)
  }

  const damage = formatDamageValue(displayDice.damage)
  if (damage !== null && !pureAreaEffect && !pureDisplacement) entries.push(`伤害 ${damage}`)
  const hitRiderRolls = displayDice.dice?.hit_rider_rolls || displayDice.damage_roll?.hit_rider_rolls || []
  for (const roll of hitRiderRolls) {
    if (roll?.source === 'absorb_elements' && Array.isArray(roll.rolls) && Number.isFinite(roll.total)) {
      entries.push(`吸收元素附伤（${localizedDamageType(roll.damage_type) || '元素'}） ${roll.notation} (${roll.rolls.join('+')}) = ${roll.total}`)
    }
  }
  const damageComponents = displayDice.damage_resolution_components || displayDice.incoming_attack?.damage_resolution_components
  if (Array.isArray(damageComponents)) {
    entries.push(...damageOriginWarnings(damageComponents))
    for (const component of damageComponents) {
      const before = component?.damage_before_resistance
      const after = component?.damage_after_resistance
      if (Number.isFinite(before) && Number.isFinite(after)) {
        const original = component.damage_before_reaction
        const reduction = component.reaction_reduction
        const prefix = Number.isFinite(original) && Number.isFinite(reduction) && reduction > 0
          ? `${original} − 反应减免${reduction} → ` : ''
        entries.push(`${localizedDamageType(component.damage_type) || '伤害'}：${prefix}${before} → ${after}`)
      }
    }
  }
  const maneuver = displayDice.maneuver_damage || displayDice.dice?.maneuver_damage || displayDice.damage_roll?.maneuver_damage
  const originTargets = uniqueResultTargets({ aoe_results: displayDice.aoe_results,
    target_results: displayDice.target_results || displayDice.special?.targets })
  for (const target of originTargets) {
    entries.push(...damageOriginWarnings(target.damage_resolution_components)
      .map(message => `${target.target_name || target.target_id || '目标'}：${message}`))
  }
  if (['lunging', 'trip', 'goading', 'menacing', 'pushing', 'disarm', 'distracting', 'maneuvering', 'feinting', 'commanders'].includes(maneuver?.name)) {
    const label = { lunging: '突刺', trip: '绊摔', goading: '挑衅', menacing: '威吓', pushing: '推离', disarm: '缴械', distracting: '扰乱', maneuvering: '机动', feinting: '佯攻', commanders: '指挥官突击' }[maneuver.name]
    entries.push(`${label} ${maneuver.count}d${maneuver.faces} (${maneuver.rolls.join('+')}) = ${maneuver.total}`)
  }
  const sweeping = displayDice.sweeping_attack
  if (Number.isFinite(sweeping?.damage_roll?.total)) {
    let outcome = `实际伤害 ${sweeping.total_damage}`
    if (sweeping.awaiting_damage) {
      outcome = '次目标等待结算'
    } else if (sweeping.hit === false) {
      const total = asNumber(sweeping.attack_total)
      const ac = asNumber(sweeping.target_ac)
      outcome = total !== null && ac !== null && total < ac
        ? `未命中（攻击总值 ${total} / AC ${ac}）`
        : '未命中'
    }
    entries.push(`横扫 ${sweeping.target_name}：优势骰 ${sweeping.damage_roll.total}，${outcome}`)
  }
  if (displayDice.war_magic_attack) {
    const bonus = displayDice.war_magic_attack
    entries.push(`战争魔法（附赠动作）：${bonus.attack?.hit ? `命中，造成${bonus.damage ?? 0}点伤害` : '未命中'}`)
  }
  if (displayDice.commanders_result) {
    const command = displayDice.commanders_result
    const effect = command.reaction_effect || {}
    entries.push(effect.reaction_type === 'decline' ? '指挥官突击：同伴放弃攻击'
      : effect.damage == null ? '指挥官突击：等待后续结算'
        : `指挥官突击：同伴造成${effect.damage}点伤害`)
  }
  if (['trip', 'goading', 'menacing'].includes(displayDice.maneuver_effect?.name)) {
    const save = displayDice.maneuver_effect.save
    if (save?.skipped) entries.push(displayDice.maneuver_effect.name === 'menacing' ? '威吓：免疫恐惧' : save.reason === 'size' ? '绊摔：体型过大，不能倒地' : '绊摔：免疫倒地')
    else if (save) entries.push(`${{ trip: '绊摔力量', goading: '挑衅感知', menacing: '威吓感知' }[displayDice.maneuver_effect.name]}豁免 ${save.total} vs DC${save.dc}：${save.success ? '成功' : '失败'}`)
  }
  if (displayDice.maneuver_effect?.name === 'pushing') {
    const effect = displayDice.maneuver_effect
    if (effect.save?.skipped) entries.push('推离：体型过大，不能推动')
    else if (effect.save) entries.push(`推离力量豁免 ${effect.save.total} vs DC${effect.save.dc}：${effect.save.success ? '成功' : '失败'}`)
    entries.push(`实际推离 ${effect.distance_ft}尺${effect.blocked_by ? '（路线受阻）' : ''}`)
    for (const hazard of effect.hazards || []) entries.push(`${hazard.label || '危险地形'}：${hazard.final_damage}点伤害`)
  }
  if (displayDice.maneuver_effect?.name === 'maneuvering') {
    const effect = displayDice.maneuver_effect
    const name = effect.beneficiary_name || '受益角色'
    entries.push(effect.pending_movement ? `机动：等待${name}的移动结算`
      : effect.declined ? `机动：${name}放弃移动，保留反应`
        : `机动：${name}移动${effect.movement?.distance_ft ?? 0}尺，消耗反应`)
  }
  if (displayDice.maneuver_effect?.name === 'distracting') {
    entries.push('扰乱：其他角色的下一次攻击具有优势，至施加者下一回合开始')
  }
  if (displayDice.maneuver_effect?.name === 'disarm') {
    const effect = displayDice.maneuver_effect
    if (effect.save) entries.push(`缴械力量豁免 ${effect.save.total} vs DC${effect.save.dc}：${effect.save.success ? '成功' : '失败'}`)
    entries.push(effect.dropped ? `${effect.item_name}落在目标脚下` : effect.weapon_bond_protected ? '武器绑定阻止掉落' : '物品未掉落')
  }

  const totalDamage = formatDamageValue(displayDice.total_damage)
  if (totalDamage !== null && totalDamage !== damage && !pureAreaEffect && !pureDisplacement) {
    entries.push(`实际伤害 ${totalDamage}`)
  }

  return [...entries, ...(pureAreaEffect ? [] : formatGenericDice(displayDice))]
}

function buildAttackFeedback(attack = {}) {
  if (!attack || typeof attack !== 'object') return null
  if (attack.is_crit) return { kind: 'crit', label: '暴击' }
  if (attack.is_fumble) return { kind: 'miss', label: '大失手' }
  if (attack.hit === false) return { kind: 'miss', label: '未命中' }
  if (attack.hit === true) return { kind: 'hit', label: '命中' }
  return null
}

function readSaveSuccess(dice = {}) {
  if (!dice || typeof dice !== 'object') return null
  if (dice.save_success !== undefined) return Boolean(dice.save_success)
  if (dice.save_result?.success !== undefined) return Boolean(dice.save_result.success)
  if (dice.saving_throw?.success !== undefined) return Boolean(dice.saving_throw.success)
  if (dice.save?.success !== undefined) return Boolean(dice.save.success)
  return null
}

function buildSaveFeedback(dice = {}) {
  const targets = savedTargetSaves(dice)
  if (targets.length > 1) {
    const successes = targets.filter(target => target?.save?.success === true).length
    const failures = targets.filter(target => target?.save?.success === false).length
    return { kind: 'multi-save', label: successes + failures === targets.length
      ? `${targets.length}目标：${successes}成功、${failures}失败`
      : `${targets.length}目标分别豁免` }
  }
  const success = targets[0]?.save?.success ?? readSaveSuccess(dice)
  if (success === null) return null
  return success
    ? { kind: 'save-success', label: '豁免成功' }
    : { kind: 'save-failure', label: '豁免失败' }
}

function buildDeathSaveFeedback(dice = {}) {
  if (dice?.type !== 'death_save') return null
  const outcome = String(dice.outcome || '').toLowerCase()
  if (dice.revived || dice.stable || ['success', 'stable', 'revive'].includes(outcome)) {
    return { kind: 'death-save-success', label: dice.revived || outcome === 'revive' ? '死亡豁免复苏' : '死亡豁免成功' }
  }
  if (dice.dead || ['failure', 'dead'].includes(outcome)) {
    return { kind: 'death-save-failure', label: dice.dead || outcome === 'dead' ? '死亡豁免死亡' : '死亡豁免失败' }
  }
  return { kind: 'death-save', label: '死亡豁免' }
}

function buildConcentrationFeedback(state = []) {
  return state.some(item => String(item || '').includes('专注中断'))
    ? { kind: 'concentration-break', label: '专注中断' }
    : null
}

function buildDefenderInterceptionFeedback(attack = {}, state = []) {
  if (attack?.defender_interception) return { kind: 'defender-interception', label: '护卫干扰' }
  return state.some(item => String(item || '').includes('护卫干扰'))
    ? { kind: 'defender-interception', label: '护卫干扰' }
    : null
}

function buildCombatFeedback({ dice, state }) {
  const attack = dice?.attack || {}
  const feedback = [
    buildAttackFeedback(attack),
    buildDefenderInterceptionFeedback(attack, state),
    buildSaveFeedback(dice),
    buildDeathSaveFeedback(dice),
    buildConcentrationFeedback(state),
  ]
  const seen = new Set()
  return compact(feedback).filter(item => {
    if (seen.has(item.kind)) return false
    seen.add(item.kind)
    return true
  })
}

function normalizeStateChanges(raw = null) {
  if (!raw) return []
  if (Array.isArray(raw)) {
    return raw.flatMap(item => normalizeStateChanges(item))
  }
  if (typeof raw === 'string') return [raw]
  if (typeof raw !== 'object') return []

  const entries = []
  if (Array.isArray(raw.entries)) entries.push(...raw.entries)
  if (raw.hp) entries.push(...normalizeHpState(raw.hp))
  if (Array.isArray(raw.hp_updates)) {
    raw.hp_updates.forEach(update => entries.push(...normalizeHpState(update)))
  }
  if (Array.isArray(raw.resources)) {
    raw.resources.forEach(resource => {
      if (typeof resource === 'string') entries.push(resource)
      else if (resource?.label && resource?.value) entries.push(`${resource.label} ${resource.value}`)
    })
  }
  if (Array.isArray(raw.status)) entries.push(...raw.status)
  return compact(entries)
}

function normalizeHpState(hp = {}) {
  if (!hp || typeof hp !== 'object') return []
  const label = hp.target || hp.name || hp.target_id || '目标'
  const before = hp.before ?? hp.hp_before
  const after = hp.after ?? hp.hp_after ?? hp.hp_current
  if (after === null || after === undefined) return []
  if (before !== null && before !== undefined) return [`${label} HP ${before} -> ${after}`]
  return [`${label} HP ${after}`]
}

function formatSlots(slots = {}) {
  return Object.entries(slots)
    .filter(([, value]) => value !== null && value !== undefined)
    .map(([level, count]) => `${SLOT_LABELS[level] || level} ${count}`)
    .join('，')
}

function summarizeTurnState(turnState = null) {
  if (!turnState || typeof turnState !== 'object') return null
  const parts = []
  if (turnState.action_used) parts.push('动作已用')
  if (turnState.additional_actions_remaining > 0) parts.push(`额外动作待用 ${turnState.additional_actions_remaining}`)
  if (turnState.survivor_healed > 0) parts.push(`生存者恢复 ${turnState.survivor_healed} HP`)
  if (turnState.bonus_action_used) parts.push('附赠动作已用')
  if (turnState.reaction_used) parts.push('反应已用')
  if (turnState.attacks_made !== undefined && turnState.attacks_max !== undefined) {
    parts.push(`攻击 ${turnState.attacks_made}/${turnState.attacks_max}`)
  }
  if (turnState.movement_used !== undefined && turnState.movement_max !== undefined) {
    const remaining = Math.max(0, Number(turnState.movement_max) - Number(turnState.movement_used))
    parts.push(`移动剩余 ${remaining}/${turnState.movement_max}`)
  }
  return parts.length ? parts.join('，') : null
}

function summarizeDeathSaves(saves = null) {
  if (!saves || typeof saves !== 'object') return null
  const successes = saves.successes ?? 0
  const failures = saves.failures ?? 0
  return `死亡豁免 成功 ${successes}/3，失败 ${failures}/3`
}

function summarizeConditions(conditions = null, targetName = null) {
  if (!Array.isArray(conditions) || !conditions.length) return null
  const summary = `状态 ${conditions.join('、')}`
  return targetName ? `${targetName} ${summary}` : summary
}

function targetLabelFrom(result = {}, options = {}) {
  return options.targetName
    || result.target_name
    || result.character_name
    || result.target_state?.name
    || result.target_state?.target_name
    || result.target_id
    || result.character_id
    || '目标'
}

function hpBeforeFrom(result = {}, options = {}) {
  return options.hpBefore
    ?? result.hp_before
    ?? result.target_hp_before_damage
    ?? result.target_state?.hp_before
    ?? result.target_state?.hp_before_damage
    ?? null
}

function hpAfterFrom(result = {}) {
  return result.target_state?.hp_current
    ?? result.target_state?.new_hp
    ?? result.target_state?.hp_after
    ?? result.new_hp
    ?? result.hp_after
    ?? result.hp_current
    ?? result.target_new_hp
    ?? null
}

function summarizeTargetResult(result = {}, options = {}) {
  const after = hpAfterFrom(result)
  if (after === null || after === undefined) return []
  return normalizeHpState({
    target: targetLabelFrom(result, options),
    before: hpBeforeFrom(result, options),
    after,
  })
}

function summarizeReactionHpResult(result = {}, options = {}) {
  const effect = result.reaction_effect || {}
  const before = effect.hp_before_reaction
  const after = effect.hp_after_reaction
  if (before === null || before === undefined || after === null || after === undefined) return []

  const restored = effect.hp_restored ?? 0
  if (before === after && restored <= 0) return []
  const label = targetLabelFrom(result, options)
  const suffix = restored > 0 ? `（反应恢复 ${restored}）` : ''
  const entries = [`${label} HP ${before} -> ${after}${suffix}`]

  if (
    effect.temporary_hp_before_reaction !== undefined
    && effect.temporary_hp_after_reaction !== undefined
    && effect.temporary_hp_before_reaction !== effect.temporary_hp_after_reaction
  ) {
    entries.push(`${label} 临时HP ${effect.temporary_hp_before_reaction} -> ${effect.temporary_hp_after_reaction}`)
  }
  if (
    effect.wild_shape_hp_before_reaction !== undefined
    && effect.wild_shape_hp_after_reaction !== undefined
    && effect.wild_shape_hp_before_reaction !== effect.wild_shape_hp_after_reaction
  ) {
    entries.push(`${label} 野性变身HP ${effect.wild_shape_hp_before_reaction} -> ${effect.wild_shape_hp_after_reaction}`)
  }
  return entries
}

function summarizeWeaponResource(resource = null) {
  if (!resource?.consumed || !resource.weapon) return null
  if (resource.resource_type === 'ammunition') {
    const remaining = resource.ammo_remaining ?? resource.ammo
    return remaining !== null && remaining !== undefined
      ? `${resource.weapon} 弹药剩余 ${remaining}`
      : `${resource.weapon} 弹药 -1`
  }
  if (resource.resource_type === 'thrown_weapon') return `投出 ${resource.weapon}`
  return null
}

function summarizeSkirmisherReposition(reposition = null) {
  if (!reposition || typeof reposition !== 'object') return null
  const steps = asNumber(reposition.steps)
  const distance = steps !== null ? `${steps * 5}ft` : ''
  const from = reposition.from
  const to = reposition.to
  const fromText = from && from.x !== undefined && from.y !== undefined ? `${from.x},${from.y}` : ''
  const toText = to && to.x !== undefined && to.y !== undefined ? `${to.x},${to.y}` : ''
  const route = fromText && toText ? `：${fromText} -> ${toText}` : ''
  return compact(['游击撤步', distance]).join(' ') + route
}

function resultGroupsFrom(result = {}) {
  return [
    result.aoe_results,
    result.target_results,
    result.resurrection_results,
  ]
}

function resultTargetKey(item = {}) {
  return String(
    item.target_id
    || item.character_id
    || item.id
    || item.target_name
    || item.character_name
    || item.name
    || '',
  )
}

function uniqueResultTargets(result = {}) {
  const seen = new Map()
  resultGroupsFrom(result).forEach(group => {
    if (!Array.isArray(group)) return
    group.forEach(item => {
      if (!item || typeof item !== 'object') return
      const key = resultTargetKey(item) || `target-${seen.size}`
      seen.set(key, { ...(seen.get(key) || {}), ...item })
    })
  })

  if (result.target_state && typeof result.target_state === 'object') {
    const key = resultTargetKey(result.target_state) || resultTargetKey(result) || `target-${seen.size}`
    seen.set(key, { ...(seen.get(key) || {}), ...result.target_state })
  } else if (hpAfterFrom(result) !== null || result.damage !== undefined || result.heal !== undefined) {
    const key = resultTargetKey(result) || `target-${seen.size}`
    seen.set(key, { ...(seen.get(key) || {}), ...result })
  }

  return [...seen.values()]
}

function targetNamesTitle(items = []) {
  return items
    .map(item => targetLabelFrom(item))
    .filter(Boolean)
    .join('、')
}

function saveSuccessFromTarget(item = {}) {
  const save = item.save || item.save_result || item.saving_throw
  if (!save || typeof save !== 'object' || save.success === undefined) return null
  return Boolean(save.success)
}

function sideFromTarget(item = {}) {
  const raw = String(item.side || item.target_side || item.allegiance || '').toLowerCase()
  if (['enemy', 'foe', 'hostile'].includes(raw)) return 'enemy'
  if (['ally', 'friend', 'friendly', 'self', 'player', 'companion'].includes(raw)) return 'ally'
  if (item.is_enemy === true) return 'enemy'
  if (item.is_enemy === false || item.is_ally === true || item.is_player === true || item.is_companion === true) return 'ally'
  return ''
}

function numberSum(items = [], field) {
  return items.reduce((sum, item) => {
    const value = asNumber(item?.[field])
    return value === null ? sum : sum + value
  }, 0)
}

function normalizeImpactSummary(items = []) {
  const seen = new Set()
  return compact(items.map((item, index) => {
    if (typeof item === 'string') {
      return { key: `impact-${index}`, label: item, tone: '', title: item }
    }
    if (!item || typeof item !== 'object' || !item.label) return null
    return {
      key: item.key || `impact-${index}`,
      label: item.label,
      tone: item.tone || '',
      title: item.title || item.label,
    }
  })).filter(item => {
    const key = `${item.key}:${item.label}`
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

export function buildCombatResultImpactSummary(result = {}) {
  const parent = wildFireballReadyAlias(result) ? [] : singleResultImpactSummary(result)
  const child = savedWildFireball(result)
  return [...parent, ...(wildFireballApplied(child) ? singleResultImpactSummary({ target_results: child.target_results }).map(chip => ({
    ...chip, key: `wild-fireball:${chip.key}`, label: `狂野火球 · ${chip.label}`,
  })) : [])]
}

function singleResultImpactSummary(result = {}) {
  if (!result || typeof result !== 'object') return []

  const targets = uniqueResultTargets(result)
  if (targets.length <= 1) return []

  const chips = []
  const title = targetNamesTitle(targets)
  chips.push({
    key: 'targets',
    label: `影响 ${targets.length} 个`,
    tone: 'info',
    title,
  })

  const enemies = targets.filter(item => sideFromTarget(item) === 'enemy')
  const allies = targets.filter(item => sideFromTarget(item) === 'ally')
  if (enemies.length > 0 || allies.length > 0) {
    if (enemies.length > 0) {
      chips.push({
        key: 'enemies',
        label: `敌方 ${enemies.length}`,
        tone: 'good',
        title: targetNamesTitle(enemies),
      })
    }
    if (allies.length > 0) {
      chips.push({
        key: 'allies',
        label: `友方 ${allies.length}`,
        tone: 'warning',
        title: targetNamesTitle(allies),
      })
    }
  }

  const damage = numberSum(targets, 'damage')
  if (damage > 0) {
    chips.push({
      key: 'damage',
      label: `总伤害 ${damage}`,
      tone: 'bad',
      title,
    })
  }

  const heal = numberSum(targets, 'heal')
  if (heal > 0) {
    chips.push({
      key: 'heal',
      label: `治疗 ${heal}`,
      tone: 'good',
      title,
    })
  }

  const saves = targets.map(saveSuccessFromTarget).filter(value => value !== null)
  if (saves.length > 0) {
    const failed = saves.filter(success => !success).length
    const succeeded = saves.length - failed
    if (failed > 0) chips.push({ key: 'save-failed', label: `豁免失败 ${failed}`, tone: 'bad', title })
    if (succeeded > 0) chips.push({ key: 'save-succeeded', label: `成功 ${succeeded}`, tone: 'good', title })
  }

  const downed = targets.filter(item => {
    const hp = hpAfterFrom(item)
    return hp !== null && hp <= 0
  }).length
  if (downed > 0) {
    chips.push({
      key: 'downed',
      label: `倒下 ${downed}`,
      tone: 'bad',
      title: targetNamesTitle(targets.filter(item => {
        const hp = hpAfterFrom(item)
        return hp !== null && hp <= 0
      })),
    })
  }

  return normalizeImpactSummary(chips)
}

export function buildCombatLogImpactSummary(log = {}) {
  if (Array.isArray(log.impact_summary) && log.impact_summary.length > 0) {
    return normalizeImpactSummary(log.impact_summary)
  }

  const result = log.result || log.action_result
  const fromResult = buildCombatResultImpactSummary(result)
  if (fromResult.length > 0) return fromResult

  const state = normalizeStateChanges(log.state_changes)
  const hpLines = state.filter(item => /\bHP\b/.test(String(item)) && /(?:->|→)/.test(String(item)))
  if (hpLines.length <= 1) return []

  const downed = hpLines.filter(item => /(?:->|→)\s*0(?:\D|$)/.test(String(item))).length
  return normalizeImpactSummary([
    {
      key: 'hp-updates',
      label: `HP变化 ${hpLines.length} 项`,
      tone: 'info',
      title: hpLines.join('；'),
    },
    downed > 0 ? {
      key: 'downed',
      label: `倒下 ${downed}`,
      tone: 'bad',
      title: hpLines.filter(item => /(?:->|→)\s*0(?:\D|$)/.test(String(item))).join('；'),
    } : null,
  ])
}

export function buildCombatStateChangeSummary(result = {}, options = {}) {
  if (!result || typeof result !== 'object') return []

  const reactionEffect = result.reaction_effect || {}
  const hasReactionHpRollback = (
    reactionEffect.hp_before_reaction !== undefined
    && reactionEffect.hp_after_reaction !== undefined
  )
  const entries = [
    ...(hasReactionHpRollback || wildFireballReadyAlias(result) ? [] : summarizeTargetResult(result, options)),
    ...summarizeReactionHpResult(result, options),
    ...wildFireballTargetStates(result).flatMap(item => summarizeTargetResult(item))
      .map(message => `狂野火球：${message}`),
  ]
  if (options.includeReactionRules !== false) {
    entries.push(formatReactionPreventionRule(reactionEffect))
    entries.push(formatCuttingWordsRule(result.cutting_words))
  }

  resultGroupsFrom(result).forEach(group => {
    if (!Array.isArray(group)) return
    group.forEach(item => {
      entries.push(...summarizeTargetResult(item))
    })
  })

  const saves = result.death_saves || result.target_state?.death_saves
  entries.push(summarizeDeathSaves(saves))
  entries.push(summarizeConditions(
    result.conditions || result.target_state?.conditions,
    options.targetName,
  ))

  const slots = result.remaining_slots ? formatSlots(result.remaining_slots) : ''
  if (slots) entries.push(`法术位剩余 ${slots}`)

  entries.push(summarizeWeaponResource(result.weapon_resource))
  entries.push(summarizeSkirmisherReposition(result.skirmisher_reposition))
  entries.push(summarizeTurnState(result.turn_state))

  if (options.includeDefenderInterception !== false) {
    entries.push(formatDefenderInterception(
      result.defender_interception
      || result.attack_result?.defender_interception
      || result.dice_result?.attack?.defender_interception,
    ))
  }

  if (result.concentration_check?.broke) {
    entries.push(`专注中断${result.concentration_check.spell_name ? `：${result.concentration_check.spell_name}` : ''}`)
  }
  if (result.combat_over) entries.push('战斗结束')

  return [...new Set(compact(entries))]
}

export function buildCombatLogView(log = {}) {
  const rawDice = log.dice_result || null
  const confusion = rawDice?.confusion_attack
  const confusionDice = confusion?.type === 'confusion_random_melee_attack' && confusion.attack
    ? { ...rawDice, attack: confusion.attack,
        ...(confusion.attack.hit === true ? {
          damage: confusion.damage,
          damage_roll: confusion.damage_roll,
          ...(Array.isArray(confusion.damage_resolution_components)
            ? { damage_resolution_components: confusion.damage_resolution_components } : {}),
        } : {}) }
    : rawDice
  const dice = normalizeHazardDice(confusionDice) || confusionDice
  const attack = dice?.attack || {}
  const counterspellEvents = dice?.type === 'instant_counterspell' ? dice.events : dice?.counterspell_events
  const rules = compact([
    log.rule_result,
    formatAttackRule(attack),
    ...formatAttackModifierRules(attack),
    formatDefenderInterception(attack.defender_interception),
    formatContestRule(dice),
    ...formatHazardRules(dice),
    formatReactionPreventionRule(log.reaction_effect || (dice?.type === 'reaction' ? dice : null)),
    formatCuttingWordsRule(dice?.cutting_words),
    ...(counterspellEvents || []).map(formatCounterspellCheckResult),
  ])
  const diceEntries = wildFireballReadyAlias(dice) ? [] : buildDiceSections(dice)
  const wildEntries = wildFireballLogEntries(dice)
  const pureAreaEffect = isPureAreaEffect(dice)
  const state = normalizeStateChanges(log.state_changes)
  const narration = log.content ? [log.content] : []
  const feedback = buildCombatFeedback({ dice, state })

  const tone = attack.is_crit
    ? 'crit'
    : attack.is_fumble || attack.hit === false
      ? 'miss'
      : log.log_type === 'combat'
        ? 'dmg'
        : log.log_type === 'dice'
          ? 'dice'
          : log.log_type === 'system'
            ? 'system'
            : 'normal'

  return {
    tone,
    feedback,
    impact: buildCombatLogImpactSummary(log),
    roleLabel: resolveRoleLabel(log.role),
    sections: compact([
      rules.length ? { kind: 'rules', label: '规则', items: rules } : null,
      diceEntries.length ? { kind: pureAreaEffect ? 'effect' : 'dice', label: pureAreaEffect ? '效果' : '骰子', items: diceEntries } : null,
      wildEntries.length ? { kind: 'wild-fireball', label: '狂野火球', items: wildEntries } : null,
      narration.length ? { kind: 'narration', label: '叙事', items: narration } : null,
      state.length ? { kind: 'state', label: '状态', items: state } : null,
    ]),
  }
}

function wildFireballLogEntries(dice) {
  const child = savedWildFireball(dice)
  if (!child) return []
  if (child.status === 'countered' || child.status === 'not_cast') {
    return [`火球术${child.status === 'countered' ? '被反制' : '未施放'}；母法术结算保留`,
      ...(typeof child.detail === 'string' ? [child.detail] : [])]
  }
  if (!wildFireballApplied(child)) return []
  const rolls = wildFireballRolls(dice).map(roll =>
    `共享火焰伤害骰 ${roll.notation} (${roll.rolls.join('+')}) = ${roll.total}`)
  return [...singleResultImpactSummary({ target_results: child.target_results }).map(chip => chip.label), ...rolls,
    ...(child.target_results?.length === 1 ? formatTargetSaveResults(child, 1) : []),
    ...buildDiceSections({ dice: child.dice, target_results: child.target_results })]
}
