import { resolveMiniatureSpec } from './miniaturePresetResolver'
import { buildLongJumpPreview } from './jumpRules'
import { difficultTerrainDetail } from './movementCost'
import {
  burningHandsDirection, getCombatLifeState, inColorSprayCone, isCombatEntityDead,
  isMagicallyAsleep, sphereContains, thunderwaveAimIssue, thunderwaveDirection,
} from './combat'
import { isWithinIceStormHeight } from './iceStorm'
import { buildCombatRuleTags } from './combatRuleTags'
import { defaultPortrait, portraitAsset, WORLD_ART } from './characterArt'
import { isBanished } from './banishment'
import {
  buildConditionFrightenedMoveBlockedReason, buildConditionSpeedLockReason, buildConditionStandUpMoveNotice,
} from './conditionRules'

export const TABLETOP_HEIGHT_PER_FOOT = 0.28 / 5
export const PROP_SYMBOLS = { brazier: '🔥', chandelier: '🕯️', oil_barrel: '🛢️', barricade: '🪵', alarm_bell: '🔔' }
export const PROP_STATE_LABELS = { intact: '完好', triggered: '已触发', spilled: '已洒漏', destroyed: '已破坏', disabled: '已禁用' }
const SOLID_TERRAIN = new Set(['wall', 'blocking', 'blocker', 'opaque', 'total_cover'])
const COVER_TERRAIN = new Set(['cover', 'half_cover', 'three_quarters_cover'])
const FALLBACK_CROP = defaultPortrait().crop
const WORLD_MATCHES = WORLD_ART.map(asset => {
  const key = asset.key?.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  return { asset, key: key ? new RegExp(`(?:^|[^\\p{L}\\p{N}_])${key}(?:$|[^\\p{L}\\p{N}_])`, 'iu') : null }
}).sort((left, right) => (right.asset.label?.length || 0) - (left.asset.label?.length || 0))

export function resolveStandeeArtSpec(entity) {
  if (!entity || entity.portrait?.source === 'emblem') return { kind: 'emblem' }
  let asset = portraitAsset(entity)
  const source = entity.portrait?.source || 'auto'
  if (!asset && source === 'auto'
      && (entity.is_enemy || entity.is_npc || entity.kind === 'npc' || (!entity.is_player && !entity.char_class))) {
    const publicName = String(entity.name || '')
    asset = WORLD_MATCHES.find(({ asset: item, key }) =>
      (item.label?.length >= 2 && publicName.includes(item.label)) || key?.test(publicName))?.asset
  }
  const crop = entity.portrait?.crop || asset?.crop || FALLBACK_CROP
  if (asset?.path) return { kind: 'builtin', assetId: asset.id, url: asset.path, crop }
  if (asset?.upload) return { kind: 'upload', assetId: asset.upload, crop }
  if (asset?.moduleAsset) return { kind: 'module', assetId: asset.moduleAsset, sessionId: asset.sessionId, crop }
  return { kind: 'emblem' }
}

function firstHeight(...heights) {
  const value = heights.find(height => (typeof height === 'number' || (typeof height === 'string' && height.trim()))
    && Number.isFinite(Number(height)))
  return value === undefined ? 0 : Number(value)
}

export function terrainElevation(detail = {}, kind = detail?.terrain) {
  const { z, z_ft, elevation_ft, height_ft, fall_from_z_ft, landing_z_ft } = detail || {}
  const elevationFt = kind === 'drop'
    ? firstHeight(landing_z_ft, z, z_ft, elevation_ft, height_ft)
    : firstHeight(z, z_ft, elevation_ft, height_ft, landing_z_ft, fall_from_z_ft)
  return {
    elevationFt,
    fallFromFt: kind === 'drop' ? Math.max(elevationFt, firstHeight(fall_from_z_ft, z, z_ft, elevation_ft, height_ft, elevationFt)) : null,
    surfaceY: elevationFt * TABLETOP_HEIGHT_PER_FOOT,
  }
}

