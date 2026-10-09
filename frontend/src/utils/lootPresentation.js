export function visibleLootItems(pool) {
  return Array.isArray(pool?.items) ? pool.items.filter(item => {
    if (!item) return false
    if (item.status === 'claimed') return true
    if (item.status !== 'available') return false
    if (item.discovered || item.revealed || item.public) return true
    return !['key_rewards', 'magic_items'].includes(String(item.source || ''))
  }) : []
}
