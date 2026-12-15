import * as THREE from 'three'
import { loadStandeePortrait, standeeEmblemTexture, standeeLabelTexture } from './dioramaStandeeArt'
import { dioramaColor } from './dioramaTerrain'

export const FALLEN_STANDEE_ANGLE = THREE.MathUtils.degToRad(82)
const ACCENTS = { player: '#f5ce74', ally: '#5ce6f7', enemy: '#ff5c66' }
const STANDEE_FALLEN_STATES = new Set(['dead', 'dying', 'stable', 'unconscious'])

export function disposeDioramaObject(group) {
  const resources = new Set()
  function collect(material) {
    if (!material || resources.has(material)) return
    resources.add(material)
    for (const value of Object.values(material)) {
      if (value?.isTexture || value?.isWebGLRenderTarget) resources.add(value)
    }
  }
  group.traverse(object => {
    if (object.geometry) resources.add(object.geometry)
    if (Array.isArray(object.material)) object.material.forEach(collect)
    else collect(object.material)
    if (object.userData.unusedMaterials) {
      object.userData.unusedMaterials.forEach(collect)
      delete object.userData.unusedMaterials
    }
  })
  for (const resource of resources) resource.dispose()
  group.removeFromParent()
  group.clear()
}

function mesh(parent, name, geometry, material, x, y, z) {
  const object = new THREE.Mesh(geometry, material)
  object.name = name
  object.position.set(x, y, z)
  parent.add(object)
  return object
}

function horizontalRing(parent, name, inner, outer, color, opacity, y, arc = Math.PI * 2) {
  const ring = mesh(parent, name, new THREE.RingGeometry(inner, outer, 64, 1, 0, arc),
    new THREE.MeshBasicMaterial({ color, transparent: true, opacity, depthWrite: false, side: THREE.DoubleSide }), 0, y, 0)
  ring.rotation.x = -Math.PI / 2
  return ring
}

function metal(color, metalness) {
  return new THREE.MeshStandardMaterial({ color: dioramaColor(color), metalness, roughness: .44 })
}

export function createDioramaBase(unit) {
  const root = new THREE.Group()
  root.name = 'miniature'
  root.userData.unitId = unit.id
  const accent = ACCENTS[unit.side]
  const pivot = new THREE.Group()
  pivot.name = 'miniature-pivot'
  root.add(pivot)
  const stationary = new THREE.Group()
  stationary.name = 'miniature-markers'
  root.add(stationary)
  const puck = mesh(pivot, 'base-puck', new THREE.CylinderGeometry(.38, .43, .105, 28), metal('#77542e', .68), 0, .06, 0)
  const inset = mesh(pivot, 'base-inset', new THREE.CylinderGeometry(.34, .36, .065, 28), metal('#271f24', .35), 0, .128, 0)
  puck.castShadow = inset.castShadow = true
  horizontalRing(pivot, 'allegiance-trim', .325, .355, accent, .8, .162)
  horizontalRing(stationary, 'hp-background', .442, .48, '#25232d', .94, .019)
  const hp = horizontalRing(stationary, 'hp-arc', .442, .478, '#9cda92', .95, .023, Math.max(unit.hpRatio, .0001) * Math.PI * 2)
  const turn = horizontalRing(stationary, 'turn-runes', .49, .52, accent, .9, .03)
  for (let i = 0; i < 8; i++) {
    const angle = i * Math.PI / 4
    const mark = mesh(turn, 'turn-glyph', new THREE.PlaneGeometry(.045, .045),
      new THREE.MeshBasicMaterial({ color: accent, depthWrite: false, side: THREE.DoubleSide }),
      Math.cos(angle) * .55, Math.sin(angle) * .55, 0)
    mark.rotation.z = angle + Math.PI / 4
  }
  const truce = horizontalRing(stationary, 'surrendered-ring', .45, .54, '#ffdfa5', .90, .033)
  const concentration = horizontalRing(stationary, 'concentration-ring', .526, .552, '#a989fa', .68, .069)
  const target = horizontalRing(stationary, 'target-ring', .565, .594, '#ffe8c0', .85, .033)
  for (let i = 0; i < 4; i++) {
    const angle = i * Math.PI / 2 + Math.PI / 4
    mesh(target, 'target-notch', new THREE.PlaneGeometry(.075, .075),
      new THREE.MeshBasicMaterial({ color: '#ffd779', side: THREE.DoubleSide }),
      Math.cos(angle) * .59, Math.sin(angle) * .59, 0).rotation.z = angle
  }

  return { root, pivot, turn, truce, concentration, target, hp, hpRatio: unit.hpRatio }
}

export function addMiniatureLabel(pivot, unit, document, artwork, height) {
  if (!unit.tokenLabel) return null
  const accent = ACCENTS[unit.side]
  return mesh(pivot, 'token-label', new THREE.PlaneGeometry(.36, .105),
    new THREE.MeshBasicMaterial({ map: (artwork.label || standeeLabelTexture)(document, unit.tokenLabel, accent),
      transparent: true, alphaTest: .03, depthWrite: false, side: THREE.DoubleSide }), 0, height, 0)
}

