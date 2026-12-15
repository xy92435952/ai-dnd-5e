import * as THREE from 'three'
import { studioEnvironment, createSculptedBattleMiniature, updateSculptAppearance } from './miniatureCasting'
import { exportModel } from './miniatureModels'
import { loadMiniatureAsset } from './miniatureAsset'

const unit = { id: 'preview', hpRatio: 1, side: 'player' }

export async function exportMiniature(spec, name, signal) {
  const piece = createSculptedBattleMiniature(unit, spec)
  const abort = () => piece.request?.abort()
  signal.addEventListener('abort', abort)
  try {
    signal.throwIfAborted()
    if (spec.assetId) await piece.loadAsset(spec.assetId, loadMiniatureAsset)
    signal.throwIfAborted()
    await exportModel(piece.pose, name)
  } finally {
    signal.removeEventListener('abort', abort)
    piece.dispose()
  }
}

// One renderer for the active editor. Render on a change or a drag, not on a
// permanent animation loop. The rest of the gallery remains plain HTML.
export function createMiniaturePreview(canvas, tier, onStatus) {
  const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: tier === 'hardware' })
  renderer.outputEncoding = THREE.sRGBEncoding
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.setPixelRatio(tier === 'hardware' ? Math.min(2, window.devicePixelRatio) : 1)
  const camera = new THREE.PerspectiveCamera(30, 1, .05, 30)
  const scene = new THREE.Scene()
  const key = new THREE.DirectionalLight(0xffdea7, 2.3)
  const rim = new THREE.DirectionalLight(0xb5ddff, 2)
  key.position.set(-3, 4, 4)
  rim.position.set(4, 2, -3)
  scene.add(key, rim, new THREE.HemisphereLight(0xd1efff, 0x735536, .75))
  let piece, signature, env, drag, disposed = false
  const draw = () => {
    if (!piece || disposed || !canvas.clientHeight || !canvas.clientWidth) return
    const width = canvas.clientWidth, height = canvas.clientHeight
    renderer.setSize(width, height, false)
    camera.aspect = width / height
    camera.updateProjectionMatrix()
    const modelHeight = piece.body.userData.modelHeight * piece.pose.scale.y
    const distance = Math.max(4.45, (modelHeight + .5) * 2.02, 3.45 * piece.pose.scale.y / camera.aspect)
    camera.position.set(0, modelHeight * .5 + distance * .19, distance)
    camera.lookAt(0, modelHeight * .5 + .12, 0)
    renderer.render(scene, camera)
  }
  const down = event => { drag = event.clientX; canvas.setPointerCapture(event.pointerId) }
  const move = event => {
    if (drag == null || !piece) return
    piece.root.rotation.y += (event.clientX - drag) * .02
    drag = event.clientX
    draw()
  }
  const end = () => { drag = null }
  const lost = event => { event.preventDefault(); onStatus('fallback') }
  const events = { pointerdown: down, pointermove: move, lostpointercapture: end, webglcontextlost: lost }
  for (const [type, fn] of Object.entries(events)) canvas.addEventListener(type, fn)
  const observer = new ResizeObserver(draw)
  observer.observe(canvas)

  return {
    update(spec) {
      const next = JSON.stringify([spec.preset, spec.variant, spec.assetId])
      if (next !== signature) {
        piece?.dispose()
        signature = next
        env ??= studioEnvironment(renderer)
        piece = createSculptedBattleMiniature(unit, spec, { reflections: env?.texture })
        piece.root.getObjectByName('miniature-markers').visible = false
        scene.add(piece.root)
        if (spec.assetId) {
          const current = piece
          onStatus('loading')
          current.loadAsset(spec.assetId, loadMiniatureAsset).then(() => {
            if (disposed || piece !== current) return
            draw()
            onStatus('ready')
          }).catch(() => { if (!disposed && piece === current) onStatus('failed') })
        } else onStatus('ready')
      }
      updateSculptAppearance(piece, spec)
      draw()
    },
    dispose() {
      disposed = true
      observer.disconnect()
      for (const [type, fn] of Object.entries(events)) canvas.removeEventListener(type, fn)
      piece?.dispose()
      env?.dispose()
      renderer.dispose()
      renderer.forceContextLoss()
    },
  }
}
