import { StrictMode } from 'react'
import * as THREE from 'three'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import CombatStage from '../CombatStage'
import { detectWebGlSupport, detectWebGlTier } from '../../../utils/combatRendererMode'
import { createDioramaSceneEngine } from '../../../utils/dioramaSceneEngine'
import { buildCombatSceneViewModel } from '../../../utils/combatSceneViewModel'
import { fitMiniature } from '../../../utils/miniatureModels'
import { FALLEN_STANDEE_ANGLE } from '../../../utils/dioramaMiniatures'

const bounds = { top: 0, left: 0, width: 900, height: 580, right: 900, bottom: 580 }
const props = {
  viewWidth: 5, viewHeight: 4, cam: { x0: 0, y0: 0 }, playerId: 'hero', currentTurnCharacterId: 'hero',
  entityPositions: { hero: { x: 0, y: 1 }, foe: { x: 3, y: 1 }, down: { x: 4, y: 1 } },
  entities: {
    hero: { name: '艾琳', hp_current: 8, hp_max: 10 },
    foe: { name: '哥布林', hp_current: 0, hp_max: 7, is_enemy: true, life_state: 'dead' },
    down: { name: '守卫', hp_current: 0, hp_max: 12, life_state: 'dying' },
  },
  tokenLabels: { hero: 'A1', foe: 'E1', down: 'A2' }, selectedTarget: 'foe',
  turnState: { movement_max: 6, movement_used: 0 }, floats: [],
}

function mockRenderer() {
  return { setSize: vi.fn(), setPixelRatio: vi.fn(), render: vi.fn(), dispose: vi.fn(), forceContextLoss: vi.fn(),
    shadowMap: {}, renderLists: { dispose: vi.fn() } }
}

function mockArtwork() {
  return { emblem: vi.fn(() => new THREE.Texture()), label: vi.fn(() => new THREE.Texture()),
    load: vi.fn(async () => new THREE.Texture()) }
}

function engineHarness(loadMiniature) {
  const canvas = document.createElement('canvas')
  vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue(bounds)
  const renderer = mockRenderer()
  const artwork = mockArtwork()
  const requestFrame = vi.fn(() => 33), cancelFrame = vi.fn()
  const engine = createDioramaSceneEngine({ canvas, loadMiniature, rendererFactory: () => renderer, artwork, requestFrame, cancelFrame })
  engine.resize(bounds.width, bounds.height)
  return { engine, renderer, artwork, requestFrame, cancelFrame }
}

afterEach(() => {
  cleanup()
  localStorage.removeItem('combat_miniature_mode')
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
})

