import { supportsSubtleSpellReaction } from './metamagic'
import { ARTIFICER_INITIATE_FREE, ARTIFICER_INITIATE_SLOT } from './artificerInitiate'

export function isReactionPromptForCharacter(prompt, characterId) {
  if (!prompt) return false
  const reactorId = prompt.reactor_character_id
  if (!reactorId || !characterId) return true
  return String(reactorId) === String(characterId)
}

export function resolveReactionPromptTargetId(prompt = {}) {
  if (!prompt) return null
  return prompt.target_id || prompt.attacker_id || prompt.caster_id || prompt.spell_target_id || null
}

export function selectedFeatherFallSource(type, source) {
  return type === 'feather_fall' && ['magic_initiate', ARTIFICER_INITIATE_FREE, ARTIFICER_INITIATE_SLOT].includes(source)
    ? source : null
}

export function featherFallUsesSlot(source) {
  return !source || source === ARTIFICER_INITIATE_SLOT
}

export function spellReactionOptionKey(option, type = option.type) {
  if (!supportsSubtleSpellReaction(type)) return null
  const source = option.shield_source ?? option.rebuke_source ?? option.feather_fall_source ?? option.absorb_elements_source ?? ''
  const slot = option.absorb_elements_source || !featherFallUsesSlot(option.feather_fall_source) ? '' : option.spell_slot_level ?? ''
  const element = type === 'absorb_elements' && option.absorb_elements_damage_type
    ? `:${option.absorb_elements_damage_type}` : ''
  return `${type}:${slot}:${source}:${option.metamagic ?? ''}${element}`
}

export function featherFallCastLabel(option) {
  const label = option.metamagic === 'subtle' ? '施放精妙羽落术' : '施放羽落术'
  if (option.feather_fall_source === 'magic_initiate') return `${label}（魔法学徒）`
  if (option.feather_fall_source === ARTIFICER_INITIATE_FREE) return `${label}（奇械师入门免费次数）`
  const source = option.feather_fall_source === ARTIFICER_INITIATE_SLOT ? `${label}（奇械师入门）` : label
  return Number.isInteger(option.spell_slot_level) ? `${source} · ${option.spell_slot_level}环` : source
}

export function normalizeReactionOptions(prompt = {}) {
  const reactions = prompt.available_reactions || []
  const promptTargetId = resolveReactionPromptTargetId(prompt)
  const reactionsByType = new Map()
  reactions.forEach(reaction => {
    if (reaction.id && !reactionsByType.has(reaction.id)) reactionsByType.set(reaction.id, reaction)
    if (reaction.type && !reactionsByType.has(reaction.type)) reactionsByType.set(reaction.type, reaction)
  })
  const rawOptions = prompt.options || reactions.map(reaction => ({
    type: reaction.shield_source || supportsSubtleSpellReaction(reaction.type) ? reaction.type : reaction.id || reaction.type,
    target_id: promptTargetId,
    character_id: prompt.reactor_character_id,
    label: `${reaction.name || reaction.id}${reaction.effect && !reaction.absorb_elements_damage_type ? ` - ${reaction.effect}` : ''}`,
    cost: reaction.cost,
    damage_prevented: reaction.damage_prevented,
    die: reaction.die,
    ...(reaction.spell_slot_level != null ? { spell_slot_level: reaction.spell_slot_level } : {}),
    ...(reaction.metamagic === 'subtle' ? { metamagic: reaction.metamagic } : {}),
    ...(reaction.rebuke_source ? { rebuke_source: reaction.rebuke_source } : {}),
    ...(reaction.absorb_elements_source ? { absorb_elements_source: reaction.absorb_elements_source } : {}),
    ...(reaction.absorb_elements_damage_type ? { absorb_elements_damage_type: reaction.absorb_elements_damage_type } : {}),
    ...(reaction.feather_fall_source ? { feather_fall_source: reaction.feather_fall_source,
      resource_source: reaction.resource_source, uses_remaining: reaction.uses_remaining } : {}),
    ...(reaction.shield_source ? { id: reaction.id, shield_source: reaction.shield_source,
      resource_source: reaction.resource_source } : {}),
  }))

  return rawOptions.map(option => {
    const absorbSource = option.absorb_elements_source ?? null
    const reaction = (option.spell_slot_level != null || option.shield_source || option.rebuke_source || absorbSource
      || option.absorb_elements_damage_type || option.type === 'feather_fall'
      ? reactions.find(item => (item.type === option.type || item.id === option.type)
        && (absorbSource || (item.spell_slot_level ?? null) === (option.spell_slot_level ?? null))
        && item.shield_source === option.shield_source
        && item.rebuke_source === option.rebuke_source
        && (item.absorb_elements_source ?? null) === absorbSource
        && (item.absorb_elements_damage_type ?? null) === (option.absorb_elements_damage_type ?? null)
        && (item.feather_fall_source ?? null) === (option.feather_fall_source ?? null)
        && (item.metamagic ?? null) === (option.metamagic ?? null))
      : reactionsByType.get(option.type)) || {}
    const enriched = {
      ...option,
      cost: option.cost ?? reaction.cost,
      ...(absorbSource ? { resource_source: option.resource_source ?? reaction.resource_source,
        uses_remaining: option.uses_remaining ?? reaction.uses_remaining } : {}),
      damage_prevented: option.damage_prevented ?? reaction.damage_prevented,
      damage_after_reaction: option.damage_after_reaction ?? reaction.damage_after_reaction
        ?? (option.type === 'absorb_elements' ? reaction.reduced_damage : undefined),
      ...(option.type === 'absorb_elements' ? { extra_damage_dice: option.extra_damage_dice ?? reaction.extra_damage_dice } : {}),
      die: option.die ?? reaction.die,
      target_id: option.target_id || promptTargetId,
      character_id: option.character_id || prompt.reactor_character_id,
      ...(prompt.trigger === 'area_shared_damage' && option.type === 'cutting_words_damage' ? {
        label: option.label || option.name || '切割之语',
        cost: option.cost || `反应 + 1 次吟游激励${option.inspiration_die ? ` · ${option.inspiration_die}` : ''}${option.uses_remaining != null ? ` · 剩余 ${option.uses_remaining} 次` : ''}`,
      } : {}),
    }
    return {
      ...enriched,
      ...withHpPreview(prompt, enriched),
    }
  })
}

