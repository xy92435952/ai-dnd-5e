const DIFFICULT_TERRAIN = new Set(['difficult', 'difficult_terrain'])

export function getTerrainOverlayDetails(gridData = {}) {
  const details = {}
  const layers = gridData?._terrain_overlays
  for (const layer of Array.isArray(layers) ? layers : []) {
    if (layer?.effect !== 'ice_storm' || !Array.isArray(layer.cells)
      || !Number.isFinite(layer.min_z) || !Number.isFinite(layer.max_z)) continue
    for (const key of layer.cells) {
      if (typeof key !== 'string' || !/^\d+_\d+$/.test(key)) continue
      ;(details[key] ||= []).push({ min_z: layer.min_z, max_z: layer.max_z, label: '冰雹' })
    }
  }
  return details
}

export function difficultTerrainDetail(key, { terrainDetails, gridData, z = 0 } = {}) {
  const detail = readTerrainDetail(key, terrainDetails, gridData)
  if (!detail?.overlayOnly && DIFFICULT_TERRAIN.has(normalizeTerrain(detail?.terrain))) return detail
  const layers = detail?.difficultOverlays || getTerrainOverlayDetails(gridData)[key] || []
  const active = layers.find(layer => Number.isFinite(z) && layer.min_z <= z && z <= layer.max_z)
  return active ? { key, terrain: 'difficult', label: active.label } : null
}

export function readyMovementTurnState(turnState = {}, actor = {}) {
  // A preview only: the server revalidates actual speed when Ready triggers.
  const base = turnState.base_movement_max ?? Math.floor(Number(actor?.derived?.base_speed ?? 30) / 5)
  return { ...turnState, movement_used: 0, movement_max: base, base_movement_max: base }
}

export function buildMovementPathCells(from = null, to = null) {
  const ax = readInteger(from?.x)
  const ay = readInteger(from?.y)
  const tx = readInteger(to?.x)
  const ty = readInteger(to?.y)
  if ([ax, ay, tx, ty].some(value => value == null)) return []

  const dx = tx - ax
  const dy = ty - ay
  const steps = Math.max(Math.abs(dx), Math.abs(dy))
  if (steps <= 0) return []

  const cells = []
  const seen = new Set()
  for (let index = 1; index <= steps; index += 1) {
    const cx = ax + Math.round(dx * index / steps)
    const cy = ay + Math.round(dy * index / steps)
    const key = `${cx}_${cy}`
    if (seen.has(key)) continue
    seen.add(key)
    cells.push({ key, cell: key, x: cx, y: cy })
  }
  return cells
}

export function buildDifficultTerrainMovePreview({
  actorPosition = null,
  destination = null,
  terrainDetails = null,
  gridData = null,
  turnState = {},
  reservedMovementCost = 0,
  baseMovementCost = null,
} = {}) {
  const path = buildMovementPathCells(actorPosition, destination)
  if (!path.length) return null

  const difficultCells = path
    .map(cell => ({ ...cell, detail: difficultTerrainDetail(cell.key,
      { terrainDetails, gridData, z: destination?.z ?? actorPosition?.z ?? 0 }) }))
    .filter(cell => cell.detail)

  if (!difficultCells.length) return null

  const steps = path.length
  const baseCost = readMovementNumber(baseMovementCost, steps)
  const ignoresDifficultTerrain = Boolean(
    turnState?.mobile_ignores_difficult_terrain || turnState?.mobileIgnoresDifficultTerrain,
  )
  const difficultExtra = ignoresDifficultTerrain ? 0 : difficultCells.length
  const movementCost = baseCost + difficultExtra
  const movementMax = readMovementNumber(turnState?.movement_max, 6)
  const movementUsed = readMovementNumber(turnState?.movement_used, 0)
  const reserved = readMovementNumber(reservedMovementCost, 0)
  const remaining = Math.max(0, movementMax - movementUsed)
  const effectiveRemaining = Math.max(0, remaining - reserved)
  const labelText = difficultCells
    .map(cell => cell.detail?.label || cell.key)
    .filter(Boolean)
    .slice(0, 2)
    .join('、')
  const suffix = difficultCells.length > 2 ? ` 等 ${difficultCells.length} 格` : ''
  const remainingNotice = reserved > 0
    ? `起身后剩余 ${effectiveRemaining} 格`
    : `剩余 ${effectiveRemaining} 格`
  const blockedRemaining = reserved > 0
    ? `起身后剩余 ${effectiveRemaining} 格`
    : `当前剩余 ${effectiveRemaining} 格`
  const notice = ignoresDifficultTerrain
    ? `Mobile Dash 忽略困难地形额外消耗，此移动消耗 ${movementCost} 格（${remainingNotice}）`
    : `困难地形${labelText ? ` ${labelText}${suffix}` : ''}：每格额外消耗 1 格，此移动消耗 ${movementCost} 格（${remainingNotice}）`
  const blockedReason = movementCost > effectiveRemaining
    ? (ignoresDifficultTerrain
      ? `移动需要 ${movementCost} 格移动力，${blockedRemaining}`
      : `困难地形需要 ${movementCost} 格移动力，${blockedRemaining}`)
    : ''

  return {
    type: 'difficult_terrain',
    steps,
    baseCost,
    difficultExtra,
    ignoresDifficultTerrain,
    movementCost,
    remaining,
    effectiveRemaining,
    cells: difficultCells.map(cell => ({
      key: cell.key,
      terrain: normalizeTerrain(cell.detail?.terrain),
      label: cell.detail?.label || cell.key,
      extraCost: ignoresDifficultTerrain ? 0 : 1,
    })),
    notice,
    blockedReason,
  }
}

function readTerrainDetail(key, terrainDetails, gridData) {
  const detail = terrainDetails?.[key]
  if (detail) return detail
  return buildTerrainDetail(key, gridData?.[key])
}

function buildTerrainDetail(key, value) {
  const terrain = getTerrainKind(value)
  if (!terrain) return null
  const data = value && typeof value === 'object' ? value : {}
  return {
    key,
    terrain,
    label: data.name || data.label || data.title || terrainLabel(terrain),
  }
}

function getTerrainKind(value) {
  if (typeof value === 'string') return normalizeTerrain(value)
  if (!value || typeof value !== 'object') return ''
  if (value.hazard === true) return 'hazard'
  if (value.objective === true) return 'objective'
  const raw = value.terrain || value.type || value.kind || value.category || ''
  if (raw) return normalizeTerrain(raw)
  if (value.cover || value.cover_bonus || value.cover_level) return 'cover'
  return ''
}

function terrainLabel(terrain) {
  return DIFFICULT_TERRAIN.has(terrain) ? '困难地形' : terrain || '地形'
}

function normalizeTerrain(value) {
  return String(value || '').trim().toLowerCase().replace(/[-\s]+/g, '_')
}

function readMovementNumber(value, fallback) {
  if (value === null || value === undefined || value === '') return fallback
  const numeric = Number(value)
  return Number.isFinite(numeric) ? Math.max(0, numeric) : fallback
}

function readInteger(value) {
  const numeric = Number(value)
  return Number.isFinite(numeric) ? Math.trunc(numeric) : null
}
