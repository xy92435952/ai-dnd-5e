import * as T from 'three'
import { group, brass, gilt, iron, slate, leather, ink, ivory } from './miniatureAtelier'
import { arm, cloak, crimson, glow, legs, torso, wine } from './miniatureFigureParts'
import { axe, fur } from './miniatureAdventurers'
import { dioramaColor } from './dioramaTerrain'

const green = '#627f43', hide = '#774737', rusty = '#986239', bone = '#efe1b7'
function fang(a, p, x, y, z, s, dir = 1) {
  a.rod(p, bone, [x, y, z], [x * s, y + dir * .122, z + .046], .036, .002, 8)
}

function brute(a, b, large = false) {
  const color = large ? hide : green
  legs(a, b.legs, false)
  torso(a, b.torso, color)
  a.orb(b.torso, color, 0, .82, .013, .314, .311, .224)
  a.drape(b.cloak, leather, [[.417, .323, .239], [.639, .255, .223]], 9, .11)
  a.hoop(b.cloak, brass, 0, .61, 0, .231, .032)
  fur(a, b.cloak, large ? '#573523' : iron, .318, 1.038)
  for (const s of [-1, 1]) {
    const part = s < 0 ? b.weaponArm : b.offArm
    arm(a, part, s, s < 0 ? [-.304, .899, .296] : [.413, .552, .226], false, color)
    a.orb(part, color, s * .309, .878, 0, .157, .199, .161)
    a.rod(part, iron, [s * .347, .855, 0], [s * .523, 1.117, 0], .103, .004)
    const ear = group(b.head, '尖耳', s * .121, 1.248, .053)
    ear.scale.x = s
    a.relief(ear, color, [[0, -.058], [.132, .027], [.194, .169], [0, .103]], .04)
    a.hoop(ear, brass, .101, .006, .045, .044, .009, false)
  }
  const h = b.head
  a.orb(h, color, 0, 1.214, .121, .236, .231, .213)
  a.orb(h, color, 0, 1.109, .258, .198, .125, .152)
  a.orb(h, ink, 0, 1.117, .398, .128, .017, .014)
  a.orb(h, color, 0, 1.217, .331, .086, .062, .071)
  const eyes = glow('#ff6107')
  for (const s of [-1, 1]) {
    a.orb(h, ink, s * .095, 1.261, .303, .067, .039, .04)
    a.orb(h, eyes, s * .095, 1.258, .338, .034, .019, .017)
    a.rod(h, color, [s * .012, 1.28, .342], [s * .21, 1.335, .231], .035, .062)
    a.orb(h, ink, s * .036, 1.206, .392, .017)
    fang(a, h, s * .113, 1.071, .362, 1.27)
  }
  a.hoop(h, brass, 0, 1.167, .409, .038, .008, false)
  if (!large) {
    a.drape(h, iron, [[1.33, .21, .189, 0, .113], [1.432, .129, .127, 0, .098], [1.492, .014, .013, 0, .067]])
    for (let i = -2; i <= 2; i++) a.rod(h, wine, [0, 1.403, .124 + i * .064], [0, 1.651 - Math.abs(i) * .037, i * .084], .065, .006)
    axe(a, b.weaponArm, false)
  } else {
    const club = group(b.weaponArm, '钉头巨棒', -.304, .899, .296)
    club.rotation.z = .232
    a.drape(club, leather, [[-.445, .051, .053], [.126, .06, .065], [.319, .145, .151], [.79, .164, .15], [.86, .028, .039]], 7, .083)
    for (const y of [.322, .714]) a.hoop(club, iron, 0, y, 0, .154, .029)
    for (let i = 0; i < 10; i++) a.rod(club, slate, [0, .491 + i * .009, 0], [.243 * Math.cos(i * 2.4), .617, .243 * Math.sin(i * 2.4)], .071, .004)
    b.torso.scale.set(1.156, 1.04, 1.176)
  }
}

