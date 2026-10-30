export function allowedSpellBooks(policy) {
  return policy?.allowed_books || ['PHB2014', 'XGE']
}

export function spellSourceAllowed(name, catalog = {}, policy) {
  const identity = catalog[name]
  // This policy covers audited Wizard 0-4 identities. Absence does not certify
  // PHB membership; other spell sources retain their existing eligibility.
  return !identity || identity.books.some(book => allowedSpellBooks(policy).includes(book))
}

export function filterFeatSpellSources(options = {}, catalog, policy) {
  if (!catalog || Object.keys(catalog).length === 0) return options
  const allowed = spell => spellSourceAllowed(typeof spell === 'string' ? spell : spell.name, catalog, policy)
  return Object.fromEntries(Object.entries(options).map(([name, choices]) => [name, {
    ...choices, cantrips: (choices.cantrips || []).filter(allowed), spells: (choices.spells || []).filter(allowed),
  }]))
}
