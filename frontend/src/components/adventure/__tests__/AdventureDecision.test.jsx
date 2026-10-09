import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { useDialogueFlow } from '../../../hooks/useDialogueFlow'
import { getRestAvailability } from '../../../utils/restAvailability'
import { presentAdventureLog } from '../../../utils/adventureLogPresentation'
import AdventureProgress from '../AdventureProgress'
import AdventureRestResult from '../AdventureRestResult'
import RestModal from '../RestModal'

afterEach(() => vi.useRealTimers())

describe('adventure decisions and feedback', () => {
  it('retains one source of logs after playback, including the direct-read shortcut', () => {
    const addLog = vi.fn()
    const { result } = renderHook(() => useDialogueFlow({ addLog, recordSegments: false }))
    act(() => result.current.enterStage([{ role: 'dm', text: '门已经打开' }]))
    act(() => result.current.advance())
    act(() => result.current.advance())
    expect(result.current.dialogueMode).toBe('chat')
    act(() => result.current.enterStage([{ role: 'dm', text: '你看见台阶' }]))
    act(() => result.current.finishPresentation())
    expect(result.current.dialogueMode).toBe('chat')
    expect(addLog).not.toHaveBeenCalled()
  })

  it('does not advance the theatre when typing in a form or activating its own button', () => {
    const { result } = renderHook(() => useDialogueFlow({ addLog: vi.fn(), recordSegments: false }))
    render(<><input aria-label="draft" /><div role="button" tabIndex={0}>Continue</div></>)
    act(() => result.current.enterStage([{ role: 'dm', text: '尚未打完的文字' }]))
    fireEvent.keyDown(screen.getByLabelText('draft'), { code: 'Space', key: ' ' })
    fireEvent.keyDown(screen.getByRole('button'), { code: 'Enter', key: 'Enter' })
    expect(result.current.typingDone).toBe(false)
  })

  it('shows saved checks and truthful elapsed waiting time with recovery advice', () => {
    vi.useFakeTimers()
    render(<AdventureProgress resolved hasAction />)
    expect(screen.getByRole('status')).toHaveTextContent('检定已保存')
    expect(screen.getByText(/本次不会重新掷骰/)).toBeInTheDocument()
    act(() => vi.advanceTimersByTime(31000))
    expect(screen.getByText('已等待 31 秒')).toBeInTheDocument()
    expect(screen.getByText(/结果确认入口恢复原行动/)).toBeInTheDocument()
  })

  it('blocks long-rest benefits from a rest begun at minute zero, but permits eligible teammates', () => {
    const party = [{ id: 'a', name: 'Aria', hp_current: 3 }, { id: 'b', name: 'Borin', hp_current: 5 }]
    const world = { clock: { elapsed_minutes: 480, last_long_rest_started: { a: 0 } } }
    const partial = getRestAvailability(party, world, 'long')
    expect(partial.blockedReason).toBe('')
    expect(partial.members).toEqual([{ id: 'a', name: 'Aria', reason: expect.stringContaining('960 分钟') }])
    expect(getRestAvailability(party.slice(0, 1), world, 'long').blockedReason).toContain('没有角色')
    expect(getRestAvailability(party, { clock: { elapsed_minutes: 1440, last_long_rest_started: { a: 0 } } }, 'long').members).toEqual([])
    expect(getRestAvailability(party, world, 'short').blockedReason).toBe('')
  })

  it('blocks unsafe rest and sleep loss but treats food shortage as a specific warning', () => {
    expect(getRestAvailability([], { rest_conditions: { rest_allowed: false } }, 'short').blockedReason).toContain('安全地点')
    expect(getRestAvailability([], { rest_conditions: { can_sleep: false } }, 'long').blockedReason).toContain('睡眠')
    const scarce = getRestAvailability([], { rest_conditions: { food_available: false } }, 'long')
    expect(scarce.blockedReason).toBe('')
    expect(scarce.warning).toContain('无法降低力竭')
  })

  it('prevents repeated consent and still lets the player withdraw the proposal', () => {
    const onRest = vi.fn()
    render(<RestModal myUserId="me" party={[{ id: 'a', name: 'Aria', hp_current: 3, hp_max: 12, level: 2 }]}
      pendingRest={{ id: 'r1', rest_type: 'short', accepted_user_ids: ['me'], required_user_ids: ['me', 'friend'] }}
      onRest={onRest} onClose={vi.fn()} />)
    expect(screen.getByText('已同意，等待队友')).toBeDisabled()
    expect(screen.getByLabelText('Aria 消耗生命骰')).toBeDisabled()
    fireEvent.click(screen.getByText('取消队伍提议'))
    expect(onRest).toHaveBeenCalledWith('short', { proposal_id: 'r1', decision: 'cancel' })
  })

  it('shows the interrupted rest and its cost without claiming recovery', () => {
    const onClose = vi.fn()
    render(<AdventureRestResult result={{ interrupted: true, rest_type: 'short', elapsed_minutes: 27, interruption_reason: '雾潮抵达' }} onClose={onClose} />)
    expect(screen.getByRole('status')).toHaveTextContent('休息被打断')
    expect(screen.getByRole('status')).toHaveTextContent('27 分钟')
    expect(screen.getByRole('status')).toHaveTextContent('雾潮抵达 本次未获得恢复')
    fireEvent.click(screen.getByRole('button', { name: '收起休息结果' }))
    expect(onClose).toHaveBeenCalledOnce()
  })

  it('formats model continuation and audit records without changing ordinary player text', () => {
    expect(presentAdventureLog('[服务端已结算检定 abc-123：调查 成功，d20=17，总值 16 vs DC 15] 原行动：检查。请叙述该结果及后果，不得重新掷骰或改判。', 'player'))
      .toBe('检定已确认：调查 成功，d20=17，总值 16 vs DC 15。继续叙事。')
    expect(presentAdventureLog('我去港口\n\n【多人分队上下文】\n成员用户：abc', 'player')).toBe('我去港口')
    expect(presentAdventureLog('[Room Audit] host_transferred actor=abc target=def', 'system')).toBe('队伍记录：房主已转交')
    expect(presentAdventureLog('墙上刻着 abc-123，先调查它。', 'player')).toBe('墙上刻着 abc-123，先调查它。')
  })
})
