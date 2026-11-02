import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import WorldBanishmentReturnsPanel from '../WorldBanishmentReturnsPanel'
import { gameApi } from '../../api/client'

vi.mock('../../api/client', () => ({ gameApi: {
  worldReturnsView: vi.fn(), resolveWorldReturn: vi.fn(), recoverWorldReturn: vi.fn(), pendingWorldReturn: vi.fn(),
  endWorldBanishmentConcentration: vi.fn(),
  worldReturnSiteView: vi.fn(), reviewWorldReturnSite: vi.fn(), recoverWorldReturnSite: vi.fn(), pendingWorldReturnSite: vi.fn(),
} }))
const entry = { id: 'return', name: '莱雅', status: 'waiting', can_resolve: true, description: '原落点存在危险。' }
const view = { entries: [entry], session_revision: 3 }
const props = { sessionId: 'save', characterId: 'hero', userId: 'user', revision: 3 }
beforeEach(() => { vi.resetAllMocks(); gameApi.worldReturnsView.mockResolvedValue(view) })
it('connects explicit host review to fresh return state and closes the editing form on success', async () => {
  gameApi.worldReturnsView.mockResolvedValue({ ...view, entries: [{ ...entry, can_review_site: true }] })
  gameApi.worldReturnSiteView.mockResolvedValue({ return_id: 'return', token: 'token', width: 2, height: 1,
    origin: { x: 1, y: 0 }, blocked: [], occupants: [{ id: 'hero', name: '莱雅', previous_position: { x: 0, y: 0 } }] })
  gameApi.reviewWorldReturnSite.mockImplementation(async (_session, _user, _view, _placements, refresh) => {
    gameApi.worldReturnsView.mockResolvedValue({ ...view, session_revision: 4 })
    await refresh()
    return { return_id: 'return', status: 'reviewed', message: '现场已核实', session_revision: 4 }
  })
  render(<WorldBanishmentReturnsPanel {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '复核莱雅返场现场' }))
  fireEvent.click(await screen.findByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.click(screen.getByRole('button', { name: '保存现场复核' }))
  expect(await screen.findByText('现场已核实')).toBeVisible()
  expect(screen.queryByRole('region', { name: '主持者现场复核' })).not.toBeInTheDocument()
  expect(screen.getByRole('button', { name: '确认莱雅返场' })).toBeEnabled()
})
it('offers active-site review without exposing an early return or ending concentration', async () => {
  gameApi.worldReturnsView.mockResolvedValue({ ...view, entries: [{ ...view.entries[0], status: 'active',
    can_resolve: false, can_review_site: true }] })
  gameApi.worldReturnSiteView.mockResolvedValue({ return_id: 'return', token: 'token', width: 2, height: 1,
    origin: { x: 1, y: 0 }, blocked: [], occupants: [{ id: 'hero', name: '莱雅', previous_position: { x: 0, y: 0 } }] })
  gameApi.reviewWorldReturnSite.mockResolvedValue({ status: 'reviewed', message: '原专注和剩余时间不变' })
  render(<WorldBanishmentReturnsPanel {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '复核莱雅返场现场' }))
  expect(screen.queryByRole('button', { name: '确认莱雅返场' })).not.toBeInTheDocument()
  fireEvent.click(await screen.findByRole('checkbox', { name: '已核实莱雅的位置' }))
  fireEvent.click(screen.getByRole('button', { name: '保存现场复核' }))
  expect(await screen.findByText('原专注和剩余时间不变')).toBeVisible()
  expect(gameApi.resolveWorldReturn).not.toHaveBeenCalled()
  expect(gameApi.endWorldBanishmentConcentration).not.toHaveBeenCalled()
})
it('keeps manual site recovery visible after reload and blocks return until the original result is read', async () => {
  gameApi.pendingWorldReturnSite.mockReturnValue('original')
  gameApi.recoverWorldReturnSite.mockImplementation(async (_session, _user, refresh) => {
    await refresh()
    gameApi.pendingWorldReturnSite.mockReturnValue(null)
    window.dispatchEvent(new Event('world-banishment-site-change'))
    return { message: '原复核结果已取回' }
  })
  render(<WorldBanishmentReturnsPanel {...props} />)
  expect(await screen.findByRole('button', { name: '确认莱雅返场' })).toBeDisabled()
  expect(gameApi.recoverWorldReturnSite).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '取回现场复核结果' }))
  expect(await screen.findByText('原复核结果已取回')).toBeVisible()
  expect(screen.getByRole('button', { name: '确认莱雅返场' })).toBeEnabled()
})
it('offers own concentration without visible targets and requires explicit confirmation', async () => {
  gameApi.worldReturnsView.mockResolvedValue({ entries: [], concentrations: [{ id: 'source', caster_name: '法师', can_end: true }], session_revision: 3 })
  gameApi.endWorldBanishmentConcentration.mockResolvedValue({ view: { entries: [], concentrations: [], session_revision: 4 }, result: { message: '专注已结束' } })
  render(<WorldBanishmentReturnsPanel {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '结束放逐专注' }))
  expect(gameApi.endWorldBanishmentConcentration).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '继续维持' }))
  expect(screen.queryByRole('button', { name: '确认结束放逐专注' })).not.toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '结束放逐专注' }))
  fireEvent.click(screen.getByRole('button', { name: '确认结束放逐专注' }))
  expect(await screen.findByText('专注已结束')).toBeVisible()
  expect(gameApi.endWorldBanishmentConcentration).toHaveBeenCalledExactlyOnceWith('save', 'hero', 'user', 'source')
  expect(gameApi.resolveWorldReturn).not.toHaveBeenCalled()
})
it.each(['disabled', 'pending', 'server'])('blocks concentration ending during %s gate', async gate => {
  gameApi.worldReturnsView.mockResolvedValue({ entries: [], concentrations: [{ id: 'source', caster_name: '法师', can_end: gate !== 'server' }], session_revision: 3 })
  if (gate === 'pending') gameApi.pendingWorldReturn.mockReturnValue('original')
  render(<WorldBanishmentReturnsPanel {...props} disabled={gate === 'disabled'} />)
  expect(await screen.findByRole('button', { name: '结束放逐专注' })).toBeDisabled()
  expect(gameApi.endWorldBanishmentConcentration).not.toHaveBeenCalled()
})
it('reads on mount and explicitly resolves once, retaining completion feedback', async () => {
  const changed = vi.fn()
  let finish
  gameApi.resolveWorldReturn.mockImplementation(() => new Promise(resolve => { finish = resolve }))
  render(<WorldBanishmentReturnsPanel {...props} onChanged={changed} />)
  const button = await screen.findByRole('button', { name: '确认莱雅返场' })
  expect(gameApi.resolveWorldReturn).not.toHaveBeenCalled()
  fireEvent.click(button); fireEvent.click(button)
  expect(gameApi.resolveWorldReturn).toHaveBeenCalledTimes(1)
  expect(gameApi.resolveWorldReturn).toHaveBeenCalledWith('save', 'hero', 'user', 'return')
  await act(async () => finish({ view: { entries: [], session_revision: 4 }, result: { message: '返场完成', damage: 5 } }))
  expect(screen.getByText(/返场完成/)).toBeVisible()
  expect(changed).toHaveBeenCalledOnce()
})
it('never auto-submits stored recovery and blocks new commands until manually recovered', async () => {
  gameApi.pendingWorldReturn.mockReturnValue('original')
  gameApi.recoverWorldReturn.mockResolvedValue({ view, result: { message: '原结果已取回' } })
  render(<WorldBanishmentReturnsPanel {...props} />)
  expect(await screen.findByRole('button', { name: '确认莱雅返场' })).toBeDisabled()
  expect(gameApi.recoverWorldReturn).not.toHaveBeenCalled()
  fireEvent.click(screen.getByRole('button', { name: '取回返场结果' }))
  expect(await screen.findByText('原结果已取回')).toBeVisible()
})
it.each(['active', 'resolving'])('shows %s without offering a new confirmation', async status => {
  gameApi.worldReturnsView.mockResolvedValue({ ...view, entries: [{ ...entry, status, can_resolve: false }] })
  render(<WorldBanishmentReturnsPanel {...props} />)
  await screen.findByRole('region', { name: '放逐与返场' })
  expect(screen.queryByRole('button', { name: '确认莱雅返场' })).not.toBeInTheDocument()
})
it('shows server ownership reason and respects network synchronization gate', async () => {
  gameApi.worldReturnsView.mockResolvedValue({ ...view, entries: [{ ...entry, can_resolve: false, disabled_reason: '由当前控制者处理' }] })
  render(<WorldBanishmentReturnsPanel {...props} disabled />)
  expect(await screen.findByText('由当前控制者处理')).toBeVisible()
  expect(screen.getByRole('button', { name: '确认莱雅返场' })).toBeDisabled()
})
it('clears visible entries after losing permission', async () => {
  const panel = render(<WorldBanishmentReturnsPanel {...props} />)
  await screen.findByRole('button', { name: '确认莱雅返场' })
  gameApi.worldReturnsView.mockRejectedValue(Object.assign(new Error('控制权变化'), { status: 403 }))
  panel.rerender(<WorldBanishmentReturnsPanel {...props} revision={4} />)
  expect(await screen.findByRole('alert')).toHaveTextContent('控制权变化')
  expect(screen.queryByText(/莱雅/)).not.toBeInTheDocument()
})
it('ignores a stale late snapshot after a newer revision', async () => {
  let stale
  gameApi.worldReturnsView.mockImplementationOnce(() => new Promise(resolve => { stale = resolve }))
  const panel = render(<WorldBanishmentReturnsPanel {...props} />)
  panel.rerender(<WorldBanishmentReturnsPanel {...props} revision={4} />)
  await screen.findByText(/莱雅/)
  await act(async () => stale({ entries: [{ ...entry, name: '旧状态' }], session_revision: 1 }))
  expect(screen.queryByText(/旧状态/)).not.toBeInTheDocument()
})
it('is hidden without any return, draft, error or result', async () => {
  gameApi.worldReturnsView.mockResolvedValue({ entries: [], session_revision: 3 })
  render(<WorldBanishmentReturnsPanel {...props} />)
  await waitFor(() => expect(gameApi.worldReturnsView).toHaveBeenCalled())
  expect(screen.queryByRole('region')).not.toBeInTheDocument()
})

it('removes a stale choice message when a later snapshot confirms it finished elsewhere', async () => {
  gameApi.resolveWorldReturn.mockResolvedValue({ view: { entries: [{ ...entry, status: 'resolving' }], session_revision: 4 },
    result: { return_id: 'return', status: 'awaiting_choice', message: '请完成原选择', session_revision: 4 } })
  const panel = render(<WorldBanishmentReturnsPanel {...props} />)
  fireEvent.click(await screen.findByRole('button', { name: '确认莱雅返场' }))
  expect(await screen.findByText('请完成原选择')).toBeVisible()
  gameApi.worldReturnsView.mockResolvedValue({ entries: [], session_revision: 5 })
  panel.rerender(<WorldBanishmentReturnsPanel {...props} revision={5} />)
  await waitFor(() => expect(screen.queryByRole('region')).not.toBeInTheDocument())
})
