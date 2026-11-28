const PREFIX = 'combat-reaction:'

export function combatReactionStorageKey(userId, sessionId, combatId) {
  if (!userId || !sessionId || !combatId) return null
  return PREFIX + [userId, sessionId, combatId].map(encodeURIComponent).join(':')
}

export function clearCombatReactionJournal() {
  try {
    for (let i = sessionStorage.length - 1; i >= 0; i -= 1) {
      const key = sessionStorage.key(i)
      if (key?.startsWith(PREFIX)) sessionStorage.removeItem(key)
    }
  } catch { /* Storage can be unavailable. Unowned entries are never read. */ }
}
