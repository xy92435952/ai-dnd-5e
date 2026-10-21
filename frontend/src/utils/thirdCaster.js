function progressionValue(table, level, fallback = 0) {
  return Object.entries(table || {}).sort(([a], [b]) => Number(b) - Number(a))
    .find(([threshold]) => Number(threshold) <= level)?.[1] ?? fallback
}

export function thirdCasterPlan(options, classKey, subclass, level) {
  const rules = options?.third_caster_rules?.[classKey]
  if (!rules || level < 3 || rules.subclass !== subclass) return null
  const slots = progressionValue(rules.slots_by_level, level, {})
  return { ...rules, knownCount: progressionValue(rules.known_by_level, level),
    cantripCount: progressionValue(rules.cantrips_by_level, level),
    unrestrictedCount: rules.unrestricted_levels.filter(threshold => threshold <= level).length,
    maxSpellLevel: Object.keys(slots).length }
}

export function schoolAllowed(plan, details, name) {
  return plan.schools.includes(details.find(spell => spell.name === name)?.school)
}

export function unrestrictedSelection(plan, names = [], details = [], requested = []) {
  if (!plan) return { names: [], error: '' }
  const explicit = [...new Set((requested || []).filter(name => names.includes(name)))]
  const required = names.filter(name => !schoolAllowed(plan, details, name))
  const chosen = [...new Set([...explicit, ...required])]
  return { names: [...new Set([...chosen, ...names])].slice(0, plan.unrestrictedCount),
    error: chosen.length > plan.unrestrictedCount
      ? `本次最多 ${plan.unrestrictedCount} 个不限学派名额，其余法术须来自 ${plan.schools.join(' / ')}。` : '' }
}
