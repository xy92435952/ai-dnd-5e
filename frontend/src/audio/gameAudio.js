import { MUSIC_PLAYLISTS } from './musicCatalog'

// Local audio preferences do not drive game rules or game state.
export const AUDIO_STORAGE_KEY = 'ai-dnd-audio-v1'
export const MUSIC_TRACKS = Object.fromEntries(Object.entries(MUSIC_PLAYLISTS)
  .map(([mood, playlist]) => [mood, playlist.tracks[0].src]))
export const SOUND_FILES = {
  click: '/audio/sfx/click.mp3',
  hit: '/audio/sfx/hit.mp3',
  crit: '/audio/sfx/hit.mp3',
  miss: '/audio/sfx/miss.mp3',
}
const defaults = { muted: false, musicVolume: 0.24, sfxVolume: 0.55, voiceEnabled: false, voiceVolume: 0.8 }

export const voicePlaybackAllowed = state => state.voiceEnabled && !state.muted && !state.hidden && state.voiceVolume > 0
const volume = (value, fallback) => typeof value === 'number' && Number.isFinite(value)
  ? Math.min(1, Math.max(0, value)) : fallback

export function createGameAudio({
  storage = () => globalThis.localStorage,
  makeAudio = src => new Audio(src),
  makeContext = () => {
    const Constructor = globalThis.AudioContext || globalThis.webkitAudioContext
    return Constructor ? new Constructor() : null
  },
  now = () => Date.now(),
  random = () => Math.random(),
} = {}) {
  let saved
  try { saved = JSON.parse(storage().getItem(AUDIO_STORAGE_KEY)) } catch { /* optional */ }
  let state = {
    muted: typeof saved?.muted === 'boolean' ? saved.muted : defaults.muted,
    musicVolume: volume(saved?.musicVolume, defaults.musicVolume),
    sfxVolume: volume(saved?.sfxVolume, defaults.sfxVolume),
    voiceEnabled: typeof saved?.voiceEnabled === 'boolean' ? saved.voiceEnabled : defaults.voiceEnabled,
    voiceVolume: volume(saved?.voiceVolume, defaults.voiceVolume),
    unlocked: false, hidden: false, musicState: 'idle', mood: null, track: null,
  }
  const listeners = new Set()
  const scenes = new Map()
  const voices = new Set()
  const oscillators = new Set()
  const events = new Set()
  const cooldowns = new Map()
  const queues = new Map()
  const selected = new Map()
  let context = null
  let effectsGain = null
  let hidden = false
  let music = null
  let outgoing = null
  let fadeTimer = null
  let fadeStep = 1
  let musicAttempt = 0
  let musicTimeout = null
  const emit = patch => {
    state = { ...state, ...patch }
    listeners.forEach(listener => listener())
  }
  const pause = element => { try { element?.pause() } catch { /* optional */ } }
  const musicAllowed = () => state.unlocked && !state.muted && !hidden && state.musicVolume > 0
  const effectsAllowed = () => state.unlocked && !state.muted && !hidden && state.sfxVolume > 0
  const updateVolumes = () => {
    if (music) music.element.volume = musicAllowed() ? state.musicVolume * fadeStep : 0
    if (outgoing) outgoing.element.volume = musicAllowed() ? state.musicVolume * (1 - fadeStep) : 0
    voices.forEach(element => { element.volume = effectsAllowed() ? state.sfxVolume : 0 })
    if (effectsGain) effectsGain.gain.value = effectsAllowed() ? state.sfxVolume : 0
  }
  const stopFade = () => {
    clearInterval(fadeTimer)
    fadeTimer = null
    pause(outgoing?.element)
    outgoing = null
    fadeStep = 1
  }
  const chooseTrack = (mood, advance) => {
    const previous = selected.get(mood)
    if (previous && !advance) return previous
    let queue = queues.get(mood)
    if (!queue?.length) {
      queue = [...MUSIC_PLAYLISTS[mood].tracks]
      // Shuffle each full cycle, but never repeat the last song at its boundary.
      for (let i = queue.length - 1; i > 0; i--) {
        const j = Math.floor(random() * (i + 1))
        ;[queue[i], queue[j]] = [queue[j], queue[i]]
      }
      if (queue.length > 1 && queue[0] === previous) [queue[0], queue[1]] = [queue[1], queue[0]]
      queues.set(mood, queue)
    }
    const next = queue.shift()
    selected.set(mood, next)
    return next
  }
  const startMusic = () => {
    if (!music || !musicAllowed() || music.playing || music.pending) return
    if (music.ended) { selectMusic(true); return }
    const current = music
    const attempt = ++musicAttempt
    current.pending = true
    emit({ musicState: 'loading' })
    const failed = () => {
      if (attempt !== musicAttempt || current !== music) return
      ++musicAttempt
      clearTimeout(musicTimeout)
      current.pending = false
      current.playing = false
      pause(current.element)
      stopFade()
      emit({ musicState: 'unavailable' })
    }
    current.element.onerror = failed
    clearTimeout(musicTimeout)
    musicTimeout = setTimeout(failed, 10000)
    updateVolumes()
    try {
      // A terminal media error persists across play() calls. Reload only failed
      // resources; normal visibility/mute recovery keeps its playback position.
      if (current.element.error) current.element.load()
      Promise.resolve(current.element.play()).then(() => {
        if (attempt !== musicAttempt || current !== music || !musicAllowed()) {
          if (current !== music || !musicAllowed()) pause(current.element)
          return
        }
        current.pending = false
        current.playing = true
        clearTimeout(musicTimeout)
        emit({ musicState: 'playing' })
        clearInterval(fadeTimer)
        fadeTimer = setInterval(() => {
          fadeStep = Math.min(1, fadeStep + 0.05)
          updateVolumes()
          if (fadeStep >= 1) stopFade()
        }, 60)
      }).catch(failed)
    } catch { failed() }
  }
  const selectMusic = (advance = false) => {
    const mood = [...scenes.values()].at(-1)
    const track = mood ? chooseTrack(mood, advance) : null
    const src = track?.src
    if (music?.src === src) { startMusic(); return }
    ++musicAttempt
    clearTimeout(musicTimeout)
    emit({ mood: mood || null, track, musicState: src && musicAllowed() ? 'loading' : 'idle' })
    stopFade()
    outgoing = music
    music = null
    if (!src) {
      stopFade()
      emit({ musicState: 'idle' })
      return
    }
    try {
      const element = makeAudio(src)
      element.loop = false
      element.preload = 'none'
      music = { src, element, playing: false, pending: false }
      const current = music
      element.onended = () => {
        if (music !== current) return
        current.playing = false
        current.ended = true
        if (musicAllowed()) selectMusic(true)
      }
      fadeStep = 0
      if (!musicAllowed()) stopFade()
      startMusic()
    } catch {
      stopFade()
      emit({ musicState: 'unavailable' })
    }
  }
  const suspend = (stopEffects = true) => {
    ++musicAttempt
    clearTimeout(musicTimeout)
    stopFade()
    if (music) { pause(music.element); music.playing = false; music.pending = false }
    if (stopEffects) {
      voices.forEach(pause); voices.clear()
      oscillators.forEach(oscillator => { try { oscillator.stop() } catch { /* ended */ } })
      oscillators.clear()
    }
    updateVolumes()
    emit({ musicState: 'idle' })
  }
  const getContext = () => {
    try {
      if (!context) {
        context = makeContext()
        if (context) {
          effectsGain = context.createGain()
          effectsGain.connect(context.destination)
          updateVolumes()
        }
      }
      if (context?.state === 'suspended') Promise.resolve(context.resume()).catch(() => {})
    } catch { return null }
    return context
  }
  const tone = (c, frequency, time, duration, type = 'sine', strength = 0.16) => {
    const oscillator = c.createOscillator()
    const gain = c.createGain()
    oscillator.type = type
    oscillator.frequency.value = frequency
    gain.gain.setValueAtTime(0, time)
    gain.gain.linearRampToValueAtTime(strength, time + 0.008)
    gain.gain.exponentialRampToValueAtTime(0.0001, time + duration)
    oscillator.connect(gain).connect(effectsGain)
    oscillators.add(oscillator)
    oscillator.onended = () => { oscillators.delete(oscillator); oscillator.disconnect(); gain.disconnect() }
    oscillator.start(time)
    oscillator.stop(time + duration + 0.02)
  }
  const synth = name => {
    const c = getContext()
    // A suspended context freezes its clock; queuing notes there leaks nodes and
    // creates a burst when a browser eventually permits audio.
    if (!c || c.state !== 'running' || oscillators.size >= 16) return
    const notes = {
      select: [660, 880], dice: [210, 170, 230, 150], crit: [440, 660, 880],
      heal: [523, 659, 784], spell: [330, 495, 990], turn: [392, 523],
      page: [260], unlock: [440, 554, 659, 880],
    }[name]
    notes?.forEach((note, i) => {
      if (oscillators.size < 16) tone(c, note, c.currentTime + i * 0.085,
        name === 'dice' ? 0.045 : 0.26, name === 'dice' ? 'triangle' : 'sine')
    })
  }
  const api = {
    getSnapshot: () => state,
    subscribe: listener => { listeners.add(listener); return () => listeners.delete(listener) },
    configure(patch) {
      const previous = state
      emit({
        muted: typeof patch.muted === 'boolean' ? patch.muted : state.muted,
        musicVolume: volume(patch.musicVolume, state.musicVolume),
        sfxVolume: volume(patch.sfxVolume, state.sfxVolume),
        voiceEnabled: typeof patch.voiceEnabled === 'boolean' ? patch.voiceEnabled : state.voiceEnabled,
        voiceVolume: volume(patch.voiceVolume, state.voiceVolume),
      })
      try { storage().setItem(AUDIO_STORAGE_KEY, JSON.stringify({ muted: state.muted,
        musicVolume: state.musicVolume, sfxVolume: state.sfxVolume,
        voiceEnabled: state.voiceEnabled, voiceVolume: state.voiceVolume })) } catch { /* optional */ }
      if (state.muted === previous.muted && state.musicVolume === previous.musicVolume
          && state.sfxVolume === previous.sfxVolume) return
      updateVolumes()
      if (!musicAllowed()) suspend(state.muted || hidden)
      else startMusic()
    },
    prepareVoice() {
      if (!state.muted) getContext()
    },
    getVoiceContext: () => context,
    unlock() {
      if (!state.unlocked) emit({ unlocked: true })
      if (!state.muted) getContext()
      startMusic()
    },
    nextMusic() {
      if (!state.mood || state.muted || hidden || state.musicVolume === 0) return
      if (!state.unlocked) emit({ unlocked: true })
      selectMusic(true)
    },
    setHidden(value) {
      hidden = value
      if (state.hidden !== value) emit({ hidden: value })
      if (hidden) suspend()
      else { updateVolumes(); startMusic() }
    },
    setScene(owner, mood) {
      if (mood && MUSIC_TRACKS[mood]) scenes.set(owner, mood)
      else scenes.delete(owner)
      selectMusic()
    },
    play(name, { eventId } = {}) {
      // Remember even muted events: unmuting must never replay history.
      if (eventId) {
        if (events.has(eventId)) return false
        events.add(eventId)
        if (events.size > 512) events.delete(events.values().next().value)
      }
      if (!effectsAllowed() || name === 'hover') return false
      const previous = cooldowns.get(name) ?? -Infinity
      if (now() - previous < (name === 'click' ? 70 : 100)) return false
      cooldowns.set(name, now())
      try {
        const src = SOUND_FILES[name]
        if (!src) { synth(name); return true }
        if (name === 'crit') synth('crit')
        if (voices.size >= 6) {
          const oldest = voices.values().next().value
          pause(oldest); voices.delete(oldest)
        }
        const element = makeAudio(src)
        element.volume = state.sfxVolume
        voices.add(element)
        const remove = () => voices.delete(element)
        element.onended = remove
        element.onerror = remove
        Promise.resolve(element.play()).catch(remove)
        return true
      } catch { return false }
    },
    dispose() {
      suspend()
      scenes.clear()
      queues.clear()
      selected.clear()
      music = null
      try { Promise.resolve(context?.close()).catch(() => {}) } catch { /* optional */ }
      context = null
      effectsGain = null
      listeners.clear()
    },
  }
  return api
}

export const gameAudio = createGameAudio()
