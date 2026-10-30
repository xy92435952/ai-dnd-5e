// Read-only spell identity projection. Requests and persisted names remain owned
// by their original commands; resolving a label never grants spell access.
function key(value) {
  return String(value || '').replaceAll('’', "'").trim().replace(/\s+/g, ' ').toLowerCase()
}

export function createSpellReferences({ spells = [], catalog = {}, record = null } = {}) {
  const names = new Map()
  const byId = new Map()
  const aliases = new Map()
  let error = ''
  const entries = new Map(Object.entries(catalog).map(([name, identity]) => [name, { name, identity }]))
  for (const spell of spells) {
    const entry = typeof spell === 'string' ? { name: spell } : spell
    if (entry?.name) entries.set(entry.name, { ...entries.get(entry.name), ...entry })
  }
  function bind(alias, name) {
    if (!alias) return
    const previous = aliases.get(key(alias))
    if (previous && previous !== name) error = '法术名称存在冲突，请先核实角色记录。'
    else aliases.set(key(alias), name)
  }
  for (const [name, spell] of entries) {
    const identity = spell.identity
    const id = identity?.rules_version === '5e_2014' && (!spell.rules_version || spell.rules_version === '5e_2014')
      ? identity.spell_id : null
    names.set(name, { name, id })
    bind(name, name)
    bind(spell.name_en, name)
    if (id) {
      if (byId.has(id) && byId.get(id) !== name) error = '同一法术存在多个目录条目，请先核实。'
      byId.set(id, name)
      for (const alias of [id, identity.canonical_name, ...(identity.aliases || [])]) bind(alias, name)
    }
  }
  if (record != null) {
    if (record.version !== 1 || !record.bindings || typeof record.bindings !== 'object' || Array.isArray(record.bindings)) {
      error = '角色的法术身份记录无法读取，请先核实存档。'
    } else {
      for (const [alias, id] of Object.entries(record.bindings)) {
        const existing = names.get(aliases.get(key(alias)))
        if (typeof id !== 'string' || !id.startsWith('5e_2014:spell:')
            || (existing && existing.id !== id)) {
          error = '旧法术名称与保存的身份冲突，请先核实存档。'
        } else if (byId.has(id)) bind(alias, byId.get(id))
      }
    }
  }
  const resolve = value => names.get(aliases.get(key(value))) || null
  const canonical = value => resolve(value)?.name || value
  function issues(values = []) {
    if (error) return [error]
    if (!entries.size) return [] // Catalog has not loaded yet.
    const seen = new Set()
    const result = []
    for (const value of values) {
      const found = resolve(value)
      if (!found) result.push(`「${value}」暂无可用法术资料，原记录已保留。`)
      else if (seen.has(found.name)) result.push(`「${value}」与另一条记录是同一法术，请先核实。`)
      else seen.add(found.name)
    }
    return result
  }
  return { canonical, resolve, issues, error, ready: entries.size > 0 }
}

export function spellReferencesForOptions(options = {}, character = {}) {
  function spellEntries(value) {
    if (typeof value === 'string' || value?.name) return [value]
    return value && typeof value === 'object' ? Object.values(value).flatMap(spellEntries) : []
  }
  const details = spellEntries([options.class_spells, options.class_spell_details, options.subclass_bonus_spell_details])
  const cantrips = Object.values(options.class_cantrips || {}).flat()
  return createSpellReferences({ spells: [...details, ...cantrips], catalog: options.spell_source_catalog,
    record: character.class_resources?.spell_identity_record })
}
