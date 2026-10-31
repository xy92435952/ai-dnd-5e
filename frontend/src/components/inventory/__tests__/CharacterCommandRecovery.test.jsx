import { fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
import CharacterCommandRecovery from '../CharacterCommandRecovery'
import { charactersApi } from '../../../api/client'

vi.mock('../../../api/client', () => ({ charactersApi: {
  pendingCommand: vi.fn(), recoverCommand: vi.fn(), cancelActivity: vi.fn(), restorePendingCommand: vi.fn(),
} }))

beforeEach(() => {
  vi.clearAllMocks()
  charactersApi.restorePendingCommand.mockReset()
  charactersApi.pendingCommand.mockReturnValue(JSON.stringify({ path: 'know-your-enemy',
    activity: { id: 'activity-1', remaining_seconds: 12 } }))
})

it('explains saved game time and offers continuing or stopping the activity', async () => {
  const onRecovered = vi.fn()
  charactersApi.recoverCommand.mockResolvedValue({ pending_activity: { id: 'activity-1' } })
  render(<CharacterCommandRecovery characterId="hero" onRecovered={onRecovered} />)
  expect(screen.getByText(/还需 12 秒游戏时间/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '继续活动' }))
  await waitFor(() => expect(onRecovered).toHaveBeenCalledWith({ pending_activity: { id: 'activity-1' } }))
  expect(charactersApi.recoverCommand).toHaveBeenCalledWith('hero')
})

it('discovers a server-saved activity on mount without requiring a fresh mutation first', async () => {
  charactersApi.pendingCommand.mockReturnValue(null)
  charactersApi.restorePendingCommand.mockImplementation(async () => {
    charactersApi.pendingCommand.mockReturnValue(JSON.stringify({ activity: { id: 'restored', remaining_seconds: 132 } }))
    window.dispatchEvent(new Event('character-command-change'))
  })
  render(<CharacterCommandRecovery characterId="hero" />)
  expect(await screen.findByText(/还需 132 秒游戏时间/)).toBeInTheDocument()
  expect(charactersApi.restorePendingCommand).toHaveBeenCalledWith('hero')
  expect(charactersApi.recoverCommand).not.toHaveBeenCalled()
})

it('makes failed passive restoration recoverable without hiding the error', async () => {
  charactersApi.pendingCommand.mockReturnValue(null)
  charactersApi.restorePendingCommand.mockRejectedValue(new Error('offline'))
  charactersApi.recoverCommand.mockResolvedValue({ character_snapshot: {} })
  render(<CharacterCommandRecovery characterId="hero" />)
  expect(await screen.findByText(/未能读取未完成/)).toBeInTheDocument()
  fireEvent.click(screen.getByRole('button', { name: '确认角色操作结果' }))
  await waitFor(() => expect(screen.queryByRole('status')).not.toBeInTheDocument())
})

it('stops the current activity and returns the original terminal result to the caller', async () => {
  const onRecovered = vi.fn()
  charactersApi.cancelActivity.mockResolvedValue({ status: 'interrupted', pending_activity: null })
  render(<CharacterCommandRecovery characterId="hero" onRecovered={onRecovered} />)
  fireEvent.click(screen.getByRole('button', { name: '停止活动' }))
  await waitFor(() => expect(onRecovered).toHaveBeenCalledWith({ status: 'interrupted', pending_activity: null }))
  expect(charactersApi.cancelActivity).toHaveBeenCalledWith('hero')
})

it('keeps a cancellation error visible and prevents overlapping continue and cancel requests', async () => {
  let reject
  const onError = vi.fn()
  charactersApi.cancelActivity.mockReturnValue(new Promise((_, fail) => { reject = fail }))
  render(<CharacterCommandRecovery characterId="hero" onError={onError} />)
  fireEvent.click(screen.getByRole('button', { name: '停止活动' }))
  expect(screen.getByRole('button', { name: '确认中…' })).toBeDisabled()
  expect(screen.getByRole('button', { name: '停止活动' })).toBeDisabled()
  reject(new Error('网络中断'))
  await waitFor(() => expect(onError).toHaveBeenCalledWith('网络中断'))
  expect(screen.getByRole('button', { name: '继续活动' })).toBeEnabled()
})
