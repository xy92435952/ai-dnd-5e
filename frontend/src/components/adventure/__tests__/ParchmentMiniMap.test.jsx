import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import ParchmentMiniMap from '../ParchmentMiniMap'

const graph = {
  current_location_id: 'gate',
  nodes: [
    { id: 'gate', name: '城门', fog_state: 'current', pins: {
      npcs: [{ id: 'a', name: '学徒' }], clues: [{ id: 'b', title: '断箭' }] } },
    ...['码头', '书塔', '客栈', '市集', '回廊'].map(name => ({ id: name, name, fog_state: 'frontier' })),
    { id: '私室', name: '私室' },
  ],
  edges: [
    { from: '回廊', to: 'gate', one_way: true }, { from: 'gate', to: '私室' },
    { from: 'gate', to: '码头' }, { from: 'gate', to: '书塔', dc: 10 },
    { from: 'gate', to: '客栈' }, { from: 'gate', to: '市集' },
  ],
}

describe('探索小地图', () => {
  it('展示图钉与进度，排除反向单行路、隐藏房间，并只显示三个出口', () => {
    const open = vi.fn(), travel = vi.fn()
    render(<ParchmentMiniMap graph={graph} onOpen={open} onTravel={travel} />)
    expect(screen.getByText('已踏足 1/6')).toBeInTheDocument()
    expect(screen.getByText('人物 1')).toHaveAttribute('title', '学徒')
    expect(screen.getByText('线索 1')).toHaveAttribute('title', '断箭')
    expect(screen.getAllByRole('button', { name: /前往/ })).toHaveLength(3)
    expect(screen.queryByText(/市集|私室|回廊/)).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '前往「码头」' }))
    fireEvent.click(screen.getByRole('button', { name: '尝试打通前往「书塔」的通路' }))
    expect(travel.mock.calls).toEqual([['前往「码头」'], ['尝试打通前往「书塔」的通路']])
    fireEvent.click(screen.getByText('展开羊皮全图'))
    expect(open).toHaveBeenCalledOnce()
  })

  it('只读时仍能查阅全图', () => {
    const travel = vi.fn()
    render(<ParchmentMiniMap graph={graph} blockedReason="请先完成检定" onTravel={travel} />)
    const button = screen.getByRole('button', { name: '前往「码头」' })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', '请先完成检定')
    fireEvent.click(button)
    expect(travel).not.toHaveBeenCalled()
    expect(screen.getByText('展开羊皮全图')).toBeEnabled()
  })
})
