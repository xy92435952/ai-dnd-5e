import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
const { maneuver } = vi.hoisted(() => ({ maneuver: vi.fn() }))
vi.mock('../../api/client', () => ({ gameApi: { maneuver } }))
import { useCombatManeuverFlow } from '../useCombatManeuverFlow'

function setup(overrides = {}) {
  const deps = { sessionId: 'session', playerId: 'fighter', selectedTarget: 'enemy',
    combat: { combat_id: 'battle', round_number: 1, current_turn_index: 0, turn_order: [{ character_id: 'fighter' }] },
    processingRef: { current: false }, setIsProcessing: vi.fn(), setError: vi.fn(),
    setTurnState: vi.fn(), setClassResources: vi.fn(), setCombat: vi.fn(), showDice: vi.fn(), addLog: vi.fn(),
    loadCombatSnapshot: vi.fn().mockResolvedValue({}), ...overrides }
  return { deps, ...renderHook(props => useCombatManeuverFlow(props), { initialProps: deps }) }
}
const resolved = { superiority_die: 'd8', superiority_die_roll: 6, narration: '振奋完成',
  turn_state: { bonus_action_used: true }, class_resources: { superiority_dice_remaining: 3 } }

describe('turn-bound maneuvers', () => {
  beforeEach(() => { vi.resetAllMocks(); sessionStorage.clear(); maneuver.mockResolvedValue(resolved) })
  it('recovers the same feint after remount without rolling superiority dice early', async () => {
    maneuver.mockRejectedValueOnce(new Error('network lost')).mockResolvedValueOnce({
      maneuver: 'feinting', superiority_die: '1d10', narration: '佯攻准备完成',
      turn_state: { bonus_action_used: true }, class_resources: { superiority_dice_remaining: 2 },
    })
    const first = setup()
    await act(async () => first.result.current.handleManeuver('feinting', 'enemy'))
    const intent = maneuver.mock.calls[0]
    expect(first.result.current.maneuverNeedsRecovery).toBe(true)
    first.unmount()
    const restored = setup()
    await act(async () => restored.result.current.handleManeuver('rally', 'someone-else'))
    expect(maneuver.mock.calls[1]).toEqual(intent)
    expect(intent[3]).toMatchObject({ maneuver_name: 'feinting', target_id: 'enemy', expected_turn_token: '1:0:fighter' })
    expect(restored.deps.showDice).not.toHaveBeenCalled()
    expect(restored.deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(restored.result.current.maneuverNeedsRecovery).toBe(false)
  })
  it('binds Rally to its explicit ally and displays only the server die', async () => {
    const { result, deps } = setup()
    await act(async () => result.current.handleManeuver('rally', 'ally'))
    expect(maneuver).toHaveBeenCalledWith('session', 'rally', 'ally', {
      maneuver_name: 'rally', target_id: 'ally', request_id: expect.any(String),
      character_id: 'fighter', combat_id: 'battle', expected_turn_token: '1:0:fighter' })
    expect(deps.showDice).toHaveBeenCalledWith(expect.objectContaining({ source: 'server', faces: 8, result: 6 }))
    expect(deps.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
    expect(result.current.maneuverNeedsRecovery).toBe(false)
  })
  it('retries the same actor, ally and request after a lost response, remount and combat cleanup', async () => {
    maneuver.mockRejectedValueOnce(new Error('network lost'))
    const first = setup()
    await act(async () => first.result.current.handleManeuver('rally', 'ally'))
    const original = maneuver.mock.calls[0]
    expect(first.result.current.maneuverNeedsRecovery).toBe(true)
    first.unmount()
    const restored = setup({ playerId: 'other', combat: null, canActThisTurn: false })
    await act(async () => restored.result.current.handleManeuver('trip', 'enemy'))
    expect(maneuver.mock.calls[1]).toEqual(original)
    expect(restored.deps.setTurnState).not.toHaveBeenCalled()
    expect(restored.deps.setClassResources).not.toHaveBeenCalled()
    expect(restored.result.current.maneuverNeedsRecovery).toBe(false)
  })
  it('does not duplicate rapid clicks or apply a late response to another actor', async () => {
    let finish
    maneuver.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const hook = setup()
    let flight
    act(() => { flight = hook.result.current.handleManeuver('rally', 'ally') })
    await act(async () => hook.result.current.handleManeuver('rally', 'another'))
    expect(maneuver).toHaveBeenCalledTimes(1)
    hook.rerender({ ...hook.deps, playerId: 'other' })
    await act(async () => { finish(resolved); await flight })
    expect(hook.deps.setTurnState).not.toHaveBeenCalled()
    expect(hook.deps.showDice).not.toHaveBeenCalled()
  })
  it('clears a definitively rejected attempt and permits a corrected target', async () => {
    maneuver.mockRejectedValueOnce(Object.assign(new Error('invalid target'), { status: 400 }))
    const hook = setup()
    await act(async () => hook.result.current.handleManeuver('rally', 'enemy'))
    expect(hook.result.current.maneuverNeedsRecovery).toBe(false)
    await act(async () => hook.result.current.handleManeuver('rally', 'ally'))
    expect(maneuver.mock.calls[1][3].request_id).not.toBe(maneuver.mock.calls[0][3].request_id)
  })
})
