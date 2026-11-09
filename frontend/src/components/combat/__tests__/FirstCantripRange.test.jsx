import { act, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { spellRoll, spellConfirm } = vi.hoisted(() => ({ spellRoll: vi.fn(), spellConfirm: vi.fn() }))
vi.mock('../../../api/client', () => ({ gameApi: { spellRoll, spellConfirm } }))
import SpellModal from '../SpellModal'
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'

const spells = [
  { name: '毒液喷射', name_en: 'Poison Spray', range: 2, save: 'con', damage: '1d12', level: 0, type: 'damage', casting_time: 'action' },
  { name: '霜能射线', name_en: 'Ray of Frost', range: 12, attack_roll: true, damage: '1d8', level: 0, type: 'damage', casting_time: 'action' },
]
function battle(distance) {
  return { combat_id: 'range-battle', round_number: 1, current_turn_index: 0,
    turn_order: [{ character_id: 'caster' }],
    entities: { caster: { id: 'caster', name: 'Caster', hp_current: 20 },
      target: { id: 'target', name: 'Friendly creature', hp_current: 20, is_enemy: false } },
    entity_positions: { caster: { x: 0, y: 0 }, target: { x: distance, y: 0 } } }
}
function modalProps(spell, combat) {
  return { spells: [spell], quickPick: spell.name, cantrips: [spell.name], selectedTarget: 'target',
    playerId: 'caster', combat, onCast: vi.fn(), onReady: vi.fn(), onClose: vi.fn() }
}
function flowProps(combat) {
  return { sessionId: 'range-session', playerId: 'caster', selectedTarget: 'target', combat,
    processingRef: { current: false }, isProcessing: false,
    ...Object.fromEntries(['setIsProcessing', 'setSpellModalOpen', 'setError', 'setTurnState', 'setCombat',
      'setPlayerSpellSlots', 'setClassResources', 'addLog', 'setSelectedTarget', 'setCombatOver',
      'showDice', 'loadCombatSnapshot'].map(key => [key, vi.fn()])) }
}
beforeEach(() => { vi.clearAllMocks(); spellRoll.mockReset(); spellConfirm.mockReset(); sessionStorage.clear() })

describe('first cantrip public range preflight', () => {
  it.each(spells)('blocks an out-of-range $name cast while preserving its Ready declaration and exact boundary', async spell => {
    const props = modalProps(spell, battle(spell.range + 1))
    const view = render(<SpellModal {...props} />)
    expect(await screen.findByRole('button', { name: `施放【${spell.name}】` })).toBeDisabled()
    expect(screen.getAllByText(new RegExp(`必须在 ${spell.range * 5} 尺内`)).length).toBeGreaterThan(0)
    expect(screen.getByRole('button', { name: `准备【${spell.name}】` })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: `准备【${spell.name}】` }))
    expect(props.onReady).toHaveBeenCalledWith(spell, 0, 'target')
    expect(props.onCast).not.toHaveBeenCalled()
    const boundary = battle(spell.range)
    boundary.entity_positions.caster.z = 0
    boundary.entity_positions.target.z = 0
    view.rerender(<SpellModal {...props} combat={boundary} />)
    expect(screen.getByRole('button', { name: `施放【${spell.name}】` })).toBeEnabled()
    expect(screen.getAllByText('可施放').length).toBeGreaterThan(0)
  })

  it.each(spells)('checks $name range even when a new cast bypasses the modal', async spell => {
    spellRoll.mockResolvedValue({ pending_spell_id: 'range-pending' })
    spellConfirm.mockResolvedValue({ damage: 3, narration: 'Original cast resolved', dice_detail: {} })
    const props = flowProps(battle(spell.range + 1))
    const view = renderHook(combat => useCombatSpellFlow({ ...props, combat }), { initialProps: props.combat })
    await act(() => view.result.current.handleCastSpell(spell, 0))
    expect(spellRoll).not.toHaveBeenCalled()
    expect(props.setError).toHaveBeenCalledWith(expect.stringContaining(`必须在 ${spell.range * 5} 尺内`))
    view.rerender(battle(spell.range))
    await act(() => view.result.current.handleCastSpell(spell, 0))
    expect(spellRoll).toHaveBeenCalledExactlyOnceWith('range-session', expect.objectContaining({
      caster_id: 'caster', spell_name: spell.name, target_ids: ['target'] }))
    expect(spellConfirm).toHaveBeenCalledWith('range-session', 'range-pending', {})
  })

  it.each([
    ['missing', undefined],
    ['non-numeric', { x: '2', y: 0 }],
    ['non-planar', { x: 1, y: 0, z: 10 }],
  ])('does not infer a legal range from %s public geometry', async (_label, point) => {
    const combat = battle(2)
    combat.entity_positions.target = point
    render(<SpellModal {...modalProps(spells[0], combat)} />)
    expect(await screen.findByRole('button', { name: '施放【毒液喷射】' })).toBeDisabled()
    expect(screen.getAllByText(/二维战场位置.*刷新/).length).toBeGreaterThan(0)
  })
})
