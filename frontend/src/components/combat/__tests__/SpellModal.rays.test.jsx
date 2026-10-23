import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import SpellModal from '../SpellModal'

const spell = { name: '灼热射线', name_en: 'Scorching Ray', level: 2, type: 'damage',
  damage_dice: '2d6', casting_time: 'action', range: 24 }
const combat = { entities: { p: { id: 'p', name: '施法者', hp_current: 20 },
  a: { id: 'a', name: '敌人甲', hp_current: 30, is_enemy: true },
  b: { id: 'b', name: '敌人乙', hp_current: 30, is_enemy: true } },
  entity_positions: { p: { x: 1, y: 1 }, a: { x: 5, y: 1 }, b: { x: 6, y: 1 } } }

describe('Scorching Ray allocation', () => {
  it('defaults to choosing only the first ray before seeing its result', async () => {
    const cast = vi.fn()
    render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p"
      combat={combat} slots={{ '2nd': 2 }} onCast={cast} onClose={vi.fn()} />)
    await screen.findByLabelText('第 1 束目标')
    expect(screen.getByLabelText('射线目标方式')).toHaveValue('sequential')
    expect(screen.queryByLabelText('第 2 束目标')).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled()
    fireEvent.change(screen.getByLabelText('第 1 束目标'), { target: { value: 'a' } })
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))
    expect(cast).toHaveBeenCalledWith(spell, 2, { target_ids: ['a'], ray_targeting: 'sequential' })
  })
  it('readies the selected level at a moving target without casting or using the immediate allocation', async () => {
    const ready = vi.fn(), cast = vi.fn()
    const far = { ...combat, entity_positions: { ...combat.entity_positions, a: { x: 30, y: 1 } } }
    render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p" selectedTarget="a"
      combat={far} slots={{ '2nd': 2, '3rd': 1 }} onCast={cast} onReady={ready} onClose={vi.fn()} />)
    await screen.findByRole('button', { name: '准备【灼热射线】' })
    expect(screen.getByRole('button', { name: '施放【灼热射线】' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '准备【灼热射线】' })).toBeEnabled()
    expect(screen.getByText(/射程在释放时检查/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: '3 环法术，可用 1' }))
    fireEvent.click(screen.getByRole('option', { name: '选择 灼热射线' }))
    fireEvent.click(screen.getByRole('button', { name: '准备【灼热射线】' }))
    expect(ready).toHaveBeenCalledWith(spell, 3, 'a', { ray_targeting: 'sequential' })
    expect(cast).not.toHaveBeenCalled()
    expect(screen.getByText(/剩余 3 束可逐束另选目标/)).toBeInTheDocument()
  })

  it('preserves order and duplicate targets', async () => {
    const cast = vi.fn()
    render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p" selectedTarget="a"
      combat={combat} slots={{ '2nd': 2, '3rd': 1 }} onCast={cast} onClose={vi.fn()} />)
    fireEvent.change(await screen.findByLabelText('射线目标方式'), { target: { value: 'planned' } })
    fireEvent.change(screen.getByRole('combobox', { name: '第 2 束目标' }), { target: { value: 'b' } })
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))
    expect(cast).toHaveBeenCalledWith(spell, 2, { target_ids: ['a', 'b', 'a'], ray_targeting: 'planned' })
    expect(screen.getByText(/后续射线仍射向原定目标/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('tab', { name: '3 环法术，可用 1' }))
    fireEvent.click(screen.getByRole('option', { name: '选择 灼热射线' }))
    expect(screen.getByRole('combobox', { name: '第 4 束目标' })).toHaveValue('a')
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))
    expect(cast).toHaveBeenLastCalledWith(spell, 3, { target_ids: ['a', 'a', 'a', 'a'], ray_targeting: 'planned' })
  })

  it('works without a board selection and blocks missing or out-of-range rays', async () => {
    const cast = vi.fn()
    const far = { ...combat, entity_positions: { ...combat.entity_positions, b: { x: 30, y: 1 } } }
    render(<SpellModal spells={[spell]} quickPick={spell.name} playerId="p"
      combat={far} slots={{ '2nd': 2 }} onCast={cast} onClose={vi.fn()} />)
    fireEvent.change(await screen.findByLabelText('射线目标方式'), { target: { value: 'planned' } })
    expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled()
    for (const index of [1, 2, 3]) fireEvent.change(screen.getByRole('combobox', { name: `第 ${index} 束目标` }),
      { target: { value: index === 2 ? 'b' : 'a' } })
    expect(screen.getByRole('button', { name: /施放/ })).toBeDisabled()
    expect(screen.getByText(/第 2 束：目标超出/)).toBeInTheDocument()
    fireEvent.change(screen.getByRole('combobox', { name: '第 2 束目标' }), { target: { value: 'a' } })
    expect(screen.getByRole('button', { name: /施放/ })).toBeEnabled()
    fireEvent.click(screen.getByRole('button', { name: /施放/ }))
    expect(cast).toHaveBeenCalledWith(spell, 2, { target_ids: ['a', 'a', 'a'], ray_targeting: 'planned' })
  })
})
