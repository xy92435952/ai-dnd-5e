import { adventurers } from './miniatureAdventurers'
import { creatures } from './miniatureCreatures'
import { fitMiniature } from './miniatureModels'
import * as T from 'three'
import { atelier, group, brass, gilt, iron, slate, silver, leather, ink, ivory } from './miniatureAtelier'
import { sun, shield, blade, cloak, legs, torso, arm, face, glow, buckler, crimson, wine, azure, jade, jewel } from './miniatureFigureParts'

function paladin(a, parts) {
  const p = parts.torso
  cloak(a, parts.cloak, crimson, gilt)
  legs(a, parts.legs, true)
  torso(a, p, slate)
  a.relief(p, crimson, [[-.085, .633], [-.07, .36], [0, .285], [.07, .36], [.085, .633]]).position.z = .177
  sun(a, p, 0, .442, .202, .056)
  for (const s of [-1, 1]) {
    a.cord(p, brass, [[0, .774, .134], [s * .154, .852, .115], [s * .207, .999, .066]], .014)
    a.orb(p, crimson, s * .183, 1.014, .115, .05, .054, .039)
    a.hoop(p, gilt, s * .183, 1.014, .14, .045, .009, false)
  }
  sun(a, p, 0, .908, .161, .102)
  const hand = [-.371, .79, .26]
  arm(a, parts.weaponArm, -1, hand, true, slate)
  arm(a, parts.offArm, 1, [.271, .732, .188], true, slate)
  shield(a, parts.offArm)
  blade(a, parts.weaponArm, hand, .355, .816)
  const helm = group(parts.head, '狮鹫盔', 0, 1.076, .012)
  helm.rotation.y = -.137
  a.orb(helm, slate, 0, .175, 0, .159, .187, .152)
  a.drape(helm, silver, [[.012, .103, .122, 0, .038], [.086, .154, .156, 0, .029], [.185, .151, .164, 0, .013]])
  a.drape(helm, ink, [[.164, .157, .171, 0, .017], [.209, .163, .168, 0, .01]])
  a.hoop(helm, brass, 0, .216, .004, .164, .016)
  for (const s of [-1, 1]) {
    a.rod(helm, gilt, [0, .177, .195], [.147 * s, .198, .085], .012)
    a.orb(helm, brass, .163 * s, .164, 0, .028, .059, .059)
    for (let i = 1; i <= 3; i++) a.rod(helm, iron, [s * i * .028, .067, .187 - i * i * .003], [s * i * .033, .133, .19 - i * i * .003], .009)
  }
  a.cord(helm, gilt, [[0, .025, .16], [0, .175, .194], [0, .297, .115], [0, .359, -.011], [0, .28, -.115]], .016)
  a.cylinder(helm, brass, 0, .352, -.013, .057, .034, .081)
  for (let i = -2; i <= 2; i++) {
    const offset = i * .022
    const plume = a.drape(helm, i % 2 ? crimson : '#e63a3a', [[.361, .021, .03, 0, -.016], [.46, .03, .084, offset, -.017],
      [.51, .031, .111, offset, -.094], [.476, .027, .091, offset * 1.24, -.231],
      [.365, .023, .058, offset * 1.46, -.319], [.177 + Math.abs(i) * .042, .001, .002, offset * 1.57, -.415]], 0, 0, 12)
    plume.material.side = T.DoubleSide
  }
}

