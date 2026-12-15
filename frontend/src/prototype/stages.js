import * as T from 'three'
import { atelier, brass, gilt, group, iron, leather, slate } from '../utils/miniatureAtelier'
import { buildDioramaTerrain, dioramaColor } from '../utils/dioramaTerrain'
import { TABLETOP_HEIGHT_PER_FOOT } from '../utils/combatSceneViewModel'

// Public dioramas based on The Last Beacon and the Module Studio 灰灯矿井 example.
// Keep private story data and game state out of this route.
export const stages = [
  { id: 'harbor', name: '雾港最后的灯火', title: '灯塔门廊与岸钟石阶', environment: 'harbor', theme: 'dungeon',
    pieces: [['paladin', 3, 4], ['rogue', 1, 4], ['cleric', 5, 3], ['keeper', 0, 2], ['goblin', 3, 1], ['skeleton', 6, 2]],
    props: [['alarm_bell', 5, 1, '岸钟', '敲响岸钟'], ['brazier', 2, 2, '风灯火盆', '踢翻火盆'], ['barricade', 6, 4, '储物木箱', '撞塌木箱']] },
  { id: 'mine', name: '灰灯矿井', title: '封印高台与下沉轨道', environment: 'cave', theme: 'mine',
    pieces: [['paladin', 3, 4], ['rogue', 1, 4], ['cleric', 5, 4], ['keeper', 0, 2], ['goblin', 4, 2], ['skeleton', 5, 1]],
    props: [['oil_barrel', 1, 1, '矿道油桶', '点燃油桶'], ['chandelier', 2, 1, '铁链吊灯', '放落吊灯']] },
]

export const heroes = {
  paladin: ['罗恩', '持盾战士', 'player', 'fighter-male-v1', 36, 42],
  rogue: ['莉娅', '机敏游荡者', 'ally', 'rogue-female-v1', 18, 26],
  cleric: ['艾琳', '生命牧师', 'ally', 'cleric-female-v1', 24, 28],
  keeper: ['艾拉', '雾港提灯守卫', 'ally', 'npc-guard-v1', 22, 24],
  goblin: ['哥布林劫掠者', '劫掠者', 'enemy', 'monster-goblin-v1', 7, 11],
  skeleton: ['古墓骷髅守卫', '守卫', 'enemy', 'monster-skeleton-v1', 12, 22],
}

export function cast(stage) {
  return stage.pieces.map(([id, x, y], i) => {
    const [name, role, side, asset, hp, max] = heroes[id]
    const library = /^(npc|monster)-/.test(asset) ? 'world' : 'character'
    const art = { kind: 'builtin', url: `/assets/${library}-library-v1/${asset}.webp`, crop: { x: .5, y: .02, zoom: 1.68 } }
    return { id, name, role, side, art, hp, max, x, y, hpRatio: hp / max, isCurTurn: i === 0, concentration: id === 'cleric',
      lifeState: 'alive', facing: i === 0 ? 12 : i === 1 ? -5 : 24, scale: 1, finish: 'paint', format: 'sculpt' }
  })
}

export function stageLayout(stage, triggered = []) {
  const mine = stage.id === 'mine'
  const cells = [], props = []
  for (let y = 0; y < 5; y++) for (let x = 0; x < 7; x++) {
    const z_ft = mine ? (y === 0 || (x >= 4 && y === 1) ? 15 : y === 1 ? 10 : 0)
      : y <= 1 ? 10 : y === 2 ? 5 : 0
    const data = stage.props.find(([, px, py]) => x === px && y === py)
    const surfaceY = z_ft * TABLETOP_HEIGHT_PER_FOOT
    let terrainKind = 'floor'
    if (mine && ((x === 3 && y === 1) || (x === 6 && y === 0))) terrainKind = 'wall'
    if (mine && ((x === 2 && y === 4) || (x === 0 && y === 3))) terrainKind = 'difficult'
    if (mine && x === 4 && y === 1) terrainKind = 'objective'
    if (mine && x === 6 && y === 2) terrainKind = 'drop'
    if (mine && (x === 5 || x === 6) && y === 3) terrainKind = 'hazard'
    const blocked = terrainKind === 'wall' || (y === 0 && (mine || x <= 2)) || (!mine && y === 1 && x <= 1)
      || (mine && x === 0 && y === 4)
    const cell = { x, y, key: x + '_' + y, z_ft, elevationFt: z_ft, surfaceY, terrainKind, blocked, fallFromFt: terrainKind === 'drop' ? 15 : 0 }
    if (data) {
      const [kind,,, label, action] = data
      const hit = triggered.includes(kind)
      cell.prop = { kind, x, y, label, action, id: kind, state: hit ? 'triggered' : 'intact', hp_current: 8, z_ft: kind === 'chandelier' ? z_ft + 26 : z_ft, surfaceY }
      if (hit && kind !== 'alarm_bell') cell.terrainKind = ['chandelier', 'barricade'].includes(kind) ? 'difficult' : 'hazard'
      props.push(cell.prop)
    }
    cells.push(cell)
  }
  return { viewWidth: 7, viewHeight: 5, cam: { x0: 0, y0: 0 }, cells, props }
}

