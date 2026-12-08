import spriteIndex from '../data/spriteCatalog.json'
import { classKey } from '../components/Crests'

export const CLASS_EMBLEMS = [
  ['fighter', '战士'], ['wizard', '法师'], ['cleric', '牧师'], ['rogue', '游荡者'],
  ['paladin', '圣武士'], ['ranger', '游侠'], ['barbarian', '野蛮人'], ['bard', '吟游诗人'],
  ['druid', '德鲁伊'], ['sorcerer', '术士'], ['warlock', '邪术师'], ['monk', '武僧'],
]

// Only explicit public sprite keys or recognized classes select artwork.
// Never infer an enemy's identity from a name, hidden stat block, or description.
export function entityVisual(entity = {}) {
  const candidate = String(entity?.sprite || '')
  const explicitSprite = Object.hasOwn(spriteIndex.sprites, candidate) ? candidate : null
  const crest = entity?.is_enemy ? 'enemy' : classKey(entity?.char_class, 'unknown')
  const classSprite = Object.hasOwn(spriteIndex.sprites, crest) ? crest : null
  return { crest, sprite: explicitSprite || (entity?.is_enemy ? null : classSprite) }
}

// A/E labels are shared by every combat surface and independent of turn order.
// They are derived only from the public roster and never persisted as game state.
export function buildCombatTokenLabels(entities = {}) {
  const counts = { A: 0, E: 0 }
  return Object.fromEntries(Object.keys(entities || {}).sort().filter(id => entities[id]).map(id => {
    const side = entities[id].is_enemy ? 'E' : 'A'
    return [id, `${side}${++counts[side]}`]
  }))
}

export function tokenLifeLabel(lifeState) {
  return ({ dying: '濒死', stable: '稳定', dead: '已倒下', unconscious: '已击晕', surrendered: '已投降' })[lifeState] || ''
}