function readTerrainKind(detail, wall, hazard, objective) {
  const terrain = detail?.terrain
  if (COVER_TERRAIN.has(terrain)) return 'cover'
  if (wall || SOLID_TERRAIN.has(terrain)) return 'wall'
  if (terrain === 'drop') return 'drop'
  if (terrain === 'difficult' || terrain === 'difficult_terrain') return 'difficult'
  if (hazard || terrain === 'hazard') return 'hazard'
  if (objective || terrain === 'objective') return 'objective'
  return 'floor'
}

const toPoint = key => {
  if (!key) return null
  const [x, y, z] = String(key).split(':')[0].split('_').map(Number)
  return Number.isFinite(x) && Number.isFinite(y) ? { x, y, z } : null
}

function deriveVolume(aoeCells, preview, aim, origin) {
  const kind = aoeCells.template || preview?.template
  const point = toPoint(aoeCells.center)
  if (!point || !kind) return null
  const radiusFt = (preview?.radius || 1) * 5
  if (kind === 'sphere' || kind === 'aura') {
    const sphere = aoeCells.spellSphere
    const center = sphere?.point || (preview?.fireballSpreadRule ? { ...point, z: 0 } : point)
    return { kind: 'sphere', center, radiusFt: sphere?.radiusFt || (preview?.fireballSpreadRule ? 20 : radiusFt) }
  }
  if (kind === 'cylinder') return { kind, center: { ...point, z: 0 }, radiusFt: 20, heightFt: 40 }
  if (aoeCells.slowCube) {
    const { point: face, direction: [dx, dy, dz] } = aoeCells.slowCube
    return { kind: 'cube', center: { x: face.x + dx * 4, y: face.y + dy * 4, z: face.z + dz * 20 }, sizeFt: 40 }
  }
  const directionKey = preview?.burningHands || preview?.lightningBolt
    ? burningHandsDirection(origin, aim) : origin && thunderwaveDirection(origin, aim)
  const dir = directionKey?.split('_').map(Number)
  const start = origin && { ...origin, z: firstHeight(origin.z, origin.z_ft) }
  if (kind === 'cube') {
    if (!preview?.thunderwave) return { kind, center: point, sizeFt: (preview?.size || preview?.radius || 1) * 5, grounded: true }
    const offset = preview.faceOffsetFt ?? 0
    if (!dir || thunderwaveAimIssue(origin, aim, offset)) return null
    const norm = Math.hypot(...dir)
    const [x, y] = dir.map(value => value / norm)
    return { kind, sizeFt: 15, yaw: Math.atan2(x, y),
      center: { x: start.x + x * 1.5 - y * offset / 5, y: start.y + y * 1.5 + x * offset / 5, z: start.z + 7.5 } }
  }
  if (!dir || !start || (kind !== 'line' && kind !== 'cone')) return null
  return { kind, origin: start, yaw: Math.atan2(dir[0], dir[1]),
    lengthFt: radiusFt, widthFt: kind === 'line' ? 5 : radiusFt }
}

function buildPathGeometry(origin, path, jumpMode, heightAt) {
  if (!origin || !path.length) return null
  const start = { x: origin.x, y: origin.y,
    surfaceY: firstHeight(origin.z, origin.z_ft, heightAt(origin).elevationFt) * TABLETOP_HEIGHT_PER_FOOT }
  const points = [start, ...path.map(cell => ({ x: cell.x, y: cell.y, surfaceY: heightAt(cell).surfaceY }))]
  const approach = jumpMode === 'running' ? 2 : 0
  if (!jumpMode || path.length <= approach) return { points, jump: null }
  const launch = points[approach], landing = points.at(-1)
  const peak = Math.min(1.25, Math.max(.45, Math.hypot(landing.x - launch.x, landing.y - launch.y) * .15))
  const jump = Array.from({ length: 21 }, (_, index) => {
    const t = index / 20
    return { x: launch.x + (landing.x - launch.x) * t, y: launch.y + (landing.y - launch.y) * t,
      surfaceY: launch.surfaceY + (landing.surfaceY - launch.surfaceY) * t + peak * 4 * t * (1 - t) }
  })
  return { points: points.slice(0, approach + 1), jump }
}

