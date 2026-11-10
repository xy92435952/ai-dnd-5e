import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import SpellModal from '../SpellModal'

const spell = { name: '魔法飞弹', name_en: 'Magic Missile', level: 1, type: 'damage', range: 24 }
const combat = { entities: { p: { id: 'p', name: '施法者', hp_current: 20 },
  a: { id: 'a', name: '甲', hp_current: 30, is_enemy: true },
  b: { id: 'b', name: '乙', hp_current: 30, is_enemy: true } },
  entity_positions: { p: { x: 1, y: 1 }, a: { x: 5, y: 1 }, b: { x: 6, y: 1 } } }

describe('Magic Missile allocation', () => {
  it('requires every dart and preserves duplicate allocations without sequential mode', async () => {
    const cast = vi.fn()
    render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p"
      combat={combat} slots={{ '1st': 2, '2nd': 1 }} onCast={cast} onClose={vi.fn()} />)
    await screen.findByLabelText('第 1 枚飞弹目标')
    expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled()
    expect(screen.queryByLabelText('射线目标方式')).not.toBeInTheDocument()
    for (const index of [1, 2, 3]) fireEvent.change(screen.getByLabelText(`第 ${index} 枚飞弹目标`),
      { target: { value: index === 2 ? 'b' : 'a' } })
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))
    expect(cast).toHaveBeenCalledWith(spell, 1, { target_ids: ['a', 'b', 'a'] })
    expect(screen.getByText(/共掷一次 1d4\+1/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: '2 环法术，可用 1' }))
    fireEvent.click(screen.getByRole('option', { name: '选择 魔法飞弹' }))
    expect(screen.getByLabelText('第 4 枚飞弹目标')).toHaveValue('')
    expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled()
  })

  it('blocks an unavailable spell even with a valid focused target', async () => {
    const props = { quickPick: spell.name, playerId: 'p', selectedTarget: 'a', combat,
      slots: { '1st': 2 }, onCast: vi.fn(), onClose: vi.fn() }
    const view = render(<SpellModal {...props} spells={[spell]} />)
    await screen.findByLabelText('第 1 枚飞弹目标')
    expect(screen.getByRole('button', { name: /施放/ })).toBeEnabled()
    view.rerender(<SpellModal {...props} spells={[]} />)
    expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled()
  })
})
