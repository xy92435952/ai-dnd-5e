import { useRef, useState } from 'react'
import { act, cleanup, render, renderHook, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
const { spellConfirm, spellRoll } = vi.hoisted(() => ({ spellConfirm: vi.fn(), spellRoll: vi.fn() }))
vi.mock('../../../api/client', () => ({ gameApi: { spellConfirm, spellRoll } }))
import { useCombatSpellFlow } from '../../../hooks/useCombatSpellFlow'
import { applyActionResultEntityStates } from '../../../utils/combat'
import { buildCombatResultImpactSummary, buildCombatStateChangeSummary } from '../../../utils/combatLog'
import CombatLogEntry from '../CombatLogEntry'

const files = import.meta.glob('./fixtures/wild-fireball-149/*/*.json', { eager: true, import: 'default' })
const fixture = (outcome, name) => files[`./fixtures/wild-fireball-149/${outcome}/${name}.json`]
const spell = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, type: 'damage',
  damage_dice: '1d4+1', range: 24, casting_time: 'action' }
afterEach(() => { cleanup(); sessionStorage.clear(); vi.clearAllMocks() })

async function complete(outcome) {
  const before = fixture(outcome, 'before'), result = fixture(outcome, 'parent')
  const capture = fixture(outcome, 'capture')
  const callbacks = Object.fromEntries(['setIsProcessing', 'setSpellModalOpen', 'setError', 'setTurnState',
    'setPlayerSpellSlots', 'setClassResources', 'addLog', 'setSelectedTarget', 'setCombatOver',
    'showDice', 'loadCombatSnapshot'].map(key => [key, vi.fn()]))
  spellRoll.mockResolvedValue(fixture(outcome, 'prepared'))
  spellConfirm.mockResolvedValue(result)
  const hook = renderHook(() => {
    const [combat, setCombat] = useState(before)
    const processingRef = useRef(false)
    const flow = useCombatSpellFlow({ ...callbacks, sessionId: before.session_id,
      playerId: capture.caster_id, selectedTarget: 'target', combat, setCombat,
      playerSpellSlots: { '1st': 3, '3rd': 1 }, isMultiplayer: true, isProcessing: false, processingRef })
    return { ...flow, combat }
  })
  await act(() => hook.result.current.handleCastSpell(spell, 1, { target_ids: ['target', 'outside', 'outside'] }))
  expect(callbacks.setError).toHaveBeenLastCalledWith('')
  expect(spellRoll).toHaveBeenCalledTimes(1)
  expect(spellConfirm).toHaveBeenCalledTimes(1)
  expect(callbacks.loadCombatSnapshot).toHaveBeenCalledWith({ throwOnError: true, scheduleAi: false })
  const log = callbacks.addLog.mock.calls.map(([entry]) => entry).find(entry => entry.id === result.log_id)
  expect(log.dice_result).toEqual(result.dice_result)
  return { hook, callbacks, result, log, capture }
}

it('applies the complete captured child-only HP before GET while preserving mother damage and both target summaries', async () => {
  const original = JSON.stringify(fixture('completed', 'parent'))
  const { hook, callbacks, result, log, capture } = await complete('completed')
  const actual = fixture('completed', 'after')
  expect(hook.result.current.combat.entities[capture.ward_id].hp_current).toBe(76)
  for (const id of [capture.caster_id, capture.ward_id, 'target', 'outside']) {
    expect(hook.result.current.combat.entities[id].hp_current).toBe(actual.entities[id].hp_current)
  }
  expect(applyActionResultEntityStates(hook.result.current.combat, result)).toEqual(hook.result.current.combat)
  expect(result.damage).toBe(9)
  expect(log.impact_summary.map(chip => chip.label)).toEqual(expect.arrayContaining([
    '影响 2 个', '总伤害 9', '狂野火球 · 影响 3 个', '狂野火球 · 总伤害 72',
  ]))
  expect(log.impact_summary.map(chip => chip.label)).not.toContain('总伤害 81')
  expect(callbacks.setPlayerSpellSlots).toHaveBeenCalledWith({ '1st': 2, '3rd': 1 })
  expect(callbacks.showDice.mock.calls.map(([roll]) => [roll.faces, roll.count, roll.result])).toEqual([[4, 1, 3], [6, 8, 24]])
  expect(JSON.stringify(fixture('completed', 'parent'))).toBe(original)
})

