import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { ttsApi } from '../api/client'
import AudioControls from '../components/AudioControls'
import AdventureSpeakerStage from '../components/adventure/AdventureSpeakerStage'
import { useAdventureVoiceActing } from '../hooks/useAdventureVoiceActing'
import { gameAudio } from './gameAudio'
import { setRoleVoiceEnabled } from './voiceActing'

vi.mock('../api/client', () => ({ ttsApi: { capabilities: vi.fn(), synthesize: vi.fn() } }))
vi.mock('../components/CharacterPortrait', () => ({ default: () => <div>人物立绘</div> }))

const voiceFile = new Blob(['voice'], { type: 'audio/mpeg' })
const segment = { role: 'npc', speaker: '村长', text: '[村长]: 跟我进村。' }
const stageFocus = { speaker: { name: '村长', tone: 'ally', entity: { id: 'chief' } } }
let account = 0
let media
let analyser
let source
let allowPlayback

function Fixture({ current = segment, segmentKey = 'one', visible = true }) {
  const { meter, voiceEnabled } = useAdventureVoiceActing({ segment: current, segmentKey, visible })
  return (
    <>
      <button type="button" aria-pressed={voiceEnabled}
        onClick={() => setRoleVoiceEnabled(!voiceEnabled)}>配音开关</button>
      <AdventureSpeakerStage stageFocus={stageFocus} voiceMeter={meter} />
    </>
  )
}

const aura = () => screen.getByLabelText('当前焦点人物 村长')
const toggle = () => fireEvent.click(screen.getByRole('button', { name: '配音开关' }))
const resolvedAudio = () => ttsApi.synthesize.mockResolvedValue(voiceFile)

beforeEach(() => {
  vi.clearAllMocks()
  localStorage.setItem('token', `tts-test-${++account}`)
  gameAudio.configure({ voiceEnabled: false, voiceVolume: 0.8, muted: false })
  gameAudio.setHidden(false)
  ttsApi.capabilities.mockResolvedValue({ configured: true, max_chars: 600 })
  resolvedAudio()
  media = []
  allowPlayback = true
  analyser = { getByteTimeDomainData: vi.fn(values => values.fill(170)), disconnect: vi.fn() }
  source = { connect: vi.fn(), disconnect: vi.fn() }
  vi.stubGlobal('AudioContext', class {
    state = 'running'
    destination = 'output'
    createGain = () => ({ connect: vi.fn(), gain: { value: 1 } })
    createAnalyser = () => analyser
    createMediaElementSource = () => source
    close = vi.fn().mockResolvedValue(undefined)
  })
  vi.stubGlobal('Audio', class {
    constructor(url) {
      this.src = url
      media.push(this)
    }
    play = vi.fn(async () => {
      if (!allowPlayback) throw new DOMException('gesture required', 'NotAllowedError')
      this.onplaying?.()
    })
    pause = vi.fn()
    load = vi.fn()
    removeAttribute = vi.fn()
  })
  vi.stubGlobal('URL', class extends URL {
    static createObjectURL = vi.fn(() => 'blob:voice-fixture')
    static revokeObjectURL = vi.fn()
  })
})

afterEach(() => {
  cleanup()
  gameAudio.dispose()
  vi.unstubAllGlobals()
  localStorage.removeItem('token')
})

