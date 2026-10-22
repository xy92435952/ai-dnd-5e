// Display only: the server independently chooses and rolls the damage dice.
export function spellDamageDice(spell = {}, caster = {}) {
  const base = spell.damage_dice || spell.damage || ''
  if (spell.level !== 0 || spell.type !== 'damage' || spell.cantrip_scaling === 'beams') return base
  const level = Math.max(1, Number(caster?.level) || 1)
  const choices = Object.entries(spell.cantrip_scale || {})
    .filter(([threshold]) => Number(threshold) <= level)
    .sort(([a], [b]) => Number(b) - Number(a))
  return choices[0]?.[1] || base
}
