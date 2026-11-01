import { describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useCombatLog } from '../useCombatLog'
import { mergeCombatSessionLogs } from '../../utils/combatSession'

describe('useCombatLog', () => {
  it('keeps one identified result across WS, command retry and a delayed snapshot', () => {
    const entry = { id: 'save-log', role: 'system', content: '豁免成功，另一来源仍存在。', log_type: 'combat' }
    const { result } = renderHook(() => useCombatLog())
    act(() => {
      result.current.addLog(entry)
      result.current.addLog(entry)
    })
    expect(result.current.logs).toHaveLength(1)
    act(() => result.current.setLogs(logs => mergeCombatSessionLogs([], logs)))
    expect(result.current.logs).toHaveLength(1)
    act(() => result.current.setLogs(logs => mergeCombatSessionLogs([entry], logs)))
    act(() => result.current.addLog(entry))
    expect(result.current.logs).toEqual([entry])
  })

  it('keeps separate equal-text actions when their saved log IDs differ', () => {
    const older = { id: 'old-save', role: 'system', content: '豁免成功。', log_type: 'combat' }
    const newer = { ...older, id: 'new-save' }
    const { result } = renderHook(() => useCombatLog([older]))
    act(() => result.current.addLog(newer))
    act(() => result.current.setLogs(logs => mergeCombatSessionLogs([older], logs)))
    expect(result.current.logs.map(log => log.id)).toEqual(['old-save','new-save'])
    act(() => result.current.setLogs(logs => mergeCombatSessionLogs([older,newer], logs)))
    expect(result.current.logs).toEqual([older,newer])
  })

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
