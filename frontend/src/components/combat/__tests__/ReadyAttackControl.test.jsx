import { fireEvent, render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'
import ReadyAttackControl from '../ReadyAttackControl'

const actor = { class_resources: { maneuvers_known: ['precision'], superiority_dice_remaining: 2 } }

describe('Ready attack control', () => {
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
