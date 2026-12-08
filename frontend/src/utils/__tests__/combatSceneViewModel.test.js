import { describe, expect, it, vi } from 'vitest'
import { buildAoeCells, buildGridTerrainSets, buildSpellAoePreview } from '../combat'
import { buildCombatSceneViewModel, resolveStandeeArtSpec } from '../combatSceneViewModel'
import { detectWebGlSupport } from '../combatRendererMode'

const hero = { name: '艾琳', hp_current: 8, hp_max: 10, is_player: true, char_class: 'Rogue',
  derived: { jump: { standing_long_jump_feet: 15, running_long_jump_feet: 20 } } }
const coordinates = { hero: { x: 0, y: 0, z: 5 }, foe: { x: 0, y: 1 } }
const base = { viewWidth: 5, viewHeight: 2, cam: { x0: 0, y0: 0 }, playerId: 'hero',
  currentTurnCharacterId: 'hero', entities: { hero, foe: { name: '哥布林', is_enemy: true, hp_current: 5 } },
  entityPositions: coordinates, tokenLabels: { hero: 'A1', foe: 'E1' }, turnState: { movement_max: 8, movement_used: 0 } }

describe('combatSceneViewModel', () => {
  it('maps available and spent props to visible cells with their tactical label', () => {
    const props = [
      { id: 'bell', kind: 'alarm_bell', label: '铜钟', x: 1, y: 0, state: 'intact', available_interactions: ['sabotage'] },
      { id: 'brazier', kind: 'brazier', label: '火盆', x: 2, y: 0, state: 'destroyed', available_interactions: [] },
      { id: 'barricade', kind: 'barricade', label: '掩体', x: 3, y: 0, state: 'intact' },
      { id: 'offscreen', kind: 'barricade', label: '掩体', x: 18, y: 1, state: 'intact' },
    ]
    const view = buildCombatSceneViewModel({ viewWidth: 4, viewHeight: 3, cam: { x0: 0, y0: 0 },
      interactiveProps: props, selectedPropId: 'bell', walls: new Set(['3_0']),
      terrainDetails: { '3_0': { terrain: 'half_cover' } } })
    expect(view.props.map(prop => prop.id)).toEqual(['bell', 'brazier', 'barricade'])
    expect(view.cells.find(cell => cell.key === '3_0')).toMatchObject({ interactive: true, disabledReason: '' })
    expect(view.cells.find(cell => cell.key === '1_0')).toMatchObject({ prop: { id: 'bell', isSelected: true },
      interactive: true, ariaLabel: '铜钟 · 完好' })
    expect(view.cells.find(cell => cell.key === '2_0').prop.stateLabel).toBe('已破坏')
  })
  it('retains authored height on floor, walls and drops after live terrain projection', () => {
    const terrain = buildGridTerrainSets({ '0_0': { z_ft: 5 }, '1_0': { terrain: 'wall', elevation_ft: 15 },
      '2_0': { terrain: 'half_cover', height_ft: 5 }, '3_0': { terrain: 'drop', fall_from_z_ft: 20, landing_z_ft: -5 } })
    const model = buildCombatSceneViewModel({ ...base, ...terrain, selectedTarget: 'foe', moveMode: true,
      prediction: { cover_detail: { bonus: 2, cells: [{ cell: '2_0', terrain: 'cover' }] }, cover_bonus: 2 } })
    const cells = Object.fromEntries(model.cells.map(cell => [cell.key, cell]))
    expect(cells['0_0']).toMatchObject({ terrainKind: 'floor', elevationFt: 5, surfaceY: .28 })
    expect(cells['1_0']).toMatchObject({ terrainKind: 'wall', elevationFt: 15, isWall: true, interactive: false })
    expect(cells['2_0'].coverPathHint).toContain('半掩护')
    expect(cells['2_0'].terrainKind).toBe('cover')
    expect(cells['3_0']).toMatchObject({ terrainKind: 'drop', elevationFt: -5, fallFromFt: 20, surfaceY: -.28 })
    expect(cells['0_1'].ariaLabel).toContain('棋子 E1')
    expect(model.sightline).toMatchObject({ start: { id: 'hero', surfaceY: .28 }, end: { id: 'foe' } })
  })

  it('only associates public names with exact or forward-contained art labels', () => {
    expect(resolveStandeeArtSpec({ name: '哥布林斥候', is_enemy: true })).toMatchObject({ assetId: 'monster-goblin-v1' })
    expect(resolveStandeeArtSpec({ name: 'Goblin Scout', is_enemy: true })).toMatchObject({ assetId: 'monster-goblin-v1' })
    expect(resolveStandeeArtSpec({ name: 'Hobgoblin Scout', is_enemy: true })).toMatchObject({ assetId: 'monster-hobgoblin-v1' })
    expect(resolveStandeeArtSpec({ name: '旧宝箱', true_name: '宝箱怪', is_enemy: true })).toEqual({ kind: 'emblem' })
    expect(resolveStandeeArtSpec({ name: '哥布林', is_enemy: true, portrait: { source: 'emblem' } })).toEqual({ kind: 'emblem' })
    expect(resolveStandeeArtSpec({ ...hero, gender: 'female', race: 'Human' })).toMatchObject({ kind: 'builtin' })
    const asset_id = 'ddbfb5a2-8a03-439a-8cec-8c9d6eb71e13'
    expect(resolveStandeeArtSpec({ ...hero, portrait: { source: 'upload', asset_id } })).toMatchObject({ kind: 'upload', assetId: asset_id })
    expect(resolveStandeeArtSpec({ ...hero, portrait: { source: 'module', asset_id, session_id: 'room' } }))
      .toMatchObject({ kind: 'module', assetId: asset_id, sessionId: 'room' })
  })

  it('shares normal movement warnings and distinguishes the approach and jump arc', () => {
    const terrain = buildGridTerrainSets({ '3_0': { terrain: 'hazard' }, '4_0': { terrain: 'drop', fall_from_z_ft: 15, landing_z_ft: 0 } })
    const props = { ...base, ...terrain, moveMode: true }
    const move = buildCombatSceneViewModel(props, { x: 4, y: 0 })
    expect(move.previewState.totalCost).toBe(4)
    expect(move).toMatchObject({ risk: true, leavesReach: true })
    expect(move.routeGeometry).toMatchObject({ points: [{ x: 0, y: 0, surfaceY: .28 }, ...move.routeGeometry.points.slice(1)], jump: null })
    expect(move.cells.find(cell => cell.key === '4_0')).toMatchObject({ isReachable: true, isRoute: true, isDestination: true })
    const jump = buildCombatSceneViewModel({ ...props, jumpMode: 'running' }, { x: 4, y: 0 })
    expect(jump.previewState.jumpNotice).toContain('先助跑10尺')
    expect(jump.risk).toBe(false)
    expect(jump.routeGeometry.points.map(cell => cell.x)).toEqual([0, 1, 2])
    expect(jump.routeGeometry.jump[10].surfaceY).toBeGreaterThan(.4)
    expect(jump.routeGeometry.jump.at(-1)).toEqual({ x: 4, y: 0, surfaceY: 0 })
  })

  it('projects the true intercepted center and dimensions for five different templates', () => {
    const origin = { x: 0, y: 0 }
    const props = { ...base, entityPositions: { ...coordinates, hero: origin } }
    const toVolume = (spell, aim, gridData = {}) => {
      const aoePreview = buildSpellAoePreview({ aoe: true, ...spell })
      const aoeCells = buildAoeCells({ aoePreview, origin, aoeHover: aim, gridData })
      return buildCombatSceneViewModel({ ...props, ...buildGridTerrainSets(gridData), aoeCells, aoePreview, aoeHover: aim }).volume
    }
    expect(toVolume({ name: '火球术', name_en: 'Fireball', fireball_spread_rule: 'radius_only' }, '4_0', { '2_0': 'wall' }))
      .toMatchObject({ kind: 'sphere', center: { x: 1, y: 0 }, radiusFt: 20 })
    expect(toVolume({ name: '雷鸣波', name_en: 'Thunderwave', area_face_offset_ft: 5 }, '3_0'))
      .toMatchObject({ kind: 'cube', center: { x: 1.5, y: 1, z: 7.5 }, sizeFt: 15 })
    expect(toVolume({ name: '冰风暴', name_en: 'Ice Storm', area_shape: 'cylinder' }, '3_0_40'))
      .toMatchObject({ kind: 'cylinder', center: { x: 3, y: 0, z: 0 }, radiusFt: 20, heightFt: 40 })
    expect(toVolume({ name: '燃烧之手', name_en: 'Burning Hands' }, '3_0'))
      .toMatchObject({ kind: 'cone', lengthFt: 15, widthFt: 15, yaw: Math.PI / 2 })
    expect(toVolume({ name: '闪电束', name_en: 'Lightning Bolt' }, '3_0'))
      .toMatchObject({ kind: 'line', lengthFt: 100, widthFt: 5, yaw: Math.PI / 2 })
  })

  it('skips an unavailable context and releases its explicit capability probe', () => {
    expect(detectWebGlSupport(() => ({ getContext: () => null }))).toBe(false)
    const loseContext = vi.fn()
    expect(detectWebGlSupport(() => ({ getContext: mode => mode === 'webgl'
      ? { getExtension: () => ({ loseContext }) } : null }))).toBe(true)
    expect(loseContext).toHaveBeenCalledTimes(1)
  })
})
