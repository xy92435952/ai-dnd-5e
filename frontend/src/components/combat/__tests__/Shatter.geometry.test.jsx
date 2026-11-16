import { cleanup, fireEvent, render, renderHook, screen, within } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { buildAoeCells, buildSpellAoePreview, collectSpellCastTargetIds } from '../../../utils/combat'
import { useCombatDerivedState } from '../../../hooks/useCombatDerivedState'
import SpellModal from '../SpellModal'

afterEach(cleanup)
const spell = { name: '碎裂术', name_en: 'Shatter', level: 2, aoe: true, radius: 2,
  range: 12, type: 'damage', save: 'con', damage_dice: '3d8', casting_time: 'action' }
const combat = {
  combat_id: 'geometry-battle', round_number: 1, current_turn_index: 0,
  turn_order: [{ character_id: 'caster' }], turn_states: { caster: {} }, grid_data: {},
  entity_positions: { caster: { x: 3, y: 5 }, axis: { x: 7, y: 5 }, diagonal: { x: 6, y: 6 },
    outside: { x: 7, y: 6 }, behind: { x: 5, y: 7 }, trigger: { x: 9, y: 5 } },
  entities: Object.fromEntries([
    ['caster', '自己法师', false], ['axis', '边界敌人', true], ['diagonal', '斜向同伴', false],
    ['outside', '圆外敌人', true], ['behind', '墙后敌人', true], ['trigger', '移动触发者', false],
  ].map(([id, name, is_enemy]) => [id, { id, name, is_enemy, hp_current: 30, hp_max: 30 }])),
}

it('uses precisely thirteen Shatter cell centers, including the ten-foot edge, without changing other spheres', () => {
  const expected = ['5_3', '4_4', '5_4', '6_4', '3_5', '4_5', '5_5', '6_5', '7_5', '4_6', '5_6', '6_6', '5_7']
  for (const named of [spell, { ...spell, name: 'Shatter', name_en: undefined }]) {
    const cells = buildAoeCells({ aoePreview: buildSpellAoePreview(named), aoeHover: '5_5' })
    expect(cells.ring).toEqual(new Set(expected))
    expect(cells.ring.has('7_6')).toBe(false)
  }
  const other = { ...spell, name: '其他球形法术', name_en: 'Other Sphere' }
  const legacy = buildAoeCells({ aoePreview: buildSpellAoePreview(other), aoeHover: '5_5' })
  expect(legacy.ring.size).toBe(21)
  expect(legacy.ring.has('7_6')).toBe(true)
  expect(buildAoeCells({ aoePreview: buildSpellAoePreview(spell), aoeHover: '0_0' }).ring)
    .toEqual(new Set(['0_0', '1_0', '2_0', '0_1', '1_1', '0_2']))
})

it('updates actual board preview and creature membership together when a public wall blocks the fixed center', () => {
  const props = { combat, playerId: 'caster', spells: [], playerKnownSpells: [], playerCantrips: [],
    aoePreview: buildSpellAoePreview(spell), aoeHover: '8_5', aoeLockedCenter: '5_5' }
  const { result, rerender } = renderHook(value => useCombatDerivedState(value), { initialProps: props })
  expect(result.current.aoeCells.ring.size).toBe(13)
  const blocked = { ...combat, grid_data: { '5_6': 'wall' } }
  rerender({ ...props, combat: blocked })
  expect(result.current.aoeCells.center).toBe('5_5')
  expect(result.current.aoeCells.ring.has('5_6')).toBe(false)
  expect(result.current.aoeCells.ring.has('5_7')).toBe(false)
  expect(result.current.aoeCells.ring.has('6_6')).toBe(true)
  expect(collectSpellCastTargetIds({ spell, combat: blocked, playerId: 'caster', aoeHover: '5_5' }))
    .toEqual(['caster', 'axis', 'diagonal'])
  for (const terrain of ['half_cover', 'three_quarters_cover', 'cover', 'difficult', { terrain: 'fog', blocks_sight: true }]) {
    rerender({ ...props, combat: { ...combat, grid_data: { '5_6': terrain } } })
    expect(result.current.aoeCells.ring.size).toBe(13)
  }
  rerender({ ...props, combat: { ...combat, grid_data: { '5_5': 'wall' } } })
  expect(result.current.aoeCells.ring.size).toBe(0)
})

