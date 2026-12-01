import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useCombatCheckActions } from '../useCombatCheckActions'
import { gameApi } from '../../api/client'

vi.mock('../../api/client', () => ({ gameApi: {
  grappleShove: vi.fn(), grappleEscape: vi.fn(), inspectEnemy: vi.fn(), rescueAlly: vi.fn(), move: vi.fn(),
  readyAction: vi.fn(),
} }))

const bard = { char_class: 'Bard', subclass: 'Lore', level: 5,
  class_resources: { bardic_inspiration_remaining: 2 },
  derived: { subclass_effects: { cutting_words: true, inspiration_die: 'd8' } } }

function mount(overrides = {}) {
  const deps = { sessionId: 'room', actorId: 'hero', actor: bard, canActThisTurn: true,
    isProcessing: false, processingRef: { current: false }, setIsProcessing: vi.fn(),
    setError: vi.fn(), onLoadCombat: vi.fn().mockResolvedValue({ combat: {} }),
    showDice: vi.fn(), addLog: vi.fn(), chooseCuttingWords: vi.fn().mockResolvedValue(true),
    combat: { combat_id: 'battle', round_number: 1, current_turn_index: 0,
      turn_order: [{ character_id: 'hero' }] }, ...overrides }
  return { deps, ...renderHook(props => useCombatCheckActions(props), { initialProps: deps }) }
}

beforeEach(() => {
  vi.resetAllMocks()
  for (const call of Object.values(gameApi)) call.mockResolvedValue({ narration: 'Resolved' })
})
afterEach(() => sessionStorage.clear())

it('restores the original Subtle Orb Ready element after a network loss and control change', async () => {
  gameApi.readyAction.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ narration: '已准备法术' })
  const first = mount()
  await act(async () => first.result.current.handleCheckAction({ kind: 'ready_spell', targetId: 'foe',
    spellName: '繁彩球', spellLevel: 2, spellDamageType: 'lightning', metamagic: 'subtle' }))
  const original = gameApi.readyAction.mock.calls[0]
  expect(original[3]).toMatchObject({ spellDamageType: 'lightning', metamagic: 'subtle' })
  first.unmount()
  const restored = mount({ canActThisTurn: false, actorId: 'other' })
  await act(async () => restored.result.current.handleRecoverCheck())
  expect(gameApi.readyAction.mock.calls[1]).toEqual(original)
})

it('restores the exact Ready spell declaration after a network loss and changed actor', async () => {
  gameApi.readyAction.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ narration: '已准备法术' })
  const first = mount()
  await act(async () => first.result.current.handleCheckAction({ kind: 'ready_spell', targetId: 'foe',
    spellName: '灼热射线', spellLevel: 3, rayTargeting: 'sequential' }))
  const original = gameApi.readyAction.mock.calls[0]
  expect(original).toEqual(['room', 'hero', 'foe', expect.objectContaining({ actionType: 'spell',
    spellName: '灼热射线', spellLevel: 3, rayTargeting: 'sequential', requestId: expect.any(String), expectedTurnToken: '1:0:hero' })])
  expect(first.result.current.checkNeedsRecovery).toBe(true)
  first.unmount()
  const restored = mount({ canActThisTurn: false, actorId: 'other' })
  await act(async () => restored.result.current.handleRecoverCheck())
  expect(gameApi.readyAction.mock.calls[1]).toEqual(original)
  expect(restored.result.current.checkNeedsRecovery).toBe(false)
  expect(restored.deps.showDice).not.toHaveBeenCalled()
})

it.each([
  ['次级幻象', 0, { illusionPlacement:{ mode:'sound', option_id:'bell', point:{ x:5,y:4,z:10 } },
    triggerMatch:'enters_square', triggerSquare:{ x:7,y:4,z:5 } }],
  ['治愈创伤', 2, { spellResource:'artificer_initiate_slot' }],
  ['易容术', 1, { trigger:'target_dodges', disguiseCast:{ resource:'magic_initiate',
    appearance:{ outfit:'custom', height_inches:12, build:'same', appearance_description:'披灰蓝色斗篷' } } }],
])('recovers the same prepared settings for %s', async (spellName, spellLevel, settings) => {
  gameApi.readyAction.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ narration:'已准备法术' })
  const first = mount()
  await act(async () => first.result.current.handleCheckAction({ kind:'ready_spell', targetId:'foe',
    spellName, spellLevel, ...settings }))
  const original = gameApi.readyAction.mock.calls[0]
  expect(original[3]).toMatchObject(settings)
  first.unmount()
  const restored = mount({ canActThisTurn:false, actorId:'other' })
  await act(async () => restored.result.current.handleRecoverCheck())
  expect(gameApi.readyAction.mock.calls[1]).toEqual(original)
})

