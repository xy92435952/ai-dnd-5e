import { afterEach, describe, expect, it, vi } from 'vitest'
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import AdventureActionRecovery from '../AdventureActionRecovery'

vi.mock('../../../api/client', () => ({ gameApi: {
  recoverAction: vi.fn(), acknowledgeUnknownAction: vi.fn(),
} }))
import { gameApi } from '../../../api/client'

afterEach(() => { cleanup(); vi.resetAllMocks() })
const props = {
  sessionId: 's1', pending: JSON.stringify({ action_text: '推开门' }),
  onRecovered: vi.fn(), onError: vi.fn(),
}

describe('AdventureActionRecovery', () => {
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
