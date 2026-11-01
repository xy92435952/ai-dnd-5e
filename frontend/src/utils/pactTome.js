import { spellSourceAllowed } from './spellSources'

export function pactTomePlan(charClass, level, selected, options, policy) {
  const rules = options?.pact_tome_rules
  const active = Boolean(rules && ['Warlock', '邪术师'].includes(charClass) && level >= rules.level)
  const choices = (rules?.cantrips || []).filter(name => spellSourceAllowed(name, options?.spell_source_catalog, policy))
  const values = selected ?? null
  return { active, options: choices, selected: values, unavailable: rules?.unavailable || {},
    valid: !active || values === null || (values.length === 3 && new Set(values).size === 3 && values.every(name => choices.includes(name))) }
}