describe('persistent combat checks', () => {
  it('retains a declared lunge through a lost Ready response', async () => {
    gameApi.readyAction.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ narration: '已准备突刺' })
    const first = mount()
    await act(async () => first.result.current.handleCheckAction({ kind: 'ready_attack', targetId: 'foe', isRanged: false, attackManeuver: 'lunging' }))
    const call = gameApi.readyAction.mock.calls[0]
    expect(call).toEqual(['room', 'hero', 'foe', expect.objectContaining({ attackManeuver: 'lunging' })])
    first.unmount()
    const second = mount()
    await act(async () => second.result.current.handleRecoverCheck())
    expect(gameApi.readyAction.mock.calls[1]).toEqual(call)
  })
  it('recovers the same Ready attack and precision intent after remount and a changed turn', async () => {
    gameApi.readyAction.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ narration: '已准备攻击' })
    const first = mount()
    await act(async () => first.result.current.handleCheckAction({ kind: 'ready_attack', targetId: 'foe', isRanged: true, precision: true }))
    const original = gameApi.readyAction.mock.calls[0]
    expect(original).toEqual(['room', 'hero', 'foe', expect.objectContaining({ requestId: expect.any(String),
      combatId: 'battle', expectedTurnToken: '1:0:hero', isRanged: true, attackManeuver: 'precision' })])
    expect(first.result.current.checkNeedsRecovery).toBe(true)
    first.unmount()
    const restored = mount({ canActThisTurn: false, actorId: 'other' })
    await act(async () => restored.result.current.handleRecoverCheck())
    expect(gameApi.readyAction.mock.calls[1]).toEqual(original)
    expect(restored.result.current.checkNeedsRecovery).toBe(false)
    expect(restored.deps.onLoadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: true })
  })
  it('keeps jump mode and the original actor when recovering a lost movement response', async () => {
    gameApi.move.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ movement: { jump: { mode: 'running' } } })
    const first = mount()
    await act(async () => first.result.current.handleCheckAction({ kind: 'move', x: 7, y: 1, jumpMode: 'running' }))
    const original = gameApi.move.mock.calls[0]
    expect(original[5]).toMatchObject({ jump_mode: 'running', request_id: expect.any(String) })
    first.unmount()
    const restored = mount({ canActThisTurn: false, actorId: 'other' })
    await act(async () => restored.result.current.handleCheckAction())
    expect(gameApi.move.mock.calls[1]).toEqual(original)
  })
  it('accepts movement already completed before a readied hit and waits on the saved reaction', async () => {
    gameApi.move.mockResolvedValue({ pending_movement: true, x: 6, y: 5,
      ready_action_results: [{ awaiting_damage: true }], movement: { from: { x: 7, y: 5 }, to: { x: 6, y: 5 } } })
    const combat = { combat_id: 'battle', entity_positions: { hero: { x: 6, y: 5 } },
      turn_states: { hero: { movement_used: 1, pending_attack_reaction: { pending_reaction_id: 'ready-hit' } } } }
    const view = mount({ onLoadCombat: vi.fn().mockResolvedValue({ combat }) })
    let response
    await act(async () => { response = await view.result.current.handleCheckAction({ kind: 'move', x: 6, y: 5 }) })
    expect(response.pending_movement).toBe(true)
    expect(response.entity_positions.hero).toEqual({ x: 6, y: 5 })
    expect(response.turn_state.movement_used).toBe(1)
    expect(response.turn_state.pending_attack_reaction.pending_reaction_id).toBe('ready-hit')
    expect(view.result.current.checkNeedsRecovery).toBe(false)
    expect(view.deps.onLoadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(gameApi.move).toHaveBeenCalledTimes(1)
  })
  it('keeps the evasive movement choice after a lost response and remount', async () => {
    gameApi.move.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({
      movement: { evasive_footwork: { faces: 10, rolls: [4], total: 4, ac_bonus: 4, ended: true } },
    })
    const first = mount()
    await act(async () => first.result.current.handleCheckAction({ kind: 'move', x: 2, y: 3, evasiveFootwork: true }))
    const original = gameApi.move.mock.calls[0]
    expect(original[5]).toMatchObject({ evasive_footwork: true, request_id: expect.any(String) })
    first.unmount()
    const restored = mount()
    await act(async () => restored.result.current.handleCheckAction())
    expect(gameApi.move.mock.calls[1]).toEqual(original)
    expect(restored.deps.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', faces: 10, result: 4 }))
  })
  it('uses the fresh battle rather than a completed old movement receipt',async()=>{
    gameApi.move.mockResolvedValue({combat_over:true,outcome:'objective_success',turn_state:{movement_used:6}})
    const latest={combat_id:'new',turn_states:{hero:{movement_used:0}},entity_positions:{hero:{x:1,y:1}}}
    const view=mount({onLoadCombat:vi.fn().mockResolvedValue({combat:latest})})
    let result
    await act(async()=>{result=await view.result.current.handleCheckAction({kind:'move',x:7,y:5})})
    expect(result.combat_over).toBe(false)
    expect(result.turn_state).toEqual({movement_used:0})
    expect(result.combat).toBe(latest)
  })

  it.each(['move','rescue_drag','release_rescue'])('restores %s original command after lost acknowledgement and actor change',async kind=>{
    const api=kind==='move'?gameApi.move:gameApi.rescueAlly
    api.mockRejectedValueOnce(new Error('network'))
    const first=mount()
    await act(()=>first.result.current.handleCheckAction({kind,x:7,y:5,targetId:'ally'}))
    expect(first.result.current.checkNeedsRecovery).toBe(true)
    const original=api.mock.calls[0]
    first.unmount()
    const second=mount({canActThisTurn:false,actorId:'other'})
    await act(()=>second.result.current.handleRecoverCheck())
    expect(api.mock.calls[1]).toEqual(original)
    expect(second.result.current.checkNeedsRecovery).toBe(false)
    expect(second.deps.onLoadCombat).toHaveBeenCalledWith({throwOnError:true,scheduleAi:false})
  })

  it.each(['grapple', 'shove', 'grapple_escape', 'inspect'])('retries the exact %s choice after remount and actor change', async kind => {
    const api = kind === 'inspect' ? gameApi.inspectEnemy
      : kind === 'grapple_escape' ? gameApi.grappleEscape : gameApi.grappleShove
    api.mockRejectedValueOnce(new Error('connection lost'))
    const first = mount()
    await act(async () => { await first.result.current.handleCheckAction({ kind, targetId: 'enemy' }) })
    const original = api.mock.calls[0]
    expect(first.result.current.checkNeedsRecovery).toBe(true)
    expect(first.deps.showDice).not.toHaveBeenCalled()
    first.unmount()
    const second = mount({ actorId: 'other', canActThisTurn: false, actor: {},
      combat: { combat_id: 'new-battle', round_number: 9, current_turn_index: 0,
        turn_order: [{ character_id: 'other' }] } })
    await act(async () => { await second.result.current.handleRecoverCheck() })
    expect(api.mock.calls[1]).toEqual(original)
    expect(second.deps.chooseCuttingWords).not.toHaveBeenCalled()
    expect(second.deps.onLoadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: true })
    expect(second.result.current.checkNeedsRecovery).toBe(false)
  })

  it.each(['grapple', 'grapple_escape'])('shows only the returned Cutting Words die for %s', async kind => {
    let respond
    const api = kind === 'grapple' ? gameApi.grappleShove : gameApi.grappleEscape
    api.mockImplementationOnce(() => new Promise(resolve => { respond = resolve }))
    const view = mount()
    let request
    await act(async () => {
      request = view.result.current.handleCheckAction({ kind, targetId: 'enemy' })
      await Promise.resolve()
    })
    expect(view.deps.showDice).not.toHaveBeenCalled()
    expect(api.mock.calls[0][1]).toMatchObject({ use_cutting_words: true, combat_id: 'battle',
      expected_turn_token: '1:0:hero', request_id: expect.any(String) })
    expect(api.mock.calls[0][1]).not.toHaveProperty('cutting_words_roll')
    await act(async () => {
      respond({ cutting_words: { spent: true, die: 'd8', roll: 7 } })
      await request
    })
    expect(view.deps.showDice).toHaveBeenCalledWith({ source: 'server', faces: 8,
      result: 7, label: 'Cutting Words d8', count: 1 })
  })

  it('retains a committed command on refresh failure and does not repeat the log', async () => {
    const view = mount({ onLoadCombat: vi.fn().mockRejectedValueOnce(new Error('refresh lost'))
      .mockResolvedValueOnce({ combat: { combat_id: 'new-battle' } }) })
    await act(async () => { await view.result.current.handleCheckAction({ kind: 'grapple', targetId: 'enemy' }) })
    expect(view.result.current.checkNeedsRecovery).toBe(true)
    await act(async () => { await view.result.current.handleCheckAction({ kind: 'inspect', targetId: 'changed' }) })
    expect(gameApi.inspectEnemy).not.toHaveBeenCalled()
    expect(gameApi.grappleShove.mock.calls[1]).toEqual(gameApi.grappleShove.mock.calls[0])
    expect(view.deps.addLog).toHaveBeenCalledTimes(1)
    expect(view.result.current.checkNeedsRecovery).toBe(false)
  })

  it('freezes the original target and turn during confirmation and blocks a second click', async () => {
    let choose
    const view = mount({ chooseCuttingWords: vi.fn(() => new Promise(resolve => { choose = resolve })) })
    let pending
    act(() => { pending = view.result.current.handleCheckAction({ kind: 'shove', targetId: 'original' }) })
    await act(async () => { await view.result.current.handleCheckAction({ kind: 'grapple', targetId: 'changed' }) })
    expect(view.deps.chooseCuttingWords).toHaveBeenCalledTimes(1)
    view.rerender({ ...view.deps, combat: { ...view.deps.combat, round_number: 2 } })
    await act(async () => { choose(false); await pending })
    expect(gameApi.grappleShove).toHaveBeenCalledWith('room', expect.objectContaining({
      target_id: 'original', expected_turn_token: '1:0:hero', use_cutting_words: false,
    }))
  })

  it('does not submit an unconfirmed action after leaving its page', async () => {
    let choose
    const view = mount({ chooseCuttingWords: vi.fn(() => new Promise(resolve => { choose = resolve })) })
    let pending
    act(() => { pending = view.result.current.handleCheckAction({ kind: 'grapple', targetId: 'enemy' }) })
    view.unmount()
    await act(async () => { choose(false); await pending })
    expect(gameApi.grappleShove).not.toHaveBeenCalled()
    expect(sessionStorage.getItem('combat-check-command:room')).toBeNull()
    expect(view.deps.processingRef.current).toBe(false)
  })

  it.each([403, 409])('clears a definitive rejection (%s) and refreshes', async status => {
    gameApi.inspectEnemy.mockRejectedValueOnce(Object.assign(new Error('rejected'), { status }))
    const view = mount()
    await act(async () => { await view.result.current.handleCheckAction({ kind: 'inspect', targetId: 'enemy' }) })
    expect(view.result.current.checkNeedsRecovery).toBe(false)
    expect(view.deps.onLoadCombat).toHaveBeenCalled()
    expect(view.deps.showDice).not.toHaveBeenCalled()
  })

  it('clears recovery on a confirmed terminal combat snapshot', async () => {
    const view = mount({ onLoadCombat: vi.fn().mockResolvedValue({ combat: null, combatEnded: true }) })
    await act(async () => { await view.result.current.handleCheckAction({ kind: 'inspect', targetId: 'enemy' }) })
    expect(view.result.current.checkNeedsRecovery).toBe(false)
  })
})

it('recovers a Ready move declaration with the original destination and request identity', async () => {
  gameApi.readyAction.mockRejectedValueOnce(new Error('network')).mockResolvedValueOnce({ narration: '已准备移动' })
  const first = mount()
  await act(async () => first.result.current.handleCheckAction({ kind: 'ready_move', targetId: 'ally', x: 3, y: 6,
    evasiveFootwork: true, trigger: 'target_moves', triggerMatch: 'any_movement', conditionText: '同伴移动' }))
  const call = gameApi.readyAction.mock.calls[0]
  expect(call[3]).toMatchObject({ actionType: 'move', moveToX: 3, moveToY: 6, evasiveFootwork: true,
    triggerMatch: 'any_movement', conditionText: '同伴移动', requestId: expect.any(String), combatId: 'battle' })
  first.unmount()
  const restored = mount({ canActThisTurn: false })
  expect(restored.result.current.checkNeedsRecovery).toBe(true)
  await act(async () => restored.result.current.handleRecoverCheck())
  expect(gameApi.readyAction.mock.calls[1]).toEqual(call)
  expect(restored.result.current.checkNeedsRecovery).toBe(false)
})
