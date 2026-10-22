import { act, renderHook } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import { useCombatBossFlow } from '../useCombatBossFlow'

const api = vi.hoisted(() => ({ useLegendaryAction: vi.fn(), skipLegendaryAction: vi.fn(),
  useLairAction: vi.fn(), skipLairAction: vi.fn() }))
vi.mock('../../api/client', () => ({ gameApi: api }))

beforeEach(() => { vi.resetAllMocks(); sessionStorage.clear() })

it('restores pre-roll Protection after a legendary command without continuing the turn', async () => {
  const prompt = { trigger: 'ally_attack_declared', resolution_stage: 'before_attack',
    pending_reaction_id: 'guard-choice', reactor_character_id: 'guard', parent_kind: 'legendary' }
  const fresh = { combat_id: 'battle', reaction_pending: true,
    turn_states: { guard: { pending_protection: prompt } } }
  api.useLegendaryAction.mockResolvedValue({ narration: '等待护卫，尚未掷骰',
    pending_save: true, reaction_prompt: prompt, dice_result: { resolution: 'before_attack' } })
  const { result, props } = setup({ loadCombat: vi.fn().mockResolvedValue({ combat: fresh }),
    restoreReactionPromptFromSnapshot: vi.fn().mockReturnValue(true) })
  await act(async () => result.current.handleLegendaryAction('boss', 'tail', 'hero'))
  expect(props.restoreReactionPromptFromSnapshot).toHaveBeenCalledWith(fresh)
  expect(props.continueAfterLegendaryWindow).not.toHaveBeenCalled()
  expect(props.setLegendaryActionPrompt).toHaveBeenCalledWith(null)
  expect(result.current.bossNeedsRecovery).toBe(false)
})
const context = { combat_id: 'battle', window_id: 'window' }
function setup(overrides = {}) {
  const props = { sessionId: 'session', combat: { combat_id: 'battle' },
    legendaryActionPrompt: { window_id: 'window', actor_id: 'boss', actions: [{ id: 'tail' }] },
    lairActionPrompt: null, isProcessing: false, processingRef: { current: false },
    setIsProcessing: vi.fn(), setError: vi.fn(), setLegendaryActionPrompt: vi.fn(),
    setLairActionPrompt: vi.fn(), setCombatOver: vi.fn(),
    loadCombat: vi.fn().mockResolvedValue({ combat: { current_turn_index: 0 } }),
    restoreReactionPromptFromSnapshot: vi.fn().mockReturnValue(false),
    continueAfterLegendaryWindow: vi.fn(), canDriveAiTurnsNow: vi.fn().mockReturnValue(true),
    addLog: vi.fn(), ...overrides }
  const hook = renderHook(p => useCombatBossFlow(p), { initialProps: props })
  return { ...hook, props }
}

it('retries the original choice after a lost response and never changes its target', async () => {
  api.useLegendaryAction.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ narration: 'Hit' })
  const { result, props } = setup()
  await act(async () => { await result.current.handleLegendaryAction('boss', 'tail', 'hero') })
  expect(result.current.bossNeedsRecovery).toBe(true)
  expect(props.continueAfterLegendaryWindow).not.toHaveBeenCalled()
  await act(async () => { await result.current.handleLegendaryAction('different', 'other', 'someone') })
  expect(api.useLegendaryAction.mock.calls).toEqual([
    ['session', 'boss', 'tail', 'hero', context], ['session', 'boss', 'tail', 'hero', context],
  ])
  expect(result.current.bossNeedsRecovery).toBe(false)
  expect(props.addLog).toHaveBeenCalledTimes(1)
})

