import * as T from 'three'
import { OrbitControls } from 'three/examples/jsm/controls/OrbitControls.js'
import { RoomEnvironment } from 'three/examples/jsm/environments/RoomEnvironment.js'
import { addVolume } from '../utils/dioramaSceneEngine'
import { dioramaColor } from '../utils/dioramaTerrain'
import { animateDioramaMiniature, createDioramaBase, createDioramaMiniature, disposeDioramaObject,
  updateDioramaMiniature } from '../utils/dioramaMiniatures'
import { detectWebGlTier } from '../utils/combatRendererMode'
import { stageLayout, scenery } from './stages'
import { poseSculpt } from '../utils/dioramaSculptedMiniatures'
import { createTurntable, fittedSculpt } from './turntable'
import { applyFinish, disposeModel } from './models'

const radians = T.MathUtils.degToRad
const center = new T.Vector3(3, .627, 2)
const local = new T.Vector3()
function contactShadow(entry, doc) {
  const canvas = doc.createElement('canvas')
  canvas.width = canvas.height = 96
  const ctx = canvas.getContext('2d')
  const shade = ctx.createRadialGradient(48, 48, 0, 48, 48, 48)
  shade.addColorStop(0, '#000')
  shade.addColorStop(.54, 'rgba(0,0,0,.84)')
  shade.addColorStop(1, 'rgba(0,0,0,0)')
  ctx.fillStyle = shade
  ctx.fillRect(0, 0, 96, 96)
  const shadow = new T.Mesh(new T.PlaneGeometry(1.34, 1.34), new T.MeshBasicMaterial({
    map: new T.CanvasTexture(canvas), transparent: true, depthWrite: false, opacity: .91 }))
  shadow.rotation.x = -Math.PI / 2
  shadow.position.y = .008
  shadow.renderOrder = -1
  shadow.raycast = () => {}
  entry.root.add(shadow)
}

export function makePiece(unit, doc, custom) {
  if (unit.format === 'card') return createDioramaMiniature(unit, doc)
  const entry = createDioramaBase(unit)
  const imported = unit.format === 'custom' && custom
  const body = imported || fittedSculpt(unit.id)
  const pose = new T.Group()
  pose.name = 'painted-figure'
  pose.position.y = .162
  entry.facingYaw = radians(unit.facing || 0)
  pose.rotation.y = entry.facingYaw
  entry.rig = imported ? null : body.getObjectByName(unit.id)
  pose.add(body)
  entry.pivot.add(pose)
  entry.body = body
  entry.pose = pose
  entry.dispose = () => {
    restoreFlash(entry)
    body.removeFromParent()
    if (!imported) disposeModel(body)
    disposeDioramaObject(entry.root)
  }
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
  const phase = (now - item.attackStarted - 187) / 520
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
          mat.emissive.setHex(0xff3618)
        }
      })
    }
    for (const mat of item.flash.keys()) mat.emissiveIntensity = 1.67 * (1 - (now - feedbackStarted) / 480)
  } else restoreFlash(item)
  return Math.abs(angle) > .001 || strike > 0
}

function shadeSurface(group) {
  const visited = new Set()
  group.traverse(node => {
    if (!node.isMesh) return
    for (const mat of [].concat(node.material)) {
      if (!mat.isMeshStandardMaterial || visited.has(mat)) continue
      visited.add(mat)
      mat.envMapIntensity = node.name === 'standee-portrait' ? .52 : mat.metalness > .4 ? .46 : .12
    }
  })
}

