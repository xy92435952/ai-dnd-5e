import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest'
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react'

const { loadCombatSnapshot } = vi.hoisted(() => ({ loadCombatSnapshot: vi.fn() }))

vi.mock('./components/AtmosphereBG', () => ({
  default: () => <div data-testid="atmosphere-bg" />,
}))

vi.mock('./pages/Login', () => ({ default: () => <main>Login page</main> }))
vi.mock('./pages/Home', () => ({ default: () => <main>Home page</main> }))
vi.mock('./pages/CharacterCreate', () => ({ default: () => <main>Create page</main> }))
vi.mock('./pages/Adventure', () => ({ default: () => <main>Adventure page</main> }))
vi.mock('./pages/Combat', async () => {
  const { useCallback, useEffect, useState } = await import('react')
  return {
    default: function CombatPage() {
      const [snapshot, setSnapshot] = useState(null)
      const load = useCallback(() => { void loadCombatSnapshot().then(setSnapshot) }, [])
      useEffect(load, [load])
      return <main>
        Combat page
        <button onClick={load}>Refresh combat</button>
        {snapshot && <p>{snapshot}</p>}
      </main>
    },
  }
})
vi.mock('./pages/CharacterSheet', () => ({ default: () => <main>Sheet page</main> }))
vi.mock('./pages/RoomLobby', () => ({ default: () => <main>Lobby page</main> }))
vi.mock('./pages/Room', () => ({ default: () => <main>Room page</main> }))
vi.mock('./pages/ClassGallery', () => ({ default: () => <main>Gallery page</main> }))

import App from './App'

function tokenFor(userId, issuedAt = 1) {
  const payload = btoa(JSON.stringify({ user_id: userId, iat: issuedAt })).replace(/=+$/, '')
  return 'test-header.' + payload + '.test-signature'
}

function receiveStorage(key, value) {
  const oldValue = localStorage.getItem(key)
  if (value === null) localStorage.removeItem(key)
  else localStorage.setItem(key, value)
  window.dispatchEvent(new StorageEvent('storage', { key, oldValue, newValue: value }))
}

function renderAt(pathname) {
  window.history.pushState({}, '', pathname)
  return render(<App />)
}

describe('App scenic backdrop', () => {
  beforeEach(() => {
    localStorage.setItem('token', tokenFor('account-a'))
    localStorage.setItem('user', JSON.stringify({ user_id: 'account-a' }))
    loadCombatSnapshot.mockReset().mockResolvedValue(null)
    document.body.removeAttribute('data-theme')
  })

  afterEach(() => {
    cleanup()
    localStorage.clear()
  })

  it('renders the scenic backdrop chrome through classes on non-core routes', async () => {
    const { container } = renderAt('/')

    expect(await screen.findByText('Home page')).toBeInTheDocument()
    const backdrop = container.querySelector('.scenic-backdrop')
    expect(backdrop).toBeInTheDocument()
    expect(backdrop).toHaveAttribute('data-core-route', 'false')
    expect(backdrop).not.toHaveAttribute('style')
    expect(screen.getByTestId('atmosphere-bg')).toBeInTheDocument()
    expect(document.body).toHaveAttribute('data-theme', 'bg3')
  })

  it('dims the scenic backdrop through route state on Adventure and Combat routes', async () => {
    let view = renderAt('/adventure/session-1')

    expect(await screen.findByText('Adventure page')).toBeInTheDocument()
    expect(view.container.querySelector('.scenic-backdrop')).toHaveAttribute('data-core-route', 'true')
    expect(view.container.querySelector('.scenic-backdrop')).not.toHaveAttribute('style')

    view.unmount()
    view = renderAt('/combat/session-1')

    expect(await screen.findByText('Combat page')).toBeInTheDocument()
    expect(view.container.querySelector('.scenic-backdrop')).toHaveAttribute('data-core-route', 'true')
    expect(view.container.querySelector('.scenic-backdrop')).not.toHaveAttribute('style')
  })


  it.each(['token', 'user'])('discards private combat state when the %s changes first in another tab', async firstKey => {
    let resolveOldRefresh
    loadCombatSnapshot
      .mockResolvedValueOnce('Original account private combat')
      .mockImplementationOnce(() => new Promise(resolve => { resolveOldRefresh = resolve }))
      .mockResolvedValueOnce('Replacement account private combat')

    renderAt('/combat/session-1')
    expect(await screen.findByText('Original account private combat')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Refresh combat' }))
    expect(loadCombatSnapshot).toHaveBeenCalledTimes(2)

    const replacement = { token: tokenFor('account-b'), user: JSON.stringify({ id: 'account-b' }) }
    const secondKey = firstKey === 'token' ? 'user' : 'token'
    act(() => { receiveStorage(firstKey, replacement[firstKey]) })

    expect(screen.queryByText('Original account private combat')).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('正在同步登录账号')
    expect(loadCombatSnapshot).toHaveBeenCalledTimes(2)

    act(() => { receiveStorage(secondKey, replacement[secondKey]) })
    expect(await screen.findByText('Replacement account private combat')).toBeInTheDocument()
    expect(loadCombatSnapshot).toHaveBeenCalledTimes(3)

    await act(async () => { resolveOldRefresh('Late original account private combat') })
    expect(screen.queryByText('Late original account private combat')).not.toBeInTheDocument()
    expect(screen.getByText('Replacement account private combat')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/combat/session-1')
  })

  it('leaves the protected page when another tab removes the credential', async () => {
    renderAt('/room/session-1')
    expect(await screen.findByText('Room page')).toBeInTheDocument()

    act(() => { receiveStorage('token', null) })

    expect(screen.queryByText('Room page')).not.toBeInTheDocument()
    expect(await screen.findByText('Login page')).toBeInTheDocument()
    expect(window.location.pathname).toBe('/login')
  })


  it('reloads the protected page after a token rotation for the same account', async () => {
    loadCombatSnapshot
      .mockResolvedValueOnce('Initial combat snapshot')
      .mockResolvedValueOnce('Reloaded combat snapshot')
    renderAt('/combat/session-1')
    expect(await screen.findByText('Initial combat snapshot')).toBeInTheDocument()

    act(() => { receiveStorage('user', JSON.stringify({ user_id: 'account-a', display_name: 'Same account' })) })
    expect(screen.getByText('Initial combat snapshot')).toBeInTheDocument()
    expect(loadCombatSnapshot).toHaveBeenCalledTimes(1)

    act(() => { receiveStorage('token', tokenFor('account-a', 2)) })
    expect(await screen.findByText('Reloaded combat snapshot')).toBeInTheDocument()
    expect(screen.queryByText('Initial combat snapshot')).not.toBeInTheDocument()
    expect(loadCombatSnapshot).toHaveBeenCalledTimes(2)
    expect(window.location.pathname).toBe('/combat/session-1')
  })

  it('routes malformed credentials to login without loading protected state', async () => {
    localStorage.setItem('token', 'test-header.invalid_payload.test-signature')

    renderAt('/combat/session-1')

    expect(await screen.findByText('Login page')).toBeInTheDocument()
    expect(loadCombatSnapshot).not.toHaveBeenCalled()
  })
})
