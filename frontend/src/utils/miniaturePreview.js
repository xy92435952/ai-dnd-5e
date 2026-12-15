import * as THREE from 'three'
import { studioEnvironment, createSculptedBattleMiniature, updateSculptAppearance } from './miniatureCasting'
import { prepareDioramaRenderer } from './dioramaRenderer'
import { createInspectionStudio } from './miniatureTurntable'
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
  const disposeRenderer = prepareDioramaRenderer(renderer, tier === 'hardware' ? Math.min(2, window.devicePixelRatio) : 1, 1)
  const studio = createInspectionStudio(canvas, () => draw())
  let piece, signature, env, disposed = false
  const draw = () => {
    if (!piece || disposed || !canvas.clientHeight || !canvas.clientWidth) return
    const width = canvas.clientWidth, height = canvas.clientHeight
    renderer.setSize(width, height, false)
    studio.frame(width, height, piece.body, piece.pose.scale.y)
    renderer.render(studio.scene, studio.camera)
  }
  const lost = event => { event.preventDefault(); onStatus('fallback') }
  canvas.addEventListener('webglcontextlost', lost)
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
        studio.dais.add(piece.root)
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
      canvas.removeEventListener('webglcontextlost', lost)
      piece?.dispose()
      studio.dispose()
      env?.dispose()
      disposeRenderer()
    },
  }
}
