import { useEffect, useState } from 'react'
import { ttsApi } from '../api/client'
import { useAuthToken } from './useAuthToken'

let capabilityRequest

function readCapabilities(token) {
  if (capabilityRequest?.token !== token) {
    const request = { token }
    request.promise = Promise.resolve().then(() => ttsApi.capabilities()).catch(() => {
      if (capabilityRequest === request) capabilityRequest = undefined
      return null
    })
    capabilityRequest = request
  }
  return capabilityRequest.promise
}

export function useTtsCapabilities(enabled = true) {
  const token = useAuthToken()
  const [result, setResult] = useState(null)
  useEffect(() => {
    if (!enabled || !token) return
    let active = true
    readCapabilities(token).then(value => {
      if (active) setResult({ token, value })
    })
    return () => { active = false }
  }, [enabled, token])
  if (!enabled || !token) return null
  return result?.token === token ? result.value : undefined
}
