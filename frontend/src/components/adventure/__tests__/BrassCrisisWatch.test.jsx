import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import BrassCrisisWatch from '../BrassCrisisWatch'

const watch = {
  elapsed_minutes: 1815, day_number: 2, phase_label: '破晓', rest_allowed: true, can_sleep: true,
  public_deadlines: [{ id: 'beacon', description: '灯塔将熄灭', remaining_minutes: 15, urgency: 'imminent' }],
}

describe('黄铜怀表', () => {
  it('按世界时钟转动，只展开公开事件和已知风险', () => {
    const { container } = render(<BrassCrisisWatch watch={watch}
      quest={{ failure_consequence: '船队将会迷航' }} clock={{ events: { dm: '暗线' } }} />)
    const button = screen.getByRole('button', { name: /第 2 日 · 破晓/ })
    expect(button).toHaveTextContent('历时 30 时 15 分')
    expect(button).toHaveTextContent('可扎营')
    expect(button).toHaveAttribute('data-urgency', 'imminent')
    expect(container.querySelector('path[transform="rotate(90)"]')).toBeInTheDocument()
    expect(container.querySelector('path[transform="rotate(187.5)"]')).toBeInTheDocument()
    expect(screen.queryByText('灯塔将熄灭')).not.toBeInTheDocument()
    fireEvent.click(button)
    const panel = screen.getByRole('region', { name: '公开危机倒计时' })
    expect(within(panel).getByText('剩余 15 分钟')).toBeInTheDocument()
    expect(panel).toHaveTextContent('灯塔将熄灭')
    expect(panel).toHaveTextContent('船队将会迷航')
    expect(panel).not.toHaveTextContent('暗线')
    fireEvent.keyDown(document, { key: 'Escape' })
    expect(button).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(button)
    fireEvent.click(button)
    expect(screen.queryByRole('region')).not.toBeInTheDocument()
  })

  it.each([
    [[], '', '', 'calm'], [[], '', '悬案', 'watchful'], [[{ remaining_minutes: 61 }], '', '', 'watchful'],
    [[{ remaining_minutes: 60 }], '', '', 'pressing'], [[], '紧张', '', 'pressing'],
    [[], '危急', '', 'imminent'],
  ])('综合公开期限、张力和任务风险 %j %s %s', (items, tension, failure, urgency) => {
    render(<BrassCrisisWatch watch={{ ...watch, public_deadlines: items, rest_allowed: false }}
      scene={{ tension }} quest={{ failure_consequence: failure }} />)
    expect(screen.getByRole('button')).toHaveAttribute('data-urgency', urgency)
    expect(screen.getByText('危机禁休')).toBeInTheDocument()
  })
})
