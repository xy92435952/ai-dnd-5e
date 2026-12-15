import * as T from 'three'
import { group, brass, gilt, iron, slate, silver, ink, leather, ivory } from './miniatureAtelier'
import { arm, blade, cloak, face, glow, legs, sun, torso, azure, crimson, wine, jade, skin } from './miniatureFigureParts'

const woods = '#385534', midnight = '#20224b', violet = '#752f97', ochre = '#c66124'
const hands = [[-.396, .807, .239], [.345, .741, .226]]

function outfit(a, b, color, back, { armor = false, robe = false, left = hands[0], right = hands[1], bare = false } = {}) {
  if (robe) {
    a.drape(b.legs, color, [[0, .319, .26], [.063, .342, .266], [.31, .274, .211], [.62, .19, .155]], 12, .11)
    for (const y of [.036, .094]) a.drape(b.legs, brass, [[y, .349, .275], [y + .023, .349, .275]], 12, .103)
    for (const s of [-1, 1]) a.cord(b.legs, back, [[s * .058, .604, .163], [s * .091, .357, .202], [s * .15, .096, .254]], .032)
  } else legs(a, b.legs, armor)
  torso(a, b.torso, color)
  cloak(a, b.cloak, back, armor ? gilt : brass)
  face(a, b.head)
  a.orb(b.head, leather, 0, 1.29, -.041, .153, .134, .149)
  arm(a, b.weaponArm, -1, left, armor, bare ? skin : color)
  arm(a, b.offArm, 1, right, armor, bare ? skin : color)
  a.cord(b.torso, brass, [[-.187, 1, .097], [0, .894, .17], [.187, 1, .097]], .012)
  a.orb(b.torso, back, 0, .886, .165, .046, .062, .025)
}

function helm(a, p, color) {
  a.drape(p, color, [[1.235, .172, .17], [1.325, .18, .176], [1.422, .094, .091], [1.48, .004, .003]], 8, .035)
  a.hoop(p, brass, 0, 1.269, 0, .18, .016)
  for (const s of [-1, 1]) {
    const cheek = group(p, '颊甲', s * .122, 1.245, .132)
    cheek.rotation.y = s * .72
    a.relief(cheek, color, [[-.045, 0], [.045, 0], [.038, -.114], [0, -.161], [-.034, -.12]])
    a.orb(cheek, brass, 0, -.049, .028, .014)
  }
  a.cord(p, silver, [[0, 1.169, .195], [0, 1.304, .189], [0, 1.474, .006], [0, 1.316, -.175]], .019)
}

function hood(a, p, color) {
  a.drape(p, color, [[1.004, .211, .197, 0, -.087], [1.228, .226, .225, 0, -.127], [1.404, .175, .218, 0, -.077],
    [1.519, .105, .175, 0, -.106], [1.592, .004, .009, 0, -.267]], 7, .071)
  for (const s of [-1, 1]) {
    const edge = [[0, 1.363, .154], [s * .121, 1.31, .123], [s * .167, 1.207, .099], [s * .158, 1.048, .112], [s * .234, .984, .074]]
    a.cord(p, color, edge, .052)
    a.cord(p, brass, edge.map(([x, y, z]) => [x, y, z + .046]), .01)
  }
}

function feather(a, p, x, y, z, color, lean) {
  const quill = group(p, '羽饰', x, y, z)
  quill.rotation.z = lean
  for (const s of [-1, 1]) {
    a.relief(quill, color, [[0, 0], [s * .043, .139], [s * .082, .273], [s * .032, .239], [s * .067, .314], [0, .449]], .014)
  }
  a.rod(quill, gilt, [0, 0, .022], [0, .404, .022], .011, .002)
}

