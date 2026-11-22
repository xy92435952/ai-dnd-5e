import { buildMovementPathCells } from './movementCost'

const SOLID = new Set(['wall', 'blocking', 'blocker', 'opaque', 'total_cover'])

export function hasIceStormCylinder(spell) {
  return spell?.name_en === 'Ice Storm' && spell.area_shape === 'cylinder'
}

function validPosition(point) {
  const z = point?.z === undefined ? 0 : point.z
  return point && Number.isInteger(point.x) && point.x >= 0 && point.x < 20
    && Number.isInteger(point.y) && point.y >= 0 && point.y < 12
    && Number.isFinite(z) && z >= 0 && z <= 10000
}

export function containsIceStormPoint(center, point) {
  return isWithinIceStormHeight(point)
    && (point.x - center.x) ** 2 + (point.y - center.y) ** 2 <= 16
}

export function isWithinIceStormHeight(point) {
  return Boolean(validPosition(point) && (point.z ?? 0) <= 40)
}
export function parseIceStormCenter(key) {
  if (typeof key !== 'string' || !/^\d+_\d+(?:_(?:0|40))?$/.test(key)) return null
  const [x, y, z = 0] = key.split('_').map(Number)
  const point = { x, y, z }
  return validPosition(point) ? point : null
}

export function previewIceStormShape(key, origin, grid = {}) {
  const requested = parseIceStormCenter(key)
  if (!requested || !validPosition(origin)) return null
  if (Math.max(Math.abs(origin.x - requested.x) * 5, Math.abs(origin.y - requested.y) * 5,
    Math.abs((origin.z ?? 0) - requested.z)) > 300) return null
  const solidAt = (x, y) => {
    const terrain = grid?.[`${x}_${y}`]
    if (terrain?.hazard === true || terrain?.objective === true) return false
    const kind = typeof terrain === 'string' ? terrain : terrain?.terrain || terrain?.type || terrain?.kind || terrain?.category
    return SOLID.has(String(kind || '').trim().toLowerCase().replace(/[-\s]/g, '_'))
  }
  if (solidAt(origin.x, origin.y)) return null
  let center = { x: origin.x, y: origin.y, z: requested.z }
  for (const cell of buildMovementPathCells(origin, requested)) {
    if (solidAt(cell.x, cell.y)) break
    center = { x: cell.x, y: cell.y, z: requested.z }
  }
  const cells = new Set()
  for (let x = Math.max(0, center.x - 4); x <= Math.min(19, center.x + 4); x += 1) {
    for (let y = Math.max(0, center.y - 4); y <= Math.min(11, center.y + 4); y += 1) {
      const point = { x, y }
      if (containsIceStormPoint(center, point)
        && !buildMovementPathCells(center, point).some(cell => solidAt(cell.x, cell.y))) {
        cells.add(`${x}_${y}`)
      }
    }
  }
  return { center, cells, intercepted: center.x !== requested.x || center.y !== requested.y }
}
