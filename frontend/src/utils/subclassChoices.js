export function availableSubclassChoices(catalog, classKey, subclass, level, existing = {}) {
  return Object.entries(catalog?.[classKey]?.[subclass] || {})
    .filter(([key, definition]) => definition.level <= level && !(key in existing))
}
