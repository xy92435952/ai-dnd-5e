import * as T from 'three'
import { disposeDioramaObject } from './dioramaMiniatures'
import { fittedSculpt } from './dioramaSculptedMiniatures'
import { atelier, brass, gilt, group, iron } from './miniatureAtelier'
import { applyFinish, disposeModel } from './miniatureModels'

// The character editor owns its WebGL canvas. The exhibition reuses the
// battlefield renderer. Both use the same camera framing, lighting and controls.
export function createInspectionStudio(canvas, invalidate, environment = null) {
  const scene = new T.Scene()
  scene.environment = environment
  const camera = new T.PerspectiveCamera(30, 1, .05, 30)
  const key = new T.DirectionalLight(0xffdea7, 2.3)
  const rim = new T.DirectionalLight(0xb5ddff, 2)
  key.position.set(-3, 4, 4)
  rim.position.set(4, 2, -3)
  scene.add(key, rim, new T.HemisphereLight(0xd1efff, 0x735536, .75))
  const dais = group(scene, '黄铜鉴赏台')
  let drag
  const down = event => { drag = event.clientX; canvas.setPointerCapture(event.pointerId) }
  const move = event => {
    if (drag == null) return
    dais.rotation.y += (event.clientX - drag) * .02
    drag = event.clientX
    invalidate()
  }
  const end = () => { drag = null }
  const events = { pointerdown: down, pointermove: move, lostpointercapture: end }
  for (const [name, fn] of Object.entries(events)) canvas.addEventListener(name, fn)
  return {
    scene, camera, dais,
    spin(dt) { if (drag == null) dais.rotation.y += dt * .00094 },
    frame(width, height, body, scale) {
      camera.aspect = width / height
      camera.updateProjectionMatrix()
      const modelHeight = body.userData.modelHeight * scale
      const distance = Math.max(4.45, (modelHeight + .5) * 2.02, 3.45 * scale / camera.aspect)
      camera.position.set(0, modelHeight * .5 + distance * .19, distance)
      camera.lookAt(0, modelHeight * .5 + .12, 0)
    },
    dispose() {
      for (const [name, fn] of Object.entries(events)) canvas.removeEventListener(name, fn)
      disposeDioramaObject(scene)
    },
  }
}

// Render a small scissored pass before the main frame. The readout uses a 2D
// canvas, so neither the preview nor a model swap needs another WebGL context.
export function createTurntable(canvas, renderer, environment, invalidate) {
  const ctx = canvas.getContext('2d')
  const studio = createInspectionStudio(canvas, invalidate, environment)
  const { scene, camera, dais } = studio
  const a = atelier()
  a.cylinder(dais, iron, 0, .055, 0, .509, .584, .119, 56)
  a.cylinder(dais, brass, 0, .132, 0, .443, .5, .06, 56)
  for (const y of [.018, .092, .149]) a.hoop(dais, gilt, 0, y, 0, .565 - y * .65, .012)
  for (let i = 0; i < 32; i++) {
    const t = i * Math.PI / 16
    a.orb(dais, brass, Math.cos(t) * .55, .063, Math.sin(t) * .55, .013)
  }
  a.fuse(dais)
  const holder = group(dais, '预览', 0, .162)
  let model, owned = false, previous, angle
  function render(unit, body, dt, spin) {
    if (previous?.id !== unit.id || previous?.preset !== unit.preset || previous?.format !== unit.format || (!owned && model !== body)) {
      if (owned) disposeModel(model)
      owned = !body
      model = body || fittedSculpt(unit.preset || unit.id)
      previous = null
      dais.rotation.y = .17
    }
    if (owned && previous?.finish !== unit.finish) applyFinish(model, unit.finish)
    if (spin) studio.spin(dt)
    const ratio = renderer.getPixelRatio()
    const w = Math.min(canvas.clientWidth, Math.floor(renderer.domElement.width / ratio))
    const h = Math.min(canvas.clientHeight, Math.floor(renderer.domElement.height / ratio))
    // Copy only a changed view. Reading back every frame can stall WebGL
    // on integrated GPUs when the inspection turntable is stationary.
    const cached = previous === unit && angle === dais.rotation.y
    previous = unit
    angle = dais.rotation.y
    if (!w || !h || (cached && canvas.width === Math.floor(w * ratio) && canvas.height === Math.floor(h * ratio))) return
    if (canvas.width !== Math.floor(w * ratio)) canvas.width = Math.floor(w * ratio)
    if (canvas.height !== Math.floor(h * ratio)) canvas.height = Math.floor(h * ratio)
    holder.scale.setScalar(unit.scale ?? 1)
    studio.frame(w, h, model, holder.scale.y)
    const parent = model.parent
    const shadows = renderer.shadowMap.enabled
    const viewport = renderer.getViewport(new T.Vector4())
    const needsUpdate = renderer.shadowMap.needsUpdate
    try {
      holder.add(model)
      renderer.shadowMap.enabled = false
      renderer.setViewport(0, 0, w, h)
      renderer.setScissor(0, 0, w, h)
      renderer.setScissorTest(true)
      renderer.render(scene, camera)
      ctx.clearRect(0, 0, canvas.width, canvas.height)
      ctx.drawImage(renderer.domElement, 0, renderer.domElement.height - canvas.height, canvas.width, canvas.height, 0, 0, canvas.width, canvas.height)
    } finally {
      holder.remove(model)
      parent?.add(model)
      renderer.setScissorTest(false)
      renderer.setViewport(viewport)
      renderer.shadowMap.enabled = shadows
      renderer.shadowMap.needsUpdate = needsUpdate
    }
  }
  return { render, dispose() {
    if (owned) disposeModel(model)
    studio.dispose()
  } }
}
