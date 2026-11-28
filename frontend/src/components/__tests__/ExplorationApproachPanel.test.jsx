import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import ExplorationApproachPanel from '../ExplorationApproachPanel'
import { gameApi } from '../../api/client'

vi.mock('../../api/client', () => ({ gameApi: {
  approachView: vi.fn(), approachTarget: vi.fn(), recoverApproach: vi.fn(), pendingApproach: vi.fn(),
} }))
const target = { kind: 'world', id: 'lamp' }
const initial = { available: true, character_id: 'hero', session_revision: 0, mode: 'walk',
  targets: [{ target, name: '铜灯', within_touch: false, distance_feet: 30, movement_cost_feet: 30, reaches_this_step: false }] }
const props = { sessionId: 'save', characterId: 'hero', userId: 'user', revision: 0 }
beforeEach(() => { vi.resetAllMocks(); gameApi.approachView.mockResolvedValue(initial) })
async function open() { fireEvent.click(await screen.findByText('场景走位 · 靠近物件与同伴')) }

it('collects a touched fragment as a separate intent even when walking is unavailable', async () => {
  gameApi.approachView.mockResolvedValue({ ...initial, disabled_reason: '当前速度为零', targets: [
    { ...initial.targets[0], within_touch: true, is_loose_part: true, collect_disabled_reason: null },
  ] })
  gameApi.approachTarget.mockResolvedValue({ view: { ...initial, targets: [] }, result: { narration:'部件已收进背包', elapsed_seconds:6 } })
  render(<ExplorationApproachPanel {...props} />)
  await open()
  fireEvent.click(screen.getByRole('button', { name:'拾取铜灯' }))
  await waitFor(() => expect(gameApi.approachTarget).toHaveBeenCalledWith('save','hero','user',target,'walk','collect_part'))
  expect(await screen.findByText(/部件已收进背包/)).toBeVisible()
})
it('shows pickup recovery without submitting automatically on reload', async () => {
  gameApi.pendingApproach.mockReturnValue(JSON.stringify({ operation:'collect_part' }))
  gameApi.recoverApproach.mockResolvedValue({ view:initial })
  render(<ExplorationApproachPanel {...props} />)
  const recover = await screen.findByRole('button',{name:'取回拾取结果'})
  expect(gameApi.recoverApproach).not.toHaveBeenCalled()
  fireEvent.click(recover)
  await waitFor(() => expect(gameApi.recoverApproach).toHaveBeenCalledOnce())
})
it('requires approaching a distant fragment before collection', async () => {
  gameApi.approachView.mockResolvedValue({ ...initial, targets:[{...initial.targets[0],is_loose_part:true,collect_disabled_reason:'请先靠近'}] })
  render(<ExplorationApproachPanel {...props} />)
  await open()
  expect(screen.getByRole('button',{name:'拾取铜灯'})).toBeDisabled()
  expect(screen.getByRole('button',{name:'靠近铜灯'})).toBeEnabled()
})

