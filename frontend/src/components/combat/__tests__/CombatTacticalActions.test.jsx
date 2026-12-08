import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { CombatParleyControls, CombatPropPanel, CombatTacticalShortcuts } from '../CombatTacticalActions'
import { useCombatTacticalActions } from '../../../hooks/useCombatTacticalActions'
import { gameApi } from '../../../api/client'

vi.mock('../../../api/client', () => ({ gameApi: { interactProp: vi.fn(), parley: vi.fn() } }))

beforeEach(() => {
  sessionStorage.clear()
  vi.clearAllMocks()
})

describe('combat tactical actions', () => {
  it('guards a non-lethal toggle in ranged mode and opens the prop picker', () => {
    const onToggleNonLethal = vi.fn(), onOpenProps = vi.fn()
    const props = { onToggleNonLethal, onOpenProps, nonLethal: false }
    const view = render(<CombatTacticalShortcuts {...props} isRanged />)
    expect(screen.getByRole('button', { name: '非致命' })).toBeDisabled()
    view.rerender(<CombatTacticalShortcuts {...props} isRanged={false} />)
    fireEvent.click(screen.getByRole('button', { name: '非致命' }))
    fireEvent.click(screen.getByRole('button', { name: '环境物件' }))
    expect(onToggleNonLethal).toHaveBeenCalledOnce()
    expect(onOpenProps).toHaveBeenCalledOnce()
  })

  it('submits only the prop intent and shows the parley die and DC breakdown', () => {
    const onSubmit = vi.fn()
    const prop = { id: 'brazier', kind: 'brazier', label: '火盆', state: 'intact', x: 2, y: 1, ac: 11,
      hp_current: 8, hp_max: 8, available_interactions: ['trigger', 'attack'] }
    const view = render(<CombatPropPanel prop={prop} props={[prop]} origin={{ x: 1, y: 1 }} canAct onSubmit={onSubmit} />)
    fireEvent.change(screen.getByRole('combobox', { name: '作用方向' }), { target: { value: 'e' } })
    fireEvent.click(screen.getByRole('button', { name: '踢翻火盆' }))
    expect(onSubmit).toHaveBeenCalledExactlyOnceWith({ prop_id: 'brazier', interaction: 'trigger', direction: 'e' })
    const entity = { id: 'goblin', is_enemy: true, hp_current: 4, hp_max: 10 }
    view.rerender(<CombatParleyControls entity={entity} canAct onSubmit={onSubmit} />)
    fireEvent.click(screen.getByText(/重伤易劝降/))
    fireEvent.click(screen.getByRole('button', { name: '说服停火' }))
    expect(onSubmit).toHaveBeenLastCalledWith({ approach: 'persuade', target_id: 'goblin' })
    view.rerender(<CombatParleyControls entity={{ ...entity, life_state: 'surrendered' }} canAct onSubmit={onSubmit}
      result={{ target_id: 'goblin', narration: '哥布林放下武器。', dice_result: {
        d20: 14, total: 17, dc: 11, dc_breakdown: { base: 12, injury: -3, wisdom: 2 },
      } }} />)
    expect(screen.getByRole('status')).toHaveTextContent('d20 14 · 合计 17 / DC 11')
    expect(screen.getByRole('status')).toHaveTextContent('伤势 -3')
  })

  it('replays a lost response with the original intent and applies the committed outcome', async () => {
    gameApi.parley.mockRejectedValueOnce(new Error('response lost')).mockResolvedValueOnce({
      narration: '哥布林放下武器。', combat_over: true, outcome: 'victory', encounter_result: { reason: 'parley' },
      dice_result: { d20: 18 }, target_id: 'goblin',
    })
    const setCombatOver = vi.fn(), showDice = vi.fn()
    const { result } = renderHook(() => useCombatTacticalActions({
      combat: { combat_id: 'battle', round_number: 2, current_turn_index: 0, turn_order: [{ character_id: 'hero' }] },
      sessionId: 'session', actorId: 'hero', processingRef: { current: false }, setIsProcessing: vi.fn(),
      setError: vi.fn(), showDice, addLog: vi.fn(), setCombatOver, setSession: vi.fn(),
    }))
    await act(() => result.current.submit('parley', { approach: 'intimidate', target_id: 'goblin' }))
    expect(result.current.pending).not.toBeNull()
    await act(() => result.current.recover())
    expect(gameApi.parley).toHaveBeenCalledTimes(2)
    expect(gameApi.parley.mock.calls[1]).toEqual(gameApi.parley.mock.calls[0])
    expect(result.current.pending).toBeNull()
    expect(setCombatOver).toHaveBeenCalledExactlyOnceWith('victory')
    expect(showDice).toHaveBeenCalledWith(expect.objectContaining({ result: 18 }))
  })
})
