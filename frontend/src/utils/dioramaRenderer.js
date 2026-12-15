import * as THREE from 'three'

const owners = new WeakMap()

// React StrictMode may dispose and immediately remount on the same canvas.
// Release Three resources synchronously, but only lose the context if no
// replacement renderer has claimed that canvas by the end of the commit.
export function prepareDioramaRenderer(renderer, pixelRatio, exposure = 1.1) {
  const canvas = renderer.domElement
  renderer.outputEncoding = THREE.sRGBEncoding
  renderer.toneMapping = THREE.ACESFilmicToneMapping
  renderer.toneMappingExposure = exposure
  renderer.setPixelRatio(pixelRatio)
  const release = () => {
    if (canvas && owners.get(canvas) !== release) return
    if (canvas) owners.delete(canvas)
    renderer.forceContextLoss?.()
  }
  if (canvas) owners.set(canvas, release)
  return () => {
    renderer.dispose()
    if (canvas?.isConnected) queueMicrotask(release)
    else release()
  }
}
