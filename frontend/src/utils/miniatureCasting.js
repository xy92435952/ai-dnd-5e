import * as T from 'three'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import { createDioramaBase, disposeDioramaObject } from './dioramaMiniatures'
import { applyFinish, disposeModel } from './miniatureModels'
import { fittedSculpt, poseSculpt } from './dioramaSculptedMiniatures'

export function studioEnvironment(renderer, scene) {
  if (typeof renderer.getContext !== 'function' || !renderer.getContext()) return null
  const studio = new RoomEnvironment()
  const generator = new T.PMREMGenerator(renderer)
  try {
    const map = generator.fromScene(studio, .031)
    if (scene) scene.environment = map.texture
    return map
  } finally {
    generator.dispose()
    disposeDioramaObject(studio)
  }
}

export function updateSculptAppearance(entry, spec) {
  entry.spec = spec
  const finish = spec.finish || 'paint'
  if (entry.finish !== finish) {
    restoreFlash(entry)
    applyFinish(entry.body, finish)
    entry.finish = finish
  }
  entry.pose.scale.setScalar(spec.scale ?? 1)
  entry.body.rotation.y = spec.facingOffset || 0
  if (entry.label) entry.label.position.y = entry.tilt ? .98 : .38 + entry.body.userData.modelHeight * entry.pose.scale.y
}

export function createSculptedBattleMiniature(unit, spec = unit.miniature, { custom, reflections } = {}) {
  const preset = spec.variant === 'cube' ? 'gelatinous_cube' : spec.preset
  const entry = createDioramaBase(unit)
  const body = custom || fittedSculpt(preset)
  const pose = new T.Group()
  pose.name = 'painted-figure'
  pose.position.y = .162
  entry.facingYaw = spec.facingYaw ?? unit.facingYaw ?? T.MathUtils.degToRad(unit.facing || 0)
  pose.rotation.y = entry.facingYaw
  entry.pivot.add(pose)
  entry.pose = pose

  // A prototype import is borrowed from the foundry. Downloaded models
  // belong to this piece and must be freed even if the fetch finishes late.
  function releaseBody() {
    if (!entry.body) return
    restoreFlash(entry)
    if (reflections) entry.body.traverse(node => {
      if (node.material?.envMap === reflections) node.material.envMap = null
    })
    entry.body.removeFromParent()
    if (entry.body !== custom) disposeModel(entry.body)
    entry.body = null
    entry.rig = null
  }
  function mount(model, rig) {
    releaseBody()
    entry.body = model
    entry.rig = rig
    entry.finish = null
    if (reflections) model.traverse(node => {
      if (!node.material?.isMeshStandardMaterial) return
      node.material.envMap = reflections
      node.material.envMapIntensity = node.material.metalness > .4 ? .46 : .16
    })
    pose.add(model)
  }
  mount(body, custom ? null : body.getObjectByName(preset))
  entry.dispose = () => {
    entry.request?.abort()
    releaseBody()
    disposeDioramaObject(entry.root)
  }
  entry.loadAsset = async (assetId, load) => {
    const controller = new AbortController()
    entry.request?.abort()
    entry.request = controller
    const model = await load(assetId, controller.signal)
    if (controller.signal.aborted) {
      disposeModel(model)
      return
    }
    mount(model, null)
    updateSculptAppearance(entry, entry.spec)
    entry.root.updateMatrixWorld(true)
  }
  updateSculptAppearance(entry, spec)
  return entry
}

function restoreFlash(item) {
  if (!item.flash) return
  for (const [mat, [emissive, intensity]] of item.flash) {
    mat.emissive.copy(emissive)
    mat.emissiveIntensity = intensity
  }
  item.flash = null
}

export function animateSculpt(item, now, dt, reducedMotion) {
  const { pose, rig, facingYaw, feedbackStarted } = item
  const delta = facingYaw - pose.rotation.y
  const angle = Math.atan2(Math.sin(delta), Math.cos(delta))
  pose.rotation.y += angle * (reducedMotion ? 1 : 1 - Math.exp(-dt / 85))
  const phase = item.attackStarted == null ? 0 : (now - item.attackStarted - 187) / 520
  const strike = !reducedMotion && phase > 0 && phase < 1 ? Math.sin(phase * Math.PI) ** 2 : 0
  pose.rotation.x = rig ? 0 : strike * .33
  pose.position.set(Math.sin(pose.rotation.y) * strike * .18, .162, Math.cos(pose.rotation.y) * strike * .18)
  if (rig) poseSculpt(rig, reducedMotion ? 0 : now, strike)
  if (feedbackStarted != null && now - feedbackStarted < 480) {
    if (!item.flash) {
      item.flash = new Map()
      item.body.traverse(node => {
        for (const mat of [].concat(node.material || [])) if (mat.emissive && !item.flash.has(mat)) {
          item.flash.set(mat, [mat.emissive.clone(), mat.emissiveIntensity])
          mat.emissive.setHex(({ heal: 0x22ef9f, crit: 0xffbb23, miss: 0x93daff })[item.feedbackKind] ?? 0xff3618)
        }
      })
    }
    for (const mat of item.flash.keys()) mat.emissiveIntensity = 1.67 * (1 - (now - feedbackStarted) / 480)
  } else restoreFlash(item)
  return Math.abs(angle) > .001 || strike > 0
}