export function buildCombatSceneViewModel({
  viewWidth, viewHeight, cam, terrainDetails = {}, walls = new Set(), hazards = new Set(), objectives = new Set(),
  entityPositions = {}, entities = {}, tokenLabels = {}, miniatureMode = 'hybrid', selectedTarget, prediction, currentTurnCharacterId,
  interactiveProps = [], selectedPropId,
  threatCells = new Set(), aoeCells = { center: null, ring: new Set() },
  moveMode, helpMode, jumpMode, aoePreview, aoeHover, aoeLockedCenter, playerId, feedback, turnState: currentTurnState,
} = {}, preview = null) {
  const turnState = currentTurnState ?? {}
  const origin = entityPositions[currentTurnCharacterId || playerId]
  const heightAt = ({ x, y }) => terrainElevation(terrainDetails[`${x}_${y}`])
  const moveArgs = { jumpMode, terrainDetails, walls, entityPositions, entities, currentTurnCharacterId, playerId, turnState }
  const previewState = preview ? buildMovementCellState({ ...moveArgs, x: preview.x, y: preview.y }) : null
  const route = new Set((previewState?.path || []).map(point => `${point.x}_${point.y}`))
  const risk = (previewState?.groundContacts ?? previewState?.path)?.some(({ x, y }) => {
    const key = `${x}_${y}`
    const terrain = terrainDetails[key]?.terrain
    return hazards.has(key) && !['difficult', 'difficult_terrain'].includes(terrain) && !(jumpMode && terrain === 'drop')
  })
  const leavesReach = Boolean(origin && preview && !turnState.disengaged && Object.entries(entities).some(([id, entity]) => {
    const position = entityPositions[id]
    return entity.is_enemy && entity.hp_current > 0 && getCombatLifeState(entity) !== 'surrendered' && position
      && Math.max(Math.abs(position.x - origin.x), Math.abs(position.y - origin.y)) <= 1
      && Math.max(Math.abs(position.x - preview.x), Math.abs(position.y - preview.y)) > 1
  }))
  const propsByCell = new Map(interactiveProps.map(prop => [`${prop.x}_${prop.y}`, {
    ...prop, symbol: PROP_SYMBOLS[prop.kind], stateLabel: PROP_STATE_LABELS[prop.state],
    isSelected: prop.id === selectedPropId,
  }]))
  const unitsByCell = new Map()
  const allUnits = new Map()
  const units = []
  for (const [id, position] of Object.entries(entityPositions)) {
    const entity = entities[id]
    if (!entity || !Number.isFinite(position?.x) || !Number.isFinite(position?.y) || entity.present === false || isBanished(entity)) continue
    const { x, y } = position
    const surfaceY = firstHeight(position.z, position.z_ft, heightAt(position).elevationFt) * TABLETOP_HEIGHT_PER_FOOT
    const waking = isMagicallyAsleep(entity)
    const unit = {
      id, x, y, surfaceY, entity, name: entity.name || id, waking,
      side: entity.is_enemy ? 'enemy' : id === playerId ? 'player' : 'ally',
      lifeState: getCombatLifeState(entity), hpRatio: Math.max(0, Math.min(1, (entity.hp_current || 0) / (entity.hp_max || 1))),
      tokenLabel: tokenLabels[id], isCurTurn: id === currentTurnCharacterId, isTarget: id === selectedTarget,
      canHelp: Boolean(helpMode && id !== playerId && (!entity.is_enemy || waking)),
      concentration: Boolean(entity.concentration),
      feedback: feedback?.targetId === id ? feedback : null,
    }
    allUnits.set(id, unit)
    if (x < cam.x0 || y < cam.y0 || x >= cam.x0 + viewWidth || y >= cam.y0 + viewHeight) continue
    unit.art = resolveStandeeArtSpec(entity)
    unit.presetCandidate = resolveMiniatureSpec(entity)
    unit.miniature = resolveMiniatureSpec(entity, { mode: miniatureMode, candidate: unit.presetCandidate })
    units.push(unit)
    const key = `${x}_${y}`
    if (!unitsByCell.has(key)) unitsByCell.set(key, unit)
  }
  // Face the action in board coordinates, independently of the viewer's orbit.
  const actorId = currentTurnCharacterId || playerId
  const striking = ['hit', 'crit', 'miss', 'spell'].includes(feedback?.kind)
  for (const unit of units) {
    const victim = striking && unit.id === (feedback.actorId || actorId) && allUnits.get(feedback.targetId)
    if (victim && victim !== unit) unit.attackId = feedback.id
    const aim = victim || (unit.id === actorId && ((moveMode && preview) || allUnits.get(selectedTarget)))
    const enemy = unit.side === 'enemy'
    const player = allUnits.get(playerId)
    const defaultYaw = enemy && player ? Math.atan2(player.x - unit.x, player.y - unit.y) : (enemy ? Math.PI : 0)
    unit.facingYaw = aim && aim !== unit
      ? Math.atan2(aim.x - unit.x, aim.y - unit.y)
      : unit.presetCandidate.facingYaw ?? defaultYaw
  }
  const coverCells = coverPathCells(prediction)
  const coverByKey = new Map(coverCells.map(cell => [cell.key, cell]))
  const coverTag = coverCells.length ? buildCombatRuleTags(prediction, {}).find(tag => String(tag.key || '').startsWith('cover-')) : null
  const aim = aoeLockedCenter || aoeHover
  const aoeImpact = aoePreview ? buildAoeImpactSummary({ aoeCells, entityPositions, entities, playerId, aoePreview }) : ''
  const cells = []
  for (let y = cam.y0; y < cam.y0 + viewHeight; y++) {
    for (let x = cam.x0; x < cam.x0 + viewWidth; x++) {
      const key = `${x}_${y}`
      const unit = unitsByCell.get(key)
      const prop = propsByCell.get(key)
      const detail = terrainDetails[key] || null
      const isWall = walls.has(key), isHazard = hazards.has(key), isObjective = objectives.has(key)
      const terrainKind = readTerrainKind(detail, isWall, isHazard, isObjective)
      const coverCell = coverByKey.get(key)
      const coverPathHint = coverCell && coverTag ? `掩护路径 ${coverCell.terrain || 'cover'}：${coverTag.label}` : ''
      const movement = moveMode && !isWall && !unit ? buildMovementCellState({ ...moveArgs, x, y, terrainDetail: detail }) : null
      const canSelectProp = Boolean(prop && !moveMode && !aoePreview && !helpMode)
      const interactive = canSelectProp || (!isWall && Boolean(unit || moveMode || aoePreview))
      const disabledReason = isWall && !canSelectProp ? joinTitleParts([wallDisabledReason(detail), coverPathHint])
        : movement?.disabledReason || (!interactive ? joinTitleParts([emptyCellReason(detail), coverPathHint]) : '')
      const aoeTemplate = aoeCells.template || aoePreview?.template || ''
      const aoeUnitHint = aoePreview && unit && isUnitInAoe(entityPositions[unit.id], aoeCells)
        ? buildAoeUnitHint({ entityId: unit.id, entity: unit.entity, playerId, aoePreview }) : ''
      const targetHint = unit ? buildSelectedAttackHint({ entId: unit.id, selectedTarget, prediction, entity: unit.entity }) : ''
      const normalTitle = unit
        ? withTerrainHint(joinTitleParts([unit.canHelp ? `${unit.waking ? '唤醒' : '协助'} ${unit.name}` : `选择 ${unit.name}`,
          !unit.canHelp && targetHint, aoeUnitHint]), detail)
        : aoePreview && !isWall ? withTerrainHint(buildAoeCellTitle({ template: aoeTemplate, locked: aoeLockedCenter === key, x, y, impact: aoeImpact }), detail)
          : moveMode && !isWall ? movement?.title || withTerrainHint(`移动到 ${x}, ${y}`, detail) : ''
      const title = joinTitleParts([normalTitle, prop && `${prop.label} · ${prop.stateLabel}`])
      const ariaLabel = unit ? [title, unit.tokenLabel && `棋子 ${unit.tokenLabel}`, unit.isCurTurn && '当前回合',
        unit.isTarget && '选中目标'].filter(Boolean).join('，') : title
      const isAoeCenter = aoeCells.center === key
      cells.push({
        key, x, y, unit, prop, detail, terrainKind, isWall, isHazard, isObjective, ...terrainElevation(detail, terrainKind),
        isReachable: Boolean(movement && !disabledReason), isRoute: route.has(key), isDestination: preview?.x === x && preview?.y === y,
        isThreat: threatCells.has(key) && !isWall && unit?.side !== 'enemy', coverPathHint, isAoeCenter,
        isAoeRing: !isAoeCenter && aoeCells.ring.has(key) && !isWall, aoeTemplate, interactive, disabledReason, title, ariaLabel,
      })
    }
  }
  const source = allUnits.get(playerId || currentTurnCharacterId)
  const target = allUnits.get(selectedTarget)
  const sightline = source && target && source !== target && (prediction?.cover_detail || prediction?.coverDetail)
    ? { start: source, end: target } : null
  return {
    cam, viewWidth, viewHeight, cells, units, miniatureMode, props: cells.flatMap(cell => cell.prop ? [cell.prop] : []), preview, previewState, risk, leavesReach, remaining: movementRemaining(turnState),
    routeGeometry: buildPathGeometry(origin, previewState?.path || [], jumpMode, heightAt),
    sightline, volume: deriveVolume(aoeCells, aoePreview, aim, entityPositions[playerId] || origin),
  }
}

