import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor, act } from '@testing-library/react'
import AdventureActionRecovery from '../AdventureActionRecovery'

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
    expect(screen.getByRole('button', { name: '重试原行动' })).toBeEnabled()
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
})
