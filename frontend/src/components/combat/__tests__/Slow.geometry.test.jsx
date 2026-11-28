import { fireEvent, render, screen, within } from '@testing-library/react'
import { expect, it, vi } from 'vitest'
import SpellModal from '../SpellModal'

it('chooses six targets independently of other creatures and respects the face and altitude', () => {
  const spell = {
    name: '缓慢术', name_en: 'Slow', level: 3, range: 24, aoe: true, save: 'wis',
    type: 'control', condition: 'slowed', concentration: true, desc: '120尺内放置40尺立方，选择至多6个生物。',
    support: { combat_mode: 'action' },
  }
  const entity_positions = {
    caster: { x: 7, y: 3 },
    ground: { x: 8, y: 5 },
    origin: { x: 7, y: 5 },
    edge: { x: 11, y: 5, z: 40 },
    above: { x: 11, y: 5, z: 45 },
    wall: { x: 4, y: 5 },
    b: { x: 7, y: 6 },
    c: { x: 8, y: 6 },
    d: { x: 9, y: 6 },
    e: { x: 10, y: 6 },
    spare: { x: 11, y: 6 },
  }
  const combat = {
    entity_positions,
    entities: Object.fromEntries(Object.keys(entity_positions).map(id => [id, { name: id, hp_current: 50 }])),
    grid_data: { '6_5': 'wall' },
  }
  const onCast = vi.fn()
  const onReady = vi.fn()
  const onSpellHover = vi.fn()
  render(<SpellModal spells={[spell]} slots={{ '3rd': 1 }} cantrips={[]}
    combat={combat} playerId="caster" selectedTarget="wall" onCast={onCast} onReady={onReady}
    onSpellHover={onSpellHover} />)
  fireEvent.click(screen.getByRole('tab', { name: /3 环法术/ }))
  fireEvent.click(screen.getByRole('option', { name: '选择 缓慢术' }))
  const cast = screen.getByRole('button', { name: '施放【缓慢术】' })
  expect(cast).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: /origin 7,5/ }))
  const selection = screen.getByRole('group', { name: /缓慢术受术者/ })
  expect(within(selection).queryByRole('checkbox', { name: /^(origin|above|wall)$/ })).not.toBeInTheDocument()
  for (const id of ['ground', 'edge', 'b', 'c', 'd', 'e']) {
    fireEvent.click(within(selection).getByRole('checkbox', { name: id }))
  }
  expect(within(selection).getByRole('checkbox', { name: 'spare' })).toBeDisabled()
  fireEvent.click(cast)
  expect(onCast).toHaveBeenLastCalledWith(spell, 3, {
    aoe_center: '7_5_0:bottom', area_include_origin: false, target_ids: ['ground', 'edge', 'b', 'c', 'd', 'e'],
  })
  fireEvent.change(within(selection).getByLabelText('出发面'), { target: { value: 'top' } })
  fireEvent.change(within(selection).getByLabelText('原点高度（尺）'), { target: { value: '40' } })
  expect(onSpellHover).toHaveBeenLastCalledWith(expect.objectContaining({ name_en: 'Slow' }), '7_5_40:top', 3)
  expect(cast).toBeDisabled()
  expect(within(selection).getByRole('checkbox', { name: 'origin' })).toBeEnabled()
  fireEvent.click(screen.getByRole('button', { name: '准备【缓慢术】' }))
  expect(onReady).toHaveBeenCalledExactlyOnceWith(spell, 3, 'wall',
    { aoe_center: '7_5_40:top', area_include_origin: false })
})