it('mounts read-only, shows the actual cost, moves selected target and refreshes', async () => {
  const changed = vi.fn()
  gameApi.approachTarget.mockResolvedValue({ view: { ...initial, session_revision: 1 }, result: { narration: '向铜灯靠近了30尺。', elapsed_seconds: 6 } })
  render(<ExplorationApproachPanel {...props} onChanged={changed} />)
  await open()
  expect(gameApi.approachTarget).not.toHaveBeenCalled()
  expect(screen.getByText(/本次前进 30 尺/)).toBeVisible()
  fireEvent.click(screen.getByRole('button', { name: '靠近铜灯' }))
  await waitFor(() => expect(gameApi.approachTarget).toHaveBeenCalledWith('save', 'hero', 'user', target, 'walk'))
  expect(await screen.findByText(/向铜灯靠近了30尺/)).toBeVisible()
  expect(changed).toHaveBeenCalledTimes(1)
})
it('keeps manual original-result recovery and prevents new movement', async () => {
  gameApi.pendingApproach.mockReturnValue('original')
  gameApi.recoverApproach.mockResolvedValue({ view: initial })
  render(<ExplorationApproachPanel {...props} />)
  expect(await screen.findByRole('button', { name: '靠近铜灯' })).toBeDisabled()
  expect(gameApi.recoverApproach).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '取回移动结果' }))
  await waitFor(() => expect(gameApi.recoverApproach).toHaveBeenCalledWith('save', 'hero', 'user'))
})
it('switches crawling only after its fresh preview and shows continuing-cast warning', async () => {
  gameApi.approachView.mockResolvedValue({ ...initial, continuing_cast: true })
  render(<ExplorationApproachPanel {...props} />)
  await open()
  expect(screen.getByText(/移动时继续原施法/)).toBeVisible()
  gameApi.approachView.mockResolvedValue({ ...initial, mode: 'crawl' })
  fireEvent.change(screen.getByRole('combobox'), { target: { value: 'crawl' } })
  await waitFor(() => expect(gameApi.approachView).toHaveBeenLastCalledWith('save', 'hero', 'crawl', 0))
  expect(screen.getByText(/匍匐每尺多消耗/)).toBeVisible()
})
it('shows a stand-only interval, pagination and blocked routes', async () => {
  gameApi.approachView.mockResolvedValue({ ...initial, stands_up: true, next_offset: 50,
    targets: [{ ...initial.targets[0], distance_feet: 0, movement_cost_feet: 7.5 }] })
  render(<ExplorationApproachPanel {...props} />)
  await open()
  expect(screen.getByRole('button', { name: '靠近铜灯' })).toHaveTextContent('先起身（6 秒）')
  gameApi.approachView.mockResolvedValue({ ...initial, targets: [{ ...initial.targets[0], blocked_reason: '没有可行路线' }] })
  fireEvent.click(screen.getByRole('button', { name: '下一页目标' }))
  await waitFor(() => expect(screen.getByRole('button', { name: '靠近铜灯' })).toBeDisabled())
  expect(gameApi.approachView).toHaveBeenLastCalledWith('save', 'hero', 'walk', 50)
})
it('does not retain private targets after permission is lost', async () => {
  const panel = render(<ExplorationApproachPanel {...props} />)
  await open()
  gameApi.approachView.mockRejectedValue(Object.assign(new Error('控制权已变化'), { status: 403 }))
  panel.rerender(<ExplorationApproachPanel {...props} revision={1} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('控制权已变化')
  expect(screen.queryByText('铜灯')).not.toBeInTheDocument()
})


it('offers contact Wake for a known sleeper and recovers the original operation', async () => {
  gameApi.pendingApproach.mockReturnValue(JSON.stringify({ operation: 'wake' }))
  gameApi.approachView.mockResolvedValue({ ...initial, targets: [
    { ...initial.targets[0], within_touch: true, is_magically_asleep: true },
  ] })
  gameApi.recoverApproach.mockImplementation(async () => {
    gameApi.pendingApproach.mockReturnValue(null)
    return { view: { ...initial, targets: [] }, result: { narration: '已唤醒铜灯', elapsed_seconds: 6 } }
  })
  render(<ExplorationApproachPanel {...props} />)
  const retry = await screen.findByRole('button', { name: '取回唤醒结果' })
  expect(screen.getByRole('button', { name: '唤醒铜灯' })).toBeDisabled()
  expect(gameApi.recoverApproach).not.toHaveBeenCalled()
  fireEvent.click(retry)
  expect(await screen.findByText(/已唤醒铜灯/)).toBeVisible()
  expect(gameApi.recoverApproach).toHaveBeenCalledOnce()
})



it('routes a visible ground item through contact pickup and the shared recovery action', async () => {
  const ground = { kind:'ground',id:'ground-1' }
  gameApi.approachView.mockResolvedValue({ ...initial, targets:[{
    ...initial.targets[0], name:'Dagger', target:ground, within_touch:true,
  }] })
  gameApi.approachTarget.mockResolvedValue({ view:{...initial,targets:[]},
    result:{narration:'已经拾起Dagger。',elapsed_seconds:6} })
  render(<ExplorationApproachPanel {...props} />)
  await open()
  fireEvent.click(screen.getByRole('button',{name:'拾取Dagger'}))
  await waitFor(() => expect(gameApi.approachTarget)
    .toHaveBeenCalledWith('save','hero','user',ground,'walk','collect_ground'))
  expect(await screen.findByText(/已经拾起Dagger/)).toBeVisible()
  expect(screen.queryByRole('button',{name:'拾取Dagger'})).not.toBeInTheDocument()
})

it('shows the original recovery button for a saved ground pickup', async () => {
  gameApi.pendingApproach.mockReturnValue(JSON.stringify({operation:'collect_ground'}))
  gameApi.recoverApproach.mockResolvedValue({view:initial})
  render(<ExplorationApproachPanel {...props} />)
  const retry=await screen.findByRole('button',{name:'取回拾取结果'})
  expect(gameApi.recoverApproach).not.toHaveBeenCalled()
  fireEvent.click(retry)
  await waitFor(() => expect(gameApi.recoverApproach).toHaveBeenCalledWith('save','hero','user'))
})