function undead(a, b, spirit = false) {
  const shroud = spirit ? new T.MeshStandardMaterial({ color: dioramaColor('#92e5ef'), emissive: dioramaColor('#2bd3ce'),
    emissiveIntensity: .6, transparent: true, opacity: .61, depthWrite: false, side: T.DoubleSide }) : '#716153'
  const flesh = spirit ? '#97d2cc' : '#748065'
  if (spirit) {
    a.drape(b.legs, shroud, [[0, .001, .001, -.18, -.16], [.124, .123, .096, -.09, -.08], [.314, .18, .137, .074], [.674, .221, .164]], 9, .138)
    for (let i = -2; i < 3; i++) a.cord(b.legs, shroud, [[.085 * i, .514, 0], [.166 * i, .263, -.141], [.131 * i, .117, -.384]], .022)
  } else legs(a, b.legs, false)
  torso(a, b.torso, shroud)
  cloak(a, b.cloak, shroud, spirit ? ivory : leather)
  for (let i = -3; i <= 3; i++) a.rod(b.cloak, shroud, [i * .077, .829, .046], [i * .086, .341 + (i % 2) * .112, .163], .065, .001)
  a.orb(b.head, flesh, 0, 1.221, .102, .167, .198, .171)
  a.orb(b.head, ink, 0, 1.142, .251, .083, .042, .03)
  for (let i = -2; i <= 2; i++) a.box(b.head, ivory, .024 * i, 1.16, .284, .015, .03, .013)
  const soul = glow(spirit ? '#0deee9' : '#ff9700')
  for (const s of [-1, 1]) {
    a.orb(b.head, ink, .07 * s, 1.233, .244, .065, .051, .037)
    a.orb(b.head, soul, .07 * s, 1.23, .272, .028)
    if (spirit) a.cord(b.head, shroud, [[0, 1.412, .178], [s * .124, 1.341, .224], [s * .191, 1.218, .143], [s * .247, .94, -.107]], .082)
    const p = s < 0 ? b.weaponArm : b.offArm
    const elbow = [.392 * s, .83 + s * .094, .223], palm = [.322 * s, .91 + s * .136, .49]
    a.rod(p, shroud, [s * .196, .977, 0], elbow, .125, .09)
    a.rod(p, flesh, elbow, palm, .075, .041)
    a.orb(p, flesh, ...palm, .071)
    for (let i = -2; i <= 2; i++) a.cord(p, flesh, [[palm[0] + i * .021, palm[1], .524], [palm[0] + i * .035, palm[1] + .047, .591], [palm[0] + i * .03, palm[1] - .02, .641]], .014)
    if (!spirit) a.cord(b.head, wine, [[s * .121, 1.369, .129], [s * .077, 1.331, .209], [s * .028, 1.282, .265]], .012)
  }
}

function predator(a, b, rat = false) {
  const color = rat ? '#786562' : '#54606d'
  const h = b.head
  a.orb(b.torso, color, 0, .395, -.056, .232, .241, .444)
  a.orb(b.cloak, color, 0, .446, .189, .267, .266, .277)
  a.cord(b.cloak, rat ? '#cb9481' : color, [[0, .423, -.409], [.073, .292, -.652], [.229, rat ? .138 : .324, -.704], [.31, .253, -.62]], rat ? .024 : .071)
  for (const s of [-1, 1]) {
    for (const front of [false, true]) {
      const limb = front ? (s < 0 ? b.weaponArm : b.offArm) : b.legs
      const x = s * .148, z = front ? .211 : -.235
      a.orb(limb, color, x, .341, z, .109, .177, .111)
      a.rod(limb, color, [x, .377, z], [x, .157, z - .071], .104, .059)
      a.rod(limb, ivory, [x, .177, z - .071], [x, .05, z], .062, .046)
      a.orb(limb, rat ? '#d4988b' : ivory, x, .052, z + .042, .068, .052, .096)
      for (let i = -1; i <= 1; i++) a.rod(limb, ink, [x + .028 * i, .051, z + .09], [x + .028 * i, .019, z + .153], .013, .002)
    }
    if (!rat) for (let j = 0; j < 4; j++) a.rod(b.cloak, j % 2 ? slate : ivory, [s * .142, .561 - j * .047, .273], [s * .32, .558 - j * .073, .122], .09, .002)
  }
  a.orb(h, color, 0, .593, .373, .211, .198, .208)
  a.orb(h, ivory, 0, .526, .531, .111, .09, .129)
  a.orb(h, rat ? '#cb7c6b' : ink, 0, .557, .652, .062, .045, .046)
  for (const s of [-1, 1]) {
    if (rat) {
      a.orb(h, color, s * .161, .751, .381, .111, .113, .052)
      a.orb(h, '#db857b', s * .161, .751, .424, .081, .081, .021)
      for (let i = -1; i <= 1; i++) a.rod(h, ivory, [s * .071, .526, .614], [s * .27, .499 + i * .049, .652], .006, .003)
    } else {
      a.rod(h, color, [s * .124, .682, .313], [s * .191, .92, .276], .091, .005, 6)
      a.rod(h, leather, [s * .124, .712, .367], [s * .189, .871, .311], .047, .002, 5)
    }
    a.orb(h, ink, s * .094, .627, .534, .048, .036, .032)
    a.orb(h, rat ? '#ec4a39' : gilt, s * .094, .63, .561, .021)
    fang(a, h, s * .067, .517, .592, .78, -1)
  }
}

