import { act, renderHook } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../../api/client', () => ({
  gameApi: {
    skillCheck: vi.fn(),
  },
}))

vi.mock('../../utils/diceRoller', () => ({
  rollDice3D: vi.fn(),
}))

vi.mock('../../juice', () => ({
  JuiceAudio: { crit: vi.fn(), miss: vi.fn(), unlock: vi.fn() },
  shake: vi.fn(),
}))

import { gameApi } from '../../api/client'
import { rollDice3D } from '../../utils/diceRoller'
import { useSkillCheck } from '../useSkillCheck'

describe('useSkillCheck Bardic Inspiration', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('submits Bardic intent and consumes the server result only once', async () => {
    const addLog = vi.fn()
    const onBardicInspirationSpent = vi.fn()
    gameApi.skillCheck.mockResolvedValue({
      check_id: 'check-1',
      d20: 10,
      modifier: 5,
      total: 20,
      success: true,
      proficient: true,
      bardic_inspiration: {
        spent: true,
        die: 'd8',
        roll: 5,
        uses_remaining: 0,
      },
    })

    const { result } = renderHook(() => useSkillCheck({
      sessionId: 'sess-1',
      playerId: 'char-1',
      player: { class_resources: { bardic_inspiration: { die: 'd8', uses_remaining: 1 } } },
      addLog,
      onBardicInspirationSpent,
    }))

    act(() => {
      result.current.setPendingCheck({
        check_id: 'check-1',
        check_type: 'Athletics',
        dc: 20,
        use_bardic_inspiration: true,
      })
    })

    await act(async () => {
      await result.current.rollPending()
    })

    expect(rollDice3D).not.toHaveBeenCalled()
    expect(gameApi.skillCheck).toHaveBeenCalledWith({
      session_id: 'sess-1',
      character_id: 'char-1',
      check_id: 'check-1',
      use_bardic_inspiration: true,
    })
    expect(onBardicInspirationSpent).toHaveBeenCalledWith(0)
    await act(async () => { await result.current.rollPending() })
    expect(gameApi.skillCheck).toHaveBeenCalledTimes(1)
    expect(onBardicInspirationSpent).toHaveBeenCalledTimes(1)
    expect(addLog).toHaveBeenCalledWith(
      'dice',
      expect.stringContaining('Bardic d8+5'),
      'dice',
      expect.objectContaining({ dice_result: expect.any(Object) }),
    )
  })
})
