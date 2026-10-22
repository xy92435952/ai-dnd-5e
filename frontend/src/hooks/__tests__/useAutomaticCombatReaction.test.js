import { act, renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { useAutomaticCombatReaction } from '../useAutomaticCombatReaction'

const prompt = { trigger: 'melee_attack_missed', automatic_reaction: 'riposte',
  pending_reaction_id: 'event', reactor_character_id: 'ally', target_id: 'enemy', combat_id: 'battle' }
function props(extra = {}) {
  return { sessionId: 'session', combatId: 'battle', reactionPrompt: prompt, choice: null,
    isProcessing: false, processingRef: { current: false }, handleReaction: vi.fn(), ...extra }
}
afterEach(() => { vi.restoreAllMocks(); vi.useRealTimers() })

describe('server-owned automatic reaction', () => {
  it('dispatches once despite ordinary renders, then handles a new event', () => {
    const value = props()
    const hook = renderHook(p => useAutomaticCombatReaction(p), { initialProps: value })
    expect(value.handleReaction).toHaveBeenCalledWith('riposte', 'enemy', 'ally',
      { prompt, automatic_reaction: true })
    hook.rerender({ ...value, reactionPrompt: { ...prompt } })
    expect(value.handleReaction).toHaveBeenCalledTimes(1)
    hook.rerender({ ...value, reactionPrompt: { ...prompt, pending_reaction_id: 'next' } })
    expect(value.handleReaction).toHaveBeenCalledTimes(2)
  })
  it.each([null, { ...prompt, automatic_reaction: undefined }, { ...prompt, automatic_reaction: 'shield' },
    { ...prompt, trigger: 'incoming_attack' }])('does not invent a decision for %j', reactionPrompt => {
    const value = props({ reactionPrompt })
    renderHook(() => useAutomaticCombatReaction(value))
    expect(value.handleReaction).not.toHaveBeenCalled()
  })
  it('waits for the active command to settle', () => {
    const value = props({ isProcessing: true })
    const hook = renderHook(p => useAutomaticCombatReaction(p), { initialProps: value })
    expect(value.handleReaction).not.toHaveBeenCalled()
    hook.rerender({ ...value, isProcessing: false })
    expect(value.handleReaction).toHaveBeenCalledTimes(1)
  })
  it('retries once per online event and never polls a failed command', () => {
    const online = vi.spyOn(navigator, 'onLine', 'get').mockReturnValue(false)
    const value = props()
    const hook = renderHook(p => useAutomaticCombatReaction(p), { initialProps: value })
    expect(value.handleReaction).not.toHaveBeenCalled()
    online.mockReturnValue(true)
    act(() => window.dispatchEvent(new Event('online')))
    expect(value.handleReaction).toHaveBeenCalledTimes(1)
    hook.rerender({ ...value })
    expect(value.handleReaction).toHaveBeenCalledTimes(1)
    act(() => window.dispatchEvent(new Event('online')))
    expect(value.handleReaction).toHaveBeenCalledTimes(2)
  })
  it('recovers the stored automatic command after the prompt disappeared', () => {
    const choice = { type: 'riposte', prompt, options: { pendingReactionId: 'event', automaticReaction: true } }
    const value = props({ reactionPrompt: null, choice })
    renderHook(() => useAutomaticCombatReaction(value))
    expect(value.handleReaction).toHaveBeenCalledTimes(1)
  })
  it('does not override a manual retry or the new human owner prompt', () => {
    const choice = { type: 'decline', prompt, options: { pendingReactionId: 'event' } }
    const value = props({ choice })
    const hook = renderHook(p => useAutomaticCombatReaction(p), { initialProps: value })
    expect(value.handleReaction).not.toHaveBeenCalled()
    hook.rerender({ ...value, choice: { ...choice, options: { ...choice.options, automaticReaction: true } },
      reactionPrompt: { ...prompt, automatic_reaction: undefined } })
    expect(value.handleReaction).not.toHaveBeenCalled()
  })
  it('can decline an invalidated trigger after a rejected choice and fresh snapshot', () => {
    const value = props()
    const hook = renderHook(p => useAutomaticCombatReaction(p), { initialProps: value })
    hook.rerender({ ...value, reactionPrompt: { ...prompt, automatic_reaction: 'decline' } })
    expect(value.handleReaction).toHaveBeenLastCalledWith('decline', 'enemy', 'ally',
      { prompt: { ...prompt, automatic_reaction: 'decline' }, automatic_reaction: true })
  })
  it('retries an unconfirmed command twice with backoff, preserving its identity', () => {
    vi.useFakeTimers()
    const choice = { type: 'riposte', prompt, options: { pendingReactionId: 'event', automaticReaction: true } }
    const value = props({ choice })
    const hook = renderHook(p => useAutomaticCombatReaction(p), { initialProps: value })
    expect(value.handleReaction).toHaveBeenCalledTimes(1)
    hook.rerender({ ...value, choice: { ...choice } })
    act(() => vi.advanceTimersByTime(1000))
    expect(value.handleReaction).toHaveBeenCalledTimes(2)
    hook.rerender({ ...value, choice: { ...choice } })
    act(() => vi.advanceTimersByTime(3000))
    expect(value.handleReaction).toHaveBeenCalledTimes(3)
    hook.rerender({ ...value, choice: { ...choice } })
    act(() => vi.advanceTimersByTime(30000))
    expect(value.handleReaction).toHaveBeenCalledTimes(3)
    expect(value.handleReaction.mock.calls.every(call => JSON.stringify(call) === JSON.stringify(value.handleReaction.mock.calls[0]))).toBe(true)
  })
})
