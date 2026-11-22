import { cleanup, fireEvent, render, renderHook, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import { buildAoeCells, buildSpellAoePreview, collectSpellCastTargetIds } from '../../../utils/combat'
import { useCombatDerivedState } from '../../../hooks/useCombatDerivedState'
import SpellModal from '../SpellModal'
import vectors from './fixtures/fireball-conditional-geometry.json'

afterEach(cleanup)
const spell = { name: '火球术', name_en: 'Fireball', level: 3, type: 'damage', casting_time: 'action',
  aoe: true, range: 30, save: 'dex', damage_dice: '8d6', desc: '20尺半径火焰。' }

it.each(['radius_only', 'route_limit'])('locks the Fireball preview and sends the original wall point under %s', async rule => {
  const candidate = { ...spell, fireball_spread_rule: rule }
  const combat = { grid_data: { '4_4': 'wall' }, turn_states: { caster: {} },
    entities: { caster: { name: '法师', hp_current: 100 }, trigger: { name: '同伴', hp_current: 100 } },
    entity_positions: { caster: { x: 2, y: 4 }, trigger: { x: 1, y: 4 } } }
  const cast = vi.fn(), ready = vi.fn(), preview = vi.fn()
  render(<SpellModal spells={[candidate]} slots={{ '3rd': 2 }} quickPick={candidate.name}
    combat={combat} playerId="caster" selectedTarget="trigger" aoeHover="2_4"
    onCast={cast} onReady={ready} onSpellHover={preview} onClose={() => {}} />)
  expect(await screen.findByRole('button', { name: '施放【火球术】' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '准备【火球术】' })).toBeDisabled()
  const wall = screen.getByRole('button', { name: '阻挡 4,4 · 10 尺' })
  expect(wall).toBeEnabled()
  fireEvent.click(wall)
  expect(preview).toHaveBeenLastCalledWith(candidate, '4_4')
  fireEvent.mouseLeave(screen.getByRole('option', { name: '已选择 火球术' }))
  expect(preview).toHaveBeenLastCalledWith(candidate, '4_4')
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('预计爆点(3, 4)')
  fireEvent.click(screen.getByRole('button', { name: '施放【火球术】' }))
  fireEvent.click(screen.getByRole('button', { name: '准备【火球术】' }))
  expect(cast).toHaveBeenCalledWith(candidate, 3, { aoe_center: '4_4' })
  expect(ready).toHaveBeenCalledWith(candidate, 3, 'trigger', { aoe_center: '4_4' })
  fireEvent.click(screen.getByRole('tab', { name: '戏法，可用 0' }))
  expect(preview).toHaveBeenLastCalledWith(null)
})

it('preserves the old hover selection and wall restriction without explicit candidate metadata', async () => {
  const combat = { grid_data: { '4_4': 'wall' }, turn_states: { caster: {} },
    entities: { caster: { name: '法师', hp_current: 100 }, trigger: { name: '同伴', hp_current: 100 } },
    entity_positions: { caster: { x: 2, y: 4 }, trigger: { x: 3, y: 4 } } }
  render(<SpellModal spells={[spell]} slots={{ '3rd': 2 }} quickPick={spell.name}
    combat={combat} playerId="caster" selectedTarget="trigger" aoeHover="2_4"
    onCast={() => {}} onReady={() => {}} onClose={() => {}} />)
  expect(await screen.findByRole('button', { name: '施放【火球术】' })).toBeEnabled()
  expect(screen.getByRole('button', { name: '准备【火球术】' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '阻挡 4,4 · 10 尺' })).toBeDisabled()
})

it('allows an explicitly selected candidate area with no public creatures without guessing object eligibility', async () => {
  const candidate = { ...spell, fireball_spread_rule: 'radius_only' }
  const combat = { grid_data: {}, turn_states: { caster: {} }, objects: [{ id: 'box', name: '场景木箱' }],
    entities: { caster: { name: '法师', hp_current: 100 }, trigger: { name: '同伴', hp_current: 100 } },
    entity_positions: { caster: { x: 2, y: 4 }, trigger: { x: 18, y: 9 } } }
  const cast = vi.fn()
  render(<SpellModal spells={[candidate]} slots={{ '3rd': 2 }} quickPick={candidate.name}
    combat={combat} playerId="caster" selectedTarget="trigger" onCast={cast} onReady={() => {}} onClose={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '地图向右' }))
  fireEvent.click(screen.getByRole('button', { name: '地图向右' }))
  fireEvent.click(screen.getByRole('button', { name: '空格 10,4 · 40 尺' }))
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('预估生物0 个')
  expect(plan).not.toHaveTextContent('场景木箱')
  expect(screen.getByRole('button', { name: '施放【火球术】' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: '施放【火球术】' }))
  expect(cast).toHaveBeenCalledWith(candidate, 3, { aoe_center: '10_4' })
})