function cleric(a, { torso: p, head, weaponArm, offArm, legs: skirt, cloak: mantle }) {
  cloak(a, mantle, azure, gilt)
  a.drape(skirt, ivory, [[0, .319, .259], [.05, .348, .267], [.24, .29, .212], [.5, .23, .167], [.68, .18, .151]], 12, .108)
  a.drape(skirt, brass, [[.04, .35, .27], [.074, .345, .269]], 12, .111)
  torso(a, p, ivory)
  for (const s of [-1, 1]) {
    a.cord(p, azure, [[s * .157, 1.04, .104], [s * .066, .89, .16], [s * .078, .659, .164], [s * .127, .21, .215], [s * .162, .084, .253]], .038)
    a.cord(p, gilt, [[s * .157, 1.04, .139], [s * .066, .89, .196], [s * .078, .659, .202], [s * .127, .21, .251], [s * .162, .084, .289]], .009)
    a.cord(head, '#94522e', [[s * .076, 1.321, .015], [s * .135, 1.227, .039], [s * .14, 1.049, .012], [s * .192, .986, .116]], .054)
  }
  sun(a, p, 0, .937, .201, .091)
  face(a, head)
  a.orb(head, '#94522e', 0, 1.292, -.03, .163, .145, .162)
  a.hoop(head, brass, 0, 1.315, 0, .165, .021)
  for (let i = -4; i <= 4; i++) {
    const t = i * .423, h = 1.474 - Math.abs(i) * .025
    a.rod(head, gilt, [.157 * Math.sin(t), 1.31, .157 * Math.cos(t)], [.185 * Math.sin(t), h, .185 * Math.cos(t)], .032, .002, 5)
  }
  a.orb(head, jewel, 0, 1.337, .19, .019, .035, .021)
  arm(a, offArm, 1, [.321, .739, .192], true, slate)
  buckler(a, offArm)
  arm(a, weaponArm, -1, [-.441, 1.018, .21], true, ivory)
  const staff = group(weaponArm, '晨曦权杖', -.441, 0, .21)
  a.cylinder(staff, brass, 0, .75, 0, .025, .02, 1.19)
  for (const y of [.165, .899, 1.116, 1.271]) a.cylinder(staff, gilt, 0, y, 0, .043, .04, .039)
  a.hoop(staff, gilt, 0, 1.46, 0, .15, .022, false)
  a.hoop(staff, brass, 0, 1.46, 0, .101, .013, false)
  for (let i = 0; i < 12; i++) {
    const t = Math.PI * i / 6, r = i % 3 ? .206 : .254
    a.rod(staff, gilt, [.15 * Math.sin(t), 1.46 + .15 * Math.cos(t), 0], [r * Math.sin(t), 1.46 + r * Math.cos(t), 0], .03, .001, 5)
  }
  a.mesh(staff, new T.OctahedronGeometry(.084), glow('#ffab21'), 0, 1.46, 0)
}

function rogue(a, { torso: p, head, weaponArm, offArm, legs: boots, cloak: mantle }) {
  legs(a, boots, false)
  torso(a, p, leather)
  cloak(a, mantle, '#245448', brass)
  mantle.scale.x = .79
  a.cord(p, '#215353', [[-.255, .861, 0], [-.136, .919, .151], [.095, .955, .151], [.257, 1.014, 0]], .073)
  a.cord(p, ink, [[-.186, .664, .093], [.01, .857, .169], [.178, 1.026, .138]], .04)
  for (let i = 0; i < 5; i++) a.orb(p, brass, i * .05 - .139, .71 + i * .051, .18, .013)
  face(a, head)
  const hood = group(head, '风帽', 0, 0, -.074)
  a.drape(hood, '#193d36', [[.995, .171, .184], [1.178, .21, .193], [1.33, .19, .187], [1.487, .106, .105, 0, -.006], [1.556, .006, .01, 0, -.12]], 6, .051)
  for (const s of [-1, 1]) {
    a.cord(head, '#257265', [[0, 1.372, .151], [s * .102, 1.305, .137], [s * .141, 1.231, .122], [s * .178, 1.115, .143], [s * .205, 1.031, .076]], .049)
    a.cord(head, brass, [[0, 1.359, .189], [s * .104, 1.285, .179], [s * .14, 1.214, .159], [s * .194, 1.039, .122]], .009)
  }
  a.drape(head, ink, [[1.042, .105, .111, 0, .041], [1.173, .14, .147, 0, .047], [1.201, .143, .148, 0, .047]], 7, .036)
  arm(a, weaponArm, -1, [-.411, .768, .281], false, leather)
  const bow = group(weaponArm, '反曲弓', -.411, .768, .281)
  bow.rotation.z = .154
  for (const s of [-1, 1]) {
    a.cord(bow, brass, [[0, 0, 0], [-.084, .229 * s, 0], [-.027, .442 * s, 0], [.083, .552 * s, 0], [.07, .631 * s, 0]], .024)
    a.rod(bow, ivory, [.07, .63 * s, 0], [.195, 0, .018], .005)
  }
  a.cylinder(bow, leather, 0, 0, 0, .029, .029, .195)
  a.rod(bow, ivory, [-.31, .026, .021], [.31, .026, .021], .011)
  a.relief(bow, silver, [[-.351, .026], [-.243, .071], [-.258, .026], [-.243, -.019]]).position.z = .013
  for (const s of [-1, 1]) a.rod(bow, crimson, [.191, .026, .021], [.305, .026 + s * .039, .021], .008, .014)
  arm(a, offArm, 1, [.321, .651, .232], false, leather)
  blade(a, offArm, [.321, .651, .232], -2.62, .482)
}