function buildMovementCellState({
  jumpMode = null,
  x,
  y,
  terrainDetail,
  terrainDetails = {},
  walls = new Set(),
  entityPositions = {},
  entities = {},
  currentTurnCharacterId,
  playerId,
  turnState = {},
}) {
  const actorId = String(currentTurnCharacterId || playerId || '')
  const actor = entities?.[actorId] || entities?.[playerId] || null
  const conditions = actor?.conditions || []
  const durations = actor?.condition_durations || {}
  const speedLock = buildConditionSpeedLockReason(conditions, durations)
  if (speedLock) {
    return { disabledReason: speedLock, title: speedLock }
  }

  const destination = { x, y }
  const actorPosition = positionFrom(entityPositions?.[actorId] || entityPositions?.[playerId])
  const remaining = movementRemaining(turnState)
  const standUp = buildConditionStandUpMoveNotice({ conditions, durations, turnState })
  if (standUp?.blocksMovement) {
    return { disabledReason: standUp.reason, title: standUp.reason }
  }

  const frightenedBlock = actorPosition
    ? buildConditionFrightenedMoveBlockedReason({
        conditions,
        durations,
        from: actorPosition,
        to: destination,
        entityPositions,
      })
    : ''
  if (frightenedBlock) {
    return { disabledReason: frightenedBlock, title: frightenedBlock }
  }

  const path = actorPosition ? movementPath(actorPosition, destination) : []
  if (path.some(p => walls.has(`${p.x}_${p.y}`))) {
    return { disabledReason: '路线被障碍阻挡，请分段绕行', title: '路线被障碍阻挡，请分段绕行', path }
  }
  const baseCost = path.length
  if (jumpMode) {
    const jump = buildLongJumpPreview({ profile: actor?.derived?.jump, mode: jumpMode, from: actorPosition,
      to: destination, terrainDetails, turnState, reservedMovementCost: standUp?.cost || 0,
      dragging: Boolean(findDraggedEntity({ actorId, entities }) || actor?.class_resources?.rescue_target) })
    const occupied = path.slice(jumpMode === 'running' ? 2 : 0).some(cell => Object.entries(entityPositions)
      .some(([id, pos]) => id !== actorId && pos.x === cell.x && pos.y === cell.y))
    const reason = jump.blockedReason || (occupied ? '跳跃路线有其他生物，无法确认跨越高度。' : '')
    return { disabledReason: reason, title: reason || jump.notice, path, groundContacts: jump.groundContacts,
      totalCost: jump.totalCost, jumpNotice: jump.notice }
  }
  const difficultExtra = turnState.mobile_ignores_difficult_terrain ? 0 : difficultTerrainExtra(path, terrainDetails, actorPosition?.z ?? 0)
  const dragged = findDraggedEntity({ actorId, entities })
  const dragCost = dragged ? baseCost * 2 + difficultExtra : null
  const normalCost = baseCost + difficultExtra
  const totalCost = (dragged ? dragCost : normalCost) + (standUp?.cost || 0)

  if (dragged && totalCost > remaining) {
    const reason = `拖拽 ${dragged.name} 需要 ${dragCost} 格移动力，当前剩余 ${remaining} 格`
    return { disabledReason: reason, title: reason, path, totalCost }
  }

  if (!dragged && totalCost > remaining) {
    const reason = `${difficultExtra > 0 ? '困难地形' : '路线'}需要 ${totalCost} 格移动力，当前剩余 ${remaining} 格`
    return { disabledReason: reason, title: reason, path, totalCost }
  }

  const titleParts = [`移动到 ${x}, ${y}`]
  if (standUp?.title) titleParts.push(standUp.title)
  if (dragged && dragCost > 0) {
    titleParts.push(`拖拽 ${dragged.name}：移动消耗翻倍，此移动消耗 ${dragCost} 格（剩余 ${remaining} 格）`)
  } else if (difficultExtra > 0) {
    titleParts.push(`困难地形${labelSuffix(terrainDetail).replace(':', '')}，此移动消耗 ${normalCost} 格`)
  } else {
    const terrain = terrainHint(terrainDetail)
    if (terrain) titleParts.push(terrain)
  }

  return {
    disabledReason: '',
    title: joinTitleParts(titleParts),
    totalCost,
    path,
  }
}

