import * as T from 'three'
import { mergeBufferGeometries } from 'three/examples/jsm/utils/BufferGeometryUtils.js'
import { dioramaColor } from '../utils/dioramaTerrain'

export const brass = '#d99b45', gilt = '#ffda88', iron = '#293442', slate = '#53697c'
export const leather = '#5c3225', ink = '#16172a', ivory = '#e4d2a6', silver = '#b3c7d6'

const up = new T.Vector3(0, 1, 0)
const vec = p => new T.Vector3(...p)
export function group(parent, name, x = 0, y = 0, z = 0) {
  const node = new T.Group()
  node.name = name
  node.position.set(x, y, z)
  parent?.add(node)
  return node
}

// Each casting owns its materials. Fuse fine trim by finish instead of issuing
// a draw call for every rivet, fold or strand of rope.
function patina(shader) {
  // The pigment follows the object through camera moves. Fine granulation and
  // a directional wash break up flat cast surfaces, including unwrapped cloth.
  shader.vertexShader = 'varying vec3 castPos;\n' + shader.vertexShader.replace(
    '#include <begin_vertex>', '#include <begin_vertex>\ncastPos = position;')
  shader.fragmentShader = `
    varying vec3 castPos;
    float grain(vec3 p) {
      vec3 q = fract(p * .1031);
      q += dot(q, q.yxz + 33.33);
      return fract((q.x + q.y) * q.z);
    }
  ` + shader.fragmentShader.replace('#include <color_fragment>', `
    #include <color_fragment>
    float d = grain(floor(castPos * 152.0));
    float band = sin(dot(castPos, vec3(29.,44.,16.)) + 3. * sin(castPos.z * 32.));
    diffuseColor.rgb *= .90 + .25 * (d - .5) + band * .055;
  `)
}

export function atelier() {
  const paints = new Map()
  function material(c) {
    if (c.isMaterial) return c
    if (!paints.has(c)) {
      const metal = [brass, gilt, iron, slate, silver].includes(c)
      paints.set(c, new T.MeshStandardMaterial({ name: [gilt, brass].includes(c) ? 'gilt' : 'pigment', color: dioramaColor(c),
        roughness: metal ? .34 : .77, metalness: metal ? .64 : .025 }))
    }
    return paints.get(c)
  }
  function mesh(parent, geo, color, x = 0, y = 0, z = 0) {
    const node = new T.Mesh(geo, material(color))
    node.position.set(x, y, z)
    node.castShadow = node.receiveShadow = true
    parent.add(node)
    return node
  }
  function box(p, c, x, y, z, w, h, d) {
    return mesh(p, new T.BoxGeometry(w, h, d), c, x, y, z)
  }
  function orb(p, c, x, y, z, rx, ry = rx, rz = rx, segments = 16) {
    const ball = mesh(p, new T.SphereGeometry(1, segments, 12), c, x, y, z)
    ball.scale.set(rx, ry, rz)
    return ball
  }
  function cylinder(p, c, x, y, z, top, bottom, h, sides = 20) {
    return mesh(p, new T.CylinderGeometry(top, bottom, h, sides), c, x, y, z)
  }
  function rod(p, c, a, b, start, end = start, sides = 10) {
    const delta = vec(b).sub(vec(a))
    const mid = vec(a).lerp(vec(b), .5)
    const node = cylinder(p, c, mid.x, mid.y, mid.z, end, start, delta.length(), sides)
    node.quaternion.setFromUnitVectors(up, delta.normalize())
    return node
  }
  function cord(p, c, points, r, segments = 18) {
    return mesh(p, new T.TubeGeometry(new T.CatmullRomCurve3(points.map(vec)), segments, r, 6), c)
  }
  function hoop(p, c, x, y, z, r, width, flat = true) {
    const ring = mesh(p, new T.TorusGeometry(r, width, 7, 32), c, x, y, z)
    if (flat) ring.rotation.x = Math.PI / 2
    return ring
  }
  function relief(p, c, points, depth = .016, bevel = .006) {
    const shape = new T.Shape(points.map(([x, y]) => new T.Vector2(x, y)))
    shape.closePath()
    return mesh(p, new T.ExtrudeGeometry(shape, { depth, bevelThickness: bevel, bevelSize: bevel, bevelSegments: 2 }), c)
  }
  // Ring profiles can bend off centre (a windblown hem, a folded hood or plume).
  function drape(p, c, rows, folds = 0, amount = 0, segments = 36) {
    const profile = rows.map(([y, radius]) => new T.Vector2(radius, y))
    const geo = new T.LatheGeometry(profile, segments)
    rows.forEach(([y, w, d, dx = 0, dz = 0], row) => {
      for (let i = 0; i <= segments; i++) {
        const a = i * Math.PI * 2 / segments
        const ripple = 1 + amount * Math.cos(folds * a + row * .24)
        geo.attributes.position.setXYZ(i * rows.length + row, dx + Math.sin(a) * w * ripple, y, dz + Math.cos(a) * d * ripple)
      }
    })
    geo.computeVertexNormals()
    return mesh(p, geo, c)
  }
  function fuse(root) {
    root.updateWorldMatrix(true, true)
    const inverse = root.matrixWorld.clone().invert()
    const batches = new Map()
    root.traverse(node => {
      if (!node.isMesh) return
      const g = node.geometry
      g.deleteAttribute('uv')
      g.applyMatrix4(new T.Matrix4().multiplyMatrices(inverse, node.matrixWorld))
      if (!batches.has(node.material)) batches.set(node.material, [])
      batches.get(node.material).push(g)
    })
    root.clear()
    for (const [paint, geometries] of batches) {
      const pieces = geometries.map(g => g.index ? g : g.setIndex(Array.from({ length: g.attributes.position.count }, (_, i) => i)))
      const combined = mergeBufferGeometries(pieces)
      for (const g of geometries) g.dispose()
      paint.onBeforeCompile = patina
      mesh(root, combined, paint)
    }
    return root
  }
  return { mesh, box, orb, cylinder, rod, cord, hoop, relief, drape, fuse }
}
