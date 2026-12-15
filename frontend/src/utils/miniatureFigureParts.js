import * as T from 'three'
import { group, brass, gilt, iron, slate, silver, leather, ink, ivory } from './miniatureAtelier'
import { dioramaColor } from './dioramaTerrain'

const crimson = '#b32835', wine = '#611931', azure = '#254d90', jade = '#17867e'
const skin = '#c88253', jewel = '#3fe2e8'

function sun(a, parent, x, y, z, size) {
  const seal = group(parent, '北辰纹章', x, y, z)
  seal.scale.setScalar(size)
  const points = Array.from({ length: 16 }, (_, i) => {
    const t = i * Math.PI / 8, r = i % 2 ? .26 : i % 4 ? .62 : 1
    return [r * Math.sin(t), r * Math.cos(t)]
  })
  a.relief(seal, gilt, points, .06, .018)
  a.hoop(seal, brass, 0, 0, .04, .48, .05, false)
  a.orb(seal, jewel, 0, 0, .12, .205, .205, .12)
}

function shield(a, p) {
  const guard = group(p, '日轮盾', .305, .692, .249)
  guard.rotation.set(-.12, .36, -.16)
  const edge = [[0, -.39], [-.147, -.22], [-.226, -.065], [-.245, .224], [-.128, .252],
    [0, .32], [.128, .252], [.245, .224], [.226, -.065], [.147, -.22]]
  a.relief(guard, brass, edge, .036, .013)
  for (const [scale, color, z] of [[.915, gilt, .043], [.868, wine, .055], [.74, crimson, .063]]) {
    const shape = a.relief(guard, color, edge.map(([x, y]) => [x * scale, y * scale]), .008)
    shape.position.z = z
  }
  for (const [x, y] of edge) a.orb(guard, gilt, x * .945, y * .945, .052, .013)
  sun(a, guard, 0, .02, .077, .165)
  a.relief(guard, gilt, [[0, -.26], [-.014, -.145], [0, -.11], [.014, -.145]], .01).position.z = .074
}

function blade(a, p, hand, angle, length) {
  const grip = group(p, '仪式长剑', ...hand)
  grip.rotation.z = angle
  a.cylinder(grip, leather, 0, 0, 0, .026, .023, .26)
  a.orb(grip, brass, 0, -.14, 0, .043, .051, .041)
  a.relief(grip, gilt, [[-.151, .149], [-.072, .104], [.072, .104], [.151, .149], [.151, .17], [0, .142], [-.151, .17]], .02)
  for (const x of [-.153, .153]) a.orb(grip, brass, x, .16, 0, .025)
  a.relief(grip, silver, [[-.055, .141], [-.038, length - .1], [0, length], [.038, length - .1], [.055, .141]], .013)
  a.relief(grip, slate, [[0, .152], [0, length - .043], [.03, length - .104], [.045, .152]], .005, .001).position.z = .02
  a.box(grip, brass, 0, .15, 0, .078, .078, .065).rotation.z = Math.PI / 4
  a.orb(grip, jewel, 0, .15, .04, .025)
}

function cloak(a, p, color, lining) {
  a.drape(p, color, [[.083, .004, .01, -.123, -.357], [.093, .422, .123, -.12, -.355],
    [.16, .43, .118, -.112, -.34], [.37, .394, .122, -.085, -.289], [.65, .325, .095, -.033, -.22],
    [.94, .253, .091, 0, -.155], [1.053, .183, .085, 0, -.068], [1.07, .025, .015]], 10, .084)
  a.drape(p, lining, [[.116, .432, .126, -.118, -.355], [.145, .435, .124, -.114, -.346]], 10, .09)
  for (const side of [-1, 1]) {
    a.cord(p, lining, [[side * .17, 1.04, 0], [side * .27, .86, -.12], [side * .32 - .05, .51, -.19],
      [side * .406 - .109, .124, -.294]], .013)
  }
}

function legs(a, p, armored) {
  for (const s of [-1, 1]) {
    const ankle = [s * .172, .129, s * .077], knee = [s * .136, .356, .085 + s * .062]
    const boot = group(p, '皮靴', ankle[0], 0, ankle[2])
    boot.rotation.y = s * .32
    a.orb(boot, ink, 0, .042, .049, .094, .042, .157)
    a.orb(boot, armored ? slate : leather, 0, .089, .044, .09, .082, .147)
    a.rod(p, iron, [s * .082, .625, 0], knee, .106, .089)
    a.rod(p, armored ? slate : leather, ankle, knee, .07, .093)
    for (const t of [.17, .72, .83]) {
      const pt = new T.Vector3(...ankle).lerp(new T.Vector3(...knee), t)
      a.cylinder(p, t === .72 ? leather : brass, pt.x, pt.y, pt.z, .08 + t * .023, .08 + t * .022, .027)
    }
    a.orb(p, armored ? silver : iron, knee[0], knee[1], knee[2] + .026, .098, .111, .094)
    if (armored) a.box(p, brass, knee[0], knee[1], knee[2] + .113, .058, .058, .019).rotation.z = .785
  }
}

