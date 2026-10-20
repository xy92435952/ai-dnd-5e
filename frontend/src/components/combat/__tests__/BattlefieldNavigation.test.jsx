import { it, expect, vi } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import CombatStage from '../CombatStage'

it('locates a distant target, pans within bounds, restores zoom, and keeps movement coordinates unchanged', () => {
  const onMoveTo = vi.fn()
  const { container } = render(<CombatStage viewWidth={4} viewHeight={4} cam={{x0:0,y0:0}} gridWidth={20} gridHeight={12}
    walls={new Set()} hazards={new Set()} threatCells={new Set()} aoeCells={{ring:new Set()}}
    entityPositions={{hero:{x:1,y:1},enemy:{x:19,y:11}}} entities={{hero:{name:'英雄'},enemy:{name:'远处怪物',is_enemy:true}}}
    playerId="hero" currentTurnCharacterId="hero" selectedTarget="enemy" floats={[]} moveMode onMoveTo={onMoveTo} />)
  expect(container.querySelector('[data-grid-key="19_11"]')).toBeNull()
  fireEvent.click(screen.getByRole('button',{name:'定位目标'}))
  expect(container.querySelector('[data-grid-key="19_11"]')).toBeInTheDocument()
  expect(screen.getByRole('button',{name:'向右查看战场'})).toBeDisabled()
  fireEvent.click(screen.getByRole('button',{name:'放大战场'}))
  expect(screen.getByLabelText('战场缩放')).toHaveTextContent('120%')
  fireEvent.click(screen.getByRole('button',{name:'恢复视野'}))
  expect(screen.getByLabelText('战场缩放')).toHaveTextContent('100%')
  fireEvent.click(container.querySelector('[data-grid-key="2_1"]'))
  expect(onMoveTo).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', {name:'确认移动'}))
  expect(onMoveTo).toHaveBeenCalledWith(2,1)
})
