import * as THREE from 'three'

export const DIORAMA_THEMES = {
  dungeon: { stone: '#41545b', side: '#273943', wall: '#56636a', wood: '#1b1720', brass: '#a47c45',
    light: '#ffd399', ambient: '#a4c3d0', torch: '#ff973d', fog: '#1b2832' },
  mine: { stone: '#67524b', side: '#3e2e2d', wall: '#725950', wood: '#211513', brass: '#b77946',
    light: '#ffe0ae', ambient: '#b3a4a3', torch: '#ff6e39', fog: '#30231e' },
  forest: { stone: '#4c6054', side: '#283e37', wall: '#556b59', wood: '#162423', brass: '#b89455',
    light: '#d6edff', ambient: '#a8c9bf', torch: '#94cffe', fog: '#203330' },
  ruins: { stone: '#7c7060', side: '#54483d', wall: '#8b7b68', wood: '#28212b', brass: '#b69256',
    light: '#ffe6bd', ambient: '#c3b6cc', torch: '#c897ff', fog: '#382e36' },
}

const LAYER_COLORS = {
  hazard: '#db6641',
  objective: '#f3c773',
  drop: '#cc9a54',
}

export function dioramaColor(value) {
  const color = new THREE.Color(value)
  return THREE.ColorManagement.legacyMode ? color.convertSRGBToLinear() : color
}

function standard(color, { emissive, ...options } = {}) {
  return new THREE.MeshStandardMaterial({ color: color?.isColor ? color : dioramaColor(color), roughness: .89,
    ...options, ...(emissive ? { emissive: dioramaColor(emissive) } : {}) })
}

function stoneGrain(theme) {
  const side = 96
  const data = new Uint8Array(side * side * 4)
  let seed = 14589
  for (let y = 0; y < side; y++) {
    for (let x = 0; x < side; x++) {
      seed = (Math.imul(seed, 1664525) + 1013904223) >>> 0
      const edge = Math.min(x, y, side - x - 1, side - y - 1)
      const vein = Math.sin((x + y * .41 + Math.sin(y * .13) * 6) * .14)
      const grit = (seed >>> 27) - 15
      const brush = theme === 'mine' ? Math.sin(y * .78 + x * .015) : Math.sin(x * .13 + y * .23)
      const wear = edge <= 1 ? -29 : edge === 2 ? 15 : 0
      const tone = 228 + grit + vein * 9 + brush * 5 + wear
      const index = 4 * (y * side + x)
      const level = Math.min(255, Math.max(0, Math.round(tone)))
      data.set([level, level, level, 255], index)
    }
  }
  const texture = new THREE.DataTexture(data, side, side)
  texture.encoding = THREE.sRGBEncoding
  texture.magFilter = THREE.LinearFilter
  texture.minFilter = THREE.LinearFilter
  texture.needsUpdate = true
  return texture
}

function marker(color, opacity) {
  return new THREE.MeshBasicMaterial({ color, transparent: opacity < 1, opacity,
    depthWrite: false, side: THREE.DoubleSide, polygonOffset: true, polygonOffsetFactor: -1 })
}

export function addDioramaMesh(parent, name, geometry, material, x, y, z) {
  const mesh = new THREE.Mesh(geometry, material)
  mesh.name = name
  mesh.position.set(x, y, z)
  mesh.receiveShadow = true
  parent.add(mesh)
  return mesh
}

function block(parent, name, material, size, position) {
  return addDioramaMesh(parent, name, new THREE.BoxGeometry(...size), material, ...position)
}

function surfaceRing(parent, name, color, inner, outer, y, opacity) {
  const ring = addDioramaMesh(parent, name, new THREE.RingGeometry(inner, outer, 28), marker(color, opacity), 0, y, 0)
  ring.rotation.x = -Math.PI / 2
  return ring
}

function addPlinth(board, scene, palette, baseY) {
  const w = scene.viewWidth, h = scene.viewHeight
  const x = scene.cam.x0 + (w - 1) / 2, z = scene.cam.y0 + (h - 1) / 2
  block(board, 'tabletop-plinth', standard(palette.wood), [w + 1, .35, h + 1], [x, baseY - .18, z])
  block(board, 'bevel-foot', standard('#14111a'), [w + .85, .18, h + .85], [x, baseY - .38, z])
  const brass = standard(palette.brass, { roughness: .38, metalness: .55 })
  for (const sign of [-1, 1]) {
    block(board, 'brass-table-rim', brass, [w + 1, .06, .058], [x, baseY - .095, z + sign * (h + .946) / 2])
    block(board, 'brass-table-rim', brass, [.058, .06, h + .88], [x + sign * (w + .946) / 2, baseY - .095, z])
  }
  const bolt = standard('#dfbb76', { roughness: .33, metalness: .6 })
  for (const dx of [-1, 1]) {
    for (const dz of [-1, 1]) {
      addDioramaMesh(board, 'plinth-corner-rivet', new THREE.CylinderGeometry(.068, .085, .022, 8),
        bolt, x + dx * (w + .23) / 2, baseY + .01, z + dz * (h + .23) / 2)
    }
  }
}

