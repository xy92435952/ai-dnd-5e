import { gameAudio, voicePlaybackAllowed } from './gameAudio'
import { ttsApi } from '../api/client'

export const SILENT_VOICE = Object.freeze({ active: false, level: 0 })

export function createVoiceMeter() {
  let reading = SILENT_VOICE
  const listeners = new Set()
  return {
    getSnapshot: () => reading,
    subscribe(listener) {
      listeners.add(listener)
      return () => listeners.delete(listener)
    },
    sample(active, level = 0) {
      if (reading.active === active && reading.level === level) return
      reading = active ? { active, level } : SILENT_VOICE
      listeners.forEach(listener => listener())
    },
  }
}

export function setRoleVoiceEnabled(enabled) {
  if (enabled) gameAudio.prepareVoice()
  gameAudio.configure({ voiceEnabled: enabled })
}

function* speechChunks(text, limit) {
  const chars = Array.from(text.trim())
  for (let start = 0; start < chars.length;) {
    let end = Math.min(chars.length, start + limit)
    if (end < chars.length) {
      const boundary = chars.slice(start + Math.floor(limit / 2), end)
        .findLastIndex(character => /[。！？；，.!?;\s]/u.test(character))
      if (boundary >= 0) end = start + Math.floor(limit / 2) + boundary + 1
    }
    const chunk = chars.slice(start, end).join('').trim()
    if (chunk) yield chunk
    start = end
  }
}

export function segmentSpeech(segment) {
  const label = segment?.text?.match(/^\s*\[([^\]]+)\]\s*[:：]\s*/u)
  return label && label[1] === segment.speaker && segment.role !== 'dm'
    ? segment.text.slice(label[0].length) : segment?.text
}

function playClip(blob, signal, meter, audioEngine) {
  return new Promise((resolve, reject) => {
    const url = URL.createObjectURL(blob)
    let audio
    let unsubscribe
    let frame
    let source
    let analyser
    let samples
    let gestureRetried = false
    let released = false

    function silence() {
      cancelAnimationFrame(frame)
      frame = undefined
      meter.sample(false)
    }

    function clearGesture() {
      window.removeEventListener('click', retry)
      window.removeEventListener('keydown', retry)
    }

    function release() {
      if (released) return
      released = true
      silence()
      clearGesture()
      unsubscribe?.()
      signal.removeEventListener('abort', finish)
      if (audio) {
        audio.onplaying = audio.onwaiting = audio.onended = audio.onerror = audio.onpause = null
        audio.pause()
        audio.removeAttribute('src')
        audio.load()
      }
      source?.disconnect()
      analyser?.disconnect()
      URL.revokeObjectURL(url)
    }

    function finish() {
      release()
      resolve()
    }

    function fail(error) {
      release()
      reject(error)
    }

    function retry() {
      clearGesture()
      gestureRetried = true
      audioEngine.prepareVoice()
      launch()
    }

    function launch() {
      try {
        Promise.resolve(audio.play()).catch(error => {
          if (signal.aborted || released) return
          if (!gestureRetried && error?.name === 'NotAllowedError') {
            window.addEventListener('click', retry, { once: true })
            window.addEventListener('keydown', retry, { once: true })
          } else {
            fail(error)
          }
        })
      } catch (error) {
        fail(error)
      }
    }

    function monitor() {
      let level = 0
      function sample() {
        analyser.getByteTimeDomainData(samples)
        let energy = 0
        for (const value of samples) energy += ((value - 128) / 128) ** 2
        level += (Math.min(1, Math.sqrt(energy / samples.length) * 3) - level) * 0.45
        meter.sample(true, Math.round(level * 40) / 40)
        frame = requestAnimationFrame(sample)
      }
      frame = requestAnimationFrame(sample)
    }

    function onPlaying() {
      meter.sample(true)
      if (!analyser) {
        const context = audioEngine.getVoiceContext()
        if (context?.state === 'running') {
          try {
            const node = context.createAnalyser()
            node.fftSize = 256
            source = context.createMediaElementSource(audio)
            source.connect(context.destination)
            source.connect(node)
            analyser = node
            samples = new Uint8Array(node.fftSize)
          } catch { /* native playback still works when analysis is unavailable */ }
        }
      }
      if (analyser && frame === undefined) monitor()
    }

    try {
      audio = new Audio(url)
      audio.preload = 'auto'
      audio.volume = audioEngine.getSnapshot().voiceVolume
      audio.onplaying = onPlaying
      audio.onwaiting = audio.onpause = silence
      audio.onended = finish
      audio.onerror = () => fail(audio.error)
      unsubscribe = audioEngine.subscribe(() => { audio.volume = audioEngine.getSnapshot().voiceVolume })
      signal.addEventListener('abort', finish, { once: true })
      launch()
    } catch (error) {
      fail(error)
    }
  })
}

export function startVoiceActing({ text, role, maxChars, meter, audioEngine = gameAudio, synthesize = ttsApi.synthesize }) {
  const controller = new AbortController()
  const { signal } = controller
  const stop = () => {
    unsubscribe()
    controller.abort()
    meter.sample(false)
  }
  const unsubscribe = audioEngine.subscribe(() => {
    if (!voicePlaybackAllowed(audioEngine.getSnapshot())) stop()
  })
  const limit = Number.isInteger(maxChars) ? Math.max(1, Math.min(600, maxChars)) : 600
  Promise.resolve().then(async () => {
    for (const chunk of speechChunks(text, limit)) {
      if (signal.aborted) return
      const audio = await synthesize(chunk, role, signal)
      if (signal.aborted) return
      await playClip(audio, signal, meter, audioEngine)
    }
  }).catch(() => { /* the current dialogue remains readable if speech fails */ })
    .finally(() => { unsubscribe(); if (!signal.aborted) meter.sample(false) })
  return stop
}