it.each(vectors)('matches the explicit backend $rule candidate for $name without choosing a default', vector => {
  const cells = buildAoeCells({ aoePreview: buildSpellAoePreview({ ...spell, fireball_spread_rule: vector.rule }),
    aoeHover: vector.requested, origin: vector.origin, gridData: vector.grid })
  expect(cells.center).toBe(vector.center)
  expect([...cells.ring].sort()).toEqual(vector.cells)
})

it('keeps missing and unknown policy metadata on the exact old sphere and never changes other spells', () => {
  const args = { aoeHover: '8_6', origin: { x: 2, y: 6 }, gridData: { '9_6': 'wall' } }
  const legacy = buildAoeCells({ ...args, aoePreview: { radius: 4, template: 'sphere' } })
  expect(legacy.ring.has('12_7')).toBe(true)
  expect(legacy.ring.has('9_6')).toBe(true)
  for (const rule of [undefined, null, '', 'unknown']) {
    expect(buildAoeCells({ ...args, aoePreview: buildSpellAoePreview({ ...spell, fireball_spread_rule: rule }) })).toEqual(legacy)
  }
  expect(buildAoeCells({ ...args, aoePreview: buildSpellAoePreview({ ...spell,
    name: '其他球形法术', name_en: 'Other Sphere', fireball_spread_rule: 'radius_only' }) })).toEqual(legacy)
})

it('refuses unknown planar coordinates and respects closed diagonals only for the explicit candidate', () => {
  const preview = buildSpellAoePreview({ ...spell, fireball_spread_rule: 'radius_only' })
  for (const origin of [null, { x: 2, y: 4, z: 5 }, { x: true, y: 4 }]) {
    expect(buildAoeCells({ aoePreview: preview, aoeHover: '8_4', origin }).ring.size).toBe(0)
  }
  expect(buildAoeCells({ aoePreview: preview, aoeHover: '20_4', origin: { x: 2, y: 4 } }).ring.size).toBe(0)
  const blocked = buildAoeCells({ aoePreview: preview, aoeHover: '4_6', origin: { x: 2, y: 4 },
    gridData: { '3_4': 'wall', '2_5': 'total_cover' } })
  expect(blocked.center).toBe('2_4')
})

it('uses the same candidate cells on the board and in the modal but preserves the requested Ready point', async () => {
  const candidate = { ...spell, fireball_spread_rule: 'route_limit' }
  const combat = { combat_id: 'candidate-render', turn_states: { caster: {} }, grid_data: { '5_4': 'wall' },
    entities: { caster: { id: 'caster', name: '自己法师', hp_current: 100 },
      near: { id: 'near', name: '近侧同伴', hp_current: 100 },
      far: { id: 'far', name: '墙后外敌', hp_current: 100, is_enemy: true },
      trigger: { id: 'trigger', name: '移动触发者', hp_current: 100 } },
    entity_positions: { caster: { x: 2, y: 4 }, near: { x: 4, y: 4 }, far: { x: 9, y: 4 }, trigger: { x: 18, y: 9 } } }
  const derived = renderHook(() => useCombatDerivedState({ combat, playerId: 'caster', spells: [],
    playerKnownSpells: [], playerCantrips: [], aoePreview: buildSpellAoePreview(candidate),
    aoeHover: '8_4', aoeLockedCenter: '8_4' }))
  expect(derived.result.current.aoeCells.center).toBe('4_4')
  expect(derived.result.current.aoeCells.ring.has('9_4')).toBe(false)
  expect(collectSpellCastTargetIds({ spell: candidate, combat, playerId: 'caster', aoeHover: '8_4' }))
    .toEqual(['caster', 'near'])
  const cast = vi.fn(), ready = vi.fn()
  render(<SpellModal spells={[candidate]} slots={{ '3rd': 2 }} quickPick={candidate.name}
    combat={combat} playerId="caster" selectedTarget="trigger" onCast={cast} onReady={ready} onClose={() => {}} />)
  fireEvent.click(await screen.findByRole('button', { name: '地图向右' }))
  fireEvent.click(screen.getByRole('button', { name: '空格 8,4 · 30 尺' }))
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('近侧同伴')
  expect(plan).not.toHaveTextContent(/墙后外敌|移动触发者/)
  expect(plan).toHaveTextContent('预计爆点')
  expect(plan).toHaveTextContent('(4, 4)')
  fireEvent.click(screen.getByRole('button', { name: '施放【火球术】' }))
  expect(cast).toHaveBeenCalledWith(candidate, 3, { aoe_center: '8_4' })
  fireEvent.click(screen.getByRole('button', { name: '准备【火球术】' }))
  expect(ready).toHaveBeenCalledWith(candidate, 3, 'trigger', { aoe_center: '8_4' })
  expect(screen.queryByRole('combobox', { name: /裁定|绕行/ })).not.toBeInTheDocument()
})
