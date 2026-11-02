import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ReadyAttackControl from '../ReadyAttackControl'

const actor = { class_resources: { maneuvers_known: ['precision'], superiority_dice_remaining: 2 } }

describe('Ready attack control', () => {
  it('offers temporary returns without inventing positions and rejects a departed or removed target', () => {
    const onReady = vi.fn()
    const combat = { entities: { hero: { name: '自己', hp_current: 10 },
      foe: { name: '守卫', hp_current: 20, banishment: { status: 'return_pending' } },
      gone: { name: '已离场访客', hp_current: 20, banishment: { status: 'departed' } },
      dead: { name: '倒下守卫', hp_current: 0 },
      unknown: { name: '位置不明', hp_current: 20 } }, entity_positions: { hero: { x: 0, y: 0 } } }
    const view = render(<ReadyAttackControl actor={actor} actorId="hero" combat={combat} onReady={onReady} />)
    const select = screen.getByRole('combobox', { name: '准备攻击目标' })
    expect(screen.getAllByRole('option')).toHaveLength(2)
    expect(screen.getByRole('button', { name: '准备攻击' })).toBeDisabled()
    fireEvent.change(select, { target: { value: 'foe' } })
    expect(screen.getByText(/可以等待这个目标返场/)).toBeVisible()
    fireEvent.click(screen.getByRole('button', { name: '准备攻击' }))
    expect(onReady).toHaveBeenCalledWith({ targetId: 'foe', isRanged: undefined, precision: false })
    view.rerender(<ReadyAttackControl actor={actor} actorId="hero" combat={{ ...combat,
      entities: { ...combat.entities, foe: { ...combat.entities.foe, banishment: { status: 'departed' } } } }} onReady={onReady} />)
    expect(select).toHaveValue('')
    expect(screen.getByRole('button', { name: '准备攻击' })).toBeDisabled()
    expect(onReady).toHaveBeenCalledTimes(1)
  })

  it('uses the current selected target but keeps the entire choice disabled while synchronization is blocked', () => {
    const onReady = vi.fn()
    const combat = { entities: { foe: { name: '守卫', hp_current: 20 } }, entity_positions: { foe: { x: 1, y: 0 } } }
    const view = render(<ReadyAttackControl actor={actor} actorId="hero" combat={combat} selectedTarget="foe" disabled onReady={onReady} />)
    expect(screen.getByRole('combobox', { name: '准备攻击目标' })).toHaveValue('foe')
    expect(screen.getByRole('combobox', { name: '准备攻击目标' })).toBeDisabled()
    expect(screen.getByRole('button', { name: '准备攻击' })).toBeDisabled()
    expect(onReady).not.toHaveBeenCalled()
    view.rerender(<ReadyAttackControl actor={actor} actorId="hero" combat={combat} selectedTarget="foe" onReady={onReady} />)
    fireEvent.change(screen.getByRole('combobox', { name: '准备攻击目标' }), { target: { value: '' } })
    expect(screen.getByRole('combobox', { name: '准备攻击目标' })).toHaveValue('')
    expect(screen.getByRole('button', { name: '准备攻击' })).toBeDisabled()
  })

  it('keeps Precision and Lunging mutually exclusive and rejects a stale ranged lunge', () => {
    const onReady = vi.fn()
    const fighter = { class_resources: { maneuvers_known: ['precision', 'lunging'], superiority_dice_remaining: 2 } }
    const view = render(<ReadyAttackControl actor={fighter} isRanged={false} onReady={onReady} />)
    fireEvent.click(screen.getByRole('checkbox', { name: '预用精准' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '预用突刺' }))
    expect(screen.getByRole('checkbox', { name: '预用精准' })).not.toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: '准备攻击' }))
    expect(onReady).toHaveBeenLastCalledWith({ isRanged: false, precision: false, attackManeuver: 'lunging' })
    view.rerender(<ReadyAttackControl actor={fighter} isRanged onReady={onReady} />)
    expect(screen.getByRole('checkbox', { name: '预用突刺' })).toBeDisabled()
    expect(screen.getByRole('checkbox', { name: '预用突刺' })).not.toBeChecked()
    fireEvent.click(screen.getByRole('button', { name: '准备攻击' }))
    expect(onReady).toHaveBeenLastCalledWith({ isRanged: true, precision: false })
  })
  it('explains the own-turn limit when restoring a held lunge', () => {
    render(<ReadyAttackControl actor={actor} ready={{ action_type: 'attack', attack_maneuver: 'lunging' }} />)
    expect(screen.getByRole('status')).toHaveTextContent('仅在自己回合触发时使用突刺')
  })
  it('restores the held attack and its maneuver from the server snapshot', () => {
    render(<ReadyAttackControl actor={actor} ready={{ action_type: 'attack', target_name: '兽人', attack_maneuver: 'precision' }} />)
    expect(screen.getByRole('status')).toHaveTextContent('已准备攻击：兽人')
    expect(screen.getByRole('status')).toHaveTextContent('触发时使用精准')
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
  })
  it('defaults to a normal attack and explicitly opts into precision', () => {
    const onReady = vi.fn()
    render(<ReadyAttackControl actor={actor} isRanged onReady={onReady} />)
    fireEvent.click(screen.getByRole('button', { name: '准备攻击' }))
    expect(onReady).toHaveBeenLastCalledWith({ isRanged: true, precision: false })
    fireEvent.click(screen.getByRole('checkbox', { name: '预用精准' }))
    fireEvent.click(screen.getByRole('button', { name: '准备攻击' }))
    expect(onReady).toHaveBeenLastCalledWith({ isRanged: true, precision: true })
  })
  it('does not keep a stale precision choice when the resource disappears', () => {
    const onReady = vi.fn()
    const { rerender } = render(<ReadyAttackControl actor={actor} onReady={onReady} />)
    fireEvent.click(screen.getByRole('checkbox'))
    rerender(<ReadyAttackControl actor={{ class_resources: { ...actor.class_resources, superiority_dice_remaining: 0 } }} onReady={onReady} />)
    expect(screen.getByRole('checkbox')).toBeDisabled()
    expect(screen.getByRole('checkbox')).not.toBeChecked()
    fireEvent.click(screen.getByRole('button'))
    expect(onReady).toHaveBeenLastCalledWith({ isRanged: undefined, precision: false })
  })
  it('hides unknown maneuvers and blocks an unavailable action', () => {
    const onReady = vi.fn()
    render(<ReadyAttackControl actor={{}} disabled onReady={onReady} />)
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button'))
    expect(onReady).not.toHaveBeenCalled()
  })
})
