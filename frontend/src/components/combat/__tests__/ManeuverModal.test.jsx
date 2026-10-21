import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import ManeuverModal from '../ManeuverModal'

describe('ManeuverModal', () => {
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
