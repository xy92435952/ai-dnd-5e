import * as T from 'three'
import { disposeDioramaObject } from '../utils/dioramaMiniatures'
import { sculpt } from '../utils/dioramaSculptedMiniatures'
import { atelier, brass, gilt, group, iron } from './atelier'
import { applyFinish, disposeModel, fitMiniature } from './models'

export function fittedSculpt(id) {
  const fitted = fitMiniature(sculpt(id), id === 'goblin' ? 1.29 : 1.72)
  // The built-ins have a known ankle pivot. A long bow or cape must not
  // displace the feet off the puck. Unknown GLBs retain the Box3 centre.
  const offset = fitted.children[0].position
  offset.x = offset.z = 0
  return fitted
}

// Render a small scissored pass before the main frame. The readout uses a 2D
// canvas, so neither the preview nor a model swap needs another WebGL context.
export function createTurntable(canvas, renderer, environment, invalidate) {
  const ctx = canvas.getContext('2d')
  const scene = new T.Scene()
  scene.environment = environment
  const camera = new T.PerspectiveCamera(28, 1, .05, 20)
  camera.position.set(0, 1.72, 4.72)
  camera.lookAt(0, .885, 0)
  const key = new T.DirectionalLight(0xffdfbe, 2.01)
  key.position.set(-3, 4, 3)
  const rim = new T.DirectionalLight(0xbceaff, 2.48)
  rim.position.set(4, 1, -3)
  scene.add(key, rim, new T.HemisphereLight(0xe2f2ff, 0x694437, .64))
  const dais = group(scene, '黄铜鉴赏台')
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
  let model, owned = false, previous, drag, angle
  function down(e) { canvas.setPointerCapture(e.pointerId); drag = e.clientX }
  function move(e) {
    if (drag == null) return
    dais.rotation.y += (e.clientX - drag) * .024
    drag = e.clientX
    invalidate()
  }
  function end() { drag = null }
  const events = { pointerdown: down, pointermove: move, lostpointercapture: end }
  for (const [name, fn] of Object.entries(events)) canvas.addEventListener(name, fn)
  function render(unit, body, dt, spin) {
    if (previous?.id !== unit.id || previous?.format !== unit.format || (!owned && model !== body)) {
      if (owned) disposeModel(model)
      owned = !body
      model = body || fittedSculpt(unit.id)
      previous = null
      dais.rotation.y = .17
    }
    if (owned && previous?.finish !== unit.finish) applyFinish(model, unit.finish)
    if (spin && drag == null) dais.rotation.y += dt * .00094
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
    camera.aspect = w / h
    camera.updateProjectionMatrix()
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
    for (const [name, fn] of Object.entries(events)) canvas.removeEventListener(name, fn)
    if (owned) disposeModel(model)
    disposeDioramaObject(scene)
  } }
}
