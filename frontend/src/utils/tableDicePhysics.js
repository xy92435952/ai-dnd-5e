// DiceBox 1.1.4 has no forced-roll API. Keep the original Ammo throw and
// change the visual orientation at sleep, before Babylon reads the top face.
// Only the check receipt supplies values. Never use a client roll as a result.
export function orientD20(die, value) {
  const { scene, mesh, config } = die
  const faces = scene.themeData[config.meshName].colliderFaceMap.d20
  const face = Object.keys(faces).find(index => faces[index] === value)
  if (face == null) throw new Error('Missing d20 face')
  const collider = scene.getMeshByName(config.meshName + '_d20_collider')
  const indices = collider.getIndices()
  const xyz = collider.getVerticesData('position')
  const center = [0, 0, 0]
  for (let vertex = 0; vertex < 3; vertex++) {
    const start = indices[3 * Number(face) + vertex] * 3
    for (let axis = 0; axis < 3; axis++) center[axis] += xyz[start + axis]
  }
  // Quaternion taking the face-centre direction to world up (+Y).
  const [x, y, z] = center
  const w = Math.hypot(x, y, z) + y
  const length = Math.hypot(x, z, w)
  if (length < 1e-8) mesh.rotationQuaternion.set(1, 0, 0, 0)
  else mesh.rotationQuaternion.set(-z / length, 0, x / length, w / length)
}

export function playTableDice(box, World, values) {
  const prototype = World.prototype
  const original = prototype.handleAsleep
  if (typeof original !== 'function') return null
  const faces = new Map(values.map(value => [{}, value]))
  const release = () => {
    if (prototype.handleAsleep === settle) prototype.handleAsleep = original
  }
  // The facade doesn't expose its world instance. Scope this hook to the exact
  // notation objects of this throw and restore it on settlement or cancellation.
  function settle(die) {
    const value = faces.get(die.config?.data)
    if (value != null) {
      try {
        orientD20(die, value)
      } catch {
        box.canvas.style.visibility = 'hidden'
      }
    }
    return original.call(this, die)
  }
  prototype.handleAsleep = settle
  box.canvas.style.visibility = ''
  try {
    const completion = box.roll(Array.from(faces.keys(), data => ({ qty: 1, sides: 20, data })))
    return {
      release,
      completion: Promise.resolve(completion).finally(release),
    }
  } catch (error) {
    release()
    throw error
  }
}