function addRampart(cellGroup, type, palette) {
  const cover = type === 'cover'
  const stone = standard(palette.wall)
  const trim = standard(palette.brass, { roughness: .66, metalness: .18 })
  const height = cover ? .34 : .9
  const wall = block(cellGroup, cover ? 'cover-barricade' : 'carved-wall', stone, [.87, height, .67], [0, height / 2, 0])
  wall.castShadow = true
  const carving = cover ? .055 : .068
  const top = block(cellGroup, 'stone-cap', stone, [.92, carving, .725], [0, height + carving / 2, 0])
  top.castShadow = true
  for (const side of [-1, 1]) {
    block(cellGroup, 'masonry-pilaster', stone, [.105, height * .71, .104], [side * .301, height * .46, .361])
    block(cellGroup, 'stone-carving', trim, [.061, .025, .016], [side * .301, height * .61, .418])
  }
  if (!cover) {
    for (const y of [.22, .45, .68]) {
      block(cellGroup, 'masonry-joint', standard(palette.side), [.86, .016, .018], [0, y, .337])
    }
  }
}

function addTerrainDecoration(group, cell, palette, theme, animated) {
  const kind = cell.terrainKind
  if (kind === 'wall' || kind === 'cover') {
    addRampart(group, kind, palette)
  } else if (kind === 'difficult') {
    const stone = standard(palette.wall)
    for (const [x, z, height] of [[-.25, .14, .12], [.2, -.18, .17], [.1, .29, .087]]) {
      const rubble = addDioramaMesh(group, 'difficult-rubble', new THREE.DodecahedronGeometry(height), stone, x, height * .55, z)
      rubble.scale.set(1.15, .65, .85)
      rubble.rotation.set(.23, x * 4, z * 3)
      rubble.castShadow = true
    }
  } else if (kind === 'hazard') {
    const color = theme === 'forest' ? '#79bc6c' : LAYER_COLORS.hazard
    const fissure = standard('#442127', { emissive: color, emissiveIntensity: .65 })
    const crack = [[-.34, -.2], [-.13, -.25], [-.02, .08], [.16, .04], [.37, .25]]
    crack.slice(1).forEach(([x, z], i) => {
      const [ax, az] = crack[i]
      const mesh = block(group, 'hazard-fissure', fissure, [Math.hypot(x - ax, z - az), .018, .066],
        [(x + ax) / 2, .014, (z + az) / 2])
      mesh.rotation.y = -Math.atan2(z - az, x - ax)
    })
    animated.push(fissure)
  } else if (kind === 'objective') {
    const altar = addDioramaMesh(group, 'objective-dais', new THREE.CylinderGeometry(.34, .39, .11, 16),
      standard(palette.brass, { metalness: .37 }), 0, .056, 0)
    altar.castShadow = true
    surfaceRing(group, 'objective-sigil', LAYER_COLORS.objective, .28, .333, .122, .92)
    surfaceRing(group, 'objective-inner-sigil', '#fff2c3', .145, .181, .124, .82)
    for (let i = 0; i < 4; i++) {
      const angle = i * Math.PI / 2
      const glyph = block(group, 'objective-rune', standard(LAYER_COLORS.objective, { emissive: '#c18931', emissiveIntensity: .44 }),
        [.028, .016, .097], [Math.sin(angle) * .22, .124, Math.cos(angle) * .22])
      glyph.rotation.y = angle
    }
  } else if (kind === 'drop') {
    const ledge = Math.max(.09, (cell.fallFromFt - cell.elevationFt) * .056)
    const step = Math.min(.28, ledge / 3)
    for (let tier = 0; tier < 3; tier++) {
      const stair = block(group, 'drop-step', standard(palette.side), [.32 + tier * .11, step, .095],
        [0, step * (tier + .5), -.42 + tier * .087])
      stair.castShadow = true
    }
    const warning = marker(LAYER_COLORS.drop, .84)
    for (let i = 0; i < 5; i++) {
      const dash = addDioramaMesh(group, 'drop-caution', new THREE.PlaneGeometry(.057, .175), warning,
        -.28 + i * .14, .026, .33)
      dash.rotation.set(-Math.PI / 2, 0, -.47)
    }
  } else if ((cell.x * 53 + cell.y * 17) % 5 === 0 && theme !== 'dungeon') {
    const detail = theme === 'mine' ? '#5e3f32' : theme === 'forest' ? '#52663b' : '#9b846f'
    const plank = block(group, 'themed-surface-detail', standard(detail),
      [theme === 'mine' ? .78 : .26, .017, theme === 'mine' ? .097 : .086], [.03, .01, .22])
    plank.rotation.y = theme === 'mine' ? 0 : .48
  }
}

