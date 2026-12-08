import { useLayoutEffect, useState, useSyncExternalStore } from 'react'
import { gameAudio, voicePlaybackAllowed } from '../audio/gameAudio'
import { createVoiceMeter, segmentSpeech, startVoiceActing } from '../audio/voiceActing'
import { useTtsCapabilities } from './useTtsCapabilities'

const ROLES = new Set(['dm', 'npc', 'companion', 'whisper'])

export function useAdventureVoiceActing({ segment, segmentKey, visible }) {
  const audio = useSyncExternalStore(gameAudio.subscribe, gameAudio.getSnapshot)
  const capabilities = useTtsCapabilities(visible && audio.voiceEnabled)
  const [meter] = useState(createVoiceMeter)
  const { configured, max_chars: maxChars } = capabilities || {}
  const allowed = visible && configured === true && voicePlaybackAllowed(audio)
  const text = segmentSpeech(segment)
  const role = segment?.role

  useLayoutEffect(() => {
    if (!allowed || !text?.trim() || !ROLES.has(role)) return
    return startVoiceActing({ text, role, maxChars, meter })
  }, [allowed, segmentKey, text, role, maxChars, meter])
  return { meter, voiceEnabled: audio.voiceEnabled }
}
