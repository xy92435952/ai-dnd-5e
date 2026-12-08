import { gameAudio } from './gameAudio'

export function handleAudioClick(event) {
  const target = event.target?.closest?.('button, a[href], summary, [role="button"]')
  if (!target || target.closest('[disabled], [aria-disabled="true"], [inert], [data-voice-control]')) return
  gameAudio.unlock()
  if (!target.closest('[data-audio-silent]')) gameAudio.play('click')
}
