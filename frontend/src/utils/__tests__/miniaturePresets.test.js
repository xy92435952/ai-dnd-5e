import * as THREE from 'three'
import { describe, it, expect, vi } from 'vitest'
import heroes from '../../data/characterArtCatalog.json'
import world from '../../data/worldArtCatalog.json'
import { SCULPT_PRESETS } from '../dioramaSculptedMiniatures'
import { resolveMiniatureSpec, miniatureLabels } from '../miniaturePresetResolver'
import { animateSculpt, createSculptedBattleMiniature, studioEnvironment, updateSculptAppearance } from '../miniatureCasting'
import { readCombatMiniatureMode, saveCombatMiniatureMode } from '../combatRendererMode'

describe('production miniature library', () => {
  it('keeps a deterministic upload placeholder and obeys the standee override', () => {
    const entity = { char_class: 'Bard', miniature: { source: 'upload', asset_id: 'model', finish: 'brass', facing_deg: -90 } }
    expect(resolveMiniatureSpec(entity)).toMatchObject({ preset: 'bard', assetId: 'model',
      finish: 'brass', facingOffset: -Math.PI / 2 })
    expect(resolveMiniatureSpec(entity, { mode: 'standee' })).toEqual({ format: 'card' })
    expect(resolveMiniatureSpec({ ...entity, miniature: { source: 'standee' } })).toEqual({ format: 'card' })
  })

  it('resolves every hero and world portrait and matches bilingual class names', () => {
    expect(SCULPT_PRESETS.length).toBeGreaterThanOrEqual(27)
    expect([...SCULPT_PRESETS].sort()).toEqual(Object.keys(miniatureLabels).sort())
    for (const asset of [...heroes.assets, ...world.assets]) {
      const spec = resolveMiniatureSpec({ portrait: { asset_id: asset.id } })
      expect(SCULPT_PRESETS, asset.id).toContain(spec.preset)
      if (asset.class) expect(spec.preset).toBe(asset.class)
    }
    for (const [id, label] of Object.entries(miniatureLabels)) {
      const expected = id === 'gelatinous_cube' ? 'mimic' : id
      expect(resolveMiniatureSpec({ char_class: id.toUpperCase() }).preset).toBe(expected)
      expect(resolveMiniatureSpec({ name: label }).preset).toBe(expected)
    }
  })

  it('prefers explicit choices to class, species or name and respects mixed tables', () => {
    const entity = { miniature: { preset: 'bard', finish: 'brass', scale: 1.1, facingYaw: 2 },
      portrait: { asset_id: 'monster-giant-spider-v1' }, char_class: '奇械师', type: '巨魔', name: '棕熊' }
    expect(resolveMiniatureSpec(entity)).toEqual({ format: 'sculpt', ...entity.miniature })
    expect(resolveMiniatureSpec({ ...entity, miniature: null }).preset).toBe('spider')
    expect(resolveMiniatureSpec({ ...entity, miniature: null, portrait: null }).preset).toBe('artificer')
    expect(resolveMiniatureSpec({ type: '巨魔', name: '棕熊' }).preset).toBe('ogre')
    expect(resolveMiniatureSpec(entity, { mode: 'mixed' }).preset).toBe('bard')
    expect(resolveMiniatureSpec({ ...entity, is_enemy: true }, { mode: 'mixed' })).toEqual({ format: 'card' })
    expect(resolveMiniatureSpec(entity, { mode: 'standee' })).toEqual({ format: 'card' })
    expect(resolveMiniatureSpec({ name: '宝箱', true_name: '宝箱怪', true_name_revealed: false })).toEqual({ format: 'card' })
    expect(resolveMiniatureSpec({ name: '深海异怪', portrait: { asset_id: 'unknown-wolf' } })).toEqual({ format: 'card' })
    expect(resolveMiniatureSpec({ name: '古墓骷髅守卫' }).preset).toBe('skeleton')
    expect(resolveMiniatureSpec({ true_name: 'Gelatinous Cube' })).toMatchObject({ preset: 'mimic', variant: 'cube' })
    for (const [preset, names] of Object.entries({
      orc: ['Hobbit', 'Hobgoblin captain', 'Bugbear', '熊地精', '大地精'], goblin: ['Kobold', '狗头人'],
      wolf: ['Wolf', 'Bear', 'Boar', '恐狼'], cultist: ['Bandit', 'Cultist', '盗匪'], zombie: ['Ghoul', 'Zombie', '食尸鬼'],
    })) for (const name of names) expect(resolveMiniatureSpec({ creature_type: name }).preset, name).toBe(preset)
  })

  it.each(SCULPT_PRESETS)('%s is articulated, seated on brass and releases each allocation once', preset => {
    const spec = resolveMiniatureSpec({ miniature: preset })
    const piece = createSculptedBattleMiniature({ id: 'a', side: 'ally', hpRatio: .75 }, spec)
    expect(piece.rig.name).toBe(preset)
    for (const joint of ['legs', 'torso', 'head', 'weaponArm', 'offArm', 'cloak']) {
      const part = piece.rig.getObjectByName(joint)
      expect(part.isGroup).toBe(true)
      expect(part.children.length, joint).toBeGreaterThan(0)
    }
    const box = new THREE.Box3().setFromObject(piece.pose, true)
    const size = box.getSize(new THREE.Vector3())
    expect(box.min.y).toBeCloseTo(.162, 5)
    expect(size.y).toBeGreaterThan(.4)
    expect(size.y).toBeLessThanOrEqual(2)
    if (preset === 'ogre') expect(size.y).toBeCloseTo(1.98)
    expect(Math.max(size.x, size.z)).toBeLessThan(1.45)
    const allocations = new Set()
    piece.root.traverse(obj => {
      if (obj.geometry) allocations.add(obj.geometry)
      for (const mat of [].concat(obj.material || [])) {
        allocations.add(mat)
        for (const value of Object.values(mat)) if (value?.isTexture) allocations.add(value)
      }
    })
    const dispose = vi.fn()
    for (const resource of allocations) resource.addEventListener('dispose', dispose)
    piece.dispose()
    expect(dispose).toHaveBeenCalledTimes(allocations.size)
    expect(new Set(dispose.mock.instances).size).toBe(allocations.size)
  })

  it('updates finishes, tactical rotation, strike and hit response without recasting', () => {
    const unit = { id: 'hero', side: 'player', hpRatio: 1, facingYaw: 1.3 }
    const piece = createSculptedBattleMiniature(unit, { preset: 'wizard', scale: 1.32, finish: 'basalt' })
    expect(piece.pose.rotation.y).toBe(1.3)
    expect(new THREE.Box3().setFromObject(piece.pose, true).min.y).toBeCloseTo(.162)
    const material = piece.rig.getObjectByProperty('isMesh', true).material
    updateSculptAppearance(piece, { finish: 'ivory' })
    expect(material.metalness).toBe(.085)
    piece.attackStarted = piece.feedbackStarted = 0
    piece.facingYaw = -1
    animateSculpt(piece, 420, 40, false)
    expect(piece.pose.rotation.y).toBeLessThan(1.3)
    expect(piece.rig.getObjectByName('weaponArm').rotation.x).toBeGreaterThan(.5)
    expect(material.emissiveIntensity).toBeGreaterThan(0)
    animateSculpt(piece, 1400, 80, true)
    expect(piece.pose.rotation.y).toBeCloseTo(-1)
    expect(material.emissiveIntensity).toBe(0)
    piece.dispose()
  })

  it('leaves shared environment textures alive for other castings', () => {
    const reflections = new THREE.Texture()
    const dispose = vi.spyOn(reflections, 'dispose')
    const piece = createSculptedBattleMiniature({ side: 'player', hpRatio: 1 }, { preset: 'fighter' }, { reflections })
    expect(piece.body.getObjectByProperty('isMesh', true).material.envMap).toBe(reflections)
    piece.dispose()
    expect(dispose).not.toHaveBeenCalled()
    reflections.dispose()
    expect(dispose).toHaveBeenCalledOnce()
  })

  it('skips PMREM without a real context and ignores invalid mode preferences', () => {
    expect(studioEnvironment({}, new THREE.Scene())).toBeNull()
    expect(studioEnvironment({ getContext: () => null }, new THREE.Scene())).toBeNull()
    localStorage.setItem('combat_miniature_mode', 'invalid')
    expect(readCombatMiniatureMode()).toBe('hybrid')
    saveCombatMiniatureMode('standee')
    expect(readCombatMiniatureMode()).toBe('standee')
    localStorage.removeItem('combat_miniature_mode')
  })
})
