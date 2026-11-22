import { act, cleanup, render, renderHook, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
const { spellConfirm, spellRoll } = vi.hoisted(() => ({ spellConfirm: vi.fn(), spellRoll: vi.fn() }))
vi.mock('../../../api/client', () => ({ gameApi: { spellConfirm, spellRoll } }))
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'
import CombatLogEntry from '../CombatLogEntry'
import envelope from './fixtures/fireball-pure-ignition-radius-only-response.json'

afterEach(() => { cleanup(); sessionStorage.clear(); vi.clearAllMocks() })

it('renders the complete captured HTTP ignition envelope through actual spell completion without invented dice or targets', async () => {
  const original = JSON.stringify(envelope)
  const actorId = envelope.caster_state.entity_id
  const callbacks = Object.fromEntries(['setIsProcessing', 'setSpellModalOpen', 'setError', 'setTurnState',
    'setCombat', 'setPlayerSpellSlots', 'setClassResources', 'addLog', 'setSelectedTarget',
    'setCombatOver', 'showDice', 'loadCombatSnapshot'].map(key => [key, vi.fn()]))
  spellConfirm.mockResolvedValue(envelope)
  const hook = renderHook(() => useCombatSpellFlow({ sessionId: 'render-captured-result', playerId: actorId,
    isMultiplayer: true, isProcessing: false, processingRef: { current: false }, ...callbacks,
    combat: { combat_id: envelope.combat_id, turn_states: { [actorId]: {
      pending_spell: { pending_spell_id: 'render-only-saved-command' },
    } } },
  }))
  await act(() => hook.result.current.handleCastSpell())
  expect(spellRoll).not.toHaveBeenCalled()
  expect(callbacks.showDice).not.toHaveBeenCalled()
  expect(callbacks.setError).toHaveBeenCalledWith('')
  expect(callbacks.addLog).toHaveBeenCalledTimes(1)
  const log = callbacks.addLog.mock.calls[0][0]
  expect(log.dice_result).toEqual(envelope.dice_result)
  expect(log.id).toBe(envelope.log_id)
  expect(log.content).toBe(envelope.narration)
  render(<CombatLogEntry log={log} />)
  expect(screen.getByText('实际爆点：(8, 6)')).toBeVisible()
  expect(screen.getByText('物体 c149-magic-wood：已点燃；HP 30/30（未受物体伤害）')).toBeVisible()
  expect(screen.getByLabelText('战报效果')).not.toHaveTextContent(/伤害 0|豁免|8d6|总计/)
  expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  expect(screen.queryByText(/c149-hidden|c149-carried/)).not.toBeInTheDocument()
  expect(JSON.stringify(envelope)).toBe(original)
})