function coverPathCells(prediction) {
  const cells = prediction?.cover_detail?.cells || prediction?.coverDetail?.cells || []
  if (!Array.isArray(cells)) return []
  return cells.map(cell => {
    if (typeof cell === 'string') return { key: cell, terrain: '' }
    if (!cell || typeof cell !== 'object') return null
    return {
      key: String(cell.cell || cell.key || ''),
      terrain: String(cell.terrain || cell.type || cell.kind || ''),
    }
  }).filter(cell => cell?.key)
}

function movementRemaining(turnState = {}) {
  const max = readMovementNumber(turnState?.movement_max, 6)
  const used = readMovementNumber(turnState?.movement_used, 0)
  return Math.max(0, max - used)
}

function movementPath(from, to) {
  const start = positionFrom(from)
  const end = positionFrom(to)
  if (!start || !end) return []
  const dx = end.x - start.x
  const dy = end.y - start.y
  const steps = Math.max(Math.abs(dx), Math.abs(dy))
  if (steps <= 0) return []
  return Array.from({ length: steps }, (_, index) => {
    const step = index + 1
    return {
      x: start.x + Math.round((dx * step) / steps),
      y: start.y + Math.round((dy * step) / steps),
    }
  })
}

function difficultTerrainExtra(path, terrainDetails = {}, z = 0) {
  return path.filter(pos => difficultTerrainDetail(`${pos.x}_${pos.y}`, { terrainDetails, z })).length
}