function lighting(scene, mine, hardware) {
  const hemi = new T.HemisphereLight(dioramaColor('#c5eaff'), dioramaColor('#4c2d37'), .51)
  const key = new T.DirectionalLight(dioramaColor('#ffddba'), 1.92)
  key.position.set(-1.6, 6.64, 5.08)
  key.target.position.copy(center)
  key.castShadow = true
  key.shadow.mapSize.setScalar(hardware ? 2048 : 1024)
  Object.assign(key.shadow.camera, { left: -5.9, right: 5.9, top: 5.9, bottom: -5.9, near: .15, far: 20 })
  key.shadow.camera.updateProjectionMatrix()
  key.shadow.bias = -.00038
  key.shadow.normalBias = .014
  const rim = new T.DirectionalLight(dioramaColor(mine ? '#ffa754' : '#8ed8ff'), 2.26)
  rim.position.set(4, 3, -6)
  const fire = new T.PointLight(dioramaColor('#ff9130'), 4.1, 3.36, 2)
  const lamp = new T.PointLight(dioramaColor('#ff9223'), 5, 3.98, 2)
  lamp.position.set(.86, 2.1, 1.274)
  const fill = new T.PointLight(dioramaColor(mine ? '#19abf5' : '#ff9b42'), 4.21, 3.4, 2)
  fill.position.set(6, 2.319, 1.406)
  scene.add(hemi, key, key.target, rim, fire, lamp, fill)
  return { key, fire, rim, fill }
}

export function buildSpell(kind, point, layout) {
  const group = new T.Group()
  if (kind === 'none') return group
  addVolume(group, { kind, center: point, origin: point, radiusFt: kind === 'sphere' ? 20 : 8, heightFt: 35, sizeFt: 12, lengthFt: 15,
    widthFt: kind === 'cone' ? 15 : 4, grounded: true, yaw: Math.PI * .81 }, layout.cells)
  const volume = group.getObjectByName('spell-volume-' + kind)
  if (kind === 'sphere') {
    // The ground cuts through the centre of a 20 ft sphere.
    volume.geometry.setDrawRange(0, volume.geometry.index.count / 2)
    volume.scale.y = 1 / .28
    volume.material.opacity = .125
    const fire = new T.PointLight(dioramaColor('#ff7219'), 6, 6.25, 1.9)
    fire.name = 'fireball-core'
    fire.position.copy(volume.position)
    fire.position.y += 1.32
    group.add(fire)
    const motes = Array.from({ length: 230 }, (_, i) => {
      const t = i * 2.39996, h = .15 + (i % 37) * .095
      const r = Math.sqrt(16 - h * h) * (.88 + .12 * Math.sin(7 * i))
      return new T.Vector3(Math.cos(t) * r, h, Math.sin(t) * r)
    })
    const sparks = new T.Points(new T.BufferGeometry().setFromPoints(motes), new T.PointsMaterial({
      color: 0xff9f43, size: .036, transparent: true, opacity: .82, blending: T.AdditiveBlending, depthWrite: false
    }))
    sparks.position.copy(volume.position)
    sparks.name = 'embers'
    group.add(sparks)
    const threads = new T.LineBasicMaterial({ color: 0xff8c26, transparent: true, opacity: .61, depthWrite: false, blending: T.AdditiveBlending })
    for (let k = 0; k < 4; k++) {
      const points = Array.from({ length: 146 }, (_, i) => {
        const t = i * .042 + k * 1.571, h = .11 + i * .019 + .096 * Math.cos(t * 7)
        const r = Math.sqrt(16 - h * h)
        return new T.Vector3(r * Math.cos(t), h, r * Math.sin(t))
      })
      const strand = new T.Line(new T.BufferGeometry().setFromPoints(points), threads)
      strand.position.copy(volume.position)
      group.add(strand)
    }
    volume.position.y += .09
  }
  if (kind === 'cone') {
    volume.scale.y = 2.5
    volume.position.y += .72
  }
  if (kind === 'cylinder' || kind === 'cone') {
    const mat = new T.LineBasicMaterial({ color: volume.material.color, transparent: true, opacity: .28, depthWrite: false })
    volume.add(new T.LineSegments(new T.EdgesGeometry(volume.geometry, 9), mat))
  }
  return group
}

function studioEnvironment(renderer, scene) {
  const studio = new RoomEnvironment()
  const generator = new T.PMREMGenerator(renderer)
  try {
    const map = generator.fromScene(studio, .031)
    scene.environment = map.texture
    return map
  } finally {
    generator.dispose()
    disposeDioramaObject(studio)
  }
}

