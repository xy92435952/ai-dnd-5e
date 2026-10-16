import { beforeEach, describe, expect, it, vi } from 'vitest'
const { play, unlock } = vi.hoisted(() => ({ play: vi.fn(), unlock: vi.fn() }))
vi.mock('./gameAudio', () => ({ gameAudio: { play, unlock } }))
import { handleAudioClick } from './buttonAudio'
describe('button audio', () => {
  beforeEach(() => { play.mockClear(); unlock.mockClear(); document.body.replaceChildren() })
  it('plays once for a nested icon click and for a keyboard activation', () => {
    const button = document.createElement('button')
    const icon = document.createElement('span'); button.append(icon); document.body.append(button)
    handleAudioClick({ target: icon }); expect(play).toHaveBeenCalledTimes(1)
    handleAudioClick({ target: button, detail: 0 }); expect(play).toHaveBeenCalledTimes(2)
  })
  it('keeps disabled and explicitly silent controls quiet', () => {
    const button = document.createElement('button'); button.disabled = true
    handleAudioClick({ target: button }); expect(unlock).not.toHaveBeenCalled()
    button.disabled = false; button.dataset.audioSilent = ''
    handleAudioClick({ target: button }); expect(unlock).toHaveBeenCalledTimes(1)
    expect(play).not.toHaveBeenCalled()
  })
})
