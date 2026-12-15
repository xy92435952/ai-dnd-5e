import { describe, it, expect, vi } from 'vitest'
import * as T from 'three'
import { createTurntable } from '../../utils/miniatureTurntable'
import { cast, stageLayout, stages } from '../stages'
import { applyFinish, bakeModel, disposeModel, fitMiniature, inspectGlb, readModel, MAX_GLB_BYTES } from '../../utils/miniatureModels'
import { animateSculpt } from '../../utils/miniatureCasting'
import { makePiece, buildSpell } from '../engine'
import { animateDioramaMiniature, disposeDioramaObject, updateDioramaMiniature } from '../../utils/dioramaMiniatures'

describe('module dioramas', () => {
  it.each(stages)('$name uses valid raised tiles, distinct actor spawns and resettable props', stage => {
    const layout = stageLayout(stage)
    expect(new Set(layout.cells.map(c => c.z_ft))).toEqual(new Set(stage.id === 'mine' ? [0, 10, 15] : [0, 5, 10]))
    expect(layout.props.map(p => p.kind)).toEqual(stage.id === 'mine' ? ['oil_barrel', 'chandelier'] : ['alarm_bell', 'brazier', 'barricade'])
    const pieces = cast(stage)
    expect(new Set(pieces.map(u => u.x + ',' + u.y)).size).toBe(pieces.length)
    for (const u of pieces) {
      const c = layout.cells.find(c => c.x === u.x && c.y === u.y)
      expect(c.blocked || c.prop).toBeFalsy()
    }
    const source = stage.id === 'mine' ? 'oil_barrel' : 'brazier'
    expect(stageLayout(stage, [source]).cells.find(c => c.prop?.kind === source).terrainKind).toBe('hazard')
    expect(layout.props.every(p => p.state === 'intact')).toBe(true)
  })

  it('shares the renderer, returns the model to its pose and frees the inspection dais', () => {
    const unit = cast(stages[0])[0]
    const piece = makePiece(unit)
    const canvas = document.createElement('canvas')
    const ctx = { clearRect: vi.fn(), drawImage: vi.fn() }
    canvas.getContext = vi.fn(() => ctx)
    Object.defineProperties(canvas, { clientWidth: { value: 294 }, clientHeight: { value: 156 } })
    const renderer = {
      shadowMap: { enabled: true, needsUpdate: true }, domElement: { width: 1280, height: 800 },
      setViewport: vi.fn(), getViewport: vi.fn(() => new T.Vector4(0, 0, 1280, 800)),
      setScissor: vi.fn(), setScissorTest: vi.fn(), render: vi.fn(), getPixelRatio: () => 1,
    }
    const preview = createTurntable(canvas, renderer, null, vi.fn())
    preview.render(unit, piece.body, 16, false)
    expect(canvas.getContext).toHaveBeenCalledExactlyOnceWith('2d')
    expect(ctx.drawImage).toHaveBeenCalledOnce()
    expect(piece.body.parent).toBe(piece.pose)
    const dais = renderer.render.mock.calls[0][0].getObjectByName('黄铜鉴赏台')
    const free = vi.spyOn(dais.children[0].geometry, 'dispose')
    const angle = dais.rotation.y
    preview.render(unit, piece.body, 16, true)
    expect(dais.rotation.y).not.toBe(angle)
    expect(piece.pose.rotation.y).toBeCloseTo(T.MathUtils.degToRad(unit.facing))
    renderer.render.mockImplementationOnce(() => { throw Error('test interrupted frame') })
    expect(() => preview.render(unit, piece.body, 16, true)).toThrow('interrupted frame')
    expect(piece.body.parent).toBe(piece.pose)
    expect(renderer.shadowMap).toEqual({ enabled: true, needsUpdate: true })
    expect(renderer.setScissorTest).toHaveBeenLastCalledWith(false)
    preview.dispose()
    expect(free).toHaveBeenCalledOnce()
    piece.dispose()
  })

  it.each(['sphere', 'cylinder', 'cone', 'cube', 'line'])('disposes the %s volume', kind => {
    const shape = buildSpell(kind, { x: 3, y: 2 }, stageLayout(stages[0]))
    const mesh = shape.getObjectByName('spell-volume-' + kind)
    expect(mesh.isMesh).toBe(true)
    if (kind === 'sphere') expect(mesh.userData.shape.radiusFt).toBe(20)
    const release = vi.spyOn(mesh.geometry, 'dispose')
    disposeDioramaObject(shape)
    expect(release).toHaveBeenCalledOnce()
  })

  it.each(['paladin', 'cleric', 'goblin', 'rogue', 'keeper', 'skeleton'])('casts %s onto the reusable puck with markers', id => {
    const unit = { ...cast(stages[0])[0], id, surfaceY: .28, format: 'sculpt', isTarget: true, concentration: true }
    const item = makePiece(unit)
    updateDioramaMiniature(item, unit)
    item.root.updateMatrixWorld(true)
    const bounds = new T.Box3().setFromObject(item.body, true)
    expect(bounds.min.y).toBeCloseTo(unit.surfaceY + .162, 3)
    for (const key of ['torso', 'head', 'weaponArm', 'offArm', 'cloak']) expect(item.rig.getObjectByName(key).children.length).toBeGreaterThan(0)
    const owned = new Set()
    item.root.traverse(node => {
      if (node.isMesh) { owned.add(node.geometry); owned.add(node.material) }
    })
    const spies = Array.from(owned, o => vi.spyOn(o, 'dispose'))
    item.facingYaw = Math.PI
    item.attackStarted = 0
    item.feedbackStarted = 380
    animateSculpt(item, 447, 45, false)
    expect(item.pose.rotation.y).toBeGreaterThan(T.MathUtils.degToRad(unit.facing))
    expect(item.pose.rotation.y).toBeLessThan(Math.PI)
    expect(item.rig.getObjectByName('weaponArm').rotation.x).toBeGreaterThan(.5)
    expect(item.flash.size).toBeGreaterThan(1)
    animateSculpt(item, 1000, 45, false)
    expect(item.flash).toBeNull()
    for (const key of ['base-puck', 'base-inset', 'allegiance-trim', 'turn-runes', 'hp-arc', 'target-ring', 'concentration-ring']) {
      expect(item.root.getObjectByName(key).visible).toBe(true)
    }
    updateDioramaMiniature(item, { ...unit, lifeState: 'dead' })
    animateDioramaMiniature(item, 0, 0, true)
    expect(T.MathUtils.radToDeg(item.pivot.rotation.x)).toBeCloseTo(82)
    item.dispose()
    for (const dispose of spies) expect(dispose).toHaveBeenCalledOnce()
  })
})