it('renders the real persisted parent log with a separate child fireball section and its saved shared roll and saves', () => {
  const result = fixture('completed', 'parent')
  const log = fixture('completed', 'session').logs.find(row => row.id === result.log_id)
  render(<CombatLogEntry log={log} />)
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('伤害 9')
  expect(screen.getByLabelText('战报叙事')).toHaveTextContent('target：3 点力场伤害；outside：6 点力场伤害')
  const child = screen.getByLabelText('战报狂野火球')
  expect(child).toHaveTextContent('8d6')
  expect(child).toHaveTextContent('实际爆点：(4, 5)')
  expect(child).toHaveTextContent('影响 3 个')
  expect(child).toHaveTextContent('总伤害 72')
  expect(within(child).getAllByText(/敏捷豁免 10 \/ DC 15，失败；伤害 24/)).toHaveLength(3)
  expect(child).not.toHaveTextContent('outside')
  expect(screen.getAllByText(/共享火焰伤害骰 8d6/)).toHaveLength(1)
})

it.each(['countered', 'not_cast'])('preserves the captured mother when the child is %s without displaying fake fire damage dice', async outcome => {
  const { hook, callbacks, result, log, capture } = await complete(outcome)
  expect(hook.result.current.combat.entities[capture.caster_id].hp_current).toBe(100)
  expect(hook.result.current.combat.entities[capture.ward_id].hp_current).toBe(100)
  expect(hook.result.current.combat.entities.target.hp_current).toBe(97)
  expect(hook.result.current.combat.entities.outside.hp_current).toBe(94)
  expect(result.damage).toBe(9)
  expect(buildCombatResultImpactSummary(result).map(chip => chip.label)).toContain('总伤害 9')
  expect(callbacks.showDice.mock.calls.map(([roll]) => roll.faces)).toEqual([4])
  const persisted = fixture(outcome, 'session').logs.find(row => row.id === result.log_id)
  expect(persisted.dice_result.dice.wild_magic_fireball).toEqual(log.dice_result.dice.wild_magic_fireball)
  render(<CombatLogEntry log={persisted} />)
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('伤害 9')
  const child = screen.getByLabelText('战报狂野火球')
  expect(child).toHaveTextContent(outcome === 'countered' ? '被反制' : '未施放')
  expect(child).toHaveTextContent('母法术结算保留')
  expect(child).not.toHaveTextContent(/8d6|总伤害|豁免|实际爆点/)
})

it('renders the single caster save from a real solo-child envelope without hiding it behind the mother two-target summary', () => {
  const result = fixture('solo', 'parent')
  const log = fixture('solo', 'session').logs.find(row => row.id === result.log_id)
  render(<CombatLogEntry log={log} />)
  expect(screen.getByLabelText('战报骰子')).toHaveTextContent('伤害 9')
  const child = screen.getByLabelText('战报狂野火球')
  expect(child).toHaveTextContent('测试战士：敏捷豁免 10 / DC 15，失败；伤害 24')
  expect(child).not.toHaveTextContent(/outside|Shield defender/)
})

it('deduplicates the documented Ready public alias without treating ordinary mother damage as a child alias', () => {
  const result = fixture('ready', 'response')
  const dice = result.dice_result
  expect(result.action).toBe('ready_action')
  expect(result.target_results).toEqual(result.dice_detail.wild_magic_fireball.target_results)
  const summary = buildCombatResultImpactSummary(result).map(chip => chip.label)
  expect(summary).toContain('狂野火球 · 总伤害 72')
  expect(summary).not.toContain('总伤害 72')
  expect(summary).not.toContain('总伤害 144')
  const state = buildCombatStateChangeSummary(result)
  expect(state.filter(line => line.includes('Shield defender') && line.includes('76'))).toHaveLength(1)
  const view = render(<CombatLogEntry log={{ role: result.log_role, log_type: 'combat', content: result.narration, dice_result: dice, state_changes: state }} />)
  expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  expect(screen.getAllByText(/敏捷豁免 10 \/ DC 15，失败；伤害 24/)).toHaveLength(3)
  const persisted = fixture('ready', 'session').logs.find(row => row.id === result.log_id)
  expect(persisted).toBeDefined()
  view.rerender(<CombatLogEntry log={persisted} />)
  expect(screen.queryByLabelText('战报骰子')).not.toBeInTheDocument()
  expect(screen.getAllByText(/敏捷豁免 10 \/ DC 15，失败；伤害 24/)).toHaveLength(3)
  expect(screen.getAllByText(/共享火焰伤害骰 8d6/)).toHaveLength(1)
})
