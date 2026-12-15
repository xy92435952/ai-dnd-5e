import * as THREE from 'three'
import { atelier, brass, gilt, group, iron, leather } from './miniatureAtelier'
import { lanternGlass, standard } from './dioramaMaterials'

const environments = new Map([
  ['harbor', 'harbor'], ['mine', 'mine'], ['underground', 'mine'], ['cave', 'mine'],
  ['forest', 'forest'], ['woodland', 'forest'], ['settlement', 'tavern'],
  ['camp', 'tavern'], ['tavern', 'tavern'], ['ruins', 'ruins'], ['dungeon', 'dungeon'],
])

export function sceneryKind(theme, environment) {
  const tag = typeof environment === 'string' ? environment.trim().toLowerCase() : ''
  return environments.get(tag) || environments.get(theme) || 'dungeon'
}

const oak = '#985935', moss = '#7da748'
const ignoreRay = () => {}

// A half-cell frame. Work along local X, with Z pointing away from the board.
// Only the corners carry tall pieces. Keep the inner edge below the tile tops.
function lamp(a, p, glass) {
  a.cylinder(p, iron, 0, .075, 0, .126, .17, .136, 8)
  a.cylinder(p, brass, 0, .14, 0, .152, .152, .034, 8)
  a.cylinder(p, glass, 0, .222, 0, .103, .127, .148, 6)
  for (const x of [-.088, .088]) for (const z of [-.063, .063]) {
    a.cylinder(p, iron, x, .22, z, .012, .013, .159, 5)
  }
  a.cylinder(p, brass, 0, .307, 0, .055, .147, .067, 8)
  a.cylinder(p, gilt, 0, .349, 0, .025, .042, .03, 6)
}

function bollard(a, p) {
  a.cylinder(p, iron, 0, .033, 0, .118, .144, .066, 8)
  a.cylinder(p, brass, 0, .14, 0, .067, .081, .197, 10)
  for (const y of [.098, .137, .176]) a.cylinder(p, '#e2b576', 0, y, 0, .093, .092, .031, 9)
  a.cylinder(p, gilt, 0, .22, 0, .111, .105, .037, 10)
  a.cylinder(p, brass, 0, .249, 0, .068, .111, .023, 10)
}

function rails(a, edge, length) {
  const ties = Math.ceil(length * 2.3)
  for (let i = 0; i < ties; i++) {
    const x = length * ((i + .5) / ties - .5)
    a.box(edge, i % 2 ? leather : oak, x, .029, 0, .155, .058, .39)
    for (const z of [-.159, .159]) a.box(edge, brass, x, .065, z, .04, .016, .035)
  }
  for (const z of [-.101, .101]) {
    a.box(edge, iron, 0, .078, z, length, .052, .064)
    a.box(edge, brass, 0, .11, z, length, .019, .036)
  }
}

function quartz(a, p, ore, tip) {
  for (const [x, z, h, lean] of [[0, -.045, .346, -.09], [.096, 0, .214, -.29], [-.098, .053, .18, .31], [.02, .101, .135, -.2]]) {
    const shard = group(p, 'quartz', x, 0, z)
    shard.rotation.z = lean
    a.cylinder(shard, ore, 0, h * .38, 0, .056, .061, h * .76, 5)
    a.cylinder(shard, tip, 0, h * .88, 0, 0, .056, h * .24, 5)
  }
}

function stump(a, p) {
  a.cylinder(p, leather, 0, .088, 0, .111, .175, .176, 9)
  a.cylinder(p, oak, 0, .166, 0, .12, .126, .092, 9)
  a.cylinder(p, '#ebbb7b', 0, .215, 0, .105, .105, .014, 10)
  a.cylinder(p, oak, .008, .224, 0, .05, .05, .006, 9)
  for (let i = 0; i < 6; i++) {
    const t = i * Math.PI / 3
    a.rod(p, leather, [.178 * Math.cos(t), .014, .178 * Math.sin(t)],
      [.094 * Math.cos(t), .152, .094 * Math.sin(t)], .034, .018, 5)
  }
}

function mossStones(a, p, rock) {
  for (const [x, z, r] of [[-.076, .027, .116], [.086, -.053, .102], [.092, .093, .07]]) {
    a.mesh(p, new THREE.DodecahedronGeometry(r), rock, x, .043, z).scale.y = .8
    a.mesh(p, new THREE.IcosahedronGeometry(r * .87), moss, x, r * .88, z).scale.y = .54
  }
  for (const d of [-1, 0, 1]) {
    a.cylinder(p, moss, d * .047, .129, .113, .001, .032, .154, 4).rotation.z = -d * .57
  }
}

