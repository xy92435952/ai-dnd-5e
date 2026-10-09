import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook, act } from '@testing-library/react'
vi.mock('../../api/client', () => ({ gameApi: { skillCheck: vi.fn() } }))
vi.mock('../../juice', () => ({ JuiceAudio: { crit: vi.fn(), miss: vi.fn(), unlock: vi.fn() } }))
import { gameApi } from '../../api/client'
import { JuiceAudio } from '../../juice'
import { useGameStore } from '../../store/gameStore'
import { useSkillCheck } from '../useSkillCheck'

const check = { check_id: 'check-1', check_type: '运动', dc: 15, character_id: 'char-1', context: '推开门' }
const outcome = { check_id: 'check-1', d20: 17, modifier: 4, total: 21, dc: 15, success: true, proficient: true, context: '推开门' }
function mount(extra = {}) {
  const addLog = vi.fn()
  const view = renderHook(() => useSkillCheck({ sessionId: 'sess-1', playerId: 'char-1', addLog, ...extra }))
  return { ...view, addLog }
}
beforeEach(() => { vi.clearAllMocks(); gameApi.skillCheck.mockResolvedValue(outcome) })

describe('authoritative skill checks', () => {
  it('does nothing without a pending check', async () => {
    const { result } = mount()
    let next
    await act(async () => { next = await result.current.rollPending() })
    expect(next).toBeNull()
    expect(gameApi.skillCheck).not.toHaveBeenCalled()
  })
  it('sends only the check identity and displays the returned dice', async () => {
    const { result, addLog } = mount()
    act(() => result.current.setPendingCheck(check))
    let next
    await act(async () => { next = await result.current.rollPending() })
    expect(gameApi.skillCheck).toHaveBeenCalledWith({ session_id: 'sess-1', character_id: 'char-1', check_id: 'check-1' })
    expect(next).toEqual({ resolutionId: 'check-1', actionText: expect.stringContaining('运动检定 成功') })
    expect(useGameStore.getState().diceRoll).toMatchObject({ result: 17, source: 'server', checkType: 'ability' })
    expect(addLog).toHaveBeenCalledWith('dice', expect.stringContaining('成功'), 'dice', { dice_result: outcome })
    expect(result.current.pendingCheck).toMatchObject({ phase: 'resolved', result: outcome })
    expect(result.current.checkRolling).toBe(false)
  })
  it('resumes a committed check without rerolling after a failed narration', async () => {
    const { result } = mount()
    act(() => result.current.setPendingCheck({ ...check, phase: 'resolved', result: outcome }))
    let next
    await act(async () => { next = await result.current.rollPending() })
    expect(next.resolutionId).toBe('check-1')
    expect(gameApi.skillCheck).not.toHaveBeenCalled()
  })
  it('keeps the original check on network failure so retry uses the same ID', async () => {
    gameApi.skillCheck.mockRejectedValue(new Error('offline'))
    const { result, addLog } = mount()
    act(() => result.current.setPendingCheck(check))
    await act(async () => { await result.current.rollPending() })
    expect(result.current.pendingCheck).toEqual(check)
    expect(result.current.checkRolling).toBe(false)
    expect(addLog).toHaveBeenCalledWith('system', expect.stringContaining('offline'), 'system')
  })
  it('can adopt a stored legacy check while never submitting a dice value', async () => {
    const { result } = mount()
    act(() => result.current.setPendingCheck({ check_type: '运动', dc: 15, context: '推开门' }))
    await act(async () => { await result.current.rollPending() })
    expect(gameApi.skillCheck).toHaveBeenCalledWith({ session_id: 'sess-1', character_id: 'char-1', skill: '运动', dc: 15 })
  })
  it('submits resource choices and adopts server resource counts', async () => {
    const onLuckySpent = vi.fn(), onBardicInspirationSpent = vi.fn()
    gameApi.skillCheck.mockResolvedValue({ ...outcome, lucky: { spent: true, d20_before: 2, d20_after: 17, lucky_points_remaining: 1 }, bardic_inspiration: { spent: true, die: 'd6', roll: 3, uses_remaining: 0 } })
    const { result } = mount({ player: { feats: [{ name: 'Lucky' }], class_resources: { lucky_points_remaining: 2, bardic_inspiration: { die: 'd6', uses_remaining: 1 } } }, onLuckySpent, onBardicInspirationSpent })
    act(() => result.current.setPendingCheck({ ...check, use_lucky: true, use_bardic_inspiration: true }))
    await act(async () => { await result.current.rollPending() })
    expect(gameApi.skillCheck).toHaveBeenCalledWith({ session_id: 'sess-1', character_id: 'char-1', check_id: 'check-1', use_lucky: true, use_bardic_inspiration: true })
    expect(onLuckySpent).toHaveBeenCalledWith(1)
    expect(onBardicInspirationSpent).toHaveBeenCalledWith(0)
  })
  it('does not turn a natural twenty failure into a critical success', async () => {
    gameApi.skillCheck.mockResolvedValue({ ...outcome, d20: 20, total: 24, dc: 25, success: false })
    const { result } = mount()
    act(() => result.current.setPendingCheck({ ...check, dc: 25 }))
    let next
    await act(async () => { next = await result.current.rollPending() })
    expect(next.actionText).toContain('失败')
    expect(JuiceAudio.crit).not.toHaveBeenCalled()
    expect(JuiceAudio.miss).toHaveBeenCalled()
    expect(useGameStore.getState().diceRoll.criticalOutcomes).toBe(false)
  })
  it('displays both server rolls for advantage', async () => {
    gameApi.skillCheck.mockResolvedValue({ ...outcome, advantage: true, other_roll: 3 })
    const { result, addLog } = mount()
    act(() => result.current.setPendingCheck({ ...check, advantage: true }))
    await act(async () => { await result.current.rollPending() })
    expect(useGameStore.getState().diceRoll).toMatchObject({ result: 17, otherRoll: 3, count: 2 })
    expect(addLog.mock.calls[0][1]).toContain('d20=17/3')
  })
})