function findDraggedEntity({ actorId, entities = {} }) {
  for (const [entityId, entity] of Object.entries(entities || {})) {
    if (String(entityId) === String(actorId)) continue
    if (!Array.isArray(entity?.conditions) || !entity.conditions.some(condition => normalizeCondition(condition) === 'grappled')) continue
    const sourceIds = conditionSourceIds(entity.condition_durations?.grappled)
    if (sourceIds.has(String(actorId))) {
      return { id: entityId, name: entity.name || entityId }
    }
  }
  return null
}

function conditionSourceIds(entry) {
  const ids = new Set()
  if (!entry) return ids
  if (typeof entry === 'object' && !Array.isArray(entry)) {
    ;['source_id', 'sourceId', 'source', 'grappler_id', 'grapplerId'].forEach(key => {
      if (entry[key] != null) ids.add(String(entry[key]))
    })
    const list = entry.source_ids || entry.sourceIds
    if (Array.isArray(list)) list.forEach(value => ids.add(String(value)))
  } else {
    ids.add(String(entry))
  }
  return ids
}

function normalizeCondition(condition) {
  return String(condition?.name || condition?.condition || condition || '').trim().toLowerCase().replace(/[-\s]+/g, '_')
}

function positionFrom(value) {
  if (!value || typeof value !== 'object') return null
  const x = Number(value.x)
  const y = Number(value.y)
  if (!Number.isFinite(x) || !Number.isFinite(y)) return null
  return { x, y, ...(Object.hasOwn(value, 'z') ? { z: value.z } : {}) }
}