const stone = '#6b7e83', dark = '#30434e', roof = '#2c5860', wood = '#885233'
function lightPaint() {
  return new T.MeshStandardMaterial({ color: dioramaColor('#ffe592'), emissive: dioramaColor('#ff700e'), emissiveIntensity: 1.85 })
}

function lighthouse(a, p) {
  const tower = group(p, '旧灯塔', .777, .56, .06)
  const glow = lightPaint()
  a.cylinder(tower, dark, 0, .082, 0, .783, .891, .154, 24)
  a.cylinder(tower, stone, 0, .835, 0, .554, .778, 1.48, 24)
  for (let k = 0; k < 7; k++) {
    const r = .778 - k * .031
    a.hoop(tower, dark, 0, .164 + k * .198, 0, r, .014)
    for (let i = 0; i < 12; i++) {
      const t = (i + k % 2 * .5) * Math.PI / 6
      a.rod(tower, dark, [Math.sin(t) * r, .164 + k * .198, Math.cos(t) * r],
        [Math.sin(t) * (r - .029), .356 + k * .198, Math.cos(t) * (r - .029)], .011)
    }
  }
  a.cylinder(tower, iron, 0, 1.568, 0, .737, .581, .156)
  a.cylinder(tower, roof, 0, 1.698, 0, .797, .785, .144)
  a.hoop(tower, brass, 0, 1.754, 0, .802, .022)
  for (const y of [1.85, 2.061]) a.hoop(tower, iron, 0, y, 0, .746, .019)
  for (let i = 0; i < 16; i++) {
    const t = i * Math.PI / 8
    a.cylinder(tower, iron, Math.sin(t) * .75, 1.916, Math.cos(t) * .75, .019, .022, .331, 8)
    if (i % 2 === 0) a.cylinder(tower, brass, Math.sin(t) * .455, 2.138, Math.cos(t) * .455, .037, .045, .78, 8)
  }
  a.cylinder(tower, glow, 0, 2.134, 0, .41, .428, .7, 12)
  for (const y of [1.855, 2.101, 2.338, 2.459]) a.hoop(tower, iron, 0, y, 0, .456, .024)
  for (let i = 0; i < 4; i++) a.cylinder(tower, roof, 0, 2.52 + i * .136, 0, .483 - .136 * i, .708 - .136 * i, .18, 12)
  a.cylinder(tower, brass, 0, 3.122, 0, .008, .072, .421)
  a.orb(tower, gilt, 0, 3.011, 0, .074)
  // Keystone portal and iron-bound timber door on the seaward side.
  const door = group(tower, '门廊', 0, .154, .673)
  door.rotation.x = -.128
  a.box(door, iron, 0, .396, .014, .728, .822, .189)
  a.orb(door, iron, 0, .793, .016, .366, .366, .091)
  for (let i = 0; i < 9; i++) {
    const t = (i - 4) * .351
    a.box(door, i % 2 ? stone : slate, Math.sin(t) * .391, .79 + Math.cos(t) * .391, .097, .144, .18, .238).rotation.z = -t
  }
  for (const s of [-1, 1]) for (let i = 0; i < 4; i++) a.box(door, stone, s * .391, .101 + .203 * i, .113, .18, .19, .238)
  for (let i = -3; i <= 3; i++) {
    const h = .776 + Math.sqrt(.092 - i * i * .007)
    a.box(door, wood, i * .082, h / 2, .12, .075, h, .068)
  }
  for (const y of [.199, .719]) a.box(door, iron, 0, y, .16, .561, .062, .043)
  a.hoop(door, gilt, .151, .481, .184, .052, .014, false)
  for (const side of [-1, 1]) {
    a.box(door, iron, side * .459, .816, .245, .148, .3, .131)
    a.box(door, glow, side * .459, .816, .272, .132, .205, .132)
  }
}