function helmeted(a, b, guard = false) {
  outfit(a, b, guard ? slate : iron, guard ? '#556858' : azure, { armor: true })
  helm(a, b.head, slate)
  for (let i = -2; i <= 2; i++) a.cylinder(b.torso, i % 2 ? iron : slate, 0, .806 + i * .041, 0, .214 + i * .01, .2 + i * .01, .034).scale.z = .779
  if (guard) {
    const shaft = group(b.weaponArm, '守卫长戟', ...hands[0])
    a.cylinder(shaft, leather, 0, .087, 0, .027, .031, 1.61)
    a.relief(shaft, silver, [[0, 1.22], [-.064, .93], [0, .85], [.064, .93]], .021)
    a.relief(shaft, slate, [[0, .91], [-.185, .986], [-.133, .86], [-.172, .69], [0, .775], [.155, .811], [0, .848]], .026)
    for (const y of [-.655, .715, .877]) a.cylinder(shaft, brass, 0, y, 0, .043, .044, .061)
    a.cord(shaft, crimson, [[0, .731, 0], [-.122, .652, .031], [-.173, .56, .071], [-.246, .571, .01]], .027)
    a.cylinder(b.head, iron, 0, 1.285, 0, .181, .27, .056)
  } else {
    blade(a, b.weaponArm, hands[0], .43, .865)
    feather(a, b.head, 0, 1.408, 0, azure, -.55)
    const shield = group(b.offArm, '鹰翼重盾', .333, .715, .308)
    shield.rotation.y = .208
    const shape = [[-.242, .289], [0, .349], [.242, .289], [.221, -.207], [0, -.341], [-.221, -.207]]
    a.relief(shield, silver, shape, .047, .013)
    a.relief(shield, slate, shape.map(([x, y]) => [x * .9, y * .9]), .02).position.z = .062
    for (const s of [-1, 1]) {
      for (let i = 0; i < 3; i++) {
        const h = .165 - i * .071
        a.relief(shield, gilt, [[0, h - .055], [s * (.195 - .02 * i), h], [s * .118, h - .074], [0, h - .095]], .012).position.z = .095
      }
    }
    a.orb(shield, brass, 0, .036, .136, .044, .137, .049)
    for (const [x, y] of shape) a.orb(shield, iron, x * .926, y * .926, .072, .013)
  }
}

function horn(a, p, s, color, curled) {
  const points = curled ? [[.122, 1.307, 0], [.286, 1.334, 0], [.361, 1.44, -.081], [.332, 1.555, -.133], [.212, 1.61, -.129], [.17, 1.558, -.076]]
    : [[.133, 1.32, 0], [.251, 1.354, .014], [.367, 1.444, .011], [.409, 1.591, -.02]]
  for (let i = 1; i < points.length; i++) {
    const vec = ([x, y, z]) => [x * s, y, z]
    const r = .095 * (1 - (i - 1) / points.length)
    a.rod(p, color, vec(points[i - 1]), vec(points[i]), r, i === points.length - 1 ? .002 : r * .81)
    a.orb(p, i === 1 ? brass : color, ...vec(points[i - 1]), r * 1.034)
  }
}

function fur(a, p, color, span = .31, y = 1) {
  for (let i = 0; i < 18; i++) {
    const t = i * Math.PI / 9, x = Math.sin(t) * span, z = Math.cos(t) * .162
    a.rod(p, i % 3 ? color : leather, [x, y + .035, z], [x * 1.17, y - .118 - (i % 3) * .039, z * 1.26], .087, .005, 7)
  }
}

function axe(a, p, giant) {
  const tool = group(p, '战斧', -.304, .899, .296)
  tool.rotation.z = giant ? .978 : .435
  a.cylinder(tool, leather, 0, 0, 0, .037, .047, giant ? 1.596 : 1.11)
  const top = giant ? .703 : .482
  for (const y of [top, top - .167, top + .114, -.403]) a.cylinder(tool, brass, 0, y, 0, .06, .06, .05)
  for (const s of giant ? [-1, 1] : [-1]) {
    const shape = [[0, .039], [s * .131, .082], [s * .266, .217], [s * .319, .062], [s * .296, -.097], [s * .204, -.211], [s * .122, -.069], [0, -.043]]
    a.relief(tool, silver, shape, .033).position.y = top
    a.relief(tool, slate, shape.map(([x, y]) => [x * .854, y * .774]), .017).position.set(0, top, .038)
    a.orb(tool, gilt, .167 * s, top, .068, .032)
  }
}

