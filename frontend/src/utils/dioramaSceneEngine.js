import * as THREE from 'three'
import { animateSculpt, createSculptedBattleMiniature, studioEnvironment, updateSculptAppearance } from './miniatureCasting'
import { loadMiniatureAsset } from './miniatureAsset'
import { resolveMiniatureSpec } from './miniaturePresetResolver'
import { detectWebGlTier } from './combatRendererMode'
import { TABLETOP_HEIGHT_PER_FOOT } from './combatSceneViewModel'
import {
  addMiniatureLabel, animateDioramaMiniature, createDioramaMiniature, disposeDioramaObject, placeDioramaMiniature, updateDioramaMiniature,
} from './dioramaMiniatures'
import { addDioramaMesh, buildDioramaTerrain, dioramaColor, DIORAMA_THEMES } from './dioramaTerrain'

const DEFAULT_YAW = THREE.MathUtils.degToRad(-31)
const DEFAULT_PITCH = THREE.MathUtils.degToRad(50)
const MIN_PITCH = THREE.MathUtils.degToRad(32)
const MAX_PITCH = THREE.MathUtils.degToRad(74)
const VERTICAL_GRID_SCALE = TABLETOP_HEIGHT_PER_FOOT * 5
const VOLUME_COLORS = { sphere: '#fb9455', cube: '#60d9e5', cylinder: '#a8e3ff', cone: '#ffbc65', line: '#bfa1ff' }

function translucent(color, opacity, side = THREE.DoubleSide) {
  return new THREE.MeshBasicMaterial({ color: dioramaColor(color), transparent: true, opacity, depthWrite: false, side, toneMapped: false })
}

function putOnSurface(parent, name, geometry, color, opacity, x, height, z) {
  const mesh = addDioramaMesh(parent, name, geometry, translucent(color, opacity), x, height, z)
  mesh.rotation.x = -Math.PI / 2
  mesh.receiveShadow = false
  return mesh
}

function addOutline(parent, name, color, width, depth, x, height, z) {
  const w = width / 2, d = depth / 2
  const points = [[-w, -d], [w, -d], [w, d], [-w, d]]
  const line = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints(
    points.map(([dx, dz]) => new THREE.Vector3(x + dx, height, z + dz)),
  ), new THREE.LineBasicMaterial({ color, transparent: true, opacity: .8, depthWrite: false }))
  line.name = name
  parent.add(line)
}

function addLine(parent, name, points, color, opacity = .9) {
  if (points.length < 2) return
  const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(points),
    new THREE.LineBasicMaterial({ color, transparent: true, opacity, depthWrite: false }))
  line.name = name
  parent.add(line)
}

function addMovementRoute(group, route, preview) {
  if (!route || !preview) return
  const points = []
  for (const [index, point] of route.points.entries()) {
    const previous = route.points[index - 1]
    if (previous && previous.surfaceY !== point.surfaceY) {
      const x = (previous.x + point.x) / 2, y = (previous.y + point.y) / 2
      points.push(new THREE.Vector3(x, previous.surfaceY + .055, y),
        new THREE.Vector3(x, point.surfaceY + .055, y))
    }
    points.push(new THREE.Vector3(point.x, point.surfaceY + .055, point.y))
  }
  addLine(group, 'movement-route', points, '#a1f8df')
  if (route.jump) {
    const path = route.jump.map(point => new THREE.Vector3(point.x, point.surfaceY + .07, point.y))
    addLine(group, 'jump-arc', path, '#f8d58a')
    const glow = new THREE.CatmullRomCurve3(path)
    const tube = addDioramaMesh(group, 'jump-arc-glow', new THREE.TubeGeometry(glow, 24, .018, 5, false),
      translucent('#ffdb91', .74), 0, 0, 0)
    tube.receiveShadow = false
  }
  const end = route.jump?.at(-1) || route.points.at(-1)
  putOnSurface(group, 'movement-landing', new THREE.RingGeometry(.22, .28, 34),
    '#c5fff0', .85, end.x, end.surfaceY + .059, end.y)
}

function addCoverSightline(group, sightline) {
  if (!sightline) return
  const { start, end } = sightline
  const from = new THREE.Vector3(start.x, start.surfaceY + .86, start.y)
  const to = new THREE.Vector3(end.x, end.surfaceY + .7, end.y)
  const mid = from.clone().lerp(to, .5)
  mid.y += .56
  addLine(group, 'cover-sightline', new THREE.QuadraticBezierCurve3(from, mid, to).getPoints(24), '#b2e6fa', .6)
}