function spider(a, b) {
  a.orb(b.torso, ink, 0, .344, .037, .231, .201, .294)
  a.orb(b.cloak, '#35223f', 0, .462, -.294, .294, .287, .34)
  for (let i = -1; i <= 1; i++) a.cord(b.cloak, wine, [[-.21, .624, -.294 + i * .091], [0, .741, -.33 + i * .091], [.21, .624, -.294 + i * .091]], .022)
  const eyes = glow('#ff1312')
  a.orb(b.head, iron, 0, .362, .289, .196, .173, .189)
  for (const s of [-1, 1]) {
    for (let i = 0; i < 4; i++) {
      const limb = i >= 2 ? b.legs : s === 1 ? b.offArm : b.weaponArm
      const z = .244 - i * .171
      const hip = [s * .153, .343, z * .687], knee = [s * (.494 + .06 * Math.sin(i)), .579 + i * .033, z * 1.484]
      const joint = [s * .431, .234, z * 1.427], tip = [s * (.278 - Math.abs(z) * .381), .004, z * 1.012]
      a.rod(limb, iron, hip, knee, .047, .038)
      a.orb(limb, '#773454', ...knee, .056)
      a.rod(limb, ink, knee, joint, .052, .036)
      a.rod(limb, slate, joint, tip, .036, .002)
      a.orb(b.head, eyes, s * (.039 + i * .04), .36 + .027 * i, .463 - i * i * .008, .038 - i * .005)
    }
    a.cord(b.head, ivory, [[s * .106, .306, .403], [s * .107, .228, .49], [s * .037, .167, .472]], .026)
  }
}

function bat(a, b) {
  a.orb(b.torso, leather, 0, .67, 0, .178, .266, .154)
  a.drape(b.legs, slate, [[0, .234, .169], [.157, .098, .09], [.296, .164, .093, .047], [.487, .029, .047]], 6, .063)
  a.orb(b.head, hide, 0, .907, .09, .193, .17, .152)
  a.rod(b.cloak, leather, [0, .67, -.04], [0, .301, -.266], .144, .016)
  for (const s of [-1, 1]) {
    const p = s > 0 ? b.offArm : b.weaponArm
    a.rod(b.head, hide, [s * .089, .97, .065], [s * .244, 1.206, .063], .09, .002)
    a.orb(b.head, crimson, s * .077, .938, .222, .032)
    fang(a, b.head, s * .052, .866, .239, .69, -1)
    const rim = [[.083, .788], [.378, 1.181], [.799, 1.266], [.69, .719], [.532, .741], [.428, .521], [.27, .581], [.124, .415]]
    a.relief(p, wine, rim.map(([x, y]) => [x * s, y]), .027)
    for (const i of [0, 2, 3, 5, 7]) a.rod(p, leather, [s * .372, 1.184, .056], [s * rim[i][0], rim[i][1], .049], .029, .014)
    a.orb(p, gilt, s * .374, 1.184, .042, .037)
  }
}

function mimic(a, b) {
  for (const s of [-1, 1]) for (const z of [-.245, .245]) a.box(b.legs, iron, s * .367, .082, z, .151, .164, .14)
  a.box(b.torso, leather, 0, .248, 0, .94, .318, .638)
  const lid = group(b.head, '活盖', 0, .421, -.303)
  lid.rotation.x = -.633
  a.box(lid, leather, 0, .095, .297, .948, .19, .64)
  a.box(lid, wine, 0, -.021, .313, .836, .049, .574)
  a.box(b.torso, wine, 0, .41, 0, .837, .042, .585)
  for (const s of [-1, 1]) {
    for (const p of [lid, b.torso]) {
      const top = p === lid
      a.box(p, brass, s * .321, top ? .095 : .247, top ? .297 : 0, .081, top ? .201 : .341, .663)
      for (let j = -1; j <= 1; j++) a.orb(p, gilt, s * .321, (top ? .095 : .243) + .061 * j, top ? .633 : .346, .014)
      for (let i = 0; i < 4; i++) a.rod(p, ivory, [s * (.063 + i * .101), top ? -.024 : .438, top ? .573 : .257],
        [s * (.069 + i * .091), top ? -.178 : .581, top ? .562 : .308], .045, .001)
    }
    a.orb(lid, glow('#ff7a00'), s * .146, .104, .621, .042)
    const limb = s === 1 ? b.offArm : b.weaponArm
    a.cord(limb, wine, [[s * .356, .375, .12], [s * .596, .45, .088], [s * .689, .201, .199], [s * .613, .219, .347]], .041)
    a.rod(limb, ivory, [s * .613, .219, .347], [s * .544, .247, .452], .054, .003)
  }
  a.cord(b.cloak, '#bb3257', [[0, .453, 0], [0, .554, .248], [.058, .446, .494], [.16, .213, .573], [.291, .194, .516]], .082)
  a.box(lid, brass, 0, .037, .648, .111, .146, .048)
}