function pier(a, p) {
  const place = (x, z) => {
    a.cylinder(p, wood, x, .108, z, .11, .126, .58, 10)
    for (const y of [.078, .143, .329]) a.hoop(p, y > .25 ? brass : iron, x, y, z, .118, .016)
    a.orb(p, brass, x, .399, z, .057, .019, .057)
  }
  for (const [x1, z1, x2, z2] of [[-.467, 4.525, .98, 4.525], [.98, 4.525, 2.25, 4.525],
    [4.73, 4.525, 6.521, 4.525], [-.467, 4.525, -.467, 3.043], [6.521, 4.525, 6.521, 3.119]]) {
    a.cord(p, '#b08858', [[x1, .297, z1], [(x1 + x2) / 2, .113, (z1 + z2) / 2], [x2, .297, z2]], .023)
  }
  for (const x of [-.467, .98, 2.25, 4.73, 6.521]) place(x, 4.525)
  for (const x of [-.467, 6.521]) place(x, 3.083)
  for (let i = 0; i < 14; i++) {
    a.box(p, i % 3 ? wood : leather, i * .5 - .25, .005, 4, .484, .023, .943)
    for (const z of [3.633, 4.374]) a.cylinder(p, iron, i * .5 - .25, .021, z, .025, .027, .009, 8)
  }
  for (const x of [2, 3, 4]) for (const z of [2, 3]) {
    const y = (3 - z) * .28
    a.box(p, stone, x, y + .062, z - .319, .958, .139, .31)
    a.box(p, dark, x, y + .152, z - .407, .964, .203, .162)
    a.box(p, brass, x, y + .124, z - .155, .953, .018, .018)
  }
  for (let i = 0; i < 5; i++) {
    const x = 2.367 + i * .822, y = .56
    a.box(p, dark, x, y + .186, -.284, .819, .377, .455)
    a.box(p, stone, x, y + .399, -.284, .796, .105, .495)
    if (i % 2 === 0) a.box(p, stone, x, y + .559, -.284, .51, .244, .447)
  }
}

function mineGate(a, p) {
  for (let i = 0; i < 13; i++) {
    const h = .62 + Math.abs(Math.cos(i * .83)) * (i < 4 ? 1.08 : 1.36)
    const rock = a.mesh(p, new T.DodecahedronGeometry(.66), i % 2 ? slate : '#654c46', i * .538 - .207, .69, -.219)
    rock.scale.set(.92, h * 1.61, .834)
    rock.rotation.z = Math.sin(i) * .27
  }
  const gate = group(p, '配重闸门', 1.18, .56, .141)
  a.box(gate, iron, 0, .944, 0, 1.93, 2.02, .134)
  for (let i = -4; i <= 4; i++) a.box(gate, wood, i * .211, .907, .142, .197, 1.807, .22)
  for (const x of [-1.09, 1.09]) {
    a.box(gate, leather, x, 1, .294, .3, 2.25, .433)
    for (const y of [.18, 1.66, 1.989]) a.box(gate, iron, x, y, .296, .326, .176, .466)
  }
  a.box(gate, wood, 0, 2.04, .426, 2.98, .293, .407)
  for (const y of [.37, 1.481]) a.box(gate, iron, 0, y, .297, 1.974, .134, .06)
  a.hoop(gate, brass, 0, 1, .255, .479, .064, false)
  a.cylinder(gate, brass, 0, 1, .287, .117, .12, .173).rotation.x = Math.PI / 2
  for (let i = 0; i < 12; i++) {
    const t = i * Math.PI / 6
    a.box(gate, brass, .54 * Math.sin(t), 1 + .54 * Math.cos(t), .266, .123, .143, .081).rotation.z = -t
    a.rod(gate, brass, [0, 1, .286], [.462 * Math.sin(t), 1 + .462 * Math.cos(t), .286], .023)
  }
  for (let i = 0; i < 7; i++) a.box(p, leather, i, .035, 2, .295, .084, 1.324)
  for (const z of [1.563, 2.437]) a.box(p, slate, 3, .092, z, 7, .081, .077)
  const ore = new T.MeshStandardMaterial({ color: dioramaColor('#8fe9ff'), emissive: dioramaColor('#0499bb'), emissiveIntensity: .68 })
  for (const [x, y, z] of [[.05, 0, 4], [5, .56, .15], [6, .56, 0], [3, .56, 0]]) {
    for (let i = 0; i < 6; i++) {
      const crystal = a.cylinder(p, ore, x + .218 * Math.sin(i), y + .244, z + .222 * Math.cos(i), .005, .129, .495 + Math.sin(i) * .312, 5)
      crystal.rotation.z = .612 * Math.sin(i)
    }
  }
}

