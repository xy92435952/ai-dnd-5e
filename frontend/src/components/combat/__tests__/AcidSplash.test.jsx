import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
const { spellRoll, spellConfirm } = vi.hoisted(() => ({ spellRoll: vi.fn(), spellConfirm: vi.fn() }))
vi.mock('../../../api/client', () => ({ gameApi: { spellRoll, spellConfirm } }))
import SpellModal from '../SpellModal'
import { buildSpellCastPlan } from '../../../utils/spellCastPlan'
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'

const spell = { name: '酸液飞溅', name_en: 'Acid Splash', level: 0, type: 'damage',
  range: 12, save: 'dex', damage: '1d6', casting_time: 'action' }
function battle() {
  return { combat_id: 'acid-battle', round_number: 1, current_turn_index: 0,
    turn_order: [{ character_id: 'p' }],
    entities: { p: { id: 'p', name: '法师', hp_current: 20, derived: { spell_save_dc: 14 } },
      e: { id: 'e', name: '甲', is_enemy: true, hp_current: 20 },
      f: { id: 'f', name: '乙', is_enemy: true, hp_current: 20 },
      g: { id: 'g', name: '丙', is_enemy: true, hp_current: 20 } },
    entity_positions: { p: { x: 0, y: 0 }, e: { x: 2, y: 0 }, f: { x: 3, y: 0 }, g: { x: 7, y: 0 } } }
}
function modalProps() {
  return { spells: [spell], quickPick: spell.name, cantrips: [spell.name], selectedTarget: 'e',
    playerId: 'p', combat: battle(), onCast: vi.fn(), onReady: vi.fn(), onClose: vi.fn() }
}
function flowProps(combat = battle()) {
  return { sessionId: 'acid-session', playerId: 'p', selectedTarget: 'e', combat,
    processingRef: { current: false }, isProcessing: false,
    ...Object.fromEntries(['setIsProcessing', 'setSpellModalOpen', 'setError', 'setTurnState', 'setCombat',
      'setPlayerSpellSlots', 'setClassResources', 'addLog', 'setSelectedTarget', 'setCombatOver',
      'showDice', 'loadCombatSnapshot', 'setUseBardicSpellSave'].map(key => [key, vi.fn()])) }
}
beforeEach(() => { vi.clearAllMocks(); sessionStorage.clear() })

describe('2014 Acid Splash selected creatures', () => {
  it('casts the two checked adjacent creatures and prevents selecting a third', async () => {
    const props = modalProps()
    render(<SpellModal {...props} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: /乙/ }))
    expect(screen.getByRole('checkbox', { name: /丙/ })).toBeDisabled()
    fireEvent.click(screen.getByRole('button', { name: '施放【酸液飞溅】' }))
    expect(props.onCast).toHaveBeenCalledWith(spell, 1, { target_ids: ['e', 'f'] })
  })
  it('blocks a now-separated pair while leaving a single-target cast available', async () => {
    const props = modalProps()
    const view = render(<SpellModal {...props} />)
    fireEvent.click(await screen.findByRole('checkbox', { name: /乙/ }))
    const moved = battle()
    moved.entity_positions.f.x = 5
    view.rerender(<SpellModal {...props} combat={moved} />)
    expect(screen.getByRole('button', { name: '施放【酸液飞溅】' })).toBeDisabled()
    expect(screen.getAllByText(/彼此.*5 尺/).length).toBeGreaterThan(0)
    fireEvent.click(screen.getByRole('checkbox', { name: /乙/ }))
    expect(screen.getByRole('button', { name: '施放【酸液飞溅】' })).toBeEnabled()
    expect(props.onCast).not.toHaveBeenCalled()
  })
  it('explains shared damage dice and independent saves for only the selected pair', () => {
    const plan = buildSpellCastPlan({ spell, playerId: 'p', combat: battle(), selectedTarget: 'e', selectedTargetIds: ['e', 'f'] })
    expect(plan.rows.find(row => row.label === '目标').value).toContain('甲、乙')
    expect(plan.rows.some(row => /伤害只掷一次/.test(row.value))).toBe(true)
    expect(plan.rows.some(row => /各自.*敏捷.*成功.*不受伤害/.test(row.value))).toBe(true)
    expect(plan.aoeBreakdown).toBeFalsy()
  })
  it('preserves the original pair after a lost prepare response and remount', async () => {
    spellRoll.mockRejectedValueOnce(new Error('lost response')).mockResolvedValueOnce({ pending_spell_id: 'acid-pending' })
    spellConfirm.mockResolvedValue({ damage: 4, narration: '酸液结算', dice_detail: {} })
    const first = renderHook(() => useCombatSpellFlow(flowProps()))
    await act(() => first.result.current.handleCastSpell(spell, 0, { target_ids: ['e', 'f'] }))
    const original = spellRoll.mock.calls[0][1]
    expect(original.target_ids).toEqual(['e', 'f'])
    first.unmount()
    const changed = battle()
    changed.entity_positions.f.x = 7
    const second = renderHook(() => useCombatSpellFlow({ ...flowProps(changed), selectedTarget: 'g' }))
    await act(() => second.result.current.handleCastSpell())
    expect(spellRoll.mock.calls[1][1]).toEqual(original)
    expect(spellConfirm).toHaveBeenCalledWith('acid-session', 'acid-pending', {})
  })
  it('rejects an invalid explicit pair before sending a new command', async () => {
    const props = flowProps()
    const hook = renderHook(() => useCombatSpellFlow(props))
    await act(() => hook.result.current.handleCastSpell(spell, 0, { target_ids: ['e', 'g'] }))
    expect(spellRoll).not.toHaveBeenCalled()
    expect(props.setError).toHaveBeenCalledWith(expect.stringMatching(/5 尺/))
  })
})
