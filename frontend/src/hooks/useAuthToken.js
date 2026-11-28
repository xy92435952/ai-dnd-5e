import { useSyncExternalStore } from 'react'

export function getAuthToken() {
  try { return localStorage.getItem('token') } catch { return null }
}

function subscribe(onChange) {
  const onStorage = event => {
    if (event.key === 'token' || event.key === null) onChange()
  }
  window.addEventListener('storage', onStorage)
  window.addEventListener('user-changed', onChange)
  return () => {
    window.removeEventListener('storage', onStorage)
    window.removeEventListener('user-changed', onChange)
  }
}

export function useAuthToken() {
  return useSyncExternalStore(subscribe, getAuthToken, () => null)
}
