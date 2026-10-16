import { useEffect, useRef } from 'react'
import { gameAudio } from './gameAudio'

export function useGameMusic(mood) {
  const owner = useRef(Symbol('music-scene'))
  useEffect(() => {
    const id = owner.current
    gameAudio.setScene(id, mood)
  }, [mood])
  useEffect(() => {
    const id = owner.current
    return () => gameAudio.setScene(id, null)
  }, [])
}
