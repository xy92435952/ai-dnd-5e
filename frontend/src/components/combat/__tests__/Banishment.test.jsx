import { expect, it, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import SpellModal from '../SpellModal'
import InitiativeRibbon from '../InitiativeRibbon'
import { banishmentTargetError, banishmentLabel } from '../../../utils/banishment'
import { applyEntityStateUpdate } from '../../../utils/combat'
import { buildCombatLogView } from '../../../utils/combatLog'

const spell = { name: '驱逐术', name_en: 'Banishment', type: 'utility', save: 'cha', level: 4, range: 12, concentration: true }
const combat = { entities: { p: { id: 'p', name: '施法者', hp_current: 30 },
  a: { id: 'a', name: '敌人甲', hp_current: 30, is_enemy: true },
  b: { id: 'b', name: '敌人乙', hp_current: 30, is_enemy: true } },
  entity_positions: { p: { x: 1, y: 1 }, a: { x: 5, y: 1 }, b: { x: 6, y: 1 } } }

it('selects one target at level four and two at level five with an explicit payload', async () => {
  const cast = vi.fn()
  render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p" combat={combat}
    slots={{ '4th': 2, '5th': 1 }} onCast={cast} onClose={vi.fn()} />)
  const a = await screen.findByRole('checkbox', { name: '敌人甲 · 敌方' })
  expect(screen.getByRole('button', { name: '施放【驱逐术】' })).toBeDisabled()
  fireEvent.click(a)
  expect(screen.getByRole('checkbox', { name: '敌人乙 · 敌方' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '施放【驱逐术】' }))
  expect(cast).toHaveBeenLastCalledWith(spell, 4, { target_ids: ['a'] })
  fireEvent.click(screen.getByRole('tab', { name: '5 环法术，可用 1' }))
  fireEvent.click(screen.getByRole('option', { name: '选择 驱逐术' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '敌人甲 · 敌方' }))
  fireEvent.click(screen.getByRole('checkbox', { name: '敌人乙 · 敌方' }))
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('2/2 个：敌人甲、敌人乙')
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('最多 2 个目标，每个目标独立豁免')
  expect(screen.getByRole('list', { name: '法术预览 驱逐术' })).toHaveTextContent('射程 60 尺（12 格）')
  fireEvent.click(screen.getByRole('button', { name: '施放【驱逐术】' }))
  expect(cast).toHaveBeenLastCalledWith(spell, 5, { target_ids: ['a', 'b'] })
  expect(screen.getByText(/旧角色未填写原生位面/)).toBeInTheDocument()
})

it('keeps the production support gate closed', async () => {
  render(<SpellModal spells={[{ ...spell, support: { status: 'unsupported', combat_mode: 'unavailable', summary: '联合验收中' } }]}
    quickPick={spell.name} playerId="p" selectedTarget="a" combat={combat} slots={{ '4th': 2 }} onCast={vi.fn()} onClose={vi.fn()} />)
  expect(await screen.findByRole('button', { name: '施放【驱逐术】' })).toBeDisabled()
})

it.each(['active', 'return_pending', 'departed'])('shows %s without marking a living creature dead', status => {
  const ent = { ...combat.entities.a, banishment: { status, rounds_remaining: 4 } }
  const select = vi.fn()
  render(<InitiativeRibbon onSelectTarget={select} initiativeChips={[
    { ent, t: { character_id: 'a', is_enemy: true, initiative: 12 }, pct: 100, dead: false, lifeState: 'alive' },
  ]} />)
  const button = screen.getByRole('button', { name: new RegExp(banishmentLabel(ent)) })
  expect(button).toBeDisabled()
  fireEvent.click(button)
  expect(select).not.toHaveBeenCalled()
  expect(button).not.toHaveAccessibleName(/已倒下/)
})

it('rejects stale targets, duplicates and range on every selected target', () => {
  expect(banishmentTargetError({ ids: ['a', 'a'], level: 5, playerId: 'p', combat })).toMatch(/不同/)
  expect(banishmentTargetError({ ids: ['a', 'b'], level: 4, playerId: 'p', combat })).toMatch(/1–1/)
  const far = { ...combat, entity_positions: { ...combat.entity_positions, b: { x: 19, y: 1 } } }
  expect(banishmentTargetError({ ids: ['a', 'b'], level: 5, playerId: 'p', combat: far })).toMatch(/60 尺/)
  const gone = { ...combat, entities: { ...combat.entities, b: { ...combat.entities.b, banishment: { status: 'active' } } } }
  expect(banishmentTargetError({ ids: ['a', 'b'], level: 5, playerId: 'p', combat: gone })).toMatch(/离场/)
})

it('renders saved banishment rolls and return events without inventing damage', () => {
  const view = buildCombatLogView({ dice_result: { banishment_results: [{ target_name: '敌人甲',
    banishment_status: 'active', native_plane_assumed: true, save: { total: 8, dc: 16, success: false } }],
    banishment_events: [{ targets: [{ target_id: 'a', status: 'return_pending' }] }] } })
  const rows = view.sections.find(section => section.kind === 'dice').items
  expect(rows).toContain('敌人甲：魅力豁免 8 / DC 16，失败；暂时离场（按当前位面原生处理）')
  expect(rows).toContain('放逐目标 a：等待返场空格')
})


it('clears a stale public absence marker when the return update arrives', () => {
  const away = { ...combat, entities: { ...combat.entities, a: { ...combat.entities.a,
    banishment: { status: 'active' }, class_resources: { banishment: { status: 'active' } } } } }
  const returned = applyEntityStateUpdate(away, { target_id: 'a', banishment: null, class_resources: {} })
  expect(banishmentLabel(returned.entities.a)).toBe('')
  expect(returned.entities.a.hp_current).toBe(30)
})
