import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import ManeuverModal from '../ManeuverModal'

describe('ManeuverModal', () => {
  it.each(['available', 'action', 'bonus', 'reaction'])('directs an explicit companion only with available action budgets (%s)', (used) => {
    const onUse = vi.fn()
    const combat = { turn_order: [{ character_id: 'hero' }, { character_id: 'ally' }],
      entities: { hero: { hp_current: 20 }, ally: { name: '同伴', hp_current: 20 } },
      turn_states: { hero: { action_used: used === 'action', bonus_action_used: used === 'bonus' },
        ally: { reaction_used: used === 'reaction' } } }
    render(<ManeuverModal known={['commanders']} diceType="d10" remaining={2} combat={combat}
      playerId="hero" selectedTarget="enemy" onUse={onUse} onClose={vi.fn()} />)
    const button = screen.getByRole('button', { name: /发动战技 指挥官突击/ })
    expect(button).toBeDisabled()
    fireEvent.change(screen.getByLabelText('指挥官突击的同伴'), { target: { value: 'ally' } })
    if (used === 'available') {
      expect(button).toBeEnabled()
      fireEvent.click(button)
      expect(onUse).toHaveBeenCalledWith('commanders', 'ally')
    } else expect(button).toBeDisabled()
  })
  it('keeps an unconscious but living creature as a feint target', () => {
    const combat = { turn_order: [{ character_id: 'hero' }, { character_id: 'dying' }, { character_id: 'corpse' }],
      entities: { hero: { hp_current: 20 }, dying: { hp_current: 0, death_saves: { failures: 1 } },
        corpse: { hp_current: 0, death_saves: { failures: 3 } } },
      entity_positions: { hero: { x: 5, y: 5 }, dying: { x: 6, y: 5 }, corpse: { x: 5, y: 6 } } }
    render(<ManeuverModal known={['feinting']} diceType="d8" remaining={1} combat={combat}
      playerId="hero" onUse={vi.fn()} onClose={vi.fn()} />)
    expect(screen.getAllByRole('option').map(option => option.value)).toEqual(['', 'dying'])
  })
  it.each([false, true])('offers a nearby living feint target and respects bonus action use (%s)', (bonusUsed) => {
    const onUse = vi.fn()
    const combat = {
      turn_order: ['hero', 'near', 'far', 'dead'].map(character_id => ({ character_id, is_enemy: character_id !== 'hero' })),
      entities: Object.fromEntries(['hero', 'near', 'far', 'dead'].map(id => [id, { name: id, hp_current: id === 'dead' ? 0 : 20 }])),
      entity_positions: { hero: { x: 5, y: 5 }, near: { x: 6, y: 6 }, far: { x: 7, y: 5 }, dead: { x: 5, y: 6 } },
      turn_states: { hero: { bonus_action_used: bonusUsed } },
    }
    render(<ManeuverModal known={['feinting']} diceType="d10" remaining={2} combat={combat}
      playerId="hero" selectedTarget="far" onUse={onUse} onClose={vi.fn()} />)
    const button = screen.getByRole('button', { name: /发动战技 佯攻/ })
    expect(button).toBeDisabled()
    expect(screen.getAllByRole('option').map(option => option.value)).toEqual(['', 'near'])
    fireEvent.change(screen.getByLabelText('佯攻的目标'), { target: { value: 'near' } })
    expect(button.disabled).toBe(bonusUsed)
    fireEvent.click(button)
    if (bonusUsed) expect(onUse).not.toHaveBeenCalled()
    else expect(onUse).toHaveBeenCalledExactlyOnceWith('feinting', 'near')
  })
  it.each([['goading', '挑衅攻击'], ['menacing', '威吓攻击'], ['pushing', '推离攻击'], ['distracting', '扰乱攻击']])('offers %s at a weapon hit', (maneuver, label) => {
    const onUse = vi.fn()
    render(<ManeuverModal known={[maneuver]} diceType="d8" remaining={2} onUse={onUse} onClose={vi.fn()} />)
    const button = screen.getByRole('button', { name: new RegExp(`发动战技 ${label}`) })
    expect(button).toBeDisabled()
    fireEvent.click(button)
    expect(onUse).not.toHaveBeenCalled()
  })
  it('requires a living companion for Rally and sends its explicit target', () => {
    const onUse = vi.fn()
    const combat = { turn_order: [{ character_id: 'hero' }, { character_id: 'ally' },
      { character_id: 'down' }, { character_id: 'enemy', is_enemy: true }], entities: {
      hero: { name: 'Fighter', hp_current: 10 }, ally: { name: 'Wizard', hp_current: 10 },
      down: { name: 'Down', hp_current: 0 }, enemy: { name: 'Goblin', hp_current: 10 } } }
    render(<ManeuverModal known={['rally']} diceType="d8" remaining={2} onUse={onUse} onClose={vi.fn()}
      combat={combat} playerId="hero" selectedTarget="enemy" />)
    const button = screen.getByRole('button', { name: /发动战技 振奋/ })
    expect(button).toBeDisabled()
    expect(screen.getAllByRole('option')).toHaveLength(2)
    fireEvent.change(screen.getByLabelText('振奋的同伴'), { target: { value: 'ally' } })
    fireEvent.click(button)
    expect(onUse).toHaveBeenCalledWith('rally', 'ally')
  })
  it('requires an attack target before declaring Precision or Lunging', () => {
    const onUse = vi.fn()
    render(<ManeuverModal diceType="d8" remaining={3} onUse={onUse} onClose={vi.fn()} />)
    const precision = screen.getByRole('button', { name: /发动战技 精准攻击/ })
    expect(precision).toBeDisabled()
    expect(precision.title).toContain('攻击')
    fireEvent.click(precision)
    expect(onUse).not.toHaveBeenCalled()
    expect(screen.getByRole('button', { name: /发动战技 突刺攻击/ })).toBeDisabled()
  })
  it.each(['精准攻击', '突刺攻击'])('offers %s as one declared attack against the selected target', (name) => {
    const onUse = vi.fn()
    render(<ManeuverModal diceType="d8" remaining={3} selectedTarget="enemy" onUse={onUse} onClose={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: new RegExp(`发动战技 ${name}`) }))
    expect(onUse).toHaveBeenCalledExactlyOnceWith(name === '精准攻击' ? 'precision' : 'lunging')
  })
  it('uses a selected maneuver when superiority dice remain', () => {
    const onUse = vi.fn()
    const onClose = vi.fn()

    render(
      <ManeuverModal
        diceType="d8"
        remaining={1}
        onUse={onUse}
        onClose={onClose}
      />,
    )

    const dialog = screen.getByRole('dialog', { name: '战技选择' })
    expect(dialog).toHaveClass('maneuver-modal-dialog')
    expect(within(dialog).getByText('优越骰: d8 × 1')).toHaveClass('maneuver-modal-meta')
    const list = within(dialog).getByRole('list', { name: '可用战技' })
    expect(within(list).getAllByRole('listitem').length).toBeGreaterThan(1)
    const trip = within(list).getByRole('button', { name: /发动战技 绊摔/ })
    expect(trip).toHaveClass('maneuver-modal-action')

    fireEvent.click(trip)

    expect(trip).toBeDisabled()
    expect(onUse).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })

  it('closes when the backdrop is clicked', () => {
    const onClose = vi.fn()
    render(
      <ManeuverModal
        diceType="d10"
        remaining={2}
        onUse={vi.fn()}
        onClose={onClose}
      />,
    )

    fireEvent.click(screen.getByRole('dialog', { name: '战技选择' }).parentElement)
    expect(onClose).toHaveBeenCalledTimes(1)
  })

  it('disables maneuver buttons and explains why when no superiority dice remain', () => {
    const onUse = vi.fn()
    const onClose = vi.fn()

    render(
      <ManeuverModal
        diceType="d8"
        remaining={0}
        onUse={onUse}
        onClose={onClose}
      />,
    )

    const dialog = screen.getByRole('dialog', { name: '战技选择' })
    const list = within(dialog).getByRole('list', { name: '可用战技' })
    const trip = within(list).getByRole('button', { name: /发动战技 绊摔/ })
    expect(trip).toBeDisabled()
    expect(trip).toHaveAttribute('title', '没有可用优越骰')
    expect(within(dialog).getByRole('status')).toHaveTextContent('没有可用优越骰，无法发动战技。')
    expect(within(dialog).getByRole('button', { name: '取消' })).toHaveClass('maneuver-modal-cancel')

    fireEvent.click(trip)
    expect(onUse).not.toHaveBeenCalled()
    expect(onClose).not.toHaveBeenCalled()
  })
})