export function createDioramaMiniature(unit, document, artwork = {}) {
  const base = createDioramaBase(unit)
  const { root, pivot } = base
  const accent = ACCENTS[unit.side]
  const plate = mesh(pivot, 'acrylic-standee', new THREE.BoxGeometry(.77, 1.14, .042),
    new THREE.MeshStandardMaterial({ color: dioramaColor(accent), transparent: true, opacity: .45, roughness: .28, depthWrite: false }), 0, .735, -.019)
  plate.rotation.x = -.15
  for (const x of [-.375, .375]) {
    mesh(plate, 'acrylic-edge', new THREE.BoxGeometry(.016, 1.13, .047), metal(accent, .24), x, 0, 0)
  }
  mesh(plate, 'acrylic-top', new THREE.BoxGeometry(.74, .015, .044), metal(accent, .24), 0, .56, 0)
  const material = new THREE.MeshStandardMaterial({
    color: dioramaColor('#f8f2e7'), roughness: .67, metalness: .02, emissive: '#000000',
    map: (artwork.emblem || standeeEmblemTexture)(document, unit, accent),
    transparent: true, alphaTest: .03, side: THREE.DoubleSide,
  })
  mesh(plate, 'standee-portrait', new THREE.PlaneGeometry(.727, 1.09), material, 0, 0, .026)
  addMiniatureLabel(pivot, unit, document, artwork, 1.41)
  const controller = new AbortController()
  if (unit.art?.kind && unit.art.kind !== 'emblem') {
    Promise.resolve().then(() => {
      if (controller.signal.aborted) return null
      return (artwork.load || loadStandeePortrait)(document, unit.art, controller.signal)
    }).then(texture => {
      if (!texture) return
      if (controller.signal.aborted) { texture.dispose(); return }
      material.map?.dispose()
      material.map = texture
      material.needsUpdate = true
    }).catch(() => { /* The sculpted emblem remains visible when an image fails. */ })
  }
  const entry = { ...base, material,
    dispose() { controller.abort(); disposeDioramaObject(root) } }
  return placeDioramaMiniature(entry, unit)
}

export function placeDioramaMiniature(entry, unit) {
  const { pivot } = entry
  updateDioramaMiniature(entry, unit)
  pivot.rotation.x = entry.tilt
  pivot.position.y = Math.sin(entry.tilt) * .37
  return entry
}

export function updateDioramaMiniature(entry, unit) {
  const { root, hp, turn, truce, concentration, target } = entry
  root.position.set(unit.x ?? 0, unit.surfaceY ?? 0, unit.y ?? 0)
  root.userData.lifeState = unit.lifeState
  entry.tilt = STANDEE_FALLEN_STATES.has(unit.lifeState) ? FALLEN_STANDEE_ANGLE : 0
  turn.visible = unit.isCurTurn
  truce.visible = unit.lifeState === 'surrendered'
  concentration.visible = unit.concentration
  target.visible = unit.isTarget || unit.canHelp
  hp.visible = unit.hpRatio > 0
  if (entry.hpRatio !== unit.hpRatio) {
    hp.geometry.dispose()
    hp.geometry = new THREE.RingGeometry(.442, .478, 64, 1, 0, Math.max(unit.hpRatio, .0001) * Math.PI * 2)
    entry.hpRatio = unit.hpRatio
  }
  hp.material.color.set(unit.hpRatio < .34 ? '#f07e62' : '#a9d998')
  if (unit.feedback?.id != null && unit.feedback.id !== entry.feedbackId) {
    entry.feedbackId = unit.feedback.id
    entry.feedbackKind = unit.feedback.kind
    entry.feedbackStarted = null
  }
}

export function animateDioramaMiniature(entry, time, yaw, reducedMotion) {
  const { pivot, material, turn, concentration, target } = entry
  entry.root.rotation.y = entry.pose ? 0 : yaw
  pivot.rotation.x = reducedMotion ? entry.tilt : THREE.MathUtils.lerp(pivot.rotation.x, entry.tilt, .16)
  pivot.position.y = Math.sin(pivot.rotation.x) * .37
  let shake = 0
  if (entry.feedbackId != null) {
    entry.feedbackStarted ??= time
    const age = (time - entry.feedbackStarted) / 480
    const pulse = Math.max(0, 1 - age)
    const kind = entry.feedbackKind
    const color = kind === 'heal' ? '#46f79b' : kind === 'crit' ? '#ffd15c' : kind === 'miss' ? '#8cb5e5' : '#fc514a'
    if (material) {
      material.emissive.set(color)
      material.emissiveIntensity = pulse * (kind === 'crit' ? 1.5 : .9)
    }
    if (!reducedMotion) shake = Math.sin(age * 22) * pulse * .09
  }
  pivot.position.x = shake
  if (!reducedMotion) {
    turn.rotation.z = time * .00064
    concentration.material.opacity = .51 + Math.sin(time * .003) * .2
    target.material.opacity = .73 + Math.sin(time * .005) * .23
  }
}