function barbarian(a, b) {
  outfit(a, b, '#9d5337', wine, { bare: true, left: [-.304, .899, .296], right: [.164, .585, .301] })
  helm(a, b.head, iron)
  for (const s of [-1, 1]) horn(a, b.head, s, ivory, false)
  fur(a, b.cloak, '#b48252', .29, 1.041)
  for (let i = -3; i <= 3; i++) a.rod(b.head, '#9f4521', [i * .031, 1.14, .152], [i * .029, .935 + Math.abs(i) * .041, .205], .029, .007)
  axe(a, b.weaponArm, true)
}

function ranger(a, b) {
  outfit(a, b, leather, woods)
  hood(a, b.head, woods)
  const quiver = group(b.cloak, '羽箭', .184, .991, -.181)
  quiver.rotation.z = -.435
  a.cylinder(quiver, leather, 0, 0, 0, .095, .069, .631)
  a.hoop(quiver, brass, 0, .303, 0, .095, .016)
  for (let i = -1; i <= 1; i++) {
    a.rod(quiver, ivory, [i * .047, .217, 0], [i * .047, .541 + i * .022, 0], .009)
    a.rod(quiver, crimson, [i * .047, .416, 0], [i * .047, .535 + i * .02, 0], .026, .015)
  }
  const bow = group(b.weaponArm, '林地长弓', ...hands[0])
  bow.rotation.z = .139
  for (const s of [-1, 1]) {
    a.cord(bow, '#a76435', [[0, 0, 0], [-.06, s * .235, 0], [.032, s * .477, 0], [.223, s * .783, 0]], .028)
    a.rod(bow, ivory, [.223, s * .783, 0], [.235, 0, 0], .005)
    for (const y of [.067, .137, .194]) a.hoop(bow, brass, -y * .221, y * s, 0, .031, .01)
  }
  a.rod(b.offArm, ivory, [.021, .908, .208], [.584, .613, .243], .012)
  a.rod(b.offArm, silver, [.584, .613, .243], [.683, .55, .251], .039, .001)
}

function monk(a, b) {
  outfit(a, b, ochre, wine, { bare: true, right: [.24, .93, .251] })
  b.cloak.scale.set(.58, .76, .65)
  b.cloak.position.y = .25
  a.orb(b.head, skin, 0, 1.316, 0, .146, .119, .137)
  a.orb(b.head, ink, 0, 1.458, -.051, .091, .085, .087)
  a.hoop(b.head, gilt, 0, 1.425, -.051, .084, .012)
  for (const s of [-1, 1]) {
    const p = s === 1 ? b.offArm : b.weaponArm
    const [x, y, z] = s === 1 ? [.24, .93, .251] : hands[0]
    for (let i = 0; i < 5; i++) a.hoop(p, ivory, x, y - .046 + i * .024, z, .077, .013)
    a.cord(b.torso, wine, [[s * .026, .679, .168], [s * .153, .49, .211], [s * .315, .371, .093], [s * .338, .286, .074]], .031)
  }
  for (let i = -5; i <= 5; i++) a.orb(b.torso, leather, i * .036, .832 + i * i * .005, .176, .025)
  const staff = group(b.weaponArm, '乌木长棍', ...hands[0])
  staff.rotation.z = .338
  a.cylinder(staff, leather, 0, .063, 0, .029, .03, 1.78)
  for (const y of [-.78, -.711, .833, .91]) a.cylinder(staff, brass, 0, y, 0, .036, .036, .046)
}

function tome(a, p, color) {
  const book = group(p, '法典', .328, .824, .294)
  book.rotation.set(-.46, .217, -.227)
  a.box(book, ivory, 0, 0, 0, .309, .368, .074)
  for (const s of [-1, 1]) a.box(book, color, 0, 0, s * .046, .33, .392, .019)
  a.cylinder(book, brass, -.153, 0, 0, .053, .053, .404)
  for (const s of [-1, 1]) a.box(book, gilt, 0, .167 * s, .065, .34, .022, .021)
  sun(a, book, 0, 0, .061, .121)
}

