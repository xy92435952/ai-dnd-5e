import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import WorldBanishmentSiteReview from '../WorldBanishmentSiteReview'
import { gameApi } from '../../api/client'

vi.mock('../../api/client', () => ({ gameApi: { worldReturnSiteView: vi.fn(), reviewWorldReturnSite: vi.fn(), recoverWorldReturnSite: vi.fn() } }))
const view = { return_id: 'source', token: 'token', width: 3, height: 1, origin: { x: 2, y: 0 }, blocked: [{ x: 0, y: 0 }],
  occupants: [{ id: 'hero', name: '莱雅', previous_position: { x: 1, y: 0 } }] }
const props = { sessionId: 'save', userId: 'host', returnId: 'source', onClose: vi.fn() }
beforeEach(() => { vi.resetAllMocks(); gameApi.worldReturnSiteView.mockResolvedValue(view) })
it('requires an explicit opt-in for the private house rule without revealing any private roster', async () => {
  render(<WorldBanishmentSiteReview {...props} />)
  const choice = await screen.findByRole('checkbox', { name: '允许一次私有站位裁定（自订规则）' })
  expect(choice).not.toBeChecked()
  expect(screen.getByText(/旧站位已因旅行、世界事件等失效/)).toHaveTextContent('旧记录保留，本次结果永久保存，重试不重抽')
  expect(gameApi.reviewWorldReturnSite).not.toHaveBeenCalled()
  fireEvent.click(choice)
  fireEvent.click(screen.getByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.click(screen.getByRole('button', { name: '保存现场复核' }))
  await waitFor(() => expect(gameApi.reviewWorldReturnSite).toHaveBeenCalledWith('save', 'host', view,
    [{ id: 'hero', position: { x: 1, y: 0 }, confirmed: true }], undefined, true, false, null))
})
it('reads without submitting and requires explicit verification of stale positions', async () => {
  const completed = vi.fn()
  gameApi.reviewWorldReturnSite.mockResolvedValue({ message: '现场已复核' })
  render(<WorldBanishmentSiteReview {...props} onCompleted={completed} />)
  const save = await screen.findByRole('button', { name: '保存现场复核' })
  expect(save).toBeDisabled()
  expect(screen.getByRole('button', { name: '横1纵1，不可用' })).toBeDisabled()
  expect(gameApi.reviewWorldReturnSite).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.click(save)
  await waitFor(() => expect(completed).toHaveBeenCalledWith({ message: '现场已复核' }))
  expect(gameApi.reviewWorldReturnSite).toHaveBeenCalledWith('save', 'host', view,
    [{ id: 'hero', position: { x: 1, y: 0 }, confirmed: true }], undefined, false, false, null)
})
it('lets host explicitly confirm outside and requires recheck after coordinate changes', async () => {
  render(<WorldBanishmentSiteReview {...props} />)
  const save = await screen.findByRole('button', { name: '保存现场复核' })
  fireEvent.click(screen.getByRole('button', { name: '横3纵1，原返场起点' }))
  expect(save).toBeEnabled()
  fireEvent.change(screen.getByRole('spinbutton', { name: '莱雅横格号' }), { target: { value: 2 } })
  expect(save).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', { name: '范围外' }))
  expect(save).toBeDisabled()
  fireEvent.click(screen.getByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.click(save)
  await waitFor(() => expect(gameApi.reviewWorldReturnSite).toHaveBeenCalledWith('save', 'host', view,
    [{ id: 'hero', position: null, confirmed: true }], undefined, false, false, null))
})
it('only manually recovers pending original operation without a new GET or POST', async () => {
  gameApi.recoverWorldReturnSite.mockResolvedValue({ message: '原现场已确认' })
  render(<WorldBanishmentSiteReview {...props} pending="original" />)
  expect(gameApi.worldReturnSiteView).not.toHaveBeenCalled()
  expect(gameApi.recoverWorldReturnSite).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '取回现场复核结果' }))
  expect(await screen.findByText('原现场已确认')).toBeVisible()
  expect(gameApi.reviewWorldReturnSite).not.toHaveBeenCalled()
})
it('invalidates the editing form after stale context without automatic retry', async () => {
  gameApi.reviewWorldReturnSite.mockRejectedValue(Object.assign(new Error('场景已更新'), { status: 409 }))
  render(<WorldBanishmentSiteReview {...props} />)
  fireEvent.click(await screen.findByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.click(screen.getByRole('button', { name: '保存现场复核' }))
  expect(await screen.findByRole('alert')).toHaveTextContent('场景已更新')
  expect(screen.queryByRole('button', { name: '保存现场复核' })).not.toBeInTheDocument()
  expect(gameApi.reviewWorldReturnSite).toHaveBeenCalledOnce()
})
it('honors synchronization gate for edits and recovery', async () => {
  const panel = render(<WorldBanishmentSiteReview {...props} disabled />)
  expect(await screen.findByRole('checkbox', { name: '已核实莱雅的位置' })).toBeDisabled()
  panel.rerender(<WorldBanishmentSiteReview {...props} disabled pending="original" />)
  expect(screen.getByRole('button', { name: '取回现场复核结果' })).toBeDisabled()
})

it('explains an offboard legacy origin without clamping it or changing the board', async () => {
  const legacy = { ...view, origin: { x: 2, y: 12 } }
  gameApi.worldReturnSiteView.mockResolvedValue(legacy)
  render(<WorldBanishmentSiteReview {...props} />)
  expect(await screen.findByText(/旧记录的原返场起点位于图外（横3、纵13）/)).toBeVisible()
  expect(screen.queryByRole('button', { name: /原返场起点/ })).not.toBeInTheDocument()
  expect(screen.getAllByRole('button', { name: /^横\d+纵\d+/ })).toHaveLength(3)
  expect(gameApi.reviewWorldReturnSite).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.click(screen.getByRole('button', { name: '保存现场复核' }))
  await waitFor(() => expect(gameApi.reviewWorldReturnSite).toHaveBeenCalledWith('save', 'host', legacy,
    [{ id: 'hero', position: { x: 1, y: 0 }, confirmed: true }], undefined, false, false, null))
})

it('requires separate explicit consent to archive unidentified legacy occupancy', async () => {
  render(<WorldBanishmentSiteReview {...props} />)
  const repair = await screen.findByRole('checkbox', { name: '允许一次旧档占位修复（兼容规则）' })
  expect(repair).not.toBeChecked()
  expect(screen.getByRole('checkbox', { name: '允许一次私有站位裁定（自订规则）' })).not.toBeChecked()
  expect(screen.getByText(/无法恢复已丢失的身份/)).toBeVisible()
  expect(gameApi.reviewWorldReturnSite).not.toHaveBeenCalled()
  fireEvent.click(repair)
  fireEvent.click(screen.getByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.click(screen.getByRole('button', { name: '保存现场复核' }))
  await waitFor(() => expect(gameApi.reviewWorldReturnSite).toHaveBeenCalledWith('save', 'host', view,
    [{ id: 'hero', position: { x: 1, y: 0 }, confirmed: true }], undefined, false, true, null))
})

it('requires explicit integer translation and preserves it in the submitted command', async () => {
  const aligned = { ...view, source_frame: { width: 10, height: 8 } }
  gameApi.worldReturnSiteView.mockResolvedValue(aligned)
  render(<WorldBanishmentSiteReview {...props} />)
  const choice = await screen.findByRole('checkbox', { name: '确认地图平移对齐（自订规则）' })
  expect(choice).not.toBeChecked()
  expect(screen.queryByRole('spinbutton', { name: '地图横向偏移格数' })).not.toBeInTheDocument()
  fireEvent.click(choice)
  fireEvent.click(screen.getByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.change(screen.getByRole('spinbutton', { name: '地图横向偏移格数' }), { target: { value: '' } })
  expect(screen.getByRole('button', { name: '保存现场复核' })).toBeDisabled()
  fireEvent.change(screen.getByRole('spinbutton', { name: '地图横向偏移格数' }), { target: { value: '0.5' } })
  expect(screen.getByRole('button', { name: '保存现场复核' })).toBeDisabled()
  fireEvent.change(screen.getByRole('spinbutton', { name: '地图横向偏移格数' }), { target: { value: '4' } })
  fireEvent.change(screen.getByRole('spinbutton', { name: '地图纵向偏移格数' }), { target: { value: '3' } })
  expect(gameApi.reviewWorldReturnSite).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '保存现场复核' }))
  await waitFor(() => expect(gameApi.reviewWorldReturnSite).toHaveBeenCalledWith('save', 'host', aligned,
    [{ id: 'hero', position: { x: 1, y: 0 }, confirmed: true }], undefined, false, false, { x: 4, y: 3, confirmed: true }))
})
