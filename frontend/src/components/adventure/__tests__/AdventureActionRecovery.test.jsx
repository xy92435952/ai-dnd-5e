import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, act } from '@testing-library/react'
import AdventureActionRecovery from '../AdventureActionRecovery'
import { useSyncExternalStore } from 'react'
import { createAdventureCommands } from '../../../api/adventureCommands'

vi.mock('../../../api/client', () => ({ gameApi: {
  recoverAction: vi.fn(), acknowledgeUnknownAction: vi.fn(),
  inspectActionResult: vi.fn(),
} }))
import { gameApi } from '../../../api/client'

afterEach(() => { cleanup(); vi.resetAllMocks(); vi.useRealTimers() })
const props = {
  sessionId: 's1', pending: JSON.stringify({ action_text: '推开门' }),
  onRecovered: vi.fn(), onError: vi.fn(),
}

describe('AdventureActionRecovery', () => {
  it('automatically applies a completed snapshot even after pending storage is cleared', async () => {
    vi.useFakeTimers()
    let setPending
    const { useState, useEffect } = await import('react')
    const recovered = vi.fn()
    function Parent() {
      const [pending, update] = useState(props.pending)
      useEffect(() => { setPending = update }, [update])
      return <AdventureActionRecovery {...props} pending={pending} onRecovered={recovered} />
    }
    gameApi.inspectActionResult.mockImplementation(async () => {
      setPending(null)
      return { status: 'completed', session: { session_revision: 9 } }
    })
    await act(async () => { render(<Parent />) })
    await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    expect(recovered).toHaveBeenCalledWith(expect.objectContaining({ status: 'completed' }))
    expect(gameApi.recoverAction).not.toHaveBeenCalled()
  })
  it('explains an unrecorded action and requires a click before resending it', async () => {
    vi.useFakeTimers()
    gameApi.inspectActionResult.mockResolvedValue({ status: 'not_found' })
    await act(async () => { render(<AdventureActionRecovery {...props} />) })
    await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    expect(screen.getByRole('button', { name: '重试这次行动' })).toBeEnabled()
    expect(gameApi.recoverAction).not.toHaveBeenCalled()
  })
  it('recovers after a temporary receipt-read failure without automatically replaying', async () => {
    vi.useFakeTimers()
    gameApi.inspectActionResult.mockRejectedValueOnce(new Error('offline')).mockResolvedValue({ status: 'completed' })
    await act(async () => { render(<AdventureActionRecovery {...props} />) })
    await act(async () => { await vi.advanceTimersByTimeAsync(3000) })
    expect(screen.getByText(/原行动已保留；正在重新连接/)).toBeInTheDocument()
    await act(async () => { await vi.advanceTimersByTimeAsync(5000) })
    expect(props.onRecovered).toHaveBeenCalledWith({ status: 'completed' })
    expect(gameApi.recoverAction).not.toHaveBeenCalled()
  })
  it('offers a concrete original action and loads its current outcome', async () => {
    gameApi.recoverAction.mockResolvedValue({ status: 'completed', session: { session_revision: 8 } })
    render(<AdventureActionRecovery {...props} />)
    expect(screen.getByText('推开门')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: '确认上次行动结果' }))
    await waitFor(() => expect(props.onRecovered).toHaveBeenCalledWith({ status: 'completed', session: { session_revision: 8 } }))
    expect(gameApi.recoverAction).toHaveBeenCalledWith('s1')
  })
  it('requires a separate review before dismissing an unknown result', async () => {
    gameApi.recoverAction.mockResolvedValue({ status: 'unknown' })
    gameApi.acknowledgeUnknownAction.mockResolvedValue(undefined)
    render(<AdventureActionRecovery {...props} />)
    expect(screen.queryByText('已核对存档，结束本次确认')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: '确认上次行动结果' }))
    fireEvent.click(await screen.findByRole('button', { name: '已核对存档，结束本次确认' }))
    await waitFor(() => expect(gameApi.acknowledgeUnknownAction).toHaveBeenCalledWith('s1'))
  })
  it('does not update another page after unmounting during recovery', async () => {
    let release
    gameApi.recoverAction.mockReturnValue(new Promise(resolve => { release = resolve }))
    const view = render(<AdventureActionRecovery {...props} />)
    fireEvent.click(screen.getByRole('button', { name: '确认上次行动结果' }))
    view.unmount()
    release({ status: 'completed' })
    await Promise.resolve()
    expect(props.onRecovered).not.toHaveBeenCalled()
  })
  it('offers a friendly retry immediately and never polls or resends a confirmed failure automatically', async () => {
    vi.useFakeTimers()
    render(<AdventureActionRecovery {...props} retryable />)
    expect(screen.getByText(/这次没有推进剧情/)).toBeInTheDocument()
    expect(screen.getByText('推开门')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: '重试这次行动' })).toBeEnabled()
    await act(async () => { await vi.advanceTimersByTimeAsync(60000) })
    expect(gameApi.inspectActionResult).not.toHaveBeenCalled()
    expect(gameApi.recoverAction).not.toHaveBeenCalled()
  })
  it('explains that a resolved check continues using its saved dice', () => {
    render(<AdventureActionRecovery {...props} retryable pending={JSON.stringify({ resolution_id: 'r1', action_text: 'internal check text' })} />)
    expect(screen.getByRole('button', { name: '继续生成检定结果' })).toBeEnabled()
    expect(screen.getByText(/骰点和检定结果已保存/)).toBeInTheDocument()
    expect(screen.queryByText('internal check text')).not.toBeInTheDocument()
  })
  it('uses the persisted command across reload, repeated model failure and success without duplicate clicks', async () => {
    sessionStorage.clear()
    const command = { session_id: 's1', character_id: 'hero', action_text: '推开门', action_source: 'human_input', idempotency_key: 'k1' }
    const api = { post: vi.fn().mockResolvedValueOnce({ retryable: true }), get: vi.fn() }
    await createAdventureCommands(api, { userId: () => 'me' }).run(command)
    const commands = createAdventureCommands(api, { userId: () => 'me' })
    gameApi.recoverAction.mockImplementation(commands.recover)
    gameApi.inspectActionResult.mockImplementation(commands.inspect)
    const subscribe = fn => {
      window.addEventListener('adventure-action-change', fn)
      return () => window.removeEventListener('adventure-action-change', fn)
    }
    function Parent() {
      const pending = useSyncExternalStore(subscribe, () => commands.pending('s1'))
      const retryable = useSyncExternalStore(subscribe, () => commands.retryable('s1'))
      return <AdventureActionRecovery {...props} pending={pending} retryable={retryable} />
    }
    render(<Parent />)
    let release
    api.get.mockResolvedValueOnce({ status: 'not_found' })
    api.post.mockImplementationOnce(() => new Promise(resolve => { release = resolve }))
    const retry = screen.getByRole('button', { name: '重试这次行动' })
    fireEvent.click(retry)
    fireEvent.click(retry)
    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(2))
    expect(screen.getByRole('button', { name: '正在恢复回应…' })).toBeDisabled()
    await act(async () => { release({ retryable: true }) })
    expect(screen.getByRole('button', { name: '重试这次行动' })).toBeEnabled()
    expect(props.onRecovered).toHaveBeenLastCalledWith({ status: 'not_committed', command })

    const session = { session_revision: 3, logs: [{ role: 'dm', content: '门打开了。' }] }
    api.get.mockResolvedValueOnce({ status: 'not_found' }).mockResolvedValueOnce(session)
    api.post.mockResolvedValueOnce({ narrative: '门打开了。' })
    fireEvent.click(screen.getByRole('button', { name: '重试这次行动' }))
    await waitFor(() => expect(props.onRecovered).toHaveBeenLastCalledWith({ status: 'completed', command, session }))
    expect(screen.queryByRole('region', { name: '行动结果确认' })).not.toBeInTheDocument()
    expect(api.post.mock.calls).toEqual(Array(3).fill(['/game/action', command]))
    expect(commands.pending('s1')).toBeNull()
  })
})