function keeper(a, { torso: p, head, weaponArm, offArm, legs: boots, cloak: mantle }) {
  legs(a, boots, false)
  torso(a, p, '#24516b')
  cloak(a, mantle, jade, brass)
  a.drape(mantle, '#155354', [[.952, .296, .17], [1.082, .215, .144], [1.204, .251, .16, 0, -.071]], 8, .049)
  a.cord(p, brass, [[-.248, .953, .067], [0, .908, .179], [.241, .956, .061]], .016)
  for (let i = 0; i < 3; i++) a.orb(p, gilt, 0, .746 + i * .061, .151, .016)
  face(a, head)
  for (const s of [-1, 1]) {
    for (let i = 0; i < 10; i++) a.orb(head, i % 2 ? leather : '#97462b', s * (.142 + .011 * Math.cos(i * 2.76)), 1.121 - i * .027, .098 + .006 * i, .03 - i * .001, .038, .029)
    a.hoop(head, brass, s * .134, .889, .148, .029, .007)
    a.cord(mantle, brass, [[s * .084, .954, .181], [s * .202, 1.087, .096], [s * .235, 1.196, -.047]], .012)
  }
  a.orb(head, leather, 0, 1.258, -.045, .162, .156, .152)
  a.cylinder(head, ink, 0, 1.344, 0, .197, .157, .105)
  a.cylinder(head, jade, 0, 1.409, 0, .16, .21, .042)
  a.hoop(head, brass, 0, 1.298, 0, .169, .014)
  sun(a, head, 0, 1.361, .192, .057)
  arm(a, weaponArm, -1, [-.443, 1.02, .287], false, '#24516b')
  const lamp = group(weaponArm, '引航风灯', -.443, .486, .287)
  for (let i = 0; i < 6; i++) {
    const link = a.hoop(lamp, iron, 0, .212 + .05 * i, 0, .034, .011, false)
    link.rotation.y = i % 2 ? 1.26 : .2
    const t = i * Math.PI / 3
    a.cylinder(lamp, brass, Math.sin(t) * .121, 0, Math.cos(t) * .121, .012, .013, .246, 6)
  }
  a.cylinder(lamp, glow('#ff7b0a'), 0, 0, 0, .102, .098, .212, 6)
  a.cylinder(lamp, brass, 0, .149, 0, .04, .154, .099, 6)
  a.cylinder(lamp, brass, 0, -.139, 0, .143, .097, .066, 6)
  a.hoop(lamp, gilt, 0, 0, 0, .12, .009)
  arm(a, offArm, 1, [.369, .81, .174], false, '#24516b')
  for (let i = 0; i < 10; i++) a.hoop(offArm, leather, .369, .837, .182 + .012 * i, .051, .009, false)
  for (let i = 0; i < 5; i++) {
    const rope = a.hoop(offArm, '#cb9760', .385, .652, .206 + i * .024, .129 + i * .006, .019, false)
    rope.scale.y = 1.45
    rope.rotation.z = i * .084
  }
  a.cord(offArm, brass, [[.382, .827, .16], [.329, .743, .307], [.388, .489, .375], [.304, .29, .39]], .021)
}

