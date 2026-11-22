import { fireEvent, render, screen } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import SpellModal from '../SpellModal'
import { buildAoeCells, buildSpellAoePreview, collectSpellCastTargetIds } from '../../../utils/combat'

const spell = { name: '冰风暴', name_en: 'Ice Storm', level: 4, range: 60, aoe: true,
  aoe_radius_tiles: 4, type: 'damage', casting_time: 'action', damage_dice: '2d8+4d6',
  save: 'dex', half_on_save: true, area_shape: 'cylinder', support: { combat_mode: 'action' } }
const origin = { x: 6, y: 5 }
const combat = {
  entity_positions: { caster: origin, trigger: { x: 2, y: 6 }, top: { x: 8, y: 4, z: 40 },
    over: { x: 8, y: 6, z: 45 }, obscured: { x: 10, y: 5 } },
  entities: { caster: { name: '施法者', hp_current: 100 }, trigger: { name: '移动触发者', hp_current: 100 },
    top: { name: '圆柱上沿', hp_current: 100 }, over: { name: '高处目标', hp_current: 100 },
    obscured: { name: '墙后目标', hp_current: 100 } },
  grid_data: { '9_5': 'wall' },
}

it('uses capped height, the effective center and walls in the actual area preview', () => {
  const shape = buildAoeCells({ aoePreview: buildSpellAoePreview(spell), aoeHover: '9_5_40', origin, gridData: combat.grid_data })
  expect(shape.center).toBe('8_5')
  expect(shape.ring.has('8_5')).toBe(true)
  expect(shape.ring.has('10_5')).toBe(false)
  expect(collectSpellCastTargetIds({ spell, combat, playerId: 'caster', aoeHover: '9_5_40' }))
    .toEqual(['caster', 'top'])
})

it('submits the chosen upper circle for casting and keeps the Ready trigger separate', async () => {
  const cast = vi.fn(), ready = vi.fn(), preview = vi.fn()
  render(<SpellModal spells={[spell]} quickPick={spell.name} slots={{ '4th': 2 }} combat={combat}
    playerId="caster" selectedTarget="trigger" onCast={cast} onReady={ready} onSpellHover={preview}
    onClose={() => {}} />)
  expect(await screen.findByRole('button', { name: '施放【冰风暴】' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '阻挡 9,5 · 15 尺' }))
  expect(preview).toHaveBeenLastCalledWith(expect.objectContaining({ ice_storm_origin_height: 0 }), '9_5')
  fireEvent.change(screen.getByRole('combobox', { name: '冰风暴圆心高度' }), { target: { value: '40' } })
  expect(preview).toHaveBeenLastCalledWith(expect.objectContaining({ ice_storm_origin_height: 40 }), '9_5')
  fireEvent.mouseLeave(screen.getByRole('option', { name: '已选择 冰风暴' }))
  expect(preview).toHaveBeenLastCalledWith(expect.objectContaining({ ice_storm_origin_height: 40 }), '9_5')
  const plan = screen.getByRole('region', { name: '施法计划' })
  expect(plan).toHaveTextContent('圆柱上沿')
  expect(plan).not.toHaveTextContent(/高处目标|墙后目标|移动触发者/)
  expect(screen.getByText(/圆心预计落在墙前/)).toHaveTextContent('(8, 5)')
  fireEvent.click(screen.getByRole('button', { name: '准备【冰风暴】' }))
  expect(ready).toHaveBeenCalledWith(spell, 4, 'trigger', { aoe_center: '9_5_40' })
  fireEvent.click(screen.getByRole('button', { name: '施放【冰风暴】' }))
  expect(cast).toHaveBeenCalledWith(spell, 4, { aoe_center: '9_5_40' })
  fireEvent.click(screen.getByRole('tab', { name: '戏法，可用 0' }))
  expect(preview).toHaveBeenLastCalledWith(null)
})

it('allows empty terrain only casts when the server advertises the cylinder', async () => {
  const scene = { entity_positions: { caster: { x: 0, y: 0 }, trigger: { x: 0, y: 1 } },
    entities: combat.entities, grid_data: {} }
  const old = { ...spell, area_shape: undefined }
  const props = { slots: { '4th': 2 }, combat: scene, playerId: 'caster', selectedTarget: 'trigger',
    onCast: () => {}, onReady: () => {}, onClose: () => {} }
  const previous = render(<SpellModal {...props} spells={[old]} quickPick={old.name} />)
  expect(await screen.findByRole('button', { name: '准备【冰风暴】' })).toBeDisabled()
  expect(screen.queryByRole('combobox', { name: '冰风暴圆心高度' })).not.toBeInTheDocument()
  previous.unmount()
  render(<SpellModal {...props} spells={[spell]} quickPick={spell.name} />)
  fireEvent.click(await screen.findByRole('button', { name: '空格 5,0 · 25 尺' }))
  expect(screen.getByRole('button', { name: '施放【冰风暴】' })).toBeEnabled()
  expect(screen.getByRole('region', { name: '施法计划' })).toHaveTextContent('空范围同样生效')
})