function supplies(a, p, barrel) {
  if (barrel) {
    a.cylinder(p, oak, 0, .068, 0, .139, .111, .136, 10)
    a.cylinder(p, oak, 0, .194, 0, .11, .139, .116, 10)
    for (const y of [.054, .204]) a.cylinder(p, iron, 0, y, 0, .13, .13, .032, 10)
    a.cylinder(p, '#dfaa70', 0, .254, 0, .097, .097, .008, 10)
    a.cylinder(p, leather, .041, .26, 0, .021, .021, .012, 6)
  } else {
    a.box(p, leather, 0, .104, 0, .279, .208, .241)
    for (const d of [-1, 1]) {
      a.box(p, oak, d * .111, .118, 0, .05, .236, .266)
      a.box(p, oak, 0, .215, d * .1, .268, .039, .044)
      a.box(p, brass, 0, .111, d * .131, .267, .031, .027).rotation.z = .665 * d
    }
    a.box(p, oak, 0, .219, 0, .26, .033, .042).rotation.y = .68
  }
}

function obelisk(a, p, stone) {
  a.box(p, iron, 0, .035, 0, .345, .07, .345)
  a.box(p, brass, 0, .081, 0, .291, .028, .291)
  const shaft = a.cylinder(p, stone, 0, .184, 0, .122, .17, .196, 4)
  shaft.rotation.y = Math.PI / 4
  const positions = shaft.geometry.attributes.position
  for (let i = 0; i < positions.count; i++) {
    if (positions.getY(i) > 0) positions.setY(i, positions.getY(i) + positions.getX(i) * .47)
  }
  shaft.geometry.computeVertexNormals()
  a.box(p, gilt, 0, .16, 0, .219, .019, .219)
}

function torch(a, p, ember) {
  a.cylinder(p, iron, 0, .071, 0, .061, .124, .142, 7)
  a.cylinder(p, iron, 0, .151, 0, .133, .062, .077, 7)
  a.cylinder(p, brass, 0, .186, 0, .139, .139, .021, 7)
  for (const i of [-1, 0, 1]) {
    a.cylinder(p, ember, i * .043, .222, 0, .001, .054, i ? .093 : .15, 5).rotation.z = -.26 * i
  }
}

export function castRim(frame, width, height, kind, palette) {
  const a = atelier()
  const mine = kind === 'mine'
  const forest = kind === 'forest'
  const lamps = kind === 'harbor' || kind === 'tavern'
  const glow = mine ? standard('#38beff', { emissive: '#0089ff', emissiveIntensity: 1.1 })
    : forest ? null : lanternGlass()
  const tip = mine ? standard('#c0ffff', { emissive: '#70eeff', emissiveIntensity: 1.6 }) : null

  for (const dx of [-1, 1]) for (const dz of [-1, 1]) {
    const corner = group(frame, 'corner', dx * (width + .5) / 2, 0, dz * (height + .5) / 2)
    a.box(corner, brass, 0, -.109, 0, .451, .26, .451)
    a.box(corner, iron, 0, .022, 0, .395, .03, .395)
    const inset = group(corner, 'inset', 0, .037)
    inset.scale.setScalar(lamps || mine || forest ? .89 : .78)
    if (lamps) lamp(a, inset, glow)
    else if (mine) quartz(a, inset, glow, tip)
    else if (forest) stump(a, inset)
    else obelisk(a, inset, palette.wall)
  }
  for (let i = 0; i < 4; i++) {
    const length = i % 2 ? height : width
    const depth = i % 2 ? width : height
    const edge = group(frame, 'edge')
    edge.rotation.y = i * Math.PI / 2
    edge.translateZ((depth + .5) / 2)
    a.box(edge, brass, 0, .008, .207, length, .023, .025)
    for (let j = 0; j <= length; j++) {
      a.box(edge, gilt, j - length / 2, -.08, .236, .032, .14, .028)
    }
    if (mine) rails(a, edge, length)
    const count = Math.max(1, Math.ceil(length / 1.75))
    const step = length / count
    for (let j = 0; j < count; j++) {
      const x = (j + .5) * step - length / 2
      const post = group(edge, 'post', x)
      if (mine) {
        if ((j + i) % 2 === 0) {
          post.position.y = .115
          post.scale.setScalar(.56)
          quartz(a, post, glow, tip)
        }
      } else if (kind === 'harbor') {
        bollard(a, post)
        if (j) a.cord(edge, '#e2b576', [[x - step, .164, 0], [x - step / 2, .058, 0], [x, .164, 0]], .019, 10)
      } else if (forest) {
        if ((i + j) % 3 === 1) stump(a, post)
        else mossStones(a, post, palette.wall)
      } else if (kind === 'tavern') supplies(a, post, (i + j) % 2 === 0)
      else torch(a, post, glow)
    }
  }
  a.fuse(frame)
  for (const mesh of frame.children) {
    mesh.name = 'rim-' + kind
    mesh.raycast = ignoreRay
    mesh.castShadow = false
  }
}
