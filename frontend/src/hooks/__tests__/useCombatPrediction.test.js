import { describe, expect, it, vi, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'

const { predictMock } = vi.hoisted(() => ({
  predictMock: vi.fn(),
}))

vi.mock('../../api/client', () => ({
  gameApi: {
    predict: predictMock,
  },
}))

import { useCombatPrediction } from '../useCombatPrediction'

describe('useCombatPrediction', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.clearAllMocks()
  })

  it('debounces weapon preview requests regardless of player class', async () => {
    vi.useFakeTimers()
    predictMock.mockResolvedValue({ hit_chance: 75 })

    const { result } = renderHook(() => useCombatPrediction({
      sessionId: 'sess-1',
      playerId: 'char-1',
      selectedTarget: 'enemy-1',
      playerClass: 'Wizard',
      isRanged: true,
    }))

    expect(result.current).toBe(null)
    expect(predictMock).not.toHaveBeenCalled()

    await act(async () => {
      await vi.advanceTimersByTimeAsync(150)
    })

    expect(predictMock).toHaveBeenCalledWith('sess-1', 'char-1', 'enemy-1', 'atk', true, null)
    expect(result.current).toEqual({ hit_chance: 75 })
  })

  it('clears an old preview immediately and ignores late replies after changing weapon or revision', async () => {
    vi.useFakeTimers()
    const replies = []
    predictMock.mockImplementation(() => new Promise(resolve => replies.push(resolve)))
    const { result, rerender } = renderHook(props => useCombatPrediction({
      sessionId: 's1', playerId: 'hero', selectedTarget: 'goblin', isRanged: true, ...props,
    }), { initialProps: { selectedWeaponName: 'Shortbow', revision: 1 } })
    await act(async () => vi.advanceTimersByTimeAsync(150))
    rerender({ selectedWeaponName: 'Light Crossbow', revision: 1 })
    expect(result.current).toBeNull()
    await act(async () => vi.advanceTimersByTimeAsync(150))
    await act(async () => replies[1]({ damage_dice: '1d8+2' }))
    await act(async () => replies[0]({ damage_dice: '1d6+2' }))
    expect(result.current).toEqual({ damage_dice: '1d8+2' })
    expect(predictMock).toHaveBeenLastCalledWith('s1', 'hero', 'goblin', 'atk', true, 'Light Crossbow')
    rerender({ selectedWeaponName: 'Light Crossbow', revision: 2 })
    expect(result.current).toBeNull()
    await act(async () => vi.advanceTimersByTimeAsync(150))
    expect(predictMock).toHaveBeenCalledTimes(3)
  })

  it('returns null and skips the request until target/session/player are ready', () => {
    const { result } = renderHook(() => useCombatPrediction({
      sessionId: 'sess-1',
      playerId: 'char-1',
      selectedTarget: null,
      playerClass: 'Fighter',
      isRanged: false,
    }))

    expect(result.current).toBe(null)
    expect(predictMock).not.toHaveBeenCalled()
  })
})
