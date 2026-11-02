import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import WorldBanishmentReturnsPanel from '../WorldBanishmentReturnsPanel'
import { gameApi } from '../../api/client'

vi.mock('../../api/client', () => ({ gameApi: {
  worldReturnsView: vi.fn(), resolveWorldReturn: vi.fn(), recoverWorldReturn: vi.fn(), pendingWorldReturn: vi.fn(),
} }))
const entry = { id: 'return', name: '莱雅', status: 'waiting', can_resolve: true, description: '原落点存在危险。' }
const view = { entries: [entry], session_revision: 3 }
const props = { sessionId: 'save', characterId: 'hero', userId: 'user', revision: 3 }
beforeEach(() => { vi.resetAllMocks(); gameApi.worldReturnsView.mockResolvedValue(view) })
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