function readMovementNumber(value, fallback = 0) {
  const number = Number(value)
  if (!Number.isFinite(number)) return fallback
  return Math.max(0, Math.floor(number))
}

function buildAoeCellTitle({ template, locked, x, y, impact = '' }) {
  const prefix = locked ? '已锁定' : '预览'
  const action = locked ? '' : '；点击锁定'
  const suffix = impact ? ` · ${impact}` : ''
  if (template === 'cone') return `${prefix}锥形方向点 ${x}, ${y}${action}${suffix}`
  if (template === 'line') return `${prefix}直线方向点 ${x}, ${y}${action}${suffix}`
  if (template === 'cube') return `${prefix}立方中心 ${x}, ${y}${action}${suffix}`
  if (template === 'aura') return `${prefix}自身光环 ${x}, ${y}${action}${suffix}`
  return `${prefix}范围中心 ${x}, ${y}${action}${suffix}`
}

function buildAoeImpactSummary({ aoeCells, entityPositions = {}, entities = {}, playerId = '', aoePreview = null }) {
  if (!aoeCells?.center && !aoeCells?.ring?.size) return ''

  const groups = { enemy: [], ally: [], self: [] }
  for (const [entityId, pos] of Object.entries(entityPositions || {})) {
    if (!isUnitInAoe(pos, aoeCells)) continue
    const ent = entities?.[entityId]
    if (!ent || isCombatEntityDead(ent)) continue
    const name = ent.name || entityId
    if (entityId === playerId) groups.self.push(name)
    else if (ent.is_enemy) groups.enemy.push(name)
    else groups.ally.push(name)
  }

  const parts = []
  if (groups.enemy.length) parts.push(`敌方 ${groups.enemy.join('、')}`)
  if (groups.ally.length) parts.push(`友方 ${groups.ally.join('、')}`)
  if (groups.self.length) parts.push(`自身 ${groups.self.join('、')}`)
  const total = groups.enemy.length + groups.ally.length + groups.self.length
  if (!total) return '命中 0'
  const friendlyRisk = isHarmfulAoe(aoePreview) && (groups.ally.length || groups.self.length) ? ' · 误伤风险' : ''
  return `命中 ${total}：${parts.join('；')}${friendlyRisk}`
}

function buildAoeUnitHint({ entityId, entity, playerId, aoePreview = null }) {
  if (!entity || isCombatEntityDead(entity)) return ''
  const group = entityId === playerId ? '自身' : entity.is_enemy ? '敌方' : '友方'
  const risk = isHarmfulAoe(aoePreview) && (group === '友方' || group === '自身') ? ' · 误伤风险' : ''
  return `范围命中：${group}${risk}`
}