export function addVolume(group, volume, cells) {
  if (!volume) return
  const color = VOLUME_COLORS[volume.kind]
  const { center, origin, kind } = volume
  const point = center || origin
  const groundY = cells.find(cell => cell.x === point.x && cell.y === point.y)?.surfaceY ?? 0
  let x = point.x, y = point.z == null ? groundY : point.z * TABLETOP_HEIGHT_PER_FOOT, z = point.y
  let geometry
  if (kind === 'sphere') {
    geometry = new THREE.SphereGeometry(volume.radiusFt / 5, 32, 20)
    geometry.scale(1, VERTICAL_GRID_SCALE, 1)
    putOnSurface(group, 'spell-ground-ring', new THREE.RingGeometry(volume.radiusFt / 5 - .065, volume.radiusFt / 5 + .025, 52),
      color, .6, x, groundY + .034, z)
  } else if (kind === 'cylinder') {
    const height = volume.heightFt * TABLETOP_HEIGHT_PER_FOOT
    geometry = new THREE.CylinderGeometry(volume.radiusFt / 5, volume.radiusFt / 5, height, 42)
    y += height / 2
  } else if (kind === 'cube') {
    const height = volume.sizeFt * TABLETOP_HEIGHT_PER_FOOT
    geometry = new THREE.BoxGeometry(volume.sizeFt / 5, height, volume.sizeFt / 5)
    if (volume.grounded) y += height / 2
  } else {
    const length = volume.lengthFt / 5
    if (kind === 'cone') {
      geometry = new THREE.ConeGeometry(volume.widthFt / 10, length, 32)
      geometry.rotateX(-Math.PI / 2)
      geometry.scale(1, VERTICAL_GRID_SCALE, 1)
    } else {
      geometry = new THREE.BoxGeometry(volume.widthFt / 5, .26, length)
    }
    x += Math.sin(volume.yaw) * length / 2
    z += Math.cos(volume.yaw) * length / 2
    if (kind === 'line') y += .23
  }
  const mesh = addDioramaMesh(group, `spell-volume-${kind}`, geometry,
    translucent(color, kind === 'sphere' ? .24 : .23), x, y, z)
  mesh.userData.shape = volume
  mesh.receiveShadow = false
  mesh.rotation.y = volume.yaw || 0
  if (kind === 'cube' || kind === 'line') {
    const outline = new THREE.LineSegments(new THREE.EdgesGeometry(geometry),
      new THREE.LineBasicMaterial({ color, transparent: true, opacity: .78, depthWrite: false }))
    outline.name = 'spell-volume-edges'
    mesh.add(outline)
  }
}

function buildOverlays(model) {
  const overlay = new THREE.Group()
  overlay.name = 'tactical-overlays'
  for (const cell of model.cells) {
    const { x, y: z, surfaceY } = cell
    if (cell.isThreat) putOnSurface(overlay, 'threat-area', new THREE.PlaneGeometry(.89, .89), '#ef6557', .18, x, surfaceY + .031, z)
    if (cell.isAoeRing || cell.isAoeCenter) {
      const color = VOLUME_COLORS[cell.aoeTemplate] || '#df9afd'
      putOnSurface(overlay, cell.isAoeCenter ? 'spell-center' : 'spell-footprint', new THREE.PlaneGeometry(.92, .92),
        color, cell.isAoeCenter ? .47 : .29, x, surfaceY + .039, z)
    }
    if (cell.isReachable || cell.isRoute || cell.coverPathHint) {
      const color = cell.coverPathHint ? '#f0c580' : cell.isRoute ? '#95ffd8' : '#559796'
      addOutline(overlay, cell.coverPathHint ? 'cover-path-cell' : 'movement-outline', color, .86, .86, x,
        cell.coverPathHint && cell.terrainKind === 'cover' ? surfaceY + .407 : surfaceY + .045, z)
    }
  }
  addMovementRoute(overlay, model.routeGeometry, model.preview)
  addCoverSightline(overlay, model.sightline)
  addVolume(overlay, model.volume, model.cells)
  return overlay
}

