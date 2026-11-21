import woundedResponse from './fixtures/toll153/100-to-99-final-confirm.json'
import woundedSession from './fixtures/toll153/100-to-99-final-session-get.json'
import fullResponse from './fixtures/toll153/99-to-100-final-confirm.json'
import fullSession from './fixtures/toll153/99-to-100-final-session-get.json'
import { render, screen, within, cleanup } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import SpellModalList from '../SpellModalList'
import CombatLogEntry from '../CombatLogEntry'
import { buildSpellCastPlan } from '../../../utils/spellCastPlan'

const spell = { name: '法力打击', name_en: 'Toll the Dead', level: 0, type: 'damage',
  save: 'wis', range: 12, damage_dice: '1d8',
  cantrip_scale: { 1: '1d8', 5: '2d8', 11: '3d8', 17: '4d8' } }
afterEach(cleanup)

it.each([[1, 1], [5, 2], [11, 3], [17, 4]])('shows both formulas at level %i without deriving wounded status from hidden HP', (level, count) => {
  const combat = { entities: { caster: { id: 'caster', level, derived: { spell_save_dc: 15 } },
    target: { id: 'target', name: '可见敌人', is_enemy: true } } }
  render(<SpellModalList level={0} shownSpells={[spell]} cantrips={[spell.name]}
    caster={combat.entities.caster} combat={combat} playerId="caster" selectedTarget="target"
    selectedSpell={spell} setSelectedSpell={vi.fn()} />)
  const card = screen.getByRole('option', { name: '已选择 法力打击' })
  expect(card.querySelector('.spell-modal-list-output')).toHaveTextContent(`${count}d8（满生命）／${count}d12（生命值未满）`)
  expect(within(card).getByText('感知豁免 · DC 15 · 成功不受伤害')).toBeInTheDocument()
  const plan = buildSpellCastPlan({ spell, playerId: 'caster', selectedTarget: 'target', combat })
  expect(plan.rows.find(row => row.label === '伤害').value).toContain(`${count}d8（满生命）／${count}d12（生命值未满）`)
  expect(plan.rows.find(row => row.label === '判定').value).toContain('成功不受伤害')
  expect(spell.damage_dice).toBe('1d8')
})

it.each(['dice', 'dice_detail'])('renders only the saved %s roll rather than the catalog d8 preview', key => {
  const log = { role: 'player', content: '原目标受到了坏死伤害。', log_type: 'combat',
    dice_result: { spell_name: spell.name, damage: 9,
      [key]: { base_roll: { notation: '2d12', rolls: [2, 7], total: 9 }, total: 9 } } }
  const { rerender } = render(<CombatLogEntry log={log} />)
  expect(screen.getByText('原伤害骰 2d12 (2 + 7) = 9')).toBeInTheDocument()
  expect(screen.queryByText(/2d8/)).not.toBeInTheDocument()
  rerender(<CombatLogEntry log={{ ...log, dice_result: { spell_name: spell.name, damage: 0,
    [key]: { total: 0 } } }} />)
  expect(screen.queryByText(/原伤害骰/)).not.toBeInTheDocument()
  expect(screen.getByText('伤害 0')).toBeInTheDocument()
})

it('does not reinterpret an unrelated saved d12 roll as Toll', () => {
  render(<CombatLogEntry log={{ role: 'player', dice_result: { spell_name: '别的法术', damage: 6,
    dice: { base_roll: { notation: '1d12', rolls: [6], total: 6 } } } }} />)
  expect(screen.queryByText(/原伤害骰/)).not.toBeInTheDocument()
})


it.each([
  ['wounded after Counterspell wait', woundedResponse, woundedSession, '2d12'],
  ['healed after Counterspell wait', fullResponse, fullSession, '2d8'],
])('renders the actual HTTP and persisted receipt for %s without recomputing from final HP', (_, response, session, notation) => {
  const saved = session.logs.find(log => log.id === response.log_id)
  expect(saved).toBeDefined()
  expect(response.target_state.hp_current).toBeLessThan(100)
  const text = `原伤害骰 ${notation} (3 + 3) = 6`
  const { unmount } = render(<CombatLogEntry log={saved} />)
  expect(screen.getAllByText(text)).toHaveLength(1)
  unmount()
  render(<CombatLogEntry log={{ id: response.log_id, role: response.log_role,
    content: response.narration, dice_result: response.log_dice_result || response.dice_result }} />)
  expect(screen.getAllByText(text)).toHaveLength(1)
  expect(screen.queryByText(/2d(?:8|12)/)).toHaveTextContent(notation)
})
