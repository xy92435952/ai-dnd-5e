export const legacyMetamagic = ['quickened', 'extended']
export const metamagicCosts = { quickened: 2, extended: 1, subtle: 1, distant: 1 }

function is2014CureWounds(spell) {
  if (spell?.identity?.spell_id) return spell.identity.spell_id === '5e_2014:spell:cure-wounds'
  return (spell?.name_en === 'Cure Wounds' || spell?.name === '治愈创伤')
    && (spell.rules_version ?? '5e_2014') === '5e_2014'
}

export function supportsDistantSpell(spell) {
  return is2014CureWounds(spell)
}

export function supportsTwinnedSpell(spell) {
  return is2014CureWounds(spell)
}

export function metamagicPointCost(choice, level) {
  return choice === 'twinned' ? Math.max(1, level) : metamagicCosts[choice] || 0
}

export function withMetamagicRange(spell, choice) {
  return choice === 'distant' && supportsDistantSpell(spell) ? { ...spell, range: 6 } : spell
}

export function availableSorceryPoints(character) {
  return character?.class_resources?.sorcery_points ?? (character?.level || 0)
}

export function metamagicCapacity(classKey, level) {
  return ['Sorcerer', '术士'].includes(classKey) && level >= 3 ? 2 + Number(level >= 10) + Number(level >= 17) : 0
}

export function knownMetamagic(character) {
  if (!metamagicCapacity(character?.char_class, character?.level)) return []
  const value = character?.class_resources?.metamagic_known ?? legacyMetamagic
  return Array.isArray(value) ? value : []
}

export function subtleMetamagicReason(character) {
  if (!knownMetamagic(character).includes('subtle')) return '尚未学会精妙法术'
  return availableSorceryPoints(character) < metamagicCosts.subtle ? '术法点不足' : ''
}

export function supportsSubtleSpellReaction(reactionType) {
  return ['counterspell', 'shield', 'absorb_elements', 'feather_fall', 'hellish_rebuke'].includes(reactionType)
}

export function spellReactionMetamagic(reactionType, choice) {
  return supportsSubtleSpellReaction(reactionType) && choice.metamagic === 'subtle'
    ? { metamagic: choice.metamagic } : {}
}

export function metamagicPlan(classKey, level, selected, known = []) {
  const capacity = metamagicCapacity(classKey, level)
  const values = capacity ? (selected ?? (known.length ? known : legacyMetamagic)) : []
  return { capacity, known, selected: values,
    valid: !capacity || values.length === capacity && new Set(values).size === capacity && known.every(id => values.includes(id)) }
}
