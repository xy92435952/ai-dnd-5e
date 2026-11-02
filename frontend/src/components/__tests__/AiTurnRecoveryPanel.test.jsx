import { act, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { beforeEach, expect, it, vi } from 'vitest'
const { send } = vi.hoisted(() => ({ send: vi.fn() }))
vi.mock('../../api/client', () => ({ gameApi: { aiTurn: send } }))
import AiTurnRecoveryPanel from '../AiTurnRecoveryPanel'
import { AI_TURN_CHANGE } from '../../api/aiTurnCommands'

const body = { combat_id: 'old', expected_turn_token: '2:0:enemy' }
beforeEach(() => { sessionStorage.clear(); vi.resetAllMocks() })
function seed() { sessionStorage.setItem('ai-turn-command:u:s', JSON.stringify(body)) }

it('mounts read-only, survives reload, and recovers the original turn even if combat ended', async () => {
  seed()
  const refresh = vi.fn(async () => ({ combat: null }))
  const first = render(<AiTurnRecoveryPanel sessionId="s" userId="u" refresh={refresh} />)
  expect(send).not.toHaveBeenCalled()
  first.unmount()
  render(<AiTurnRecoveryPanel sessionId="s" userId="u" refresh={refresh} />)
  send.mockResolvedValue({ combat_over: true, narration: '守卫倒下，战斗结束。' })
  fireEvent.click(screen.getByRole('button', { name: '确认上次AI行动' }))
  await screen.findByText(/守卫倒下/)
  expect(send).toHaveBeenCalledExactlyOnceWith('s', '2:0:enemy', 'old')
  expect(refresh).toHaveBeenCalledTimes(1)
  expect(screen.queryByRole('button')).not.toBeInTheDocument()
})

it('retains recovery after refresh fails and prevents double submission', async () => {
  seed()
  let resolve
  send.mockImplementation(() => new Promise(done => { resolve = done }))
  const refresh = vi.fn().mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ combat: null })
  render(<AiTurnRecoveryPanel sessionId="s" userId="u" refresh={refresh} />)
  fireEvent.click(screen.getByRole('button'))
  expect(screen.getByRole('button')).toBeDisabled()
  await act(async () => resolve({ combat_over: true }))
  await screen.findByRole('alert')
  expect(sessionStorage.getItem('ai-turn-command:u:s')).not.toBeNull()
  send.mockResolvedValue({ combat_over: true })
  fireEvent.click(screen.getByRole('button'))
  await screen.findByRole('status')
  expect(send).toHaveBeenCalledTimes(2)
})

it('does not submit on storage changes or while synchronization is blocked', async () => {
  const refresh = vi.fn()
  render(<AiTurnRecoveryPanel sessionId="s" userId="u" disabled refresh={refresh} />)
  seed()
  act(() => window.dispatchEvent(new Event(AI_TURN_CHANGE)))
  expect(screen.getByRole('button')).toBeDisabled()
  expect(send).not.toHaveBeenCalled()
  expect(refresh).not.toHaveBeenCalled()
})

it('explains a changed authority and clears only after reading the fresh state', async () => {
  seed()
  send.mockRejectedValue(Object.assign(new Error('当前角色已交接'), { status: 403 }))
  const refresh = vi.fn(async () => ({ combat: null }))
  render(<AiTurnRecoveryPanel sessionId="s" userId="u" refresh={refresh} />)
  fireEvent.click(screen.getByRole('button'))
  await screen.findByText(/当前角色已交接/)
  await waitFor(() => expect(sessionStorage.getItem('ai-turn-command:u:s')).toBeNull())
})
