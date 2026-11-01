import { spellReferencesForOptions } from './spellReferences'
import { spellSourceAllowed } from './spellSources'

export function magicalSecretsPlan(character, options, selections, { level, policy, adoptExisting = false, exclude = [] } = {}) {
  const rules = options?.magical_secrets_rules
  const active = Boolean(rules && ['Bard', '吟游诗人'].includes(character?.char_class))
  const references = spellReferencesForOptions(options || {}, character || {})
  const known = new Set([...(character?.known_spells || []), ...(character?.cantrips || []), ...exclude].map(references.canonical))
  const bookPolicy = policy || character?.spell_source_policy || options?.spell_source_default
  const granted = character?.derived?.magical_secrets?.grants || []
  const alreadyGranted = new Set(granted.flatMap(group => group.selected || []).map(spell => spell.spell_id))
  const groups = Object.entries(active ? rules.grants || {} : {})
    .filter(([id, grant]) => (level ?? character?.level ?? 1) >= grant.level && (id !== 'lore_6' || character?.subclass === 'Lore'))
    .map(([id, grant]) => {
      const saved = granted.find(row => row.id === id)?.selected || []
      const selected = saved.length || !Object.hasOwn(selections || {}, id) ? null : selections[id]
      const choices = (rules.spells || []).filter(spell => spell.level <= grant.max_spell_level
        && !alreadyGranted.has(spell.spell_id)
        && spellSourceAllowed(spell.name, options?.spell_source_catalog, bookPolicy)
        && (adoptExisting || !known.has(spell.name)))
      return { ...grant, id, saved, selected, options: choices,
        label: id === 'lore_6' ? '知识学院 · 6级额外魔法奥秘' : `魔法奥秘 · ${grant.level}级` }
    })
  const selected = Object.fromEntries(groups.filter(group => group.selected !== null).map(group => [group.id, group.selected]))
  const values = Object.values(selected).flat().map(references.canonical)
  const valid = !active || (new Set(values).size === values.length && groups.every(group => group.selected === null
    || (Array.isArray(group.selected) && group.selected.length === 2
      && group.selected.every(name => group.options.some(spell => spell.name === references.canonical(name))))))
  return { active, groups, selected, valid, hasSelection: Object.keys(selected).length > 0,
    error: valid ? '' : '请为已启用的每组选择两个不同的合法法术，并避免与其他学习选择重复。' }
}
