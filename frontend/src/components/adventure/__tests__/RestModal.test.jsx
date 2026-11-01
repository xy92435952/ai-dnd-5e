import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, within } from '@testing-library/react'
import RestModal from '../RestModal'

describe('RestModal', () => {
  it.each(['active', 'return_pending', 'departed', 'elsewhere'])('excludes %s members from recovery and dice while keeping their absence visible', status => {
    const onRest = vi.fn()
    const present = { id: 'here', name: 'Here', level: 3, hp_current: 20, hp_max: 20 }
    const away = { id: 'away', name: 'Away', level: 3, hp_current: 2, hp_max: 20,
      spell_slots: { '1st': 0 }, derived: { spell_slots_max: { '1st': 2 } },
      ...(status === 'elsewhere' ? { presence: { present: false, status, reason: null } }
        : { class_resources: { [status === 'departed' ? 'world_presence' : 'banishment']: { status } } }) }
    const props = { party: [present, away], onRest, onClose: vi.fn() }
    const { rerender } = render(<RestModal {...props} />)
    expect(screen.getByLabelText('未参与休息的队员')).toHaveTextContent('Away')
    expect(screen.getByLabelText('未参与休息的队员')).toHaveTextContent('持续效果仍随时间经过')
    expect(screen.getByLabelText('休息前队伍状态预览')).not.toHaveTextContent('Away')
    expect(screen.getByLabelText('长休（8小时）预览摘要')).toHaveTextContent('0 人回血')
    expect(screen.getByLabelText('长休（8小时）预览摘要')).toHaveTextContent('0 人回法术位')
    fireEvent.click(screen.getByRole('button', { name: '执行长休' }))
    expect(onRest).toHaveBeenCalledWith('long', {})
    fireEvent.click(screen.getByRole('button', { name: '选择短休（1小时）' }))
    expect(screen.queryByLabelText('Away 消耗生命骰')).not.toBeInTheDocument()
    rerender(<RestModal {...props} hitDiceWindow={{ rest_id: 'rest', character_ids: ['here', 'away'] }} />)
    expect(screen.queryByRole('button', { name: 'Away 再消耗一颗生命骰' })).not.toBeInTheDocument()
    rerender(<RestModal {...props} party={[away]} />)
    expect(screen.getByRole('button', { name: '执行短休' })).toBeDisabled()
  })

  it.each(['banishment', 'elsewhere'])('drops a previously selected die allocation when its owner leaves via %s', kind => {
    const onRest = vi.fn()
    const party = [{ id: 'here', name: 'Here', level: 3, hp_current: 4, hp_max: 20 },
      { id: 'away', name: 'Away', level: 3, hp_current: 2, hp_max: 20 }]
    const { rerender } = render(<RestModal party={party} onRest={onRest} onClose={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: '选择短休（1小时）' }))
    fireEvent.change(screen.getByLabelText('Away 消耗生命骰'), { target: { value: '2' } })
    const absence = kind === 'banishment' ? { class_resources: { world_presence: { status: 'departed' } } }
      : { presence: { present: false, status: 'elsewhere' } }
    rerender(<RestModal party={[party[0], { ...party[1], ...absence }]}
      onRest={onRest} onClose={vi.fn()} />)
    fireEvent.click(screen.getByRole('button', { name: '执行短休' }))
    expect(onRest).toHaveBeenCalledWith('short', { hit_dice: {} })
  })

  it('explains a long-rest cooldown before a request can be submitted', () => {
    const onRest = vi.fn()
    render(<RestModal party={[{ id: 'hero', name: 'Hero', hp_current: 4, hp_max: 20, level: 2 }]}
      worldState={{ clock: { elapsed_minutes: 540, last_long_rest_started: { hero: 0 } } }} onRest={onRest} onClose={vi.fn()} />)
    expect(screen.getByLabelText('休息资格')).toHaveTextContent('900 分钟')
    const submit = screen.getByRole('button', { name: '执行长休' })
    expect(submit).toBeDisabled()
    fireEvent.click(submit)
    expect(onRest).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: '选择短休（1小时）' }))
    expect(screen.getByRole('button', { name: '执行短休' })).toBeEnabled()
  })
  it('continues an already completed short rest one die at a time', () => {
    const onSpendHitDie = vi.fn()
    render(<RestModal party={[{ id: 'mine', name: 'Mine', level: 3, hp_current: 2, hp_max: 20, hit_dice_remaining: 2 }]}
      hitDiceWindow={{ rest_id: 'short-1', character_ids: ['mine'] }} onSpendHitDie={onSpendHitDie} onRest={vi.fn()} onClose={vi.fn()} />)
    expect(screen.queryByRole('button', { name: '执行短休' })).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Mine 再消耗一颗生命骰' }))
    expect(onSpendHitDie).toHaveBeenCalledWith('short-1', 'mine')
  })

  it('lets a player choose only their own dice and sends the shared proposal identity', () => {
    const onRest = vi.fn()
    render(<RestModal party={[
      { id: 'mine', name: 'Mine', level: 3, hp_current: 2, hp_max: 20, hit_dice_remaining: 2 },
      { id: 'other', name: 'Other', level: 3, hp_current: 2, hp_max: 20, hit_dice_remaining: 2 },
    ]} controlledIds={['mine']} pendingRest={{ id: 'agreed-rest', rest_type: 'short', accepted_user_ids: ['other'], required_user_ids: ['me', 'other'] }} onRest={onRest} onClose={vi.fn()} />)
    fireEvent.change(screen.getByLabelText('Mine 消耗生命骰'), { target: { value: '2' } })
    expect(screen.queryByLabelText('Other 消耗生命骰')).not.toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '执行短休' }))
    expect(onRest).toHaveBeenCalledWith('short', { proposal_id: 'agreed-rest', hit_dice: { mine: 2 } })
    fireEvent.click(screen.getByText('取消队伍提议'))
    expect(onRest).toHaveBeenCalledWith('short', { proposal_id: 'agreed-rest', decision: 'cancel' })
  })

  it('shows party rest impact before confirming a long rest', () => {
    const onRest = vi.fn()
    const onClose = vi.fn()
    render(
      <RestModal
        party={[{
          id: 'hero-1',
          name: 'Aria',
          char_class: 'Wizard',
          level: 4,
          hp_current: 5,
          hp_max: 18,
          hit_dice_remaining: 1,
          spell_slots: { '1st': 0 },
          derived: { spell_slots_max: { '1st': 3 } },
          conditions: ['poisoned'],
          condition_durations: { poisoned: 10 },
          death_saves: { failures: 1 },
        }]}
        onRest={onRest}
        onClose={onClose}
      />,
    )

    expect(screen.getByText(/确认前预览/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: '关闭休息面板' }))
    expect(onClose).toHaveBeenCalledTimes(1)

    const status = screen.getByRole('status')
    expect(status).toHaveAttribute('aria-live', 'polite')
    expect(within(status).getByText('当前选择')).toBeInTheDocument()
    expect(within(status).getByText('长休')).toBeInTheDocument()
    expect(within(status).getByText('1 名角色预览')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '选择长休（8小时）' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByRole('button', { name: '选择短休（1小时）' })).toHaveAttribute('aria-pressed', 'false')

    const preview = screen.getByLabelText('休息前队伍状态预览')
    expect(within(preview).getByText('Aria')).toBeInTheDocument()
    expect(within(preview).getByText('HP 5/18')).toBeInTheDocument()
    const hpMeterFill = preview.querySelector('.rest-member-meter-fill')
    expect(hpMeterFill).toHaveStyle({ '--rest-member-hp-width': '27.77777777777778%' })
    expect(within(preview).getByText('生命骰 1/4')).toBeInTheDocument()
    expect(within(preview).getAllByText('法术位 1st+3').length).toBeGreaterThan(0)
    expect(within(preview).getByText('状态 poisoned')).toBeInTheDocument()
    expect(within(preview).getByText('HP 恢复到 18/18')).toBeInTheDocument()
    expect(within(preview).getByText('重置濒死豁免')).toBeInTheDocument()

    const actions = screen.getByRole('group', { name: '休息操作' })
    fireEvent.click(within(actions).getByRole('button', { name: '执行长休' }))
    expect(onRest).toHaveBeenCalledWith('long', {})
  })

  it('keeps short rest as an explicit confirmation and reports hit dice risk', () => {
    const onRest = vi.fn()
    const onClose = vi.fn()
    render(
      <RestModal
        party={[{
          id: 'fighter-1',
          name: 'Borin',
          char_class: 'Fighter',
          level: 2,
          hp_current: 3,
          hp_max: 14,
          hit_dice_remaining: 0,
        }]}
        onRest={onRest}
        onClose={onClose}
      />,
    )

    const shortSummary = screen.getByLabelText('短休（1小时）预览摘要')
    expect(within(shortSummary).getByText('1 人生命骰不足')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: '选择短休（1小时）' }))
    expect(onRest).not.toHaveBeenCalled()
    const status = screen.getByRole('status')
    expect(within(status).getByText('短休')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '选择长休（8小时）' })).toHaveAttribute('aria-pressed', 'false')
    expect(screen.getByRole('button', { name: '选择短休（1小时）' })).toHaveAttribute('aria-pressed', 'true')
    expect(screen.getByText('HP 缺 11，但生命骰不足')).toBeInTheDocument()

    const actions = screen.getByRole('group', { name: '休息操作' })
    fireEvent.click(within(actions).getByRole('button', { name: '执行短休' }))
    expect(onRest).toHaveBeenCalledWith('short', { hit_dice: {} })
    fireEvent.click(within(actions).getByRole('button', { name: '取消休息' }))
    expect(onClose).toHaveBeenCalledTimes(1)
  })
})
