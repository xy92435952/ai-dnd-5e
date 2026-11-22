import { cleanup, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, expect, it, vi } from 'vitest'
import SpellModal from '../SpellModal'
import catalogSpell from './fixtures/fireball-catalog-no-policy.json'

afterEach(cleanup)
const combat = { grid_data: {}, turn_states: { caster: {} },
  entities: { caster: { name: '法师', hp_current: 100 }, ward: { name: '同伴', hp_current: 100 } },
  entity_positions: { caster: { x: 5, y: 5 }, ward: { x: 6, y: 5 } } }
function dialog(spell, ready) {
  return <SpellModal spells={[spell]} slots={{ '3rd': 2 }} quickPick={spell.name}
    combat={combat} playerId="caster" selectedTarget="ward" aoeHover="5_5"
    onCast={() => {}} onReady={ready} onClose={() => {}} />
}

it('keeps the real catalog Fireball ordinary cast available but disables new Ready without a server policy field', async () => {
  expect(catalogSpell).not.toHaveProperty('fireball_spread_rule')
  const ready = vi.fn()
  render(dialog(catalogSpell, ready))
  fireEvent.click(await screen.findByRole('button', { name: '空格 5,6 · 5 尺' }))
  expect(screen.getByRole('button', { name: '施放【火球术】' })).toBeEnabled()
  const button = screen.getByRole('button', { name: '准备【火球术】' })
  expect(button).toBeDisabled()
  expect(screen.getByLabelText('准备所选法术')).toHaveTextContent('尚未开放火球术准备')
  fireEvent.click(button)
  expect(ready).not.toHaveBeenCalled()
})

it.each(['radius_only', 'route_limit'])('enables Ready only after explicit point selection with server %s metadata', async rule => {
  const spell = { ...catalogSpell, fireball_spread_rule: rule }, ready = vi.fn()
  render(dialog(spell, ready))
  expect(await screen.findByRole('button', { name: '准备【火球术】' })).toBeDisabled()
  fireEvent.click(screen.getByRole('button', { name: '空格 5,6 · 5 尺' }))
  fireEvent.click(screen.getByRole('button', { name: '准备【火球术】' }))
  expect(ready).toHaveBeenCalledWith(spell, 3, 'ward', { aoe_center: '5_6' })
})
