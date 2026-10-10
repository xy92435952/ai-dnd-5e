import { useEffect, useState } from 'react'
import { moduleArtApi } from '../api/moduleArt'

export function useModuleArtUrl(assetId, sessionId) {
  const [loaded, setLoaded] = useState(null)
  const key = `${assetId || ''}:${sessionId || ''}:${localStorage.getItem('token') || ''}`
  useEffect(() => {
    if (!assetId) return
    let url
    let cancelled = false
    const controller = new AbortController()
    moduleArtApi.image(assetId, sessionId, controller.signal).then(blob => {
      if (cancelled) return
      url = URL.createObjectURL(blob)
      setLoaded({ key, url })
    }).catch(() => {})
    return () => { cancelled = true; controller.abort(); if (url) URL.revokeObjectURL(url) }
  }, [assetId, sessionId, key])
  return loaded?.key === key ? loaded.url : null
}

export function useSessionArtwork(sessionId, revision, scene, combatRevision) {
  const [loaded, setLoaded] = useState(null)
  const key = `${sessionId}:${revision}:${scene}:${combatRevision}:${localStorage.getItem('token') || ''}`
  useEffect(() => {
    if (!sessionId) return
    let cancelled = false
    let timer
    const controller = new AbortController()
    const load = async () => {
      try {
        const data = await moduleArtApi.session(sessionId, controller.signal)
        if (cancelled) return
        setLoaded({ key, data })
        if (data.pending) timer = setTimeout(load, 8000)
      } catch { /* Artwork failure must not block play. */ }
    }
    load()
    return () => { cancelled = true; controller.abort(); clearTimeout(timer) }
  }, [sessionId, key])
  return loaded?.key === key ? loaded.data : null
}
