import { useEffect } from 'react'
import { useLocation } from 'react-router-dom'
import { gameAudio } from '../audio/gameAudio'
import { useGameMusic } from '../audio/useGameMusic'
import AudioControls from './AudioControls'
import { handleAudioClick } from '../audio/buttonAudio'

export default function AudioRuntime() {
  const { pathname } = useLocation()
  const core = /^\/(adventure|combat)\//.test(pathname)
  // Keep a quiet exploration bed across route loading. Only the loaded combat
  // page can claim the battle theme; transitions retain the shared player.
  useGameMusic(core ? 'explore' : 'hub')
  useEffect(() => {
    const visibility = () => gameAudio.setHidden(document.hidden)
    visibility()
    // Capture before actions disable/remove their button; keyboard clicks work too.
    document.addEventListener('click', handleAudioClick, true)
    document.addEventListener('visibilitychange', visibility)
    return () => {
      document.removeEventListener('click', handleAudioClick, true)
      document.removeEventListener('visibilitychange', visibility)
      gameAudio.setHidden(true)
    }
  }, [])
  return !core && pathname !== '/' ? <div className="audio-floating"><AudioControls /></div> : null
}