function torso(a, p, color) {
  a.drape(p, color, [[.49, .227, .174], [.527, .224, .171], [.684, .165, .121],
    [.783, .178, .128], [.931, .247, .151], [1.026, .198, .115], [1.065, .089, .082]], 8, .042)
  for (const y of [.65, .681, .711]) a.cylinder(p, y === .681 ? leather : brass, 0, y, 0, .19, .197, .029).scale.z = .775
  a.box(p, gilt, 0, .683, .146, .105, .08, .024)
  a.box(p, leather, 0, .683, .161, .061, .044, .018)
  a.cylinder(p, iron, 0, 1.05, 0, .134, .176, .1)
  a.hoop(p, gilt, 0, 1.084, 0, .145, .016)
}

function arm(a, p, side, hand, armor, color) {
  const top = [.24 * side, .965, 0], elbow = [.323 * side, .762, .05]
  a.rod(p, color, top, elbow, .095, .075)
  a.orb(p, leather, ...elbow, .084)
  a.rod(p, armor ? slate : color, elbow, hand, .096, .064)
  for (const t of [.2, .67, .78]) {
    const point = value => new T.Vector3(...elbow).lerp(new T.Vector3(...hand), value).toArray()
    a.rod(p, t === .67 ? iron : brass, point(t), point(t + .07), .106 - .032 * t)
  }
  a.orb(p, armor ? iron : leather, ...hand, .071, .078, .069)
  for (let i = -1; i <= 1; i++) a.orb(p, armor ? silver : skin, hand[0], hand[1] + i * .033, hand[2] + .048, .051, .019, .02)
  if (armor) {
    const cap = group(p, '肩甲', ...top)
    cap.rotation.z = -side * .32
    for (let i = 0; i < 3; i++) {
      const rim = i * .047 - .068
      a.drape(cap, i === 2 ? slate : iron, [[rim, .149, .158], [rim + .042, .142, .151], [rim + .08, .093, .102], [rim + .098, .001, .001]])
      a.hoop(cap, brass, 0, i * .047 - .069, 0, .151, .012)
    }
    for (const x of [-.07, 0, .07]) a.orb(cap, gilt, x, .043, .154 - Math.abs(x) * .25, .014)
  } else a.orb(p, color, ...top, .108, .122, .109)
}

function face(a, p) {
  a.orb(p, skin, 0, 1.217, .029, .14, .167, .127)
  for (const s of [-1, 1]) {
    const eye = group(p, '眼眸', s * .057, 1.226, .146)
    eye.rotation.y = s * .34
    eye.rotation.z = s * .103
    a.orb(eye, ink, 0, .003, 0, .035, .017, .009)
    a.orb(eye, ivory, 0, 0, .004, .029, .013, .008)
    a.orb(eye, '#28545a', 0, .002, .011, .014, .014, .006)
    a.orb(eye, ink, 0, .002, .016, .008, .01, .003)
    a.orb(eye, '#ffffff', -.004, .007, .018, .003)
    a.cord(p, leather, [[s * .025, 1.254, .155], [s * .064, 1.264, .14], [s * .098, 1.252, .119]], .007)
    a.cord(p, leather, [[s * .1, 1.311, .081], [s * .136, 1.212, .042], [s * .119, 1.132, .091], [s * .145, 1.046, .059]], .031)
    a.orb(p, brass, s * .14, 1.15, .072, .011, .015, .013)
  }
  a.rod(p, skin, [0, 1.217, .146], [0, 1.181, .17], .012, .02)
  a.orb(p, skin, 0, 1.18, .167, .024, .016, .016)
  a.cord(p, wine, [[-.031, 1.148, .142], [0, 1.144, .149], [.031, 1.148, .142]], .006)
}

function glow(color) {
  return new T.MeshStandardMaterial({ color: dioramaColor(ivory), emissive: dioramaColor(color), emissiveIntensity: 2.6 })
}

function buckler(a, p, aged = false) {
  const disc = group(p, '圆盾', .33, .755, .259)
  disc.rotation.set(-.14, .38, .19)
  const metal = aged ? '#718c76' : gilt
  const edge = Array.from({ length: 32 }, (_, i) => {
    const r = aged && [2, 3, 14, 24].includes(i) ? .17 : .256
    return [Math.sin(i * Math.PI / 16) * r, Math.cos(i * Math.PI / 16) * r]
  })
  a.relief(disc, brass, edge, .036)
  a.relief(disc, aged ? metal : azure, edge.map(([x, y]) => [x * .89, y * .89]), .018).position.z = .04
  a.hoop(disc, metal, 0, 0, .062, .15, .012, false)
  for (let i = 0; i < 12; i++) a.orb(disc, metal, Math.cos(i * Math.PI / 6) * .212, Math.sin(i * Math.PI / 6) * .212, .067, .014)
  if (aged) {
    a.orb(disc, brass, 0, 0, .07, .108, .108, .065)
    a.cord(disc, iron, [[.067, .161, .062], [.026, .111, .065], [.042, .086, .067]], .009)
  } else sun(a, disc, 0, 0, .07, .175)
}


export { sun, shield, blade, cloak, legs, torso, arm, face, glow, buckler, crimson, wine, azure, jade, skin, jewel }