function staff(a, p, color, magic) {
  const wand = group(p, '宝石权杖', ...hands[0])
  wand.rotation.z = .099
  a.cylinder(wand, color, 0, -.031, 0, .031, .035, 1.49)
  for (const y of [-.693, .53, .648]) a.cylinder(wand, brass, 0, y, 0, .051, .049, .037)
  for (const s of [-1, 1]) a.cord(wand, gilt, [[0, .556, 0], [s * .109, .686, 0], [s * .11, .815, 0], [s * .079, .911, 0]], .022)
  const gem = a.mesh(wand, new T.OctahedronGeometry(.106), glow(magic), 0, .78, 0)
  gem.scale.y = 1.51
}

function druid(a, b) {
  outfit(a, b, woods, '#84a767', { robe: true })
  fur(a, b.cloak, '#638b33', .27, 1.038)
  for (const s of [-1, 1]) {
    a.cord(b.head, ivory, [[s * .091, 1.297, 0], [s * .228, 1.397, 0], [s * .266, 1.506, 0], [s * .437, 1.62, -.064]], .027)
    for (const [x, y] of [[.192, 1.385], [.28, 1.491], [.366, 1.579]]) a.rod(b.head, ivory, [s * x, y, 0], [s * (x - .042), y + .169, .047], .033, .001)
    a.rod(b.head, woods, [s * .123, 1.298, .044], [s * .319, 1.342, .069], .071, .001)
  }
  staff(a, b.weaponArm, leather, '#80de32')
  for (let i = 0; i < 7; i++) {
    const t = i * 2.39
    a.rod(b.weaponArm, i % 2 ? woods : '#93b42f', [-.47, 1.44, .236], [-.476 + .219 * Math.sin(t), 1.52 + .147 * Math.cos(t), .217], .059, .003)
  }
  a.hoop(b.head, brass, 0, 1.32, 0, .162, .021)
}

function bard(a, b) {
  outfit(a, b, '#733052', crimson)
  a.cylinder(b.head, wine, 0, 1.331, 0, .286, .28, .045).rotation.z = -.135
  a.drape(b.head, wine, [[1.309, .19, .196], [1.429, .201, .202], [1.488, .06, .047]])
  a.hoop(b.head, gilt, 0, 1.364, 0, .201, .012)
  feather(a, b.head, -.148, 1.347, .057, ivory, .78)
  const lute = group(b.offArm, '鲁特琴', .132, .694, .328)
  lute.rotation.z = -.601
  a.orb(lute, '#9c4927', 0, 0, -.031, .209, .251, .122)
  a.orb(lute, '#f2af5b', 0, 0, .048, .19, .229, .071)
  a.rod(lute, leather, [0, .098, .03], [0, .664, .03], .051, .036)
  a.box(lute, leather, 0, .641, .035, .095, .147, .067)
  a.orb(lute, ink, 0, .028, .119, .066, .066, .008)
  a.hoop(lute, brass, 0, .028, .125, .068, .011, false)
  a.box(lute, leather, 0, -.114, .117, .151, .032, .02)
  for (let i = -2; i <= 2; i++) a.rod(lute, ivory, [i * .017, -.112, .133], [i * .011, .649, .087], .003)
  for (const s of [-1, 1]) for (let i = 0; i < 3; i++) a.orb(lute, gilt, s * .067, .59 + i * .05, .028, .016)
  const rapier = group(b.weaponArm, '细剑', ...hands[0])
  rapier.rotation.z = .391
  a.cylinder(rapier, brass, 0, 0, 0, .026, .029, .27)
  a.orb(rapier, gilt, 0, .109, 0, .101, .045, .105)
  a.hoop(rapier, brass, -.048, .019, 0, .109, .013, false)
  a.cylinder(rapier, silver, 0, .465, 0, .002, .025, .704, 6)
}