function glb(doc) {
  const raw = new TextEncoder().encode(JSON.stringify(doc))
  const length = Math.ceil(raw.length / 4) * 4
  const buffer = new ArrayBuffer(length + 20)
  new Uint32Array(buffer, 0, 5).set([0x46546c67, 2, buffer.byteLength, length, 0x4e4f534a])
  new Uint8Array(buffer, 20).fill(32).set(raw)
  return buffer
}

describe('local GLB fitting and paint', () => {
  it('bakes the finished sculpture to GLB and reloads it onto a fresh brass base', async() => {
    const unit = { ...cast(stages[0])[0], facing: 0 }
    const original = makePiece(unit)
    applyFinish(original.body, 'basalt')
    const colors = new Set()
    original.body.traverse(o => { if (o.material) colors.add(o.material.color.getHex()) })
    expect(colors.size).toBe(2)
    original.pose.userData.unitId = 'forged'
    const data = await bakeModel(original.pose)
    original.dispose()
    expect(data.byteLength).toBeLessThan(MAX_GLB_BYTES)
    const imported = await readModel({ name: '罗恩.glb', size: data.byteLength, arrayBuffer: async() => new Uint8Array(data).slice().buffer })
    imported.traverse(node => expect(node.userData.unitId).toBeUndefined())
    const piece = makePiece({ ...unit, format: 'custom' }, null, imported)
    piece.root.updateMatrixWorld()
    const box = new T.Box3().setFromObject(piece.body, true)
    expect(box.min.y).toBeCloseTo(.162, 4)
    expect(box.max.x).toBeCloseTo(-box.min.x, 4)
    expect(box.max.z).toBeCloseTo(-box.min.z, 4)
    expect(box.max.y - box.min.y).toBeCloseTo(1.68, 3)
    piece.dispose()
    disposeModel(imported)
  })
  it('recenters off-axis rotated geometry, clamps horizontal span and rests on zero', () => {
    const object = new T.Mesh(new T.BoxGeometry(15, 2, 4), new T.MeshStandardMaterial())
    object.position.set(-34, -3, 9)
    object.rotation.set(.1, .43, 0)
    const fitted = fitMiniature(object)
    const box = new T.Box3().setFromObject(fitted, true)
    expect(box.min.y).toBeCloseTo(0)
    expect(box.max.x).toBeCloseTo(.72)
    expect(box.max.z).toBeCloseTo(-box.min.z)
    disposeModel(fitted)
    expect(() => fitMiniature(new T.Group())).toThrow()
  })

  it('restores imported maps and disposes them only on final model release', () => {
    const map = new T.Texture()
    const release = vi.spyOn(map, 'dispose')
    const material = new T.MeshStandardMaterial({ map, color: 0xbbaa11, roughness: .84 })
    const model = fitMiniature(new T.Mesh(new T.BoxGeometry(), material))
    applyFinish(model, 'brass')
    expect(material.map).toBeNull()
    applyFinish(model, 'paint')
    expect(material.map).toBe(map)
    expect(material.color.getHex()).toBe(0xbbaa11)
    applyFinish(model, 'ivory')
    const piece = makePiece({ ...cast(stages[0])[0], format: 'custom' }, null, model)
    piece.dispose()
    expect(release).not.toHaveBeenCalled()
    disposeModel(model)
    expect(release).toHaveBeenCalledOnce()
  })

  it('rejects external buffers, malformed files and unsafe sizes before loading', async() => {
    expect(() => inspectGlb(glb({ images: [{ uri: 'https://example.invalid/remote.png' }] }))).toThrow(/外链/)
    expect(() => inspectGlb(glb({ buffers: [{ uri: 'file.bin' }] }))).toThrow(/外链/)
    expect(() => inspectGlb(new ArrayBuffer(9))).toThrow(/GLB/)
    const fake = glb({ meshes: [{}] })
    new DataView(fake).setUint32(0, 0)
    await expect(readModel({ name: 'bad.glb', size: fake.byteLength, arrayBuffer: async() => fake })).rejects.toThrow(/GLB/)
    expect(MAX_GLB_BYTES).toBe(8 * 1024 * 1024)
    expect(() => inspectGlb(glb({ meshes: [{}], accessors: [{ count: 1e8 }] }))).toThrow(/复杂度/)
    await expect(readModel({ name: 'foo.obj' })).rejects.toThrow(/glb/)
    const file = { name: 'a.glb', size: MAX_GLB_BYTES + 1, arrayBuffer: vi.fn() }
    await expect(readModel(file)).rejects.toThrow(/8 MB/)
    expect(file.arrayBuffer).not.toHaveBeenCalled()
  })
})
