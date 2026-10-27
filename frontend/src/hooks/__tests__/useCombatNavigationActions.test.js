import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'

vi.mock('../../api/client', () => ({
  gameApi: {
    endCombat: vi.fn(),
  },
}))

import { gameApi } from '../../api/client'
import { useCombatNavigationActions } from '../useCombatNavigationActions'

beforeEach(() => {
  vi.clearAllMocks()
  sessionStorage.clear()
  globalThis.confirm = vi.fn()
})

describe('useCombatNavigationActions', () => {
  it.each([
    [{ combat_over: false, reaction_prompt: { id: 'reaction' } }, { combat: { combat_id: 'c1' } }],
    [{ combat_over: true }, { combat: { combat_id: 'new-battle' } }],
  ])('keeps the board for pending returns or a new battle after an old receipt', async (response, fresh) => {
    const navigate = vi.fn()
    const loadCombat = vi.fn().mockResolvedValue(fresh)
    gameApi.endCombat.mockResolvedValue(response)
    const { result } = renderHook(() => useCombatNavigationActions({
      sessionId: 's1', combatId: 'c1', navigate, loadCombat,
    }))
    await act(async () => result.current.endCombatAndReturn())
    expect(navigate).not.toHaveBeenCalled()
    expect(loadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  })

  it('retains an unknown end result until a same-id retry and fresh snapshot both succeed', async () => {
    const navigate = vi.fn()
    const loadCombat = vi.fn().mockResolvedValue({ combat: null, combatEnded: true })
    gameApi.endCombat.mockRejectedValueOnce(new Error('network lost')).mockResolvedValue({ combat_over: true })
    const { result } = renderHook(() => useCombatNavigationActions({
      sessionId: 's1', combatId: 'c1', navigate, loadCombat,
    }))
    await act(async () => result.current.endCombatAndReturn())
    expect(result.current.endNeedsRecovery).toBe(true)
    expect(navigate).not.toHaveBeenCalled()
    await act(async () => result.current.endCombatAndReturn())
    expect(gameApi.endCombat.mock.calls[0][1]).toEqual(gameApi.endCombat.mock.calls[1][1])
    expect(result.current.endNeedsRecovery).toBe(false)
    expect(navigate).toHaveBeenCalledWith('/adventure/s1')
  })

  it('blocks direct and confirmed combat termination while realtime synchronization is unavailable', async () => {
    const navigate = vi.fn()
    const onBlocked = vi.fn()
    const isSyncBlocked = vi.fn(() => true)
    const { result } = renderHook(() => useCombatNavigationActions({
      sessionId: 's1', combatId: 'c1',
      navigate,
      isSyncBlocked,
      onBlocked,
    }))

    await act(async () => result.current.endCombatAndReturn())
    act(() => result.current.forceEndCombat())
    await act(async () => result.current.confirmForceEndCombat())

    expect(result.current.forceEndConfirmOpen).toBe(false)
    expect(onBlocked).toHaveBeenCalledTimes(3)
    expect(gameApi.endCombat).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })

  it('returns to the adventure route without ending combat', () => {
    const navigate = vi.fn()
    const { result } = renderHook(() => useCombatNavigationActions({ sessionId: 's1', combatId: 'c1', navigate }))

    act(() => result.current.returnToAdventure())

    expect(navigate).toHaveBeenCalledWith('/adventure/s1')
    expect(gameApi.endCombat).not.toHaveBeenCalled()
  })

  it('ends combat before returning from the stage', async () => {
    const navigate = vi.fn()
    gameApi.endCombat.mockResolvedValue({ combat_over: true })
    const { result } = renderHook(() => useCombatNavigationActions({ sessionId: 's1', combatId: 'c1', navigate }))

    await act(async () => result.current.endCombatAndReturn())

    expect(gameApi.endCombat).toHaveBeenCalledWith('s1', expect.objectContaining({ combat_id: 'c1', request_id: expect.any(String) }))
    expect(navigate).toHaveBeenCalledWith('/adventure/s1')
  })

  it('opens an in-app confirmation before force ending combat', () => {
    const navigate = vi.fn()
    const { result } = renderHook(() => useCombatNavigationActions({ sessionId: 's1', combatId: 'c1', navigate }))

    act(() => result.current.forceEndCombat())

    expect(result.current.forceEndConfirmOpen).toBe(true)
    expect(globalThis.confirm).not.toHaveBeenCalled()
    expect(gameApi.endCombat).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })

  it('confirms force ending combat from the in-app confirmation', async () => {
    const navigate = vi.fn()
    gameApi.endCombat.mockResolvedValue({ combat_over: true })
    const { result } = renderHook(() => useCombatNavigationActions({ sessionId: 's1', combatId: 'c1', navigate }))

    act(() => result.current.forceEndCombat())
    await act(async () => result.current.confirmForceEndCombat())

    expect(result.current.forceEndConfirmOpen).toBe(false)
    expect(globalThis.confirm).not.toHaveBeenCalled()
    expect(gameApi.endCombat).toHaveBeenCalledWith('s1', expect.objectContaining({ combat_id: 'c1', request_id: expect.any(String) }))
    expect(navigate).toHaveBeenCalledWith('/adventure/s1')
  })

  it('does not end combat when the in-app force confirmation is canceled', () => {
    const navigate = vi.fn()
    const { result } = renderHook(() => useCombatNavigationActions({ sessionId: 's1', combatId: 'c1', navigate }))

    act(() => result.current.forceEndCombat())
    act(() => result.current.cancelForceEndCombat())

    expect(result.current.forceEndConfirmOpen).toBe(false)
    expect(globalThis.confirm).not.toHaveBeenCalled()
    expect(gameApi.endCombat).not.toHaveBeenCalled()
    expect(navigate).not.toHaveBeenCalled()
  })
})