it('recovers an uncertain skip after remount and allows only that same operation', async () => {
  api.skipLegendaryAction.mockRejectedValueOnce(new Error('lost')).mockResolvedValue({ action: 'legendary_action_skip' })
  const first = setup()
  await act(async () => { await first.result.current.handleSkipLegendaryAction() })
  first.unmount()
  const next = setup({ legendaryActionPrompt: null })
  expect(next.result.current.bossRecoveryPrompt.retry_pending).toBe(true)
  expect(next.result.current.bossRecoveryPrompt.retry_label).toBe('重试确认跳过')
  await act(async () => { await next.result.current.handleLegendaryAction() })
  expect(api.skipLegendaryAction).toHaveBeenCalledTimes(2)
  expect(api.skipLegendaryAction).toHaveBeenLastCalledWith('session', context)
  expect(api.useLegendaryAction).not.toHaveBeenCalled()
})

it('keeps recovery until refresh succeeds without duplicating the action log', async () => {
  api.useLegendaryAction.mockResolvedValue({ narration: 'Hit' })
  const { result, props } = setup()
  props.loadCombat.mockRejectedValueOnce(new Error('refresh lost')).mockResolvedValue({
    combat: { legendary_action_prompt: { window_id: 'new-window' } },
  })
  await act(async () => { await result.current.handleLegendaryAction('boss', 'tail', 'hero') })
  expect(result.current.bossNeedsRecovery).toBe(true)
  expect(props.continueAfterLegendaryWindow).not.toHaveBeenCalled()
  await act(async () => { await result.current.handleLegendaryAction() })
  expect(props.setLegendaryActionPrompt).toHaveBeenLastCalledWith({ window_id: 'new-window' })
  expect(props.addLog).toHaveBeenCalledTimes(1)
  expect(result.current.bossNeedsRecovery).toBe(false)
})

it('clears a definitely rejected choice and refreshes without advancing', async () => {
  api.useLegendaryAction.mockRejectedValue({ response: { status: 409, data: { detail: 'stale' } } })
  const { result, props } = setup()
  await act(async () => { await result.current.handleLegendaryAction('boss', 'tail', 'hero') })
  expect(result.current.bossNeedsRecovery).toBe(false)
  expect(props.loadCombat).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  expect(props.continueAfterLegendaryWindow).not.toHaveBeenCalled()
})

it('does not apply a late result after switching battles', async () => {
  let finish
  api.useLegendaryAction.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  const { result, props, rerender } = setup()
  let operation
  await act(async () => { operation = result.current.handleLegendaryAction('boss', 'tail', 'hero') })
  rerender({ ...props, combat: { combat_id: 'another-battle' } })
  await act(async () => { finish({ combat_over: true, outcome: 'victory' }); await operation })
  expect(props.setCombatOver).not.toHaveBeenCalled()
  expect(props.addLog).not.toHaveBeenCalled()
  expect(result.current.bossNeedsRecovery).toBe(false)
})

it('requires the current driver and an identified window before submitting', async () => {
  const denied = setup({ canDriveAiTurnsNow: () => false })
  await act(async () => { await denied.result.current.handleLegendaryAction('boss', 'tail', 'hero') })
  const missing = setup({ legendaryActionPrompt: {} })
  await act(async () => { await missing.result.current.handleLegendaryAction('boss', 'tail', 'hero') })
  expect(api.useLegendaryAction).not.toHaveBeenCalled()
  expect(missing.props.setError).toHaveBeenCalledWith(expect.stringContaining('窗口尚未同步'))
})

it('uses the same contract for lair actions and stops at a retaliation victory', async () => {
  api.useLairAction.mockResolvedValue({ narration: 'Retaliation', combat_over: true, outcome: 'victory' })
  const { result, props } = setup({ lairActionPrompt: { window_id: 'lair-window', source_id: 'lair' } })
  await act(async () => { await result.current.handleLairAction('lair', 'pulse', ['hero', 'ally']) })
  expect(api.useLairAction).toHaveBeenCalledWith('session', 'lair', 'pulse', ['hero', 'ally'],
    { combat_id: 'battle', window_id: 'lair-window' })
  expect(props.setCombatOver).toHaveBeenCalledWith('victory')
  expect(props.loadCombat).not.toHaveBeenCalled()
  expect(result.current.bossNeedsRecovery).toBe(false)
})