function glowTexture(doc) {
  const canvas = doc.createElement('canvas')
  canvas.width = canvas.height = 128
  const ctx = canvas.getContext('2d')
  const gradient = ctx.createRadialGradient(64, 64, 0, 64, 64, 64)
  gradient.addColorStop(0, 'rgba(255,240,180,.89)')
  gradient.addColorStop(.26, 'rgba(255,171,65,.29)')
  gradient.addColorStop(1, 'rgba(220,88,9,0)')
  ctx.fillStyle = gradient
  ctx.fillRect(0, 0, 128, 128)
  return new T.CanvasTexture(canvas)
}

export function scenery(stage, layout, doc) {
  const { board, animated } = buildDioramaTerrain(layout, stage.theme)
  const a = atelier(), extras = group(board, '场景细节')
  const mine = stage.id === 'mine'
  const hanging = layout.props.some(prop => prop.kind === 'chandelier' && prop.state === 'intact')
  if (mine) {
    mineGate(a, extras)
    a.box(extras, wood, 2, 2.624, .789, .166, .16, 1.02)
    if (hanging) {
      for (let i = 0; i < 8; i++) a.hoop(extras, brass, 2, 2.17 + .054 * i, 1, .049, .014, false).rotation.y = i % 2 ? 1.3 : 0
      for (let i = 0; i < 5; i++) a.orb(extras, lightPaint(), 2 + .24 * Math.cos(i * Math.PI * .4), 2.223, 1 + .24 * Math.sin(i * Math.PI * .4), .037, .079, .037)
    }
    const seal = group(extras, '封印', 4, .939, 1)
    const glyph = lightPaint()
    a.hoop(seal, glyph, 0, 0, 0, .399, .016)
    for (let i = 0; i < 6; i++) {
      const t = i * Math.PI / 3
      a.rod(seal, glyph, [.36 * Math.cos(t), 0, .36 * Math.sin(t)], [.36 * Math.cos(t + 2.094), 0, .36 * Math.sin(t + 2.094)], .012)
    }
  } else {
    lighthouse(a, extras)
    pier(a, extras)
  }
  for (const x of [-.686, 6.686]) for (const z of [-.683, 4.683]) {
    a.box(extras, brass, x, -.36, z, .467, .48, .441)
    a.box(extras, iron, x, -.121, z, .36, .039, .339)
    a.cylinder(extras, gilt, x, -.089, z, .103, .139, .047, 8)
  }
  for (const z of [-.876, 4.876]) {
    a.box(extras, brass, 3, -.161, z, 7.55, .05, .054)
    a.box(extras, leather, 3, -.294, z, 7.503, .245, .203)
    for (let i = 0; i < 29; i++) a.box(extras, gilt, i * .25 - .5, -.249, z * 1.022, .016, i % 4 ? .069 : .126, .028)
  }
  for (const x of [-.21, 6.214]) {
    const z = mine ? .626 : .776
    a.cylinder(extras, iron, x, 1.217, z, .071, .117, 1.384, 8)
    a.cylinder(extras, brass, x, 1.712, z, .184, .11, .173, 8)
    a.cylinder(extras, lightPaint(), x, 1.921, z, .121, .122, .243, 8)
    a.cylinder(extras, iron, x, 2.11, z, .024, .217, .156, 8)
    for (const s of [-1, 1]) a.cylinder(extras, iron, x + s * .105, 1.922, z, .014, .014, .272, 8)
  }
  a.fuse(extras)
  const halo = glowTexture(doc)
  function beacon(x, y, z, scale) {
    const sprite = new T.Sprite(new T.SpriteMaterial({ map: halo, blending: T.AdditiveBlending, transparent: true, depthWrite: false }))
    sprite.position.set(x, y, z)
    sprite.scale.setScalar(scale)
    board.add(sprite)
  }
  if (!mine) beacon(.78, 2.706, .505, 2.41)
  else {
    beacon(6, .113, 3, 1.68)
    if (hanging) beacon(2, 2.192, 1.28, 1.27)
  }
  for (const x of [-.21, 6.214]) beacon(x, 1.922, .907, 1.389)
  board.traverse(node => {
    if (node.name === 'interactive-prop-barricade' && node.userData.state === 'intact') {
      const crate = group(node, '储物木箱', 0, .31, .104)
      for (let i = -2; i <= 2; i++) a.box(crate, wood, i * .132, 0, 0, .125, .576, .436)
      for (const side of [-1, 1]) {
        a.box(crate, leather, 0, side * .26, 0, .731, .084, .511)
        a.box(crate, brass, side * .253, 0, 0, .043, .609, .47)
        a.box(crate, wood, 0, 0, .244, .618, .054, .042).rotation.z = side * .771
      }
      a.fuse(crate)
    }
    if (node.name === 'interactive-prop-alarm_bell') {
      node.scale.setScalar(1.85)
      const mount = group(node, '岸钟吊架')
      a.hoop(mount, brass, 0, .556, 0, .054, .012, false)
      a.hoop(mount, brass, 0, .323, 0, .191, .012)
      a.hoop(mount, gilt, 0, .378, 0, .164, .006)
      a.hoop(mount, brass, 0, .484, 0, .111, .009)
      a.orb(mount, brass, 0, .249, 0, .053)
      for (const x of [-.23, .23]) {
        a.box(mount, iron, x, .067, 0, .113, .124, .137)
        for (const y of [.167, .561, .646]) a.box(mount, brass, x, y, 0, .099, .02, .121)
        a.orb(mount, gilt, x, .605, .066, .024)
      }
      a.fuse(mount)
    }
    if (node.name === 'interactive-prop-brazier' && node.userData.state === 'intact') {
      const ember = group(node, '炭火')
      a.cylinder(ember, brass, 0, .167, 0, .114, .132, .125)
      a.hoop(ember, brass, 0, .391, 0, .282, .021)
      const flame = lightPaint()
      for (let i = 0; i < 7; i++) {
        const x = .126 * Math.sin(i * .91), z = .126 * Math.cos(i * .91)
        a.drape(ember, flame, [[.37, .089, .07, x, z], [.476, .073, .059, x, z], [.531, .043, .036, x + .019, z], [.649 + Math.cos(i * 3) * .091, .001, .002, x - .039, z]], 0, 0, 11)
      }
      a.fuse(ember)
    }
    if (node.name === 'interactive-prop-brazier') node.scale.setScalar(1.24)
    if (node.name === 'stone-surface' && mine && node.parent.position.z === 2) node.position.y += .083
  })
  for (const prop of layout.props) {
    if (prop.kind === 'brazier' && prop.state === 'intact') beacon(prop.x, prop.surfaceY + .667, prop.y, 1.336)
    if (prop.state !== 'intact' && prop.kind !== 'barricade') {
      const ring = new T.Mesh(new T.TorusGeometry(.639, .021, 8, 48), new T.MeshBasicMaterial({ color: 0xffbc57 }))
      ring.rotation.x = Math.PI / 2
      ring.position.set(prop.x, prop.surfaceY + .06, prop.y)
      board.add(ring)
      if (prop.kind !== 'alarm_bell') beacon(prop.x, prop.surfaceY + .192, prop.y, 1.379)
    }
  }
  return { board, animated }
}