function cube(a, b) {
  const slime = new T.MeshStandardMaterial({ color: dioramaColor('#47ffc0'), roughness: .16, transparent: true, opacity: .46, depthWrite: false, side: T.DoubleSide })
  a.box(b.legs, slime, 0, .037, 0, .811, .074, .78)
  a.box(b.torso, slime, 0, .49, 0, .86, .858, .847)
  a.orb(b.head, bone, -.032, .596, .124, .144, .166, .133)
  for (const s of [-1, 1]) {
    a.orb(b.head, ink, .057 * s - .032, .61, .238, .041)
    const p = s > 0 ? b.offArm : b.weaponArm
    a.rod(p, bone, [.082 * s, .237, .209], [s * .319, .547, .1], .034)
    for (let i = 0; i < 4; i++) a.orb(b.cloak, slime, s * (.169 + .08 * Math.sin(i)), .217 + i * .177, -.213, .029 + i * .009)
    a.cord(p, slime, [[s * .287, .173, .276], [s * .451, .052, .398], [s * .523, .068, .242]], .049)
  }
}

function owlbear(a, b) {
  a.orb(b.torso, leather, 0, .693, -.072, .438, .527, .416)
  a.orb(b.torso, rusty, 0, .722, .128, .36, .433, .284)
  fur(a, b.cloak, '#b88854', .408, 1.114)
  const h = b.head
  a.orb(h, hide, 0, 1.218, .096, .389, .326, .294)
  for (const s of [-1, 1]) {
    const limb = s < 0 ? b.weaponArm : b.offArm
    a.rod(b.legs, hide, [s * .196, .489, -.057], [s * .246, .088, .018], .19, .131)
    a.orb(b.legs, leather, s * .246, .106, .093, .161, .106, .183)
    a.rod(limb, hide, [s * .341, .935, .016], [s * .527, .621, .293], .203, .149)
    a.orb(limb, leather, s * .517, .556, .339, .149, .177, .16)
    for (let i = -1; i <= 1; i++) {
      fang(a, limb, s * .517 + .076 * i, .491, .464, .984, -1)
      fang(a, b.legs, s * .246 + .074 * i, .126, .217, 1, -1)
      a.rod(h, i ? rusty : ivory, [s * (.161 + .052 * i), 1.34, .173], [s * (.348 + .091 * i), 1.659 - .09 * Math.abs(i), .09], .083, .003)
    }
    a.orb(h, ivory, s * .149, 1.249, .306, .184, .196, .098)
    a.orb(h, ink, s * .146, 1.271, .394, .103, .11, .037)
    a.orb(h, gilt, s * .146, 1.271, .425, .074, .079, .026)
    a.orb(h, ink, s * .146, 1.271, .451, .043, .051, .02)
    a.orb(h, ivory, s * .133, 1.297, .468, .014)
    a.rod(h, leather, [0, 1.313, .432], [s * .341, 1.474, .309], .043, .093)
    for (let j = 0; j < 4; j++) a.rod(b.torso, ivory, [s * .079, .88 - j * .09, .362], [s * .147, .759 - j * .097, .338], .065, .003)
  }
  a.rod(h, brass, [0, 1.204, .398], [0, 1.101, .568], .098, .041)
  a.rod(h, gilt, [0, 1.114, .557], [0, 1.017, .518], .047, .002)
}

export const creatures = {
  orc: brute, ogre: (a, b) => brute(a, b, true), zombie: undead, ghost: (a, b) => undead(a, b, true),
  wolf: predator, rat: (a, b) => predator(a, b, true), spider, bat, mimic, gelatinous_cube: cube, owlbear,
}