function wizard(a, b) {
  outfit(a, b, midnight, azure, { robe: true })
  const hat = group(b.head, '观星帽', 0, 1.304, 0)
  a.drape(hat, midnight, [[-.019, .33, .304], [.032, .341, .313], [.075, .184, .19], [.231, .128, .137, -.04, -.022],
    [.416, .079, .069, -.109, -.068], [.47, .049, .041, -.196, -.122], [.396, .002, .001, -.31, -.133]], 7, .037)
  a.hoop(hat, brass, 0, .008, 0, .338, .011).scale.y = .94
  a.cylinder(hat, wine, 0, .098, 0, .178, .195, .051)
  sun(a, hat, 0, .13, .201, .072)
  for (let i = -3; i <= 3; i++) {
    a.cord(b.head, ivory, [[i * .032, 1.147, .126], [i * .031, 1.016, .168], [i * .016, .891 + Math.abs(i) * .028, .196]], .028)
    sun(a, b.legs, i * .066, .226 + .059 * (i % 2), .244 - Math.abs(i) * .021, .036)
  }
  tome(a, b.offArm, wine)
  staff(a, b.weaponArm, slate, '#278cff')
}

function sorcerer(a, b) {
  outfit(a, b, wine, crimson, { robe: true, left: [-.397, .951, .221] })
  for (const s of [-1, 1]) {
    const wing = group(b.cloak, '龙鳞立领', s * .139, .984, -.13)
    a.relief(wing, crimson, [[0, 0], [s * .097, -.052], [s * .246, .387], [s * .169, .331], [s * .104, .358], [0, .106]], .056)
    for (let i = 0; i < 4; i++) a.rod(wing, brass, [0, .016, .087], [s * (.241 - i * .04), .379 - i * .027, .068], .014, .004)
    for (let i = 0; i < 3; i++) a.rod(b.head, '#b74831', [s * .101, 1.33, -.031 + i * .057], [s * (.179 - i * .047), 1.557, -.133 + i * .05], .046, .003)
    for (let i = 0; i < 3; i++) a.orb(b.torso, gilt, s * (.054 + .027 * i), .788 + i * .058, .161, .036, .049, .014)
  }
  a.orb(b.head, '#bb5739', 0, 1.197, .157, .118, .069, .092)
  const focus = group(b.weaponArm, '悬晶', -.449, 1.32, .27)
  a.hoop(focus, brass, 0, 0, 0, .163, .012, false).rotation.y = .43
  a.hoop(focus, gilt, 0, 0, 0, .138, .008, false).rotation.x = .83
  a.mesh(focus, new T.OctahedronGeometry(.106), glow('#ff3b0b')).scale.y = 1.64
  for (const s of [-1, 1]) a.mesh(focus, new T.OctahedronGeometry(.051), glow('#ff662b'), s * .174, s * .101, 0)
}

function warlock(a, b) {
  outfit(a, b, midnight, violet, { robe: true })
  hood(a, b.head, midnight)
  for (const s of [-1, 1]) horn(a, b.head, s, '#875183', true)
  tome(a, b.offArm, ink)
  const orb = group(b.weaponArm, '契约印记', -.432, 1.129, .242)
  a.hoop(orb, brass, 0, 0, 0, .149, .014, false)
  a.hoop(orb, jade, 0, 0, 0, .17, .013, false)
  for (let i = 0; i < 5; i++) {
    const pt = n => [.151 * Math.sin(n * 1.257), .151 * Math.cos(n * 1.257), 0]
    a.rod(orb, jade, pt(i), pt(i + 2), .01)
  }
  a.orb(orb, glow('#38e4b4'), 0, 0, .029, .057)
}

function gear(a, p, x, y, z, r) {
  const g = group(p, '齿轮', x, y, z)
  a.hoop(g, brass, 0, 0, 0, r, .021, false)
  for (let i = 0; i < 12; i++) {
    const t = i * Math.PI / 6
    a.box(g, gilt, r * 1.11 * Math.sin(t), r * 1.11 * Math.cos(t), 0, r * .28, r * .271, .049).rotation.z = -t
    if (i % 2 === 0) a.rod(g, brass, [0, 0, 0], [Math.sin(t) * r, Math.cos(t) * r, 0], .012)
  }
  a.orb(g, iron, 0, 0, 0, r * .31)
}