export function createDioramaSceneEngine({
  canvas, rendererFactory = options => new THREE.WebGLRenderer(options), artwork,
  requestFrame = callback => requestAnimationFrame(callback), cancelFrame = id => cancelAnimationFrame(id),
  onFrame, onError, reducedMotion = false, webGlTier = detectWebGlTier(), loadMiniature = loadMiniatureAsset,
} = {}) {
  const hardwareGraphics = webGlTier !== 'caveat'
  const renderer = rendererFactory({ canvas, antialias: hardwareGraphics, alpha: true,
    powerPreference: hardwareGraphics ? 'high-performance' : 'default' })
  renderer.outputEncoding = THREE.sRGBEncoding
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.toneMappingExposure = 1.1
  renderer.setPixelRatio(hardwareGraphics ? Math.min(2, globalThis.devicePixelRatio || 1) : 1)
  if (renderer.shadowMap) {
    renderer.shadowMap.enabled = hardwareGraphics
    if (hardwareGraphics) renderer.shadowMap.type = THREE.PCFSoftShadowMap
  }
  const scene = new THREE.Scene()
  scene.name = 'tabletop-diorama'
  const camera = new THREE.PerspectiveCamera(37, 1, .1, 3000)
  const raycaster = new THREE.Raycaster()
  const hemisphere = new THREE.HemisphereLight(dioramaColor('#bdd3dd'), dioramaColor('#28232e'), 1.05)
  const keyLight = new THREE.DirectionalLight(dioramaColor('#ffdeab'), 2.2)
  keyLight.castShadow = hardwareGraphics
  keyLight.shadow.mapSize.set(1024, 1024)
  keyLight.shadow.camera.near = .5
  keyLight.shadow.camera.far = 250
  keyLight.shadow.normalBias = .035
  const rim = new THREE.DirectionalLight(dioramaColor('#a0d7f3'), .73)
  const torch = new THREE.PointLight(dioramaColor('#ff9951'), 1.85, 9, 2)
  scene.add(hemisphere, keyLight, keyLight.target, rim, torch)
  const miniatures = new Map()
  const miniatureGroup = new THREE.Group()
  miniatureGroup.name = 'miniatures'
  scene.add(miniatureGroup)
  let board, overlays, boardSignature, overlaySignature, model, animatedHazards = []
  let frame, disposed = false, zoom = 1, yaw = DEFAULT_YAW, pitch = DEFAULT_PITCH
  const look = new THREE.Vector3()
  const destination = new THREE.Vector3()
  let initializedCamera = false
  let environment, previousTime
  let low = 0, high = 0

  function updateCamera(snap = false) {
    if (!model) return
    const { cam, viewWidth: w, viewHeight: h } = model
    destination.set(cam.x0 + (w - 1) / 2, low + (high - low) * .36, cam.y0 + (h - 1) / 2)
    const horizontal = ((w + 1) * Math.abs(Math.cos(yaw)) + (h + 1) * Math.abs(Math.sin(yaw))) / 2
    const depth = ((h + 1) * Math.abs(Math.cos(yaw)) + (w + 1) * Math.abs(Math.sin(yaw))) / 2
    const vertical = depth * Math.sin(pitch) + (high - low + 1) * .67
    const tangent = Math.tan(THREE.MathUtils.degToRad(camera.fov) / 2)
    const distance = (Math.max(horizontal / (tangent * camera.aspect), vertical / tangent) + depth * .51) / zoom
    const elevation = Math.sin(pitch) * distance
    const reach = Math.cos(pitch) * distance
    if (snap || reducedMotion) {
      look.copy(destination)
      camera.position.set(destination.x + Math.sin(yaw) * reach, destination.y + elevation, destination.z + Math.cos(yaw) * reach)
    } else {
      look.lerp(destination, .2)
      camera.position.lerp(new THREE.Vector3(destination.x + Math.sin(yaw) * reach, destination.y + elevation,
        destination.z + Math.cos(yaw) * reach), .20)
    }
    camera.lookAt(look)
    camera.updateMatrixWorld()
  }

  function resize(width, height) {
    if (disposed || width <= 0 || height <= 0) return
    renderer.setSize(width, height, false)
    camera.aspect = width / height
    camera.updateProjectionMatrix()
    updateCamera(true)
    onFrame?.(project)
  }

  function frameLoop(time) {
    if (disposed) return
    frame = requestFrame(frameLoop)
    if (previousTime !== undefined && time - previousTime < 26) return
    const dt = previousTime == null ? 33 : Math.min(time - previousTime, 100)
    previousTime = time
    updateCamera()
    const angle = Math.atan2(camera.position.x - look.x, camera.position.z - look.z)
    for (const entry of miniatures.values()) {
      animateDioramaMiniature(entry, time, angle, reducedMotion)
      if (entry.pose) {
        if (entry.label) entry.label.quaternion.copy(camera.quaternion)
        if (entry.attackId != null) entry.attackStarted ??= time
        animateSculpt(entry, time, dt, reducedMotion)
      }
    }
    if (!reducedMotion) {
      torch.intensity = 1.72 + .17 * Math.sin(time * .007) + .09 * Math.cos(time * .013)
      for (const material of animatedHazards) material.emissiveIntensity = .69 + Math.sin(time * .003) * .24
    }
    try {
      renderer.render(scene, camera)
      onFrame?.(project)
    } catch (error) {
      dispose()
      if (onError) onError(error)
      else throw error
    }
  }

  function clearBoard() {
    if (!board) return
    for (const material of board.userData.unusedMaterials) material.dispose()
    disposeDioramaObject(board)
  }

  function setModel(next, options = {}) {
    if (disposed) return
    model = next
    zoom = options.zoom || 1
    const theme = DIORAMA_THEMES[options.theme] ? options.theme : 'dungeon'
    const signature = JSON.stringify([theme, next.cam, next.viewWidth, next.viewHeight,
      next.cells.map(cell => [cell.key, cell.surfaceY, cell.fallFromFt, cell.terrainKind]),
      (next.props || []).map(prop => [prop.id, prop.kind, prop.state, prop.x, prop.y, prop.z_ft, prop.isSelected])])
    if (boardSignature !== signature) {
      clearBoard()
      const terrain = buildDioramaTerrain(next, theme)
      board = terrain.board
      animatedHazards = terrain.animated
      boardSignature = signature
      scene.add(board)
      const palette = DIORAMA_THEMES[theme]
      low = Math.min(0, ...next.cells.map(cell => cell.surfaceY))
      high = Math.max(0, ...next.cells.map(cell => Math.max(
        cell.surfaceY + (cell.terrainKind === 'wall' ? .9 : 0),
        cell.prop?.state === 'intact' ? (cell.prop.z_ft || 0) * TABLETOP_HEIGHT_PER_FOOT : 0,
      )))
      const midX = next.cam.x0 + (next.viewWidth - 1) / 2, midZ = next.cam.y0 + (next.viewHeight - 1) / 2
      scene.fog = new THREE.FogExp2(dioramaColor(palette.fog), .012)
      hemisphere.color.copy(dioramaColor(palette.ambient))
      keyLight.color.copy(dioramaColor(palette.light))
      keyLight.position.set(midX - 8, high + 14, midZ - 5)
      keyLight.target.position.set(midX, low, midZ)
      const span = Math.hypot(next.viewWidth, next.viewHeight) / 2 + 2
      Object.assign(keyLight.shadow.camera, { left: -span, right: span, top: span, bottom: -span, far: high - low + 45 })
      keyLight.shadow.camera.updateProjectionMatrix()
      rim.position.set(midX + 6, high + 5, midZ + 5)
      torch.color.copy(dioramaColor(palette.torch))
      torch.position.set(next.cam.x0 - .75, high + 1.7, next.cam.y0 + next.viewHeight - .4)
    }
    const tacticSignature = JSON.stringify([signature, next.cells.filter(cell =>
      cell.isReachable || cell.isRoute || cell.isThreat || cell.isAoeCenter || cell.isAoeRing || cell.coverPathHint,
    ).map(cell => [cell.key, cell.isReachable, cell.isRoute, cell.isThreat, cell.isAoeCenter, cell.isAoeRing, cell.aoeTemplate, cell.coverPathHint]),
    next.routeGeometry, next.volume, next.sightline && [next.sightline.start.id, next.sightline.start.x, next.sightline.start.y,
      next.sightline.start.surfaceY, next.sightline.end.id, next.sightline.end.x, next.sightline.end.y, next.sightline.end.surfaceY]])
    if (tacticSignature !== overlaySignature) {
      if (overlays) disposeDioramaObject(overlays)
      overlays = buildOverlays(next)
      overlaySignature = tacticSignature
      scene.add(overlays)
    }
    const onBoard = new Set()
    const mode = options.miniatureMode ?? next.miniatureMode ?? 'hybrid'
    for (const unit of next.units) {
      onBoard.add(unit.id)
      const spec = mode === next.miniatureMode && unit.miniature
        ? unit.miniature : resolveMiniatureSpec(unit.entity, { mode, candidate: unit.presetCandidate })
      const sculpted = spec.format === 'sculpt'
      const appearance = JSON.stringify([unit.side, unit.tokenLabel, spec.format,
        ...(sculpted ? [spec.preset, spec.variant, spec.assetId] : [unit.art, unit.name])])
      let entry = miniatures.get(unit.id)
      if (!entry || entry.appearance !== appearance) {
        entry?.dispose()
        if (sculpted) {
          if (environment === undefined) environment = studioEnvironment(renderer)
          entry = createSculptedBattleMiniature(unit, spec, { reflections: environment?.texture })
          placeDioramaMiniature(entry, unit)
          if (spec.assetId) {
            // Keep the deterministic fallback and the original base if access
            // was revoked, the download failed, or the model cannot be decoded.
            entry.loadAsset(spec.assetId, loadMiniature).catch(() => {})
          }
        } else entry = createDioramaMiniature(unit, canvas.ownerDocument, artwork)
        entry.appearance = appearance
        miniatures.set(unit.id, entry)
        miniatureGroup.add(entry.root)
        if (sculpted && unit.tokenLabel) {
          entry.label = addMiniatureLabel(entry.root, unit, canvas.ownerDocument, artwork || {}, 0)
          entry.label.scale.setScalar(2.2)
        }
        entry.root.rotation.y = sculpted ? 0 : yaw
      } else updateDioramaMiniature(entry, unit)
      if (sculpted) {
        updateSculptAppearance(entry, spec)
        entry.facingYaw = unit.facingYaw ?? entry.facingYaw
        if (unit.attackId != null && unit.attackId !== entry.attackId) {
          entry.attackId = unit.attackId
          entry.attackStarted = null
        }
      }
    }
    for (const [id, entry] of miniatures) {
      if (!onBoard.has(id)) { entry.dispose(); miniatures.delete(id) }
    }
    updateCamera(!initializedCamera)
    initializedCamera = true
    scene.updateMatrixWorld(true)
    if (frame == null) frame = requestFrame(frameLoop)
  }

  function project(x, height, z) {
    const point = new THREE.Vector3(x, height, z).project(camera)
    return { x: (point.x + 1) / 2, y: (1 - point.y) / 2 }
  }

  function pick(clientX, clientY) {
    const rect = canvas.getBoundingClientRect()
    if (!board || !rect.width || !rect.height) return null
    raycaster.setFromCamera(new THREE.Vector2(
      ((clientX - rect.left) / rect.width) * 2 - 1, 1 - ((clientY - rect.top) / rect.height) * 2,
    ), camera)
    const hits = raycaster.intersectObjects([board, ...[...miniatures.values()].map(unit => unit.pivot)], true)
    for (const hit of hits) {
      for (let object = hit.object; object; object = object.parent) {
        if (object.userData.unitId) return { unitId: object.userData.unitId }
        if (object.userData.propId) return { propId: object.userData.propId, gridKey: object.userData.gridKey }
        if (object.userData.gridKey) return { gridKey: object.userData.gridKey }
      }
    }
    return null
  }

  function orbit(dx, dy) {
    yaw = THREE.MathUtils.clamp(yaw - dx * .007, DEFAULT_YAW - 1.25, DEFAULT_YAW + 1.25)
    pitch = THREE.MathUtils.clamp(pitch + dy * .006, MIN_PITCH, MAX_PITCH)
  }

  function resetOrbit() {
    yaw = DEFAULT_YAW
    pitch = DEFAULT_PITCH
  }

  function dispose() {
    if (disposed) return
    disposed = true
    if (frame != null) cancelFrame(frame)
    for (const entry of miniatures.values()) entry.dispose()
    miniatures.clear()
    clearBoard()
    environment?.dispose()
    keyLight.shadow.dispose()
    disposeDioramaObject(scene)
    renderer.renderLists?.dispose()
    renderer.dispose()
    renderer.forceContextLoss?.()
  }

  return { scene, camera, resize, setModel, project, pick, orbit, resetOrbit, dispose }
}