function curvedBlade(a, p, serrated) {
  const sword = group(p, '残月', -.39, .747, .24)
  sword.rotation.z = .54
  a.cylinder(sword, leather, 0, 0, 0, .026, .028, .281)
  a.relief(sword, brass, [[-.109, .118], [-.085, .095], [.115, .135], [.124, .182], [.063, .151], [-.105, .146]], .038)
  const back = serrated ? [[.072, .543], [-.026, .429], [.037, .422], [-.058, .32], [-.013, .31], [-.088, .242]] : [[.041, .521], [-.022, .4], [-.054, .283]]
  a.relief(sword, serrated ? slate : '#a35939', [[-.057, .136], [.071, .136], [.083, .35], [.172, .615], [.226, .708], ...back], .026)
  a.relief(sword, silver, [[.046, .152], [.071, .152], [.083, .35], [.172, .615], [.219, .7], [.12, .558], [.051, .35]], .006, .002).position.z = .029
}

function goblin(a, { torso: p, head, weaponArm, offArm, legs: boots, cloak: mantle }) {
  const green = '#729147', moss = '#3b6737'
  legs(a, boots, false)
  torso(a, p, leather)
  a.drape(mantle, wine, [[.805, .258, .13, 0, -.08], [.947, .292, .181], [1.09, .162, .136]], 7, .122)
  for (const s of [-1, 1]) {
    for (let i = 0; i < 4; i++) a.orb(p, brass, s * (.059 + .036 * i), .795 + i * .041, .157, .022)
    const ear = group(head, '尖耳', s * .127, 1.221, .106)
    ear.scale.x = s
    a.relief(ear, green, [[0, -.085], [.101, -.066], [.239, .031], [.358, .221], [.185, .154], [0, .098]], .052, .018)
    a.relief(ear, '#965942', [[.064, -.035], [.183, .049], [.292, .167], [.084, .083]], .009).position.z = .068
    a.hoop(ear, gilt, .145, -.043, .053, .048, .009, false)
  }
  for (const s of [-1, 1]) {
    const patch = group(p, '破革', s * .155, .732, .074)
    patch.rotation.y = s * .49
    a.relief(patch, leather, [[-.072, .178], [-.087, -.148], [-.024, -.212], [.016, -.138], [.074, -.173], [.09, .168]], .041)
    for (let i = 0; i < 3; i++) a.orb(patch, brass, -.047, .11 - .069 * i, .052, .012)
    a.cord(head, green, [[s * .023, 1.293, .37], [s * .105, 1.324, .329], [s * .2, 1.343, .28]], .031)
    a.orb(head, moss, s * .034, 1.167, .466, .017, .013, .013)
  }
  a.orb(head, moss, 0, 1.217, .124, .225, .228, .19)
  a.orb(head, green, 0, 1.171, .218, .218, .153, .172)
  a.orb(head, ink, 0, 1.128, .36, .133, .03, .026)
  a.rod(head, green, [0, 1.279, .283], [0, 1.167, .47], .047, .068, 8)
  for (const s of [-1, 1]) {
    a.orb(head, ink, s * .104, 1.247, .324, .074, .056, .046)
    a.orb(head, '#fdad34', s * .104, 1.252, .357, .044, .033, .03)
    a.orb(head, ink, s * .103, 1.256, .381, .012, .022, .009)
    a.rod(head, moss, [s * .021, 1.262, .363], [s * .198, 1.343, .28], .026, .041)
    a.rod(head, ivory, [s * .091, 1.082, .383], [s * .11, 1.19, .42], .036, .001)
    a.rod(head, ink, [0, 1.426, .123], [.042 * s, 1.522, -.016], .051, .004)
  }
  arm(a, weaponArm, -1, [-.39, .747, .24], false, green)
  arm(a, offArm, 1, [.425, .725, .29], false, green)
  curvedBlade(a, weaponArm, true)
}