describe('DioramaBattlefield', () => {
  it('replaces only the placeholder, honors late finish changes and frees canceled imports', async () => {
    let deliver
    const load = vi.fn(() => new Promise(resolve => { deliver = resolve }))
    const { engine } = engineHarness(load)
    const view = (asset_id, finish = 'paint', miniatureMode = 'hybrid') => buildCombatSceneViewModel({
      ...props, miniatureMode, entities: { ...props.entities, hero: {
        ...props.entities.hero, char_class: 'Wizard', miniature: { source: 'upload', asset_id, scale: 1.3, finish, facing_deg: 90 },
      } },
    })
    engine.setModel(view('a'))
    const hero = engine.scene.getObjectByName('miniatures').children.find(n => n.userData.unitId === 'hero')
    const figure = hero.getObjectByName('painted-figure')
    const old = vi.spyOn(figure.getObjectByName('wizard').getObjectByProperty('isMesh', true).geometry, 'dispose')
    expect(load).toHaveBeenCalledWith('a', expect.any(AbortSignal))
    engine.setModel(view('a', 'ivory'))
    expect(load).toHaveBeenCalledOnce()
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(.5, 1, .5), new THREE.MeshStandardMaterial())
    const release = vi.spyOn(mesh.material, 'dispose')
    const model = fitMiniature(mesh)
    deliver(model)
    await waitFor(() => expect(old).toHaveBeenCalledOnce())
    expect(figure.children[0]).toBe(model)
    expect(figure.scale.y).toBeCloseTo(1.3)
    expect(model.rotation.y).toBeCloseTo(Math.PI / 2)
    expect(mesh.material.metalness).toBeCloseTo(.085)
    expect(hero.getObjectByName('turn-runes').visible).toBe(true)
    expect(new THREE.Box3().setFromObject(figure).min.y).toBeCloseTo(.162)
    engine.setModel(view('b'))
    expect(release).toHaveBeenCalledOnce()
    expect(load).toHaveBeenCalledTimes(2)
    const signal = load.mock.lastCall[1]
    engine.setModel(view('b', 'paint', 'standee'))
    expect(signal.aborted).toBe(true)
    const late = new THREE.Mesh(new THREE.BoxGeometry(), new THREE.MeshStandardMaterial())
    const freed = vi.spyOn(late.geometry, 'dispose')
    deliver(fitMiniature(late))
    await waitFor(() => expect(freed).toHaveBeenCalledOnce())
    engine.dispose()
    expect(freed).toHaveBeenCalledOnce()
  })

  it('keeps the live canvas when StrictMode replaces the renderer, then releases the final context once', async () => {
    const renderers = []
    const factory = ({ canvas }) => {
      const renderer = { ...mockRenderer(), domElement: canvas }
      renderers.push(renderer)
      return renderer
    }
    const view = render(<StrictMode><CombatStage {...props} webGlSupport
      dioramaRendererFactory={factory} dioramaArtwork={mockArtwork()} environment="harbor" /></StrictMode>)
    await waitFor(() => expect(renderers).toHaveLength(2))
    const [first, active] = renderers
    expect(first.domElement).toBe(active.domElement)
    expect(first.dispose).toHaveBeenCalledOnce()
    expect(first.forceContextLoss).not.toHaveBeenCalled()
    expect(active.forceContextLoss).not.toHaveBeenCalled()
    view.unmount()
    await waitFor(() => expect(active.forceContextLoss).toHaveBeenCalledOnce())
    expect(active.dispose).toHaveBeenCalledOnce()
  })

  it('opens the compatibility tier when strict WebGL contexts are rejected', async () => {
    const loseContext = vi.fn()
    const context = { getExtension: name => name === 'WEBGL_lose_context' ? { loseContext } : null }
    const getContext = vi.fn((type, options) => type === 'webgl2' && !options ? context : null)
    expect(detectWebGlSupport(() => ({ getContext }))).toBe(true)
    expect(getContext.mock.calls).toEqual([
      ['webgl2', { failIfMajorPerformanceCaveat: true }],
      ['webgl', { failIfMajorPerformanceCaveat: true }],
      ['webgl2'],
    ])
    expect(loseContext).toHaveBeenCalledTimes(1)

    vi.stubGlobal('WebGL2RenderingContext', function WebGL2RenderingContext() {})
    vi.stubGlobal('devicePixelRatio', 2.5)
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(getContext)
    const renderer = mockRenderer()
    const factory = vi.fn(() => renderer)
    render(<CombatStage {...props} dioramaRendererFactory={factory} dioramaArtwork={mockArtwork()} />)

    expect(await screen.findByRole('region', { name: '2.5D 战场沙盘' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '2.5D 沙盘', exact: true })).toBeEnabled()
    expect(factory).toHaveBeenCalledWith(expect.objectContaining({ antialias: false }))
    expect(factory.mock.lastCall[0]).not.toHaveProperty('failIfMajorPerformanceCaveat')
    expect(renderer.setPixelRatio).toHaveBeenCalledExactlyOnceWith(1)
    expect(renderer.shadowMap.enabled).toBe(false)
    expect(loseContext).toHaveBeenCalledTimes(2)
  })

  it('reports an unavailable probe when strict and standard WebGL initialization both fail', () => {
    const getContext = vi.fn(() => null)
    expect(detectWebGlSupport(() => ({ getContext }))).toBe(false)
    expect(getContext.mock.calls).toEqual([
      ['webgl2', { failIfMajorPerformanceCaveat: true }],
      ['webgl', { failIfMajorPerformanceCaveat: true }],
      ['webgl2'],
      ['webgl'],
    ])

    const loseContext = vi.fn()
    expect(detectWebGlTier(() => ({ getContext(type, options) {
      if (options) throw new Error('Context denied')
      return type === 'webgl' ? { getExtension: () => ({ loseContext }) } : null
    } }))).toBe('caveat')
    expect(loseContext).toHaveBeenCalledTimes(1)
  })

  it.each([
    { name: 'ANGLE (NVIDIA RTX)', tier: 'hardware', antialias: true, ratio: 2 },
    { name: 'ANGLE (Google SwiftShader)', tier: 'caveat', antialias: false, ratio: 1 },
  ])('applies the detected graphics settings for $name even when strict initialization succeeds', ({ name, tier, antialias, ratio }) => {
    const UNMASKED_RENDERER_WEBGL = 0x9246
    const getParameter = vi.fn(() => name)
    const context = { getExtension: extension => extension === 'WEBGL_debug_renderer_info' ? { UNMASKED_RENDERER_WEBGL } : null,
      getParameter }
    const detectedTier = detectWebGlTier(() => ({ getContext: () => context }))
    expect(detectedTier).toBe(tier)
    expect(getParameter).toHaveBeenCalledExactlyOnceWith(UNMASKED_RENDERER_WEBGL)

    vi.stubGlobal('devicePixelRatio', 2.5)
    const renderer = mockRenderer()
    const factory = vi.fn(() => renderer)
    const engine = createDioramaSceneEngine({ canvas: document.createElement('canvas'), rendererFactory: factory,
      webGlTier: detectedTier, requestFrame: () => 1, cancelFrame: vi.fn() })
    expect(factory).toHaveBeenCalledWith(expect.objectContaining({ antialias }))
    expect(renderer.setPixelRatio).toHaveBeenCalledExactlyOnceWith(ratio)
    expect(renderer.shadowMap.enabled).toBe(antialias)
    if (antialias) expect(renderer.shadowMap.type).toBe(THREE.PCFSoftShadowMap)
    expect(engine.scene.children.find(node => node.isDirectionalLight).castShadow).toBe(antialias)
    engine.dispose()
  })

  it('updates the public frame without remounting units or rebuilding for aliases', () => {
    const { engine, renderer } = engineHarness()
    renderer.getContext = vi.fn(() => null)
    const model = buildCombatSceneViewModel(props)
    engine.setModel(model, { theme: 'dungeon', environment: 'harbor' })
    const rim = () => engine.scene.getObjectByName('perimeter-scenery')
    const first = rim()
    const hero = engine.scene.getObjectByName('miniatures').children[0]
    const released = vi.spyOn(first.children[0].geometry, 'dispose')
    expect(first.userData.kind).toBe('harbor')
    engine.setModel(model, { theme: 'dungeon', environment: 'underground' })
    expect(released).toHaveBeenCalledOnce()
    const mine = rim()
    expect(mine.userData.kind).toBe('mine')
    engine.setModel(model, { theme: 'dungeon', environment: 'cave' })
    expect(rim()).toBe(mine)
    // Scenery tags must not shadow or reset the shared PMREM lookup.
    expect(renderer.getContext).toHaveBeenCalledOnce()
    expect(engine.scene.getObjectByName('miniatures').children[0]).toBe(hero)
    const disposed = vi.spyOn(mine.children[0].material, 'dispose')
    engine.dispose()
    expect(disposed).toHaveBeenCalledOnce()
    expect(released).toHaveBeenCalledOnce()
  })

  it('builds four themed tables with solid height and distinct stone decorations', () => {
    const { engine, renderer } = engineHarness()
    const model = buildCombatSceneViewModel({ ...props, terrainDetails: {
      '0_0': { terrain: 'wall', z_ft: 15 }, '1_0': { terrain: 'cover', z_ft: 5 }, '2_0': { terrain: 'difficult' },
      '3_0': { terrain: 'hazard' }, '4_0': { terrain: 'objective' },
      '4_2': { terrain: 'drop', fall_from_z_ft: 20, landing_z_ft: -5 },
    } })
    const colors = new Set()
    for (const theme of ['dungeon', 'mine', 'forest', 'ruins']) {
      engine.setModel(model, { theme })
      const board = engine.scene.getObjectByName('terrain-table')
      expect(board.userData.theme).toBe(theme)
      expect(board.getObjectByName('tabletop-plinth')).toBeInstanceOf(THREE.Mesh)
      expect(board.getObjectByName('cover-barricade')).toBeInstanceOf(THREE.Mesh)
      expect(board.getObjectByName('difficult-rubble')).toBeInstanceOf(THREE.Mesh)
      expect(board.getObjectByName('hazard-fissure')).toBeInstanceOf(THREE.Mesh)
      expect(board.getObjectByName('objective-dais')).toBeInstanceOf(THREE.Mesh)
      expect(board.getObjectByName('drop-step')).toBeInstanceOf(THREE.Mesh)
      const raised = board.children.find(node => node.userData.gridKey === '0_0')
      expect(raised.position.y).toBeCloseTo(.84)
      expect(raised.getObjectByName('solid-stone-tile').geometry.parameters.height).toBeGreaterThan(.84)
      colors.add(board.getObjectByName('stone-surface').material.color.getHex())
    }
    expect(colors.size).toBe(4)
    expect(renderer.outputEncoding).toBe(THREE.sRGBEncoding)
    expect(engine.scene.fog).toBeInstanceOf(THREE.FogExp2)
    engine.dispose()
  })

  it('orients the active sculpt, shares stationary rings and preserves the rig as enemies switch to cards', () => {
    const { engine, requestFrame } = engineHarness()
    const entities = { ...props.entities, hero: { ...props.entities.hero, char_class: 'Wizard', concentration: true } }
    const model = buildCombatSceneViewModel({ ...props, entities })
    engine.setModel(model)
    expect(engine.scene.environment).toBeNull()
    const piece = id => engine.scene.getObjectByName('miniatures').children.find(n => n.userData.unitId === id)
    const wizard = piece('hero')
    const figure = wizard.getObjectByName('painted-figure')
    expect(figure.rotation.y).toBeCloseTo(Math.PI / 2)
    expect(wizard.getObjectByName('turn-runes').visible).toBe(true)
    expect(wizard.getObjectByName('concentration-ring').visible).toBe(true)
    expect(wizard.getObjectByName('token-label').position.y).toBeGreaterThan(1.7)
    expect(piece('foe').getObjectByName('target-ring').visible).toBe(true)
    expect(piece('foe').getObjectByName('painted-figure').rotation.y).toBeCloseTo(-Math.PI / 2)
    for (const id of ['foe', 'down']) {
      expect(piece(id).getObjectByName('miniature-pivot').rotation.x).toBeCloseTo(FALLEN_STANDEE_ANGLE)
      expect(piece(id).getObjectByName('miniature-markers').rotation.x).toBe(0)
    }
    const part = piece('foe').getObjectByName('goblin').getObjectByProperty('isMesh', true)
    const disposed = vi.spyOn(part.geometry, 'dispose')
    engine.setModel(buildCombatSceneViewModel({ ...props, entities, feedback: { id: 17, kind: 'crit', targetId: 'foe' } }))
    const step = requestFrame.mock.calls[0][0]
    step(50)
    expect(part.material.emissiveIntensity).toBeGreaterThan(1)
    step(480)
    expect(figure.getObjectByName('weaponArm').rotation.x).toBeGreaterThan(.5)
    const moving = buildCombatSceneViewModel({ ...props, entities, moveMode: true }, { x: 0, y: 2 })
    engine.setModel(moving, { miniatureMode: 'mixed' })
    step(580)
    expect(figure.rotation.y).toBeLessThan(Math.PI / 2)
    expect(piece('hero')).toBe(wizard)
    expect(piece('down').getObjectByName('guard')).toBeTruthy()
    expect(piece('foe').getObjectByName('acrylic-standee')).toBeTruthy()
    expect(disposed).toHaveBeenCalledOnce()
    engine.setModel(model, { miniatureMode: 'standee' })
    expect(piece('hero').getObjectByName('acrylic-standee')).toBeTruthy()
    expect(wizard.children).toHaveLength(0)
    engine.dispose()
    expect(disposed).toHaveBeenCalledOnce()
  })

  it('stores the sculpt preference separately, switches in place and hides it on the grid', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(bounds)
    const renderer = mockRenderer()
    const factory = vi.fn(() => renderer)
    const stage = <CombatStage {...props} webGlSupport dioramaRendererFactory={factory} dioramaArtwork={mockArtwork()} />
    const first = render(stage)
    const select = screen.getByRole('combobox', { name: '棋子模式' })
    expect(select).toHaveValue('hybrid')
    await waitFor(() => expect(renderer.render).toHaveBeenCalled())
    const [scene] = renderer.render.mock.lastCall
    expect(scene.getObjectByName('goblin')).toBeTruthy()
    fireEvent.change(select, { target: { value: 'mixed' } })
    expect(scene.getObjectByName('goblin')).toBeUndefined()
    expect(scene.getObjectByName('guard')).toBeTruthy()
    expect(factory).toHaveBeenCalledOnce()
    expect(localStorage.getItem('combat_miniature_mode')).toBe('mixed')
    first.unmount()
    render(stage)
    expect(screen.getByRole('combobox', { name: '棋子模式' })).toHaveValue('mixed')
    fireEvent.click(screen.getByRole('button', { name: '2D 平面' }))
    expect(screen.queryByRole('combobox', { name: '棋子模式' })).toBeNull()
    localStorage.removeItem('combat_renderer_mode')
  })

  it('tilts dead and dying miniatures, builds spell volumes, and releases all GPU resources', async () => {
    const { engine, renderer, artwork, cancelFrame } = engineHarness()
    const base = buildCombatSceneViewModel({ ...props, miniatureMode: 'standee', feedback: { id: 1, kind: 'crit', targetId: 'hero' } })
    for (const volume of [
      { kind: 'sphere', center: { x: 1, y: 1, z: 0 }, radiusFt: 20 },
      { kind: 'cube', center: { x: 1, y: 1, z: 7.5 }, sizeFt: 15, yaw: 0 },
      { kind: 'cylinder', center: { x: 1, y: 1, z: 0 }, radiusFt: 20, heightFt: 40 },
      { kind: 'cone', origin: { x: 1, y: 1, z: 0 }, lengthFt: 15, widthFt: 15, yaw: 0 },
      { kind: 'line', origin: { x: 1, y: 1, z: 0 }, lengthFt: 100, widthFt: 5, yaw: 0 },
    ]) {
      engine.setModel({ ...base, volume })
      expect(engine.scene.getObjectByName(`spell-volume-${volume.kind}`).userData.shape).toEqual(volume)
    }
    const pieces = engine.scene.getObjectByName('miniatures').children
    for (const id of ['foe', 'down']) {
      const piece = pieces.find(node => node.userData.unitId === id)
      expect(piece.getObjectByName('miniature-pivot').rotation.x).toBeCloseTo(FALLEN_STANDEE_ANGLE)
      expect(piece.getObjectByName('acrylic-standee')).toBeInstanceOf(THREE.Mesh)
    }
    expect(pieces.find(node => node.userData.unitId === 'hero').getObjectByName('turn-runes').visible).toBe(true)
    await waitFor(() => expect(artwork.load).toHaveBeenCalledTimes(1))
    const geometry = vi.spyOn(engine.scene.getObjectByName('stone-surface').geometry, 'dispose')
    const material = vi.spyOn(engine.scene.getObjectByName('spell-volume-line').material, 'dispose')
    const paint = vi.spyOn(pieces[0].getObjectByName('standee-portrait').material.map, 'dispose')
    const keyLight = engine.scene.children.find(node => node.isDirectionalLight)
    keyLight.shadow.map = new THREE.WebGLRenderTarget(32, 32)
    const shadow = vi.spyOn(keyLight.shadow.map, 'dispose')
    engine.dispose()
    engine.dispose()
    for (const spy of [geometry, material, paint, shadow, renderer.dispose, renderer.forceContextLoss, renderer.renderLists.dispose]) {
      expect(spy).toHaveBeenCalledTimes(1)
    }
    expect(cancelFrame).toHaveBeenCalledExactlyOnceWith(33)
  })

  it('builds all five props, replaces a broken prop and releases scene resources', () => {
    const { engine } = engineHarness()
    const kinds = ['brazier', 'chandelier', 'oil_barrel', 'barricade', 'alarm_bell']
    const interactiveProps = kinds.map((kind, x) => ({ id: kind, kind, label: kind, x, y: 0,
      z_ft: kind === 'chandelier' ? 15 : 0, state: 'intact' }))
    const model = overrides => buildCombatSceneViewModel({ ...props, interactiveProps, ...overrides })
    engine.setModel(model({ entities: { ...props.entities, foe: { ...props.entities.foe, life_state: 'surrendered' } } }))
    for (const kind of kinds) {
      expect(engine.scene.getObjectByName(`interactive-prop-${kind}`).userData.state).toBe('intact')
    }
    const trucePiece = engine.scene.children.find(node => node.name === 'miniatures').children
      .find(node => node.userData.unitId === 'foe')
    expect(trucePiece.getObjectByName('surrendered-ring').visible).toBe(true)
    expect(trucePiece.getObjectByName('miniature-pivot').rotation.x).toBeCloseTo(0)
    const bowl = engine.scene.getObjectByName('brazier-bowl')
    const geometry = vi.spyOn(bowl.geometry, 'dispose'), material = vi.spyOn(bowl.material, 'dispose')
    engine.setModel(model({ interactiveProps: interactiveProps.map(prop =>
      prop.kind === 'brazier' ? { ...prop, state: 'destroyed' } : prop) }))
    expect(geometry).toHaveBeenCalledOnce()
    expect(material).toHaveBeenCalledOnce()
    const debris = engine.scene.getObjectByName('prop-debris')
    const disposeDebris = vi.spyOn(debris.geometry, 'dispose')
    expect(engine.scene.getObjectByName('interactive-prop-brazier').getObjectByName('brazier-flame')).toBeUndefined()
    engine.dispose()
    expect(disposeDebris).toHaveBeenCalledOnce()
  })

  it('disposes a private or builtin portrait that resolves after its miniature was removed', async () => {
    const { engine, artwork } = engineHarness()
    let complete
    const late = new THREE.Texture()
    const disposeLate = vi.spyOn(late, 'dispose')
    artwork.load.mockImplementation(() => new Promise(resolve => { complete = resolve }))
    const model = buildCombatSceneViewModel({ ...props, miniatureMode: 'standee', entities: { ...props.entities, down: { ...props.entities.down,
      portrait: { source: 'emblem' } } } })
    engine.setModel(model)
    await waitFor(() => expect(artwork.load).toHaveBeenCalledTimes(1))
    const signal = artwork.load.mock.lastCall[2]
    engine.setModel({ ...model, units: model.units.filter(unit => unit.id !== 'foe') })
    expect(signal.aborted).toBe(true)
    complete(late)
    await waitFor(() => expect(disposeLate).toHaveBeenCalledTimes(1))
    engine.dispose()
    expect(disposeLate).toHaveBeenCalledTimes(1)
  })

  it('raycasts the miniature and empty cell through the same target and movement controls and remembers the view mode', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(bounds)
    const renderers = []
    const factory = vi.fn(() => { const renderer = mockRenderer(); renderers.push(renderer); return renderer })
    const artwork = mockArtwork()
    const onSelectTarget = vi.fn(), onMoveTo = vi.fn()
    const stage = <CombatStage {...props} moveMode webGlSupport dioramaRendererFactory={factory}
      dioramaArtwork={artwork} onSelectTarget={onSelectTarget} onMoveTo={onMoveTo} />
    const instance = render(stage)
    const diorama = await screen.findByRole('region', { name: '2.5D 战场沙盘' })
    const canvas = diorama.querySelector('canvas')
    await waitFor(() => expect(renderers[0].render).toHaveBeenCalled())
    const [, camera] = renderers[0].render.mock.lastCall
    const clickAt = (x, y, z) => {
      const point = new THREE.Vector3(x, y, z).project(camera)
      fireEvent.click(canvas, { clientX: (point.x + 1) * bounds.width / 2, clientY: (1 - point.y) * bounds.height / 2 })
    }
    clickAt(0, .69, 1)
    expect(onSelectTarget).toHaveBeenCalledExactlyOnceWith('hero')
    clickAt(1, .012, 1)
    expect(screen.getByText('路线预览 · 1 格移动力')).toBeInTheDocument()
    expect(onMoveTo).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '确认移动' }))
    expect(onMoveTo).toHaveBeenCalledExactlyOnceWith(1, 1)
    expect(within(diorama).getByRole('button', { name: /选择 艾琳.*A1/ })).toBeEnabled()

    fireEvent.click(screen.getByRole('button', { name: '2D 平面', exact: true }))
    expect(screen.queryByRole('region', { name: '2.5D 战场沙盘' })).not.toBeInTheDocument()
    expect(instance.container.querySelector('.iso-grid')).toBeInTheDocument()
    expect(localStorage.getItem('combat_renderer_mode')).toBe('grid')
    expect(renderers[0].dispose).toHaveBeenCalledTimes(1)
    instance.unmount()
    const restored = render(stage)
    expect(restored.container.querySelector('.iso-grid')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '2.5D 沙盘', exact: true }))
    expect(await screen.findByRole('region', { name: '2.5D 战场沙盘' })).toBeInTheDocument()
    expect(localStorage.getItem('combat_renderer_mode')).toBe('diorama')
    restored.unmount()
    expect(renderers[1].dispose).toHaveBeenCalledTimes(1)
  })

  it('falls back to a playable grid after WebGL context loss', async () => {
    const renderer = mockRenderer()
    const onSelect = vi.fn()
    const { container } = render(<CombatStage {...props} webGlSupport dioramaRendererFactory={() => renderer}
      dioramaArtwork={mockArtwork()} onSelectTarget={onSelect} />)
    const diorama = await screen.findByRole('region', { name: '2.5D 战场沙盘' })
    fireEvent(diorama.querySelector('canvas'), new Event('webglcontextlost', { cancelable: true }))
    expect(container.querySelector('.iso-grid')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '2.5D 沙盘', exact: true })).toBeDisabled()
    fireEvent.click(container.querySelector('[data-grid-key="3_1"]'))
    expect(onSelect).toHaveBeenCalledExactlyOnceWith('foe')
    expect(renderer.dispose).toHaveBeenCalledTimes(1)
  })
})
