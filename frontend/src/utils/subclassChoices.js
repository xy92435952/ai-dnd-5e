export function availableSubclassChoices(catalog, classKey, subclass, level, existing = {}, fightingStyle = '') {
  return Object.entries(catalog?.[classKey]?.[subclass] || {})
    .filter(([key, definition]) => definition.level <= level && !(key in existing))
    .map(([key, definition]) => {
      if (key !== 'additional_fighting_style') return [key, definition]
      const options = definition.options.filter(option => option.id !== fightingStyle)
      return [key, { ...definition, options, default: options.find(option => option.id === definition.default)?.id || options[0]?.id }]
    })
}