function addDioramaProp(tile, cell, animated) {
  const prop = cell.prop
  const group = new THREE.Group()
  group.name = `interactive-prop-${prop.kind}`
  group.userData = { propId: prop.id, gridKey: cell.key, state: prop.state }
  const wood = standard('#684126', { roughness: .92 })
  const brass = standard('#ba8646', { metalness: .58, roughness: .42 })
  const iron = standard('#39343a', { metalness: .38, roughness: .54 })
  const box = (name, material, size, position) => block(group, name, material, size, position)
  const round = (name, material, top, base, height, y) =>
    addDioramaMesh(group, name, new THREE.CylinderGeometry(top, base, height, 12), material, 0, y, 0)
  if (prop.isSelected) surfaceRing(group, 'prop-selection-ring', '#ffdca0', .31, .37, .024, .88)

  if (prop.state !== 'intact' && !(prop.kind === 'alarm_bell' && prop.state === 'triggered' && prop.hp_current > 0)) {
    const material = prop.kind === 'barricade' || prop.kind === 'oil_barrel' ? wood : iron
    const scrap = box('prop-debris', material, [.43, .09, .24], [.08, .065, .04])
    scrap.rotation.y = .57
  } else if (prop.kind === 'brazier') {
    round('brazier-foot', iron, .12, .24, .13, .064)
    round('brazier-bowl', iron, .29, .16, .20, .31)
    const flame = standard('#e3a03c', { emissive: '#fa5b16', emissiveIntensity: .78, roughness: .8 })
    addDioramaMesh(group, 'brazier-flame', new THREE.ConeGeometry(.16, .34, 7), flame, 0, .51, 0)
    animated.push(flame)
  } else if (prop.kind === 'chandelier') {
    const height = Math.max(.30, (prop.z_ft - cell.elevationFt) * .056)
    round('chandelier-chain', iron, .027, .027, .32, height + .32)
    round('chandelier-frame', brass, .30, .25, .09, height)
    for (let i = 0; i < 5; i += 1) {
      const angle = i * Math.PI * .4
      box('chandelier-candle', brass, [.055, .16, .055], [Math.cos(angle) * .24, height + .1, Math.sin(angle) * .24])
    }
  } else if (prop.kind === 'oil_barrel') {
    round('barrel-oak', wood, .24, .22, .48, .24)
    for (const y of [.1, .39]) round('barrel-hoop', iron, .253, .253, .055, y)
    round('barrel-lid', brass, .21, .21, .017, .488)
  } else if (prop.kind === 'barricade') {
    for (const x of [-.24, .24]) {
      box('barricade-stake', wood, [.11, .55, .12], [x, .27, 0]).rotation.z = -.18
    }
    box('barricade-rail', wood, [.75, .14, .13], [0, .26, 0])
    box('barricade-crossbar', brass, [.68, .065, .09], [0, .38, .035]).rotation.z = .25
  } else {
    for (const x of [-.23, .23]) box('bell-post', wood, [.083, .61, .1], [x, .30, 0])
    box('bell-frame', wood, [.59, .085, .11], [0, .62, 0])
    round('alarm-bell', brass, .085, .19, .21, .425)
    round('bell-clapper', brass, .043, .036, .105, .28)
  }
  const materials = new Set(group.children.map(child => child.material))
  for (const material of [wood, brass, iron]) if (!materials.has(material)) material.dispose()
  tile.add(group)
}

export function buildDioramaTerrain(scene, theme) {
  const board = new THREE.Group()
  const palette = DIORAMA_THEMES[theme] || DIORAMA_THEMES.dungeon
  board.name = 'terrain-table'
  board.userData.theme = DIORAMA_THEMES[theme] ? theme : 'dungeon'
  const floorY = Math.min(0, ...scene.cells.map(cell => cell.surfaceY)) - .17
  addPlinth(board, scene, palette, floorY)
  const animated = []
  const grain = scene.cells.length ? stoneGrain(board.userData.theme) : null
  const tileMaterials = Array.from({ length: 5 }, (_, index) => {
    const top = dioramaColor(palette.stone).multiplyScalar(.81 + index * .089)
    return standard(top, { map: grain })
  })
  const stoneSides = standard(palette.side)
  for (const cell of scene.cells) {
    const tile = new THREE.Group()
    tile.name = 'terrain-cell'
    tile.userData = { gridKey: cell.key, terrainKind: cell.terrainKind, elevationFt: cell.elevationFt }
    tile.position.set(cell.x, cell.surfaceY, cell.y)
    board.add(tile)
    const height = cell.surfaceY - floorY
    const base = block(tile, 'solid-stone-tile', stoneSides, [.958, height, .958], [0, -height / 2, 0])
    base.castShadow = height > .30
    const tone = tileMaterials[Math.abs(cell.x * 13 + cell.y * 31) % tileMaterials.length]
    block(tile, 'stone-surface', tone, [.956, .034, .956], [0, -.012, 0])
    addTerrainDecoration(tile, cell, palette, board.userData.theme, animated)
    if (cell.prop) addDioramaProp(tile, cell, animated)
  }
  // All materials, including a shade unused by a small viewport, belong to the board.
  board.userData.unusedMaterials = tileMaterials.filter(shade => !board.children.some(tile =>
    tile.children.some(mesh => mesh.material === shade)))
  return { board, animated }
}