function skeleton(a, { torso: p, head, weaponArm, offArm, legs: boots, cloak: mantle }) {
  const bone = '#dbcdac', rot = '#80765a', cold = glow('#1bfdeb')
  for (let i = 0; i < 9; i++) {
    a.cylinder(p, i % 2 ? ivory : rot, 0, .633 + i * .054, -.034, .047, .061, .051, 8)
  }
  a.orb(p, bone, 0, .575, 0, .166, .103, .108)
  a.rod(p, bone, [-.235, .985, 0], [.235, .985, 0], .04)
  a.rod(p, bone, [0, 1.006, .089], [0, .782, .143], .039, .021)
  for (const s of [-1, 1]) {
    const hip = [s * .106, .574, 0], knee = [s * .145, .301, .047 + s * .05], ankle = [s * .198, .067, s * .08]
    a.rod(boots, bone, hip, knee, .045, .035)
    a.rod(boots, bone, knee, ankle, .04, .025)
    a.rod(boots, ivory, [knee[0] + s * .04, .304, knee[2]], [ankle[0] + s * .034, .072, ankle[2]], .015)
    a.orb(boots, ivory, ...knee, .059)
    a.orb(boots, rot, ankle[0], .043, ankle[2] + .036, .072, .043, .127)
    for (let i = -1; i <= 1; i++) a.orb(boots, bone, ankle[0] + i * .04, .026, ankle[2] + .134, .021, .026, .044)
    const limb = s > 0 ? offArm : weaponArm, elbow = [s * .341, .728, .04], hand = [s > 0 ? .312 : -.39, .747, .24]
    a.rod(limb, bone, [s * .219, .985, 0], elbow, .041, .032)
    a.orb(limb, ivory, ...elbow, .054)
    for (const dx of [-.021, .021]) a.rod(limb, bone, [elbow[0] + dx, .736, .042], hand, .022)
    a.orb(limb, ivory, ...hand, .061)
    for (let i = 0; i < 5; i++) {
      const rib = group(p, '胸肋', 0, .731 + i * .052, .099)
      rib.scale.x = s * (.79 + .22 * Math.sin(i * .74))
      const arc = a.relief(rib, bone, [[0, 0], [.093, -.022], [.172, .006], [.184, .041], [.126, .011], [.066, .01], [0, .028]], .024, .004)
      arc.rotation.y = .523
      a.cord(rib, bone, [[.149, .028, -.071], [.145, .054, -.153], [.073, .052, -.205], [0, .051, -.139]], .016)
    }
  }
  a.drape(mantle, '#52605c', [[.448, .212, .158], [.61, .175, .128]], 8, .17)
  a.hoop(mantle, brass, 0, .593, 0, .177, .021)
  a.orb(head, bone, 0, 1.271, .01, .182, .191, .166)
  a.orb(head, bone, 0, 1.154, .051, .138, .124, .119)
  a.orb(head, ink, 0, 1.105, .154, .097, .052, .032)
  for (const s of [-1, 1]) {
    a.orb(head, ink, s * .078, 1.238, .153, .072, .068, .045)
    a.orb(head, cold, s * .078, 1.236, .191, .036, .025, .014)
    a.rod(head, bone, [s * .021, 1.267, .193], [s * .155, 1.314, .117], .022, .035)
    a.orb(head, bone, s * .124, 1.179, .126, .043, .025, .047)
  }
  a.relief(head, ink, [[-.023, 1.151], [0, 1.207], [.023, 1.151]]).position.z = .179
  for (let i = -3; i <= 3; i++) a.box(head, ivory, i * .024, 1.109, .191, .018, .051, .022)
  for (const s of [-1, 1]) {
    const pauldron = group(s > 0 ? offArm : weaponArm, '残甲', s * .213, .983, 0)
    pauldron.rotation.z = -s * .32
    a.drape(pauldron, '#56736d', [[0, .116, .112], [.055, .093, .086], [.08, .009, .009]], 6, .062)
    a.hoop(pauldron, brass, 0, .004, 0, .112, .011)
    a.cord(p, rot, [[s * .205, 1, .018], [s * .124, .97, .106], [0, .961, .128]], .013)
    for (let i = 0; i < 3; i++) a.orb(s > 0 ? offArm : weaponArm, bone, s > 0 ? .323 : -.39, .71 + .03 * i, .281, .038, .016, .02)
  }
  sun(a, p, 0, .943, .149, .047)
  curvedBlade(a, weaponArm, false)
  buckler(a, offArm, true)
}

