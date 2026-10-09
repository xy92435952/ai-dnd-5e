import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useCombatLog } from '../useCombatLog'

describe('useCombatLog', () => {
  it('scrolls only its log container when a snapshot refreshes', () => {
    const { result } = renderHook(() => useCombatLog())
    const container = { scrollTop: 0, scrollHeight: 640 }
    const scrollIntoView = vi.fn()
    result.current.logsEndRef.current = { parentElement: container, scrollIntoView }

    act(() => result.current.setLogs([{ id: 'saved-log', content: '新的战斗记录' }]))

    expect(container.scrollTop).toBe(640)
    expect(scrollIntoView).not.toHaveBeenCalled()
  })

  it('appends timestamped combat log entries without mutating existing logs', () => {
    vi.spyOn(Date, 'now').mockReturnValue(12345)
    vi.spyOn(Math, 'random').mockReturnValue(0.6789)

    const { result } = renderHook(() => useCombatLog())

    const before = result.current.logs
    act(() => {
      result.current.addLog({
        role: 'player',
        content: '命中目标',
        log_type: 'combat',
      })
    })

    expect(before).toEqual([])
    expect(result.current.logs).toEqual([{
      id: 'log-12345-0.6789',
      role: 'player',
      content: '命中目标',
      log_type: 'combat',
    }])

    Date.now.mockRestore()
    Math.random.mockRestore()
  })
})