function toNumber(value) {
  if (value === null || value === undefined || value === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}

function withHpPreview(prompt, option) {
  const outcome = getReactionOptionOutcome(prompt, option)
  return outcome ? { hp_preview: outcome.hp_preview, hp_outcome: outcome } : {}
}

export function getReactionOptionHpPreview(prompt = {}, option = {}) {
  return getReactionOptionOutcome(prompt, option)?.hp_preview || null
}

export function getReactionOptionOutcome(prompt = {}, option = {}) {
  if (prompt.trigger === 'area_shared_damage') return null
  if (['after_damage', 'before_hit_confirmation'].includes(prompt.resolution_stage)) return null
  const prevented = toNumber(option.damage_prevented)
  if (!prevented || prevented <= 0) return null

  const hpBefore = toNumber(prompt.target_hp_before_damage ?? prompt.hp_before)
  const incoming = toNumber(prompt.damage_without_reaction ?? prompt.incoming_damage)
  if (hpBefore === null || incoming === null) {
    return {
      prevented,
      prevented_label: `减免 ${prevented} 伤害`,
      hp_preview: `预计减免 ${prevented} 伤害`,
    }
  }

  const buffer = Math.max(0, toNumber(prompt.target_temporary_hp_before_damage) || 0)
    + Math.max(0, toNumber(prompt.target_wild_shape_hp_before_damage) || 0)
  const hp_without_reaction = Math.max(0, hpBefore - Math.max(0, incoming - buffer))
  const afterDamage = toNumber(option.damage_after_reaction) ?? (incoming - prevented)
  const hp_after_reaction = Math.max(0, hpBefore - Math.max(0, afterDamage - buffer))
  if (hp_after_reaction <= hp_without_reaction) return null

  return {
    prevented,
    prevented_label: `减免 ${prevented} 伤害`,
    hp_before: hpBefore,
    incoming_damage: incoming,
    hp_without_reaction,
    hp_after_reaction,
    no_reaction_label: `不反应 HP ${hpBefore} -> ${hp_without_reaction}`,
    reaction_label: `使用后 HP ${hpBefore} -> ${hp_after_reaction}`,
    risk_label: hp_without_reaction <= 0 && hp_after_reaction > 0
      ? '可避免倒地'
      : hp_after_reaction <= 0
        ? '仍可能倒地'
        : '',
    hp_preview: `不反应 HP ${hpBefore} -> ${hp_without_reaction}；使用后 HP ${hpBefore} -> ${hp_after_reaction}`,
  }
}

export function getReactionPromptContext(prompt = {}) {
  if (prompt.trigger === 'area_shared_damage') {
    return `${prompt.attacker_name || '原施法者'} 的${prompt.spell_name || '范围法术'}共享伤害骰为 ${prompt.damage_roll_before ?? '?'}，尚未造成伤害。切割之语降低这一次共享骰，多位诗人的减值取最大；各自消耗的反应与吟游激励不会退还。`
  }
  if (prompt.trigger === 'hazard_absorb') {
    return prompt.context || `${prompt.hazard_label || '环境危险'}有待结算的伤害，选择反应后继续。`
  }
  if (prompt.cancelled_action === 'spell_hit' && prompt.cancellation_reason === 'participant_absent') {
    return '参与者已离场，本次法术不再造成伤害。保留原骰点与已付施法资源，不消耗护盾术。'
  }
  if (prompt.cancelled_action === 'concentration' && ['participant_absent', 'concentration_replaced'].includes(prompt.cancellation_reason) && prompt.ray_progress) {
    return `第 ${prompt.ray_progress.current}/${prompt.ray_progress.total} 束射线的 ${prompt.applied_damage} 点伤害已结算。旧专注已结束，关闭此等待不消耗不屈，也不会结束当前专注。`
  }
  if (prompt.cancelled_action === 'concentration' && prompt.cancellation_reason === 'concentration_replaced') {
    return prompt.context || '原专注已结束或被替换。关闭旧豁免，保留已结算伤害，不消耗不屈，也不会结束当前专注。'
  }
  if (prompt.cancelled_action === 'ray_spell' && prompt.cancellation_reason === 'participant_absent') {
    return '参与者已离场，本束射线不造成伤害。保留原骰点、此前伤害与已付法术位，不消耗防御资源。'
  }
  if (prompt.damage_source === 'spell' && prompt.resolution_stage === 'after_damage' && prompt.ray_progress) {
    return `${prompt.attacker_name || '施法者'} 的${prompt.spell_name || '法术'}第 ${prompt.ray_progress.current}/${prompt.ray_progress.total} 束已造成 ${prompt.incoming_damage} 点伤害。可选择受伤后的反应；选择完成后继续剩余射线，这次伤害不会重复结算。`
  }
  if (prompt.trigger === 'failed_saving_throw' && prompt.damage_applied && prompt.ray_progress) {
    return `第 ${prompt.ray_progress.current}/${prompt.ray_progress.total} 束射线的 ${prompt.applied_damage} 点伤害已结算。${prompt.context || '专注豁免失败，可选择使用不屈。'}选择完成后继续剩余射线；重掷不会撤销这次伤害。`
  }
  if (prompt.damage_source === 'spell' && prompt.resolution_stage === 'before_damage') {
    const ray = prompt.ray_progress ? `第 ${prompt.ray_progress.current}/${prompt.ray_progress.total} 束` : ''
    return `${prompt.attacker_name || '施法者'} 的${prompt.spell_name || '法术'}${ray}已命中，掷出 ${prompt.incoming_damage} 点伤害；不使用反应时承受 ${prompt.damage_without_reaction ?? prompt.incoming_damage} 点。尚未扣血，选择伤害减免后继续结算。`
  }
  if (prompt.trigger === 'magic_missile') {
    return `${prompt.attacker_name || '施法者'} 的魔法飞弹以你为目标；可施放护盾术抵消这些飞弹，尚未掷伤害骰。`
  }
  if (prompt.damage_source === 'armor_of_agathys' && prompt.resolution_stage === 'before_damage') {
    return `${prompt.attacker_name || '对方'} 的寒冰护甲触发 ${prompt.incoming_damage} 点固定冷冻反伤；不使用反应时承受 ${prompt.damage_without_reaction ?? prompt.incoming_damage} 点，尚未扣除这次反伤。`
  }
  if (prompt.damage_source === 'hellish_rebuke' && prompt.resolution_stage === 'before_damage') {
    return `${prompt.attacker_name || '对方'} 的地狱斥责在豁免后造成 ${prompt.incoming_damage} 点火焰伤害；不使用反应时承受 ${prompt.damage_without_reaction ?? prompt.incoming_damage} 点，尚未扣除这次伤害。`
  }
  if (prompt.context) return prompt.context
  if (prompt.resolution_stage === 'before_hit_confirmation') {
    return `${prompt.attacker_name || '攻击者'} 的攻击已达到你的 AC；选择是否施放护盾术，尚未掷伤害骰。`
  }
  if ((prompt.trigger === 'spell_save' || prompt.trigger === 'bardic_spell_save') && prompt.spell_name) {
    const save = prompt.save_ability ? `${String(prompt.save_ability).toUpperCase()} save` : 'saving throw'
    const dc = prompt.save_dc !== undefined && prompt.save_dc !== null ? ` DC${prompt.save_dc}` : ''
    return `${prompt.caster_name || 'Caster'}'s ${prompt.spell_name} forces a ${save}${dc}`
  }
  if (prompt.trigger === 'spell_cast' && prompt.spell_name) {
    return `${prompt.attacker_name || prompt.caster_name || '敌人'} 正在施放 ${prompt.spell_name}`
  }
  if (prompt.incoming_damage !== undefined) {
    if (prompt.resolution_stage === 'after_damage') {
      const source = prompt.damage_source === 'armor_of_agathys' ? '寒冰护甲反伤'
        : prompt.damage_source === 'hellish_rebuke' ? '地狱斥责' : '攻击'
      return `${prompt.attacker_name || '敌人'} 的${source}已造成 ${prompt.incoming_damage} 点伤害，可选择受伤后的反应`
    }
    if (prompt.damage_basis === 'raw_v1') {
      if (toNumber(prompt.damage_without_reaction) === null) {
        return `${prompt.attacker_name || '敌人'} 的攻击掷出 ${prompt.incoming_damage} 点伤害；尚待抗性结算`
      }
      return `${prompt.attacker_name || '敌人'} 的攻击掷出 ${prompt.incoming_damage} 点伤害；不使用反应时，抗性结算后为 ${prompt.damage_without_reaction} 点`
    }
    return `${prompt.attacker_name || '敌人'} 的攻击造成 ${prompt.incoming_damage} 点待处理伤害`
  }
  return '选择反应'
}

export function isCounterspellCheck(type) {
  return type === 'bardic_counterspell_check' || type === 'cutting_words_counterspell_check'
}

export function formatCounterspellCheckRoll(check) {
  if (!Number.isInteger(check?.d20) || !Number.isInteger(check.total)) return ''
  const rolled = check.rolls?.length > 1 ? `d20 ${check.rolls.join('、')}，取 ${check.d20}` : `d20 ${check.d20}`
  return `${rolled} · 检定总值 ${check.total}`
}

export function formatCounterspellCheckResult(check) {
  if (!Array.isArray(check?.cutting_words) || !Number.isInteger(check.cutting_words_reduction)
      || !Number.isInteger(check.total) || !Number.isInteger(check.dc)) return ''
  const inspiration = check.bardic_inspiration?.roll ?? 0
  const reduction = check.cutting_words_reduction
  const original = check.total - inspiration + reduction
  const bonus = inspiration ? ` + 诗人激励 ${inspiration}` : ''
  const rolls = check.cutting_words.map(({ roll }) => roll).join('、')
  const penalty = reduction ? ` − 切割之语 ${reduction}${check.cutting_words.length > 1 ? `（${rolls} 取最大）` : ''}` : ' · 未使用切割之语'
  return `反制检定 ${original}${bonus}${penalty} · 总值 ${check.total}／DC ${check.dc} · ${check.success ? '成功' : '失败'}`
}

export function getReactionPromptMeta(prompt = {}) {
  if (isCounterspellCheck(prompt.trigger)) {
    const roll = formatCounterspellCheckRoll(prompt.check_roll)
    return roll ? [roll] : []
  }
  if (prompt.trigger === 'area_shared_damage') return ['共享伤害骰 · 尚未扣血']
  if (prompt.trigger === 'fall_damage') return ['坠落伤害尚未结算']
  const items = []
  if (prompt.trigger === 'hazard_absorb' && !prompt.cancelled_action) items.push('环境伤害 · 尚未扣血')
  if (prompt.trigger === 'magic_missile') items.push('魔法飞弹 · 无攻击检定')
  if (prompt.resolution_stage === 'before_attack') items.push('尚未掷攻击骰')
  if (prompt.is_attack !== false && prompt.attack_roll !== undefined && prompt.player_ac !== undefined) {
    items.push(`攻击 ${prompt.attack_roll} vs AC${prompt.player_ac}`)
  }
  if (prompt.resolution_stage === 'before_hit_confirmation') return [...items, '尚未掷伤害骰']
  if (prompt.incoming_damage !== undefined) {
    items.push(`伤害 ${prompt.incoming_damage}`)
  }
  const hpBefore = toNumber(prompt.target_hp_before_damage ?? prompt.hp_before)
  const incoming = toNumber(prompt.damage_without_reaction ?? prompt.incoming_damage)
  if (hpBefore !== null && incoming !== null) {
    const buffer = Math.max(0, toNumber(prompt.target_temporary_hp_before_damage) || 0)
      + Math.max(0, toNumber(prompt.target_wild_shape_hp_before_damage) || 0)
    const hpAfter = prompt.resolution_stage === 'after_damage'
      ? toNumber(prompt.target_hp_after_damage)
      : Math.max(0, hpBefore - Math.max(0, incoming - buffer))
    if (hpAfter !== null) items.push(`HP ${hpBefore} -> ${hpAfter}`)
  }
  if (prompt.spell_level !== undefined && prompt.spell_name) {
    items.push(`${prompt.spell_name} ${prompt.spell_level}环`)
  }
  if (prompt.save_ability) {
    const dc = prompt.save_dc !== undefined && prompt.save_dc !== null ? ` DC${prompt.save_dc}` : ''
    items.push(`${String(prompt.save_ability).toUpperCase()} save${dc}`)
  }
  if (prompt.die) {
    items.push(`Bardic ${prompt.die}`)
  }
  return items
}