describe('optional adventure voice acting', () => {
  it('requests nothing when disabled and no synthesis when the selected service is unconfigured', async () => {
    ttsApi.capabilities.mockResolvedValue({ configured: false, max_chars: 600 })
    render(<Fixture />)
    expect(aura()).toHaveAttribute('data-voice-active', 'false')
    expect(ttsApi.capabilities).not.toHaveBeenCalled()
    expect(ttsApi.synthesize).not.toHaveBeenCalled()
    toggle()
    await waitFor(() => expect(ttsApi.capabilities).toHaveBeenCalledTimes(1))
    expect(screen.getByRole('button', { name: '配音开关' })).toHaveAttribute('aria-pressed', 'true')
    expect(ttsApi.synthesize).not.toHaveBeenCalled()
    expect(aura()).toHaveAttribute('data-voice-active', 'false')
  })

  it('uses the current line, drives the aura with an analyser, and immediately cuts the clip on opt-out', async () => {
    const view = render(<Fixture />)
    toggle()
    await waitFor(() => expect(aura()).toHaveAttribute('data-voice-active', 'true'))
    const signal = ttsApi.synthesize.mock.calls[0][2]
    expect(ttsApi.synthesize).toHaveBeenCalledExactlyOnceWith('跟我进村。', 'npc', signal)
    await waitFor(() => expect(Number(aura().style.getPropertyValue('--speaker-voice-level'))).toBeGreaterThan(0))
    act(() => gameAudio.configure({ voiceVolume: 0.3 }))
    expect(media[0].volume).toBe(0.3)
    view.rerender(<Fixture current={{ ...segment }} />)
    expect(ttsApi.synthesize).toHaveBeenCalledTimes(1)
    toggle()
    expect(signal.aborted).toBe(true)
    expect(aura()).toHaveAttribute('data-voice-active', 'false')
    expect(aura().style.getPropertyValue('--speaker-voice-level')).toBe('')
    expect(media[0].pause).toHaveBeenCalledOnce()
    expect(media[0].load).toHaveBeenCalledOnce()
    expect(source.disconnect).toHaveBeenCalledOnce()
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:voice-fixture')
  })

  it('aborts late responses on advance, global mute, zero volume, and unmount', async () => {
    let resolveOld
    ttsApi.synthesize.mockImplementationOnce(() => new Promise(resolve => { resolveOld = resolve }))
    const { rerender, unmount } = render(<Fixture />)
    toggle()
    await waitFor(() => expect(ttsApi.synthesize).toHaveBeenCalledTimes(1))
    const oldSignal = ttsApi.synthesize.mock.calls[0][2]
    rerender(<Fixture current={{ role: 'dm', text: '窗外天亮了。' }} segmentKey="two" />)
    expect(oldSignal.aborted).toBe(true)
    await act(async () => resolveOld(voiceFile))
    await waitFor(() => expect(aura()).toHaveAttribute('data-voice-active', 'true'))
    expect(media).toHaveLength(1)
    expect(ttsApi.synthesize.mock.calls[1].slice(0, 2)).toEqual(['窗外天亮了。', 'dm'])
    act(() => gameAudio.configure({ muted: true }))
    expect(media[0].pause).toHaveBeenCalledOnce()
    expect(aura()).toHaveAttribute('data-voice-active', 'false')
    act(() => gameAudio.configure({ muted: false, voiceVolume: 0 }))
    expect(ttsApi.synthesize).toHaveBeenCalledTimes(2)
    act(() => gameAudio.configure({ voiceVolume: 0.8 }))
    await waitFor(() => expect(aura()).toHaveAttribute('data-voice-active', 'true'))
    const lastSignal = ttsApi.synthesize.mock.lastCall[2]
    unmount()
    expect(lastSignal.aborted).toBe(true)
    expect(media.at(-1).pause).toHaveBeenCalledOnce()
  })

  it('reuses the fetched clip when a document requires user activation', async () => {
    allowPlayback = false
    const { unmount } = render(<Fixture />)
    toggle()
    await waitFor(() => expect(media).toHaveLength(1))
    expect(aura()).toHaveAttribute('data-voice-active', 'false')
    allowPlayback = true
    fireEvent.click(document.body)
    await waitFor(() => expect(aura()).toHaveAttribute('data-voice-active', 'true'))
    expect(media[0].play).toHaveBeenCalledTimes(2)
    expect(ttsApi.synthesize).toHaveBeenCalledTimes(1)
    unmount()
  })

  it('allows preferences in the audio dialog while unconfigured and queries capability once', async () => {
    ttsApi.capabilities.mockResolvedValue({ configured: false, max_chars: 600 })
    render(<AudioControls />)
    const open = () => fireEvent.click(screen.getByRole('button', { name: '声音设置' }))
    open()
    expect(await screen.findByText(/当前尚未接入 TTS 密钥/)).toBeInTheDocument()
    const voice = screen.getByRole('button', { name: '角色配音（TTS 语音）' })
    const before = gameAudio.getSnapshot()
    fireEvent.click(voice)
    fireEvent.change(screen.getByRole('slider', { name: '配音音量' }), { target: { value: '24' } })
    expect(voice).toHaveAttribute('aria-pressed', 'true')
    expect(gameAudio.getSnapshot()).toMatchObject({
      voiceEnabled: true, voiceVolume: 0.24, musicVolume: before.musicVolume, sfxVolume: before.sfxVolume,
    })
    fireEvent.click(screen.getByRole('button', { name: '关闭声音设置' }))
    open()
    expect(await screen.findByText(/当前尚未接入 TTS 密钥/)).toBeInTheDocument()
    expect(ttsApi.capabilities).toHaveBeenCalledTimes(1)
    expect(ttsApi.synthesize).not.toHaveBeenCalled()
  })
})
