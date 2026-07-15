import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { roomsApi } from '../api/client'

export function normalizeRealtimeRoom(room) {
  if (!room?.is_multiplayer) return null
  const dmThinking = room.dm_thinking?.active ? room.dm_thinking : null
  return {
    ...room,
    _currentSpeaker: room.current_speaker_user_id,
    _dmThinking: dmThinking,
  }
}

export function mergeRealtimeRoomEvent(prev, event) {
  if (!event) return prev
  if (event.type === 'room_state_updated' && event.room) {
    return normalizeRealtimeRoom(event.room)
  }
  const transferredHostId = event.host_transferred_to || event.new_host_user_id || null
  if (Array.isArray(event.members)) {
    const merged = prev ? {
      ...prev,
      members: event.members,
      _currentSpeaker: event.current_speaker_user_id || prev._currentSpeaker,
    } : prev
    if (!merged || !transferredHostId) return merged
    return {
      ...merged,
      host_user_id: transferredHostId,
      members: (merged.members || []).map(member => ({
        ...member,
        role: member.user_id === transferredHostId ? 'host' : 'player',
      })),
    }
  }
  if (transferredHostId && prev) {
    return {
      ...prev,
      host_user_id: transferredHostId,
      members: (prev.members || []).map(member => ({
        ...member,
        role: member.user_id === transferredHostId ? 'host' : 'player',
      })),
    }
  }
  return prev
}

export function useRoomRealtime(sessionId, myUserId = null, options = {}) {
  const { enabled = true, revisionSync } = options
  const beginSnapshot = revisionSync?.beginSnapshot
  const cancelSnapshot = revisionSync?.cancelSnapshot
  const acceptSnapshot = revisionSync?.acceptSnapshot
  const [room, setRoom] = useState(null)
  const [error, setError] = useState('')
  const lifecycleRef = useRef(0)

  useEffect(() => () => {
    lifecycleRef.current += 1
  }, [enabled, sessionId])

  const refreshRoom = useCallback(async ({
    preserveOnError = false,
    throwOnError = false,
  } = {}) => {
    const lifecycle = lifecycleRef.current
    if (!sessionId || !enabled) {
      if (!preserveOnError) setRoom(null)
      setError('')
      return null
    }
    const requestToken = beginSnapshot?.('room')
    try {
      const data = await roomsApi.get(sessionId)
      if (lifecycle !== lifecycleRef.current) {
        cancelSnapshot?.(requestToken)
        return null
      }
      const accepted = acceptSnapshot?.({
        domain: 'session',
        resource: 'room',
        revision: data.session_revision,
        requestToken,
      }) ?? { accepted: true }
      if (!accepted.accepted) return null

      const normalized = normalizeRealtimeRoom(data)
      setRoom(normalized)
      setError('')
      return normalized
    } catch (e) {
      cancelSnapshot?.(requestToken)
      if (lifecycle !== lifecycleRef.current) return null
      if (!preserveOnError) {
        setRoom(null)
      }
      setError(e.message || '')
      if (throwOnError) throw e
      return null
    }
  }, [acceptSnapshot, beginSnapshot, cancelSnapshot, enabled, sessionId])

  useEffect(() => {
    if (!enabled) {
      setRoom(null)
      setError('')
      return undefined
    }
    refreshRoom()
    return undefined
  }, [enabled, refreshRoom])

  const myMember = useMemo(() => (
    (room?.members || []).find(member => member.user_id === myUserId) || null
  ), [myUserId, room])

  return {
    room,
    setRoom,
    refreshRoom,
    myMember,
    myCharacterId: myMember?.character_id || null,
    error,
  }
}