it('checks ordinary center reach and blocking without prematurely rejecting a Ready declaration', async () => {
  const ready = vi.fn()
  const dialog = (center, current = combat) => <SpellModal spells={[spell]} quickPick="碎裂术" slots={{ '2nd': 2 }}
    combat={current} playerId="caster" selectedTarget="trigger" aoeHover={center}
    onCast={() => {}} onReady={ready} onClose={() => {}} />
  const view = render(dialog('15_5'))
  const button = await screen.findByRole('button', { name: '施放【碎裂术】' })
  expect(button).toBeEnabled()
  view.rerender(dialog('16_5'))
  expect(button).toBeDisabled()
  expect(button).toHaveAttribute('title', '碎裂术中心必须位于 60 尺内')
  const prepare = screen.getByRole('button', { name: '准备【碎裂术】' })
  expect(prepare).toBeEnabled()
  fireEvent.click(prepare)
  expect(ready).toHaveBeenCalledWith(spell, 2, 'trigger', { aoe_center: '16_5' })
  view.rerender(dialog('5_5', { ...combat, grid_data: { '4_5': 'wall' } }))
  expect(button).toBeDisabled()
  expect(button).toHaveAttribute('title', '碎裂术中心被墙体阻断，请重新选择')
  view.rerender(dialog('5_5', { ...combat, grid_data: { '4_5': { terrain: 'darkness', blocks_sight: true } } }))
  expect(button).toBeEnabled()
})

it('shows the selected circular area in the real spell dialog and keeps Ready trigger separate from its fixed center', async () => {
  const ready = vi.fn(), cast = vi.fn()
  const blocked = { ...combat, grid_data: { '5_6': { terrain: 'wall' } } }
  render(<SpellModal spells={[spell]} quickPick="碎裂术" slots={{ '2nd': 2 }} combat={blocked}
    playerId="caster" selectedTarget="trigger" onCast={cast} onReady={ready} onClose={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '空格 5,5 · 10 尺' }))
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('边界敌人')
  expect(plan).toHaveTextContent('斜向同伴')
  expect(plan).toHaveTextContent('自己法师')
  expect(plan).not.toHaveTextContent(/圆外敌人|墙后敌人|移动触发者/)
  expect(screen.getByText(/格子中心.*10 尺圆形范围/)).toHaveTextContent('墙体阻断')
  expect(within(screen.getByLabelText('准备所选法术')).getByRole('button')).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: '准备【碎裂术】' }))
  expect(ready).toHaveBeenCalledWith(spell, 2, 'trigger', { aoe_center: '5_5' })
  fireEvent.click(screen.getByRole('button', { name: '施放【碎裂术】' }))
  expect(cast).toHaveBeenCalledWith(spell, 2, { aoe_center: '5_5' })
})

it('allows a selected Shatter center with only public objects without guessing magic, material or hidden counts', async () => {
  const cast = vi.fn(), ready = vi.fn()
  const scene = { ...combat, entity_positions: { caster: { x: 1, y: 5 }, trigger: { x: 2, y: 5 } },
    entities: { caster: combat.entities.caster, trigger: combat.entities.trigger },
    objects: [{ id: 'box', name: '场景箱子', hp_current: 18, hp_max: 18, position: { x: 5, y: 5 } }] }
  const dialog = value => <SpellModal spells={[spell]} quickPick="碎裂术" slots={{ '2nd': 2 }} combat={value}
    playerId="caster" selectedTarget="trigger" onCast={cast} onReady={ready} onClose={() => {}} />
  const view = render(dialog(scene))
  fireEvent.click(await screen.findByRole('button', { name: '空格 5,5 · 20 尺' }))
  const button = screen.getByRole('button', { name: '施放【碎裂术】' })
  expect(button).toBeEnabled()
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('当前可见生物 0')
  expect(plan).toHaveTextContent('场景物体由施法结算确认')
  expect(plan).not.toHaveTextContent(/没有可结算目标|非魔法箱|物体 1|隐藏/)
  view.rerender(dialog({ ...scene, objects: [] }))
  expect(button).toBeEnabled()
  fireEvent.click(button)
  expect(cast).toHaveBeenCalledWith(spell, 2, { aoe_center: '5_5' })
  fireEvent.click(screen.getByRole('button', { name: '准备【碎裂术】' }))
  expect(ready).toHaveBeenCalledWith(spell, 2, 'trigger', { aoe_center: '5_5' })
})