export function startFoundry(canvas, callbacks, preview) {
  const tier = detectWebGlTier()
  if (tier === 'none') throw new Error('浏览器未提供 WebGL，无法打开立体沙盘')
  const hardware = tier === 'hardware'
  const renderer = new T.WebGLRenderer({ canvas, antialias: true, alpha: true, powerPreference: 'high-performance' })
  renderer.outputEncoding = T.sRGBEncoding
  renderer.toneMapping = T.ACESFilmicToneMapping
  renderer.toneMappingExposure = .787
  renderer.shadowMap.enabled = true
  renderer.shadowMap.type = T.PCFSoftShadowMap
  renderer.shadowMap.autoUpdate = false
  renderer.setPixelRatio(Math.min(devicePixelRatio || 1, hardware ? 2 : 1.25))
  const scene = new T.Scene()
  const env = studioEnvironment(renderer, scene)
  const camera = new T.PerspectiveCamera(32, 1, .065, 88)
  scene.fog = new T.Fog('#172d3a', 25, 45)
  const lights = lighting(scene, false, hardware)
  const controls = new OrbitControls(camera, canvas)
  controls.enableDamping = true
  controls.dampingFactor = .115
  controls.minPolarAngle = radians(12)
  controls.maxPolarAngle = radians(83)
  controls.minDistance = 1.96
  controls.maxDistance = 26
  controls.enablePan = false
  controls.zoomSpeed = .88
  const entries = new Map(), imported = new Map(), replacements = new Map()
  const motion = matchMedia('(prefers-reduced-motion: reduce)').matches
  let layout, terrain, spell, config, signature, spellKey, frame, last = 0, dirty = true, disposed = false
  function invalidate() { dirty = true }
  const turntable = createTurntable(preview, renderer, scene.environment, invalidate)
  controls.addEventListener('change', invalidate)

  function resetCamera() {
    const entry = config?.focus && entries.get(config.selected)
    const target = entry ? local.copy(entry.root.position).add(new T.Vector3(0, 1.027, 0)) : center
    const pitch = radians(entry ? 14 : 30), yaw = radians(entry ? 14 : 16)
    const distance = entry ? Math.max(5.92, 3.68 / camera.aspect) : Math.max(16.93, 18.92 / camera.aspect)
    controls.target.copy(target)
    camera.position.setFromSphericalCoords(distance, Math.PI / 2 - pitch, yaw).add(target)
    controls.update()
    invalidate()
  }
  function resize() {
    const { width, height } = canvas.getBoundingClientRect()
    if (!width || !height) return
    camera.aspect = width / height
    camera.updateProjectionMatrix()
    renderer.setSize(width, height, false)
    resetCamera()
  }
  const observer = new ResizeObserver(resize)
  observer.observe(canvas)
  resize()
  function drop(id) {
    entries.get(id)?.dispose()
    entries.delete(id)
  }
  function clearImports() {
    for (const obj of replacements.values()) if (obj) disposeModel(obj)
    replacements.clear()
    for (const obj of imported.values()) disposeModel(obj)
    imported.clear()
  }
  function setConfig(next) {
    const old = config
    config = next
    const { stage, triggered, units, selected, focus, markers } = config
    const reframe = old?.stage !== stage
    if (reframe && old) {
      for (const id of entries.keys()) drop(id)
      clearImports()
    }
    // Swap at the React configuration boundary. No RAF can observe an
    // empty seat between parsing the GLB and committing its new controls.
    for (const [id, body] of replacements) {
      drop(id)
      const previous = imported.get(id)
      if (previous) disposeModel(previous)
      if (body) imported.set(id, body)
      else imported.delete(id)
    }
    replacements.clear()
    const key = stage.id + triggered.join(',')
    if (key !== signature) {
      if (terrain) disposeDioramaObject(terrain.board)
      layout = stageLayout(stage, triggered)
      terrain = scenery(stage, layout, canvas.ownerDocument)
      shadeSurface(terrain.board)
      scene.add(terrain.board)
      const mine = stage.id === 'mine'
      lights.rim.color.copy(dioramaColor(mine ? '#ff9753' : '#8ed8ff'))
      lights.fill.color.copy(dioramaColor(mine ? '#19abf5' : '#ff9b42'))
      const source = layout.props.find(p => p.kind === (mine ? 'chandelier' : 'brazier'))
      const flameHeight = source.state === 'intact' ? (mine ? 1.65 : 1) : .42
      lights.fire.position.set(source.x, source.surfaceY + flameHeight, source.y)
      signature = key
    }
    for (const unit of units) {
      const { id, x, y, format, scale } = unit
      const surfaceY = layout.cells.find(c => c.x === x && c.y === y).surfaceY + (stage.id === 'mine' && y === 2 ? .095 : .018)
      let item = entries.get(id)
      const props = { ...unit, surfaceY, isTarget: id === selected }
      if (!item || item.format !== format) {
        drop(id)
        item = makePiece(props, canvas.ownerDocument, imported.get(id))
        item.root.getObjectByName('miniature-markers').traverse(node => {
          if (node.isMesh && node.material?.isMeshBasicMaterial && !node.material.map) {
            node.material.toneMapped = false
            node.material.color.convertSRGBToLinear()
          }
        })
        contactShadow(item, canvas.ownerDocument)
        item.format = format
        entries.set(id, item)
        scene.add(item.root)
      }
      if (item.body && item.finish !== unit.finish) {
        restoreFlash(item)
        applyFinish(item.body, unit.finish)
        item.finish = unit.finish
      }
      shadeSurface(item.root)
      item.root.visible = !focus || id === selected
      updateDioramaMiniature(item, props)
      item.hp.material.color.convertSRGBToLinear()
      item.root.getObjectByName('miniature-markers').visible = markers
      if (item.pose) {
        item.pose.scale.setScalar(scale)
        item.facingYaw = radians(unit.facing)
      } else {
        const plate = item.pivot.getObjectByName('acrylic-standee')
        plate.scale.setScalar(scale)
        plate.position.y = .165 + .57 * scale
      }
    }
    if (next.action && old?.action !== next.action) {
      const { actor, target } = next.action
      if (actor) entries.get(actor).attackStarted = performance.now()
      entries.get(target).hitTime = performance.now() + (actor && !motion ? 375 : 0)
    }
    const nextSpellKey = key + config.spell + config.aim.x + ',' + config.aim.y
    if (spellKey !== nextSpellKey) {
      if (spell) disposeDioramaObject(spell)
      spell = buildSpell(config.spell, config.aim, layout)
      scene.add(spell)
      spellKey = nextSpellKey
    }
    if (reframe || old?.focus !== focus || (focus && selected !== old?.selected)) resetCamera()
    if (focus) {
      const point = entries.get(selected).root.position
      const nextTarget = local.copy(point).add(new T.Vector3(0, 1.027, 0))
      camera.position.add(nextTarget).sub(controls.target)
      controls.target.copy(nextTarget)
    }
    renderer.shadowMap.needsUpdate = true
    invalidate()
  }
  function frameLoop(now) {
    frame = requestAnimationFrame(frameLoop)
    if (!config || document.hidden || now - last < (hardware ? 16 : 42)) return
    const dt = Math.min(64, now - last)
    last = now
    controls.update()
    if (!dirty && motion && !config.spin && !Array.from(entries.values()).some(e => e.hitTime != null || e.flash || e.feedbackStarted + 500 > now)) return
    const distance = camera.position.distanceTo(controls.target)
    scene.fog.near = config.focus ? distance + .19 : 29
    scene.fog.far = config.focus ? distance + 5.6 : 52
    const yaw = controls.getAzimuthalAngle()
    for (const item of entries.values()) {
      if (!item.root.visible) continue
      if (item.hitTime != null && now >= item.hitTime) {
        item.feedbackId = item.hitTime
        item.hitTime = null
        item.feedbackStarted = null
      }
      const tilt = item.pivot.rotation.x
      animateDioramaMiniature(item, now, item.pose ? 0 : yaw, motion)
      if (item.pose && animateSculpt(item, now, dt, motion)) renderer.shadowMap.needsUpdate = true
      if (Math.abs(tilt - item.pivot.rotation.x) > .001) renderer.shadowMap.needsUpdate = true
    }
    if (!motion) {
      lights.fire.intensity = 4.1 + Math.sin(now * .0041) * .43 + Math.cos(now * .018) * .129
      for (const m of terrain.animated) m.emissiveIntensity = .86 + .19 * Math.sin(now * .006)
    }
    if (config.spell === 'sphere' && !motion) {
      spell.getObjectByName('fireball-core').intensity = 5.2 + 1.1 * Math.sin(now * .008)
      spell.getObjectByName('embers').rotation.y = now * .00014
    }
    const unit = config.units.find(u => u.id === config.selected)
    turntable.render(unit, entries.get(unit.id).body || imported.get(unit.id), dt, config.spin)
    dirty = false
    renderer.render(scene, camera)
  }
  frame = requestAnimationFrame(frameLoop)

  const ray = new T.Raycaster()
  function pick(event) {
    const rect = canvas.getBoundingClientRect()
    ray.setFromCamera({ x: (event.clientX - rect.left) / rect.width * 2 - 1, y: 1 - 2 * (event.clientY - rect.top) / rect.height }, camera)
    const hits = ray.intersectObjects([...Array.from(entries.values(), e => e.root).filter(root => root.visible), terrain.board])
    for (const hit of hits) {
      let node = hit.object
      while (node) {
        if (!node.visible || node.name === 'miniature-markers') break
        if (node.parent === scene && entries.get(node.userData.unitId)?.root === node) return { unitId: node.userData.unitId }
        if (node.parent?.parent === terrain.board && node.userData.propId) return { propId: node.userData.propId }
        if (node.parent === terrain.board && node.name === 'terrain-cell') return { cell: layout.cells.find(c => c.key === node.userData.gridKey) }
        node = node.parent
      }
    }
    return {}
  }
  let start
  function down(e) { start = e.isPrimary && e.button === 0 ? { x: e.clientX, y: e.clientY } : null }
  function up(e) {
    const origin = start
    start = null
    if (!origin || !config || Math.hypot(e.clientX - origin.x, e.clientY - origin.y) > 5) return
    const target = pick(e)
    if (target.unitId) callbacks.select(target.unitId, e.detail >= 2)
    else if (target.propId) callbacks.prop(target.propId)
    else if (target.cell) callbacks.cell(target.cell)
  }
  function hover(e) {
    if (!config || e.buttons) return
    const target = pick(e)
    canvas.style.cursor = target.unitId || target.propId ? 'pointer' : target.cell ? 'crosshair' : 'grab'
    const prop = layout.props.find(p => p.id === target.propId)
    const title = target.unitId ? config.units.find(u => u.id === target.unitId).name : prop ?
      (prop.state === 'intact' ? prop.action : '复原' + prop.label) : target.cell ?
        `地势 +${target.cell.z_ft} 尺 · ${config.spell === 'none' ? '移动选中棋子' : '移动法术范围'}` : '拖动环视'
    if (canvas.title !== title) canvas.title = title
  }
  function contextLost(e) {
    e.preventDefault()
    callbacks.error('WebGL 上下文中断，请重新载入沙盘')
  }
  const listeners = { pointerdown: down, pointerup: up, pointermove: hover, webglcontextlost: contextLost }
  for (const [type, fn] of Object.entries(listeners)) canvas.addEventListener(type, fn)
  return {
    setConfig, resetCamera,
    zoom(factor) {
      const delta = camera.position.clone().sub(controls.target).multiplyScalar(factor)
      camera.position.copy(controls.target).add(delta)
      controls.update()
    },
    model(id) { return entries.get(id)?.pose },
    replace(id, body) {
      if (disposed) { if (body) disposeModel(body); return }
      const pending = replacements.get(id)
      if (pending) disposeModel(pending)
      replacements.set(id, body)
    },
    dispose() {
      disposed = true
      cancelAnimationFrame(frame)
      observer.disconnect()
      for (const [type, fn] of Object.entries(listeners)) canvas.removeEventListener(type, fn)
      controls.dispose()
      turntable.dispose()
      for (const id of entries.keys()) drop(id)
      clearImports()
      lights.key.shadow.dispose()
      env.dispose()
      disposeDioramaObject(scene)
      renderer.dispose()
    },
  }
}