const builders = { paladin, rogue, cleric, keeper, goblin, skeleton, ...adventurers, ...creatures }
export const SCULPT_PRESETS = Object.freeze(Object.keys(builders))
const heights = { goblin: 1.29, ogre: 1.98, owlbear: 1.88, wolf: 1.04, rat: .72, spider: .78, mimic: 1.04, gelatinous_cube: 1.03, bat: 1.13 }
const groundRigs = new Set(['wolf', 'rat', 'spider', 'mimic', 'gelatinous_cube'])
const groundJoints = { torso: [0, .33, 0], head: [0, .418, .132], weaponArm: [-.141, .324, .138], offArm: [.141, .324, .138], cloak: [0, .31, -.12] }

const joints = { legs: [0, 0, 0], torso: [0, .6, 0], head: [0, 1.064, 0], weaponArm: [-.24, .965, 0], offArm: [.24, .965, 0], cloak: [0, 1, 0] }

// The sculptor works in one coordinate system. Move each casting to its joint
// before parenting so that rotations articulate at the neck, waist and shoulders.
export function sculpt(kind) {
  const a = atelier(), root = group(null, kind)
  const parts = Object.fromEntries(Object.keys(joints).map(key => [key, group(null, key)]))
  if (!SCULPT_PRESETS.includes(kind)) throw new Error('未知棋子预设')
  builders[kind](a, parts)
  const pivots = groundRigs.has(kind) ? groundJoints : joints
  for (const [name, part] of Object.entries(parts)) {
    const pivot = new T.Vector3(...(pivots[name] || joints[name]))
    a.fuse(part)
    for (const child of part.children) child.position.sub(pivot)
    part.position.copy(pivot)
    root.add(part)
  }
  for (const part of [parts.head, parts.weaponArm, parts.offArm, parts.cloak]) parts.torso.attach(part)
  if (kind === 'goblin') {
    parts.legs.scale.y = .78
    parts.torso.position.y = .468
    parts.torso.rotation.x = .246
  }
  if (kind === 'zombie') parts.torso.rotation.x = .22
  return root
}

export function poseSculpt(root, time, strike = 0) {
  const waist = root.getObjectByName('torso')
  const hunch = root.name === 'goblin' ? .246 : root.name === 'zombie' ? .22 : 0
  const ground = groundRigs.has(root.name)
  waist.rotation.x = hunch + Math.sin(time * .0024) * .015 + strike * (ground ? .108 : .259)
  waist.rotation.y = -strike * .395
  root.getObjectByName('head').rotation.y = Math.sin(time * .0013) * .043 + strike * .245
  const reach = root.getObjectByName('weaponArm')
  reach.rotation.x = strike * (ground ? .24 : root.name === 'cleric' ? .723 : 1.151)
  reach.rotation.y = strike * (ground ? -.23 : -.765)
  root.getObjectByName('offArm').rotation.x = -strike * .251
  root.getObjectByName('cloak').rotation.x = .045 * Math.sin(time * .002) + strike * .215
}

export function fittedSculpt(id) {
  const fitted = fitMiniature(sculpt(id), heights[id] ?? 1.72)
  // The built-ins have a known ankle pivot. A long bow or cape must not
  // displace the feet off the puck. Unknown GLBs retain the Box3 centre.
  const offset = fitted.children[0].position
  offset.x = offset.z = 0
  return fitted
}
