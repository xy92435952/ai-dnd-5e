import { act, renderHook } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { useDialogueFlow } from '../useDialogueFlow'

const queue = text => text.trim() ? [{ role: 'dm', speaker: 'DM', text: text.trim() }] : []

afterEach(() => vi.useRealTimers())

it('preserves the current text and position between beats and waits for the committed result', () => {
  vi.useFakeTimers()
  const addLog = vi.fn()
  const { result } = renderHook(() => useDialogueFlow({ addLog }))
  act(() => result.current.beginStreamCue({ cue_text: '镜头转向门口' }))
  expect(result.current.stageCue.cue_text).toBe('镜头转向门口')
  act(() => result.current.pushStreamNarrative('第一句。', queue))
  act(() => vi.advanceTimersByTime(60))
  expect(result.current.typingText).toBe('第')
  act(() => result.current.pushStreamNarrative('第一句。第二句。', queue))
  expect(result.current.typingText).toBe('第')
  expect(result.current.dialogueIdx).toBe(0)
  expect(result.current.stageCue).toBeNull()
  act(() => result.current.advance())
  act(() => result.current.advance())
  expect(result.current.dialogueIdx).toBe(1)
  act(() => result.current.advance())
  act(() => result.current.advance())
  expect(result.current.dialogueMode).toBe('stage')
  expect(result.current.waitingForStream).toBe(true)
  expect(addLog).not.toHaveBeenCalled()
  const final = [{ role: 'dm', text: '第一句。第二句。', visibility: { scope: 'private' },
    table_reason: 'reason', companionReactions: [{ speaker: '伙伴', text: '我听见了。' }] }]
  act(() => result.current.finalizeStream(final, '第一句。第二句。'))
  expect(result.current.isStreaming).toBe(false)
  expect(result.current.dialogueIdx).toBe(1)
  expect(result.current.typingText).toBe('第二句。')
  expect(result.current.dialogueQueue[1]).toMatchObject({ visibility: { scope: 'private' }, table_reason: 'reason' })
  expect(result.current.dialogueQueue[1].companionReactions[0].text).toBe('我听见了。')
  act(() => result.current.advance())
  expect(result.current.dialogueMode).toBe('chat')
  expect(addLog.mock.calls.some(call => call[1] === '第一句。')).toBe(false)
})

it('drops aborted previews without writing any draft segments', () => {
  const addLog = vi.fn()
  const { result } = renderHook(() => useDialogueFlow({ addLog }))
  act(() => result.current.pushStreamNarrative('草稿。', queue))
  act(() => result.current.advance())
  act(() => result.current.advance())
  act(() => result.current.abortStream())
  expect(result.current).toMatchObject({ dialogueMode: 'chat', dialogueQueue: [], isStreaming: false, typingText: '' })
  expect(addLog).not.toHaveBeenCalled()
})

it('replaces the unverified text when adjudication changes the final narrative', () => {
  const { result } = renderHook(() => useDialogueFlow({ addLog: vi.fn(), recordSegments: false }))
  act(() => result.current.pushStreamNarrative('门前。', queue))
  act(() => result.current.pushStreamNarrative('门前。门被打开。', queue))
  act(() => result.current.finalizeStream(queue('门前。门仍然锁着。'), '门前。门仍然锁着。'))
  expect(result.current.dialogueQueue.map(line => line.text)).toEqual(['门前。', '门仍然锁着。'])
})
