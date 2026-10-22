import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import BattleMasterObservationPanel from '../BattleMasterObservationPanel'
import { charactersApi } from '../../../api/client'

vi.mock('../../../api/client', () => ({ charactersApi: { observationOptions: vi.fn() } }))
const character = { id: 'fighter', session_id: 'campaign', command_context: { expected_session_revision: 1 } }
const options = { targets: [{ id: 'world:guard', name: '守卫', methods: ['observe', 'interact'] }],
  characteristics: [{ id: 'str', label: '力量' }, { id: 'ac', label: '护甲等级' }, { id: 'dex', label: '敏捷' }],
  reports: [{ id: 'report', text: '守卫：力量高于你。', minute: 5 }] }

describe('Battle Master observation', () => {
  beforeEach(() => { vi.clearAllMocks(); charactersApi.observationOptions.mockResolvedValue(options) })

  it('requires an explicit target and exactly two traits, then submits the selected method', async () => {
    const onObserve = vi.fn()
    render(<BattleMasterObservationPanel character={character} onObserve={onObserve} />)
    const button = await screen.findByRole('button', { name: '花费1分钟了解目标' })
    expect(button).toBeDisabled()
    fireEvent.change(screen.getByRole('combobox', { name: '了解敌人的目标' }), { target: { value: 'world:guard' } })
    fireEvent.click(screen.getByRole('checkbox', { name: '力量' }))
    expect(button).toBeDisabled()
    fireEvent.click(screen.getByRole('checkbox', { name: '护甲等级' }))
    expect(screen.getByRole('checkbox', { name: '敏捷' })).toBeDisabled()
    fireEvent.change(screen.getByRole('combobox', { name: '了解敌人的方式' }), { target: { value: 'interact' } })
    fireEvent.click(button)
    expect(onObserve).toHaveBeenCalledWith({ target_id: 'world:guard', characteristics: ['str', 'ac'], method: 'interact' })
    expect(screen.getByLabelText('我的观察记录')).toHaveTextContent('守卫：力量高于你。')
    expect(screen.getByLabelText('我的观察记录')).toHaveTextContent('第5分钟')
  })

  it('disables an inaccessible observation method and recovers reports on a revised snapshot', async () => {
    charactersApi.observationOptions.mockResolvedValue({ ...options, targets: [{ ...options.targets[0], methods: ['interact'] }] })
    const { rerender } = render(<BattleMasterObservationPanel character={character} onObserve={vi.fn()} />)
    await screen.findByRole('checkbox', { name: '力量' })
    fireEvent.change(screen.getByRole('combobox', { name: '了解敌人的目标' }), { target: { value: 'world:guard' } })
    fireEvent.click(screen.getByRole('checkbox', { name: '力量' }))
    fireEvent.click(screen.getByRole('checkbox', { name: '护甲等级' }))
    expect(screen.getByRole('button', { name: '花费1分钟了解目标' })).toBeDisabled()
    fireEvent.change(screen.getByRole('combobox', { name: '了解敌人的方式' }), { target: { value: 'interact' } })
    expect(screen.getByRole('button', { name: '花费1分钟了解目标' })).toBeEnabled()
    rerender(<BattleMasterObservationPanel character={{ ...character, command_context: { expected_session_revision: 2 } }} onObserve={vi.fn()} busy />)
    await waitFor(() => expect(charactersApi.observationOptions).toHaveBeenCalledTimes(2))
    expect(await screen.findByRole('button', { name: '正在确认观察结果…' })).toBeDisabled()
  })

  it('does not load targets in combat or without a campaign', () => {
    const { rerender } = render(<BattleMasterObservationPanel character={character} disabled />)
    expect(screen.getByText('战斗结束后可使用了解敌人。')).toBeInTheDocument()
    expect(charactersApi.observationOptions).not.toHaveBeenCalled()
    rerender(<BattleMasterObservationPanel character={{ ...character, session_id: null }} />)
    expect(screen.getByText('进入战役后可观察身边的生物。')).toBeInTheDocument()
    expect(charactersApi.observationOptions).not.toHaveBeenCalled()
  })

  it('offers retry after a target-list network failure without sending an observation', async () => {
    const onObserve = vi.fn()
    charactersApi.observationOptions.mockRejectedValueOnce(new Error('连接中断'))
    render(<BattleMasterObservationPanel character={character} onObserve={onObserve} />)
    expect(await screen.findByRole('alert')).toHaveTextContent('连接中断')
    fireEvent.click(screen.getByRole('button', { name: '刷新可观察目标' }))
    expect(await screen.findByRole('combobox', { name: '了解敌人的目标' })).toBeInTheDocument()
    expect(onObserve).not.toHaveBeenCalled()
  })
})