function artificer(a, b) {
  outfit(a, b, '#82462b', leather, { armor: true })
  const pack = b.cloak
  pack.scale.y = .67
  pack.position.y = .345
  a.box(pack, iron, 0, .914, -.231, .552, .552, .221)
  a.hoop(b.head, ink, 0, 1.246, 0, .166, .038)
  for (const s of [-1, 1]) {
    a.cylinder(pack, brass, s * .297, 1.162, -.207, .068, .081, .864)
    for (const y of [.912, 1.077, 1.431, 1.567]) a.hoop(pack, iron, s * .297, y, -.207, .079, .014)
    a.cord(pack, gilt, [[s * .3, 1.557, -.207], [s * .347, 1.711, -.213], [s * .434, 1.746, -.101]], .049)
    a.hoop(b.head, brass, s * .081, 1.245, .164, .071, .017, false)
    a.orb(b.head, glow('#17bedd'), s * .081, 1.245, .166, .057, .057, .03)
    a.cord(b.torso, leather, [[s * .165, 1.052, .022], [s * .133, .908, .149], [s * .136, .696, .101]], .03)
  }
  gear(a, b.torso, 0, .81, .173, .081)
  gear(a, pack, 0, .843, -.365, .17)
  gear(a, b.offArm, .341, .761, .286, .139)
  const wrench = group(b.weaponArm, '机修扳手', ...hands[0])
  wrench.rotation.z = .289
  a.box(wrench, slate, 0, .175, 0, .095, .812, .064)
  a.hoop(wrench, brass, 0, -.224, 0, .07, .023, false)
  a.relief(wrench, silver, [[-.055, .476], [-.142, .593], [-.125, .736], [-.07, .65], [.064, .65], [.117, .739], [.144, .592], [.06, .475]], .064)
  a.box(wrench, brass, 0, .498, .046, .167, .077, .092)
}

function civilian(a, b) {
  outfit(a, b, '#426269', leather)
  b.cloak.scale.x = .716
  a.drape(b.head, leather, [[1.297, .174, .161], [1.397, .199, .197], [1.428, .063, .044, .075, 0]])
  a.hoop(b.head, brass, 0, 1.309, 0, .173, .012)
  for (const s of [-1, 1]) a.hoop(b.head, brass, s * .059, 1.225, .159, .051, .006, false)
  a.relief(b.torso, '#ab7147', [[-.132, .964], [-.186, .427], [.18, .427], [.126, .964]], .019).position.z = .155
  tome(a, b.offArm, '#385839')
  feather(a, b.weaponArm, -.401, .823, .25, ivory, .441)
}

function cultist(a, b) {
  outfit(a, b, ink, wine)
  hood(a, b.head, crimson)
  a.drape(b.head, ink, [[1.047, .091, .104, 0, .06], [1.201, .133, .152, 0, .048]], 8, .048)
  for (const s of [-1, 1]) a.rod(b.head, brass, [0, 1.056, .166], [s * .112, 1.183, .155], .013)
  const knife = group(b.weaponArm, '仪式曲刃', ...hands[0])
  a.cylinder(knife, brass, 0, .019, 0, .027, .027, .271)
  a.cord(knife, gilt, [[-.13, .133, 0], [0, .103, 0], [.11, .157, 0]], .016)
  a.relief(knife, silver, [[-.046, .128], [-.081, .267], [-.147, .427], [-.247, .492], [-.094, .456], [.015, .314], [.04, .137]], .021)
  a.orb(b.offArm, glow('#cf1959'), .354, .84, .232, .097)
}

export const adventurers = {
  fighter: helmeted, guard: (a, b) => helmeted(a, b, true), barbarian, ranger, monk, bard, druid, wizard, sorcerer, warlock, artificer, civilian, cultist,
}

export { axe, fur }