function buildSelectedAttackHint({ entId, selectedTarget, prediction = null, entity = null }) {
  if (!prediction || !entId || entId !== selectedTarget || !entity) return ''

  const parts = []
  if (prediction.hit_rate !== null && prediction.hit_rate !== undefined) {
    parts.push(`命中 ${formatPercent(prediction.hit_rate)}`)
  }

  const ruleLabels = buildCombatRuleTags(prediction, entity)
    .map(tag => tag.label)
    .filter(label => label && !label.startsWith('优势:') && !label.startsWith('劣势:'))
    .slice(0, 4)

  parts.push(...ruleLabels)
  return parts.join(' · ')
}

function formatPercent(value) {
  const number = Number(value)
  if (!Number.isFinite(number)) return '--'
  return `${Math.round((number <= 1 ? number * 100 : number))}%`
}

function isUnitInAoe(position, aoeCells) {
  if (!position || (aoeCells?.template === 'cylinder' && !isWithinIceStormHeight(position))) return false
  if (aoeCells?.spellSphere && !sphereContains(position, aoeCells.spellSphere)) return false
  const key = `${position.x}_${position.y}`
  if (aoeCells?.colorSprayCone) return aoeCells.ring.has(key) && inColorSprayCone(position, aoeCells.colorSprayCone)
  return aoeCells?.center === key || Boolean(aoeCells?.ring?.has(key))
}

function isHarmfulAoe(aoePreview = null) {
  const type = String(aoePreview?.spellType || '').toLowerCase()
  return !['heal', 'buff', 'support'].includes(type)
}

function wallDisabledReason(detail) {
  if (!detail) return '墙体阻挡，无法选择或移动'
  return `${terrainSummary(detail)}阻挡，无法选择或移动`
}

function emptyCellReason(detail) {
  return withTerrainHint('开启移动模式后可选择空格移动', detail)
}

function withTerrainHint(base, detail) {
  const hint = terrainHint(detail)
  return hint ? `${base} · ${hint}` : base
}

function joinTitleParts(parts) {
  return parts.filter(Boolean).join(' · ')
}

function terrainHint(detail) {
  if (!detail) return ''
  const terrain = detail.terrain || ''
  if (terrain === 'hazard') {
    const save = detail.saveDc ? ` DC ${detail.saveDc}${detail.saveAbility ? ` ${String(detail.saveAbility).toUpperCase()}` : ''}` : ''
    const damage = detail.damageDice ? ` ${detail.damageDice}` : ''
    return `危险地形${labelSuffix(detail)}${damage}${save}`
  }
  if (terrain === 'drop') return `落差${labelSuffix(detail)}，从上层走入时坠落`
  if (terrain === 'difficult' || terrain === 'difficult_terrain') return `困难地形${labelSuffix(detail)}，移动消耗更高`
  if (terrain === 'objective') return `目标点${labelSuffix(detail)}`
  if (terrain === 'cover' || terrain === 'half_cover' || terrain === 'three_quarters_cover') return `掩体${labelSuffix(detail)}`
  if (terrain === 'total_cover') return `全掩体${labelSuffix(detail)}`
  return ''
}

function terrainSummary(detail) {
  if (!detail) return '墙体'
  const terrain = detail.terrain || ''
  if (terrain === 'total_cover') return `全掩体${labelSuffix(detail)}`
  if (terrain === 'cover' || terrain === 'half_cover' || terrain === 'three_quarters_cover') return `掩体${labelSuffix(detail)}`
  return `${detail.label || '墙体'}`
}

function labelSuffix(detail) {
  const label = detail?.label
  if (!label) return ''
  if (['Hazard', 'Difficult terrain', 'Objective', 'Cover', 'Wall', 'Total cover', '危险', '困难地形', '目标点', '掩护', '阻挡', '全掩护'].includes(label)) return ''
  return `: ${label}`
}
