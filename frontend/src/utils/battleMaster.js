export function creationManeuverPlan(classKey, form = {}, options = {}) {
  const active = classKey === 'Fighter' && form.subclass === 'Battle Master' && Number(form.level) >= 3
  const table = options.battle_master_maneuvers_known_by_level || { 3: 3, 7: 5, 10: 7, 15: 9 }
  const count = active ? Math.max(0, ...Object.entries(table)
    .filter(([level]) => Number(level) <= Number(form.level)).map(([, value]) => Number(value))) : 0
  const choices = Object.entries(options.maneuvers || {}).map(([id, value]) => ({ id, ...value }))
  const ids = choices.map(choice => choice.id)
  const selected = active ? [...new Set(form.maneuver_choices ?? ids.slice(0, count))]
    .filter(id => ids.includes(id)).slice(0, count) : []
  return { active, count, choices, selected, valid: !active || selected.length === count }
}
