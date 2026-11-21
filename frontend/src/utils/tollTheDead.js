import { spellDamageDice } from './cantripScaling'

export function isTollTheDead(spell = {}) {
  if (spell.rules_version && spell.rules_version !== '5e_2014') return false
  return (spell.spell_id || spell.identity?.spell_id) === '5e_2014:spell:toll-the-dead'
    || [spell.name, spell.name_en, spell.spell_name].some(name =>
      ['toll the dead', '法力打击'].includes(String(name || '').trim().toLowerCase()))
}

// A choice explanation, not a prediction using potentially hidden target HP.
export function tollDamagePreview(spell, caster) {
  const normal = spellDamageDice(spell, caster)
  const match = /^([1-4])d8$/.exec(normal)
  return match ? `${normal}（满生命）／${match[1]}d12（生命值未满）` : normal
}

export function savedTollRoll(dice) {
  const layers = [dice, dice?.dice, dice?.dice_detail].filter(Boolean)
  if (!layers.some(isTollTheDead)) return null
  for (const layer of layers) {
    const roll = layer.base_roll
    const match = /^([1-4])d(8|12)$/.exec(roll?.notation || '')
    if (match && Array.isArray(roll.rolls) && roll.rolls.length === Number(match[1])
      && roll.rolls.every(value => Number.isInteger(value) && value >= 1 && value <= Number(match[2]))
      && Number.isFinite(roll.total)) return roll
  }
  return null
}
