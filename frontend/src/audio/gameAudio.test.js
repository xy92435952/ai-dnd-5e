import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { AUDIO_STORAGE_KEY, createGameAudio, voicePlaybackAllowed } from './gameAudio'
import { MUSIC_PLAYLISTS } from './musicCatalog'

let engines = []
beforeEach(() => { vi.useFakeTimers(); localStorage.clear() })
afterEach(() => { engines.forEach(engine => engine.dispose()); engines = []; vi.useRealTimers() })
function setup(options = {}) {
  const media = []
  const makeAudio = vi.fn(src => {
    const element = { src, volume: 1, play: vi.fn().mockResolvedValue(), pause: vi.fn() }
    media.push(element)
    return element
  })
  const engine = createGameAudio({ makeAudio, makeContext: () => null, ...options })
  engines.push(engine)
  return { engine, media, makeAudio }
}
const settle = async () => { await Promise.resolve(); await Promise.resolve() }

describe('optional game audio', () => {
  it('rotates every song before repeating, including at the cycle boundary', async () => {
    const { engine, media } = setup({ random: () => 0 })
    engine.setScene('route', 'hub'); engine.unlock(); await settle()
    const count = MUSIC_PLAYLISTS.hub.tracks.length
    for (let i = 0; i < count; i++) { media.at(-1).onended(); await settle() }
    expect(new Set(media.slice(0, count).map(item => item.src)).size).toBe(count)
    expect(media[count].src).not.toBe(media[count - 1].src)
    expect(media.every(item => item.loop === false && item.preload === 'none')).toBe(true)
    expect(engine.getSnapshot().track.src).toBe(media.at(-1).src)
  })
  it('ignores stale ended events and preserves a playlist choice through route updates', async () => {
    const { engine, media } = setup()
    engine.setScene('game', 'explore'); engine.unlock(); await settle()
    const oldEnded = media[0].onended
    engine.nextMusic(); await settle()
    const selected = media[1].src
    oldEnded()
    engine.setScene('game', 'explore')
    expect(media).toHaveLength(2)
    engine.setScene('game', 'combat'); await settle()
    engine.setScene('game', 'explore'); await settle()
    expect(media.at(-1).src).toBe(selected)
    expect(media).toHaveLength(4)
  })
  it('does not download the next song while hidden or muted, and recovers a failed song manually', async () => {
    const { engine, media } = setup()
    engine.setScene('game', 'combat'); engine.unlock(); await settle()
    engine.setHidden(true)
    media[0].onended(); engine.nextMusic()
    expect(media).toHaveLength(1)
    engine.setHidden(false); await settle()
    expect(media).toHaveLength(2)
    media[1].onerror()
    vi.advanceTimersByTime(60000)
    expect(media).toHaveLength(2)
    expect(engine.getSnapshot().musicState).toBe('unavailable')
    engine.nextMusic(); await settle()
    expect(engine.getSnapshot().musicState).toBe('playing')
    engine.configure({ muted: true }); engine.nextMusic()
    expect(media).toHaveLength(3)
  })
  it('waits for interaction and persists separate music/effect levels and mute', async () => {
    const { engine, media } = setup()
    engine.setScene('route', 'hub')
    expect(media[0].play).not.toHaveBeenCalled()
    expect(engine.play('hit')).toBe(false)
    engine.unlock()
    await settle()
    engine.configure({ musicVolume: 0.1, sfxVolume: 0.7, muted: true })
    expect(media[0].pause).toHaveBeenCalled()
    const restored = setup().engine
    expect(restored.getSnapshot()).toMatchObject({ musicVolume: 0.1, sfxVolume: 0.7, muted: true, unlocked: false })
  })
  it('crossfades changed scenes without restarting on repeated state updates', async () => {
    const { engine, media } = setup()
    engine.unlock()
    engine.setScene('game', 'explore')
    await settle()
    vi.advanceTimersByTime(1500)
    engine.setScene('game', 'explore')
    expect(media).toHaveLength(1)
    expect(media[0].play).toHaveBeenCalledTimes(1)
    engine.setScene('game', 'combat')
    await settle()
    vi.advanceTimersByTime(600)
    expect(media[0].volume).toBeGreaterThan(0)
    expect(media[1].volume).toBeGreaterThan(0)
    vi.advanceTimersByTime(800)
    expect(media[0].pause).toHaveBeenCalled()
    expect(media[1].volume).toBeCloseTo(0.24)
  })
  it('immediately silences active effects and both music tracks when muted', async () => {
    const { engine, media } = setup()
    engine.unlock(); engine.setScene('game', 'explore'); await settle()
    engine.setScene('game', 'combat'); await settle()
    engine.play('hit')
    engine.configure({ muted: true })
    media.forEach(element => expect(element.pause).toHaveBeenCalled())
    expect(engine.play('click')).toBe(false)
    engine.configure({ muted: false })
    await settle()
    expect(media[1].play).toHaveBeenCalledTimes(2)
    expect(media[2].play).toHaveBeenCalledTimes(1)
  })
  it('pauses in background and resumes the current track without replaying effects', async () => {
    const { engine, media } = setup()
    engine.unlock(); engine.setScene('game', 'combat'); await settle()
    engine.play('hit')
    engine.setHidden(true)
    expect(media[0].pause).toHaveBeenCalled()
    engine.play('miss', { eventId: 'hidden-event' })
    engine.setHidden(false); await settle()
    expect(media[0].play).toHaveBeenCalledTimes(2)
    expect(engine.play('miss', { eventId: 'hidden-event' })).toBe(false)
    expect(media).toHaveLength(2)
  })
  it('contains autoplay rejection and retries only on a later interaction', async () => {
    const { engine, media } = setup()
    engine.setScene('game', 'combat')
    media[0].play.mockRejectedValueOnce(new Error('NotAllowedError'))
    engine.unlock(); await settle()
    expect(engine.getSnapshot().musicState).toBe('unavailable')
    engine.unlock(); await settle()
    expect(engine.getSnapshot().musicState).toBe('playing')
  })
  it('deduplicates events, throttles rapid clicks and caps overlapping effects', () => {
    const { engine, media } = setup()
    engine.unlock()
    engine.play('hit', { eventId: 'result-1' })
    vi.advanceTimersByTime(500)
    expect(engine.play('hit', { eventId: 'result-1' })).toBe(false)
    expect(engine.play('click')).toBe(true)
    expect(engine.play('click')).toBe(false)
    for (let i = 0; i < 8; i++) { vi.advanceTimersByTime(100); engine.play('hit') }
    expect(media[0].pause).toHaveBeenCalled()
  })
  it('defaults speech off and remembers its own preferences across engine instances', async () => {
    const { engine, media } = setup()
    expect(engine.getSnapshot()).toMatchObject({ voiceEnabled: false, voiceVolume: 0.8 })
    expect(voicePlaybackAllowed(engine.getSnapshot())).toBe(false)
    engine.setScene('dialogue', 'explore')
    engine.unlock()
    await settle()
    engine.play('hit')
    const music = media[0]
    const effect = media.at(-1)
    const initial = engine.getSnapshot()
    const musicVolume = music.volume
    const effectVolume = effect.volume
    const playCalls = music.play.mock.calls.length
    const pauseCalls = music.pause.mock.calls.length
    engine.configure({ voiceEnabled: true, voiceVolume: 0.37 })
    expect(voicePlaybackAllowed(engine.getSnapshot())).toBe(true)
    expect(engine.getSnapshot()).toMatchObject({ musicVolume: initial.musicVolume, sfxVolume: initial.sfxVolume })
    expect(music.volume).toBe(musicVolume)
    expect(effect.volume).toBe(effectVolume)
    expect(music.play).toHaveBeenCalledTimes(playCalls)
    expect(music.pause).toHaveBeenCalledTimes(pauseCalls)
    const restored = setup().engine
    expect(restored.getSnapshot()).toMatchObject({ voiceEnabled: true, voiceVolume: 0.37 })
    restored.configure({ voiceVolume: 0 })
    expect(voicePlaybackAllowed(restored.getSnapshot())).toBe(false)
    restored.configure({ muted: true, voiceVolume: 1.5 })
    expect(restored.getSnapshot().voiceVolume).toBe(1)
    expect(voicePlaybackAllowed(restored.getSnapshot())).toBe(false)
  })

  it('contains unavailable storage and sanitizes saved settings', () => {
    localStorage.setItem(AUDIO_STORAGE_KEY, JSON.stringify({ musicVolume: -4, sfxVolume: 8, muted: 'false' }))
    expect(setup().engine.getSnapshot()).toMatchObject({ musicVolume: 0, sfxVolume: 1, muted: false })
    const { engine } = setup({ storage: () => { throw new Error('denied') } })
    expect(() => engine.configure({ muted: true })).not.toThrow()
  })
  it('does not pause a newer play attempt when an older promise resolves late', async () => {
    const { engine, media } = setup()
    engine.setScene('game', 'combat')
    let finish
    media[0].play.mockImplementationOnce(() => new Promise(resolve => { finish = resolve }))
    engine.unlock()
    engine.configure({ muted: true }); engine.configure({ muted: false }); await settle()
    const pauses = media[0].pause.mock.calls.length
    finish(); await settle()
    expect(media[0].pause).toHaveBeenCalledTimes(pauses)
    expect(engine.getSnapshot().musicState).toBe('playing')
  })
  it('keeps effects available when music volume is zero', () => {
    const { engine, media } = setup()
    engine.unlock(); engine.configure({ musicVolume: 0 })
    engine.play('hit')
    engine.configure({ sfxVolume: 0.3 })
    expect(media[0].pause).not.toHaveBeenCalled()
    expect(media[0].volume).toBe(0.3)
  })
  it('can recover a stream error after play has already succeeded', async () => {
    const { engine, media } = setup()
    engine.unlock(); engine.setScene('game', 'combat'); await settle()
    media[0].onerror()
    expect(engine.getSnapshot().musicState).toBe('unavailable')
    engine.unlock(); await settle()
    expect(media[0].play).toHaveBeenCalledTimes(2)
    expect(engine.getSnapshot().musicState).toBe('playing')
  })
  it('reloads a failed media resource before retrying but preserves ordinary resumes', async () => {
    const { engine, media } = setup()
    engine.setScene('game', 'explore')
    const element = media[0]
    element.load = vi.fn(() => { element.error = null })
    element.play.mockImplementation(() => element.error
      ? Promise.reject(new Error('NotSupportedError')) : Promise.resolve())
    engine.unlock(); await settle()
    element.error = { code: 4 }
    element.onerror()
    engine.unlock(); await settle()
    expect(element.load).toHaveBeenCalledTimes(1)
    expect(engine.getSnapshot().musicState).toBe('playing')
    engine.setHidden(true); engine.setHidden(false); await settle()
    expect(element.load).toHaveBeenCalledTimes(1)
  })
  it('times out a stuck music load without blocking the next manual retry', async () => {
    const { engine, media } = setup()
    engine.setScene('game', 'combat')
    media[0].play.mockImplementationOnce(() => new Promise(() => {}))
    engine.unlock(); vi.advanceTimersByTime(10000)
    expect(engine.getSnapshot().musicState).toBe('unavailable')
    engine.unlock(); await settle()
    expect(engine.getSnapshot().musicState).toBe('playing')
  })
  it('does not queue synthetic notes against a frozen browser audio clock', async () => {
    const context = { state: 'suspended', currentTime: 0,
      createGain: () => ({ gain: {}, connect: vi.fn() }), createOscillator: vi.fn(),
      resume: vi.fn().mockRejectedValue(new Error('blocked')) }
    const { engine } = setup({ makeContext: () => context })
    engine.unlock()
    for (let i = 0; i < 100; i++) { vi.advanceTimersByTime(101); engine.play('crit') }
    await settle()
    expect(context.createOscillator).not.toHaveBeenCalled()
  })
})
