import * as T from 'three'
import { describe, expect, it, vi } from 'vitest'
import { publicBattleEnvironment } from '../adventurePresentation'
import { buildDioramaTerrain } from '../dioramaTerrain'
import { disposeDioramaObject } from '../dioramaMiniatures'

const view = {
  cam: { x0: 7, y0: 3 }, viewWidth: 6, viewHeight: 4,
  cells: [{ x: 7, y: 3, key: '7_3', terrainKind: 'floor', surfaceY: -.28, elevationFt: -5 }],
}

describe('current public environment', () => {
  const hidden = { id: 'vault', get visual() { throw Error('Unrevealed visual read') } }
  const current = { id: 2, fog_state: 'current', visual: { environment: 'harbor' } }
  it('uses only current visuals, never inferring from neighboring rooms or module text', () => {
    const graph = { current_location_id: '2', nodes: [hidden, current] }
    expect(publicBattleEnvironment({ game_state: { location_graph: graph } })).toBe('harbor')
    expect(publicBattleEnvironment({ scene_visual: { environment: 'camp' }, exploration_map: graph })).toBe('camp')
    expect(publicBattleEnvironment({ exploration_map: { current_location: current } })).toBe('harbor')
    expect(publicBattleEnvironment({ exploration_map: { nodes: [hidden, current] } })).toBe('harbor')
    expect(publicBattleEnvironment({ exploration_map: { nodes: [hidden] }, current_scene: 'harbor' })).toBeUndefined()
    for (const flags of [{ secret: true }, { hidden: true }, { fog_state: 'frontier' }, { visibility: { scope: 'dm' } }]) {
      const node = { ...current, ...flags, get visual() { throw Error('Hidden visual read') } }
      expect(publicBattleEnvironment({ exploration_map: { ...graph, nodes: [node] } })).toBeUndefined()
    }
  })
})

// Each merged triangle must lie completely outside at least one board edge.
// A bounding box of a merged rim would incorrectly include the whole grid.
function checkFrame(frame, width, height) {
  let triangles = 0, overhang = 0, clearance = Infinity
  const minSlope = Math.tan(T.MathUtils.degToRad(32))
  for (const mesh of frame.children) {
    const { attributes: { position }, index } = mesh.geometry
    for (let i = 0; i < index.count; i += 3) {
      let outside = 15
      for (let k = i; k < i + 3; k++) {
        const id = index.getX(k), x = position.getX(id), z = position.getZ(id)
        outside &= (x < -width / 2 ? 1 : 0) | (x > width / 2 ? 2 : 0)
          | (z < -height / 2 ? 4 : 0) | (z > height / 2 ? 8 : 0)
        const dx = Math.abs(x) - width / 2, dz = Math.abs(z) - height / 2
        overhang = Math.max(overhang, dx, dz)
        const distance = Math.hypot(Math.max(0, dx), Math.max(0, dz))
        clearance = Math.min(clearance, .17 + minSlope * distance - position.getY(id))
      }
      if (!outside) throw Error('Rim crosses playable area')
      triangles++
    }
  }
  expect(overhang).toBeLessThanOrEqual(.501)
  expect(clearance).toBeGreaterThanOrEqual(0)
  expect(triangles).toBeGreaterThan(100)
}

describe('perimeter scenery', () => {
  it.each([
    ['dungeon', 'harbor', 'harbor'], ['forest', 'mine', 'mine'], ['forest', 'underground', 'mine'],
    ['dungeon', 'cave', 'mine'], ['mine', 'woodland', 'forest'], ['mine', 'forest', 'forest'],
    ['mine', 'camp', 'tavern'], ['forest', 'settlement', 'tavern'], ['forest', 'tavern', 'tavern'],
    ['mine', 'ruins', 'ruins'], ['mine', 'dungeon', 'dungeon'], ['ruins', null, 'ruins'],
    ['forest', 'neutral', 'forest'], ['mine', undefined, 'mine'], [undefined, 'unknown', 'dungeon'],
  ])('%s theme and %s visual produce non-interactive %s trim', (theme, environment, expected) => {
    const { board } = buildDioramaTerrain(view, theme, { environment })
    const frame = board.getObjectByName('perimeter-scenery')
    expect(frame.userData.kind).toBe(expected)
    expect(frame.position.toArray()).toEqual([9.5, -.28 - .17, 4.5])
    expect(frame.children.length).toBeLessThanOrEqual(8)
    expect(new Set(frame.children.map(mesh => mesh.material)).size).toBe(frame.children.length)
    checkFrame(frame, view.viewWidth, view.viewHeight)
    board.updateMatrixWorld(true)
    const ray = new T.Raycaster(new T.Vector3(6.75, 4, 2.75), new T.Vector3(0, -1, 0))
    expect(ray.intersectObject(frame, true)).toEqual([])
    ray.ray.origin.set(7, 4, 3)
    expect(ray.intersectObject(board, true)[0].object.parent.userData.gridKey).toBe('7_3')
    const owned = new Set(board.userData.unusedMaterials)
    expect(owned.size).toBe(4)
    board.traverse(mesh => {
      if (!mesh.isMesh) return
      owned.add(mesh.material)
      owned.add(mesh.geometry)
      if (mesh.material.map) owned.add(mesh.material.map)
    })
    const released = [...owned].map(resource => vi.spyOn(resource, 'dispose'))
    disposeDioramaObject(board)
    disposeDioramaObject(board)
    for (const dispose of released) expect(dispose).toHaveBeenCalledOnce()
    expect(board.children).toHaveLength(0)
  })

  it.each([[1, 1], [20, 12]])('keeps a %i × %i frame on the wood, even with no tiles loaded', (viewWidth, viewHeight) => {
    for (const environment of ['harbor', 'mine', 'woodland', 'tavern', 'ruins']) {
      const { board } = buildDioramaTerrain({ ...view, viewWidth, viewHeight, cells: [] }, 'dungeon', { environment })
      checkFrame(board.getObjectByName('perimeter-scenery'), viewWidth, viewHeight)
      disposeDioramaObject(board)
    }
  })
})
