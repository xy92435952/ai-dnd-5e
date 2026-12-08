import { useState, useSyncExternalStore } from 'react'
import { gameAudio } from '../audio/gameAudio'
import { setRoleVoiceEnabled } from '../audio/voiceActing'
import { useTtsCapabilities } from '../hooks/useTtsCapabilities'
import { MUSIC_PLAYLISTS } from '../audio/musicCatalog'
import ModalDialog from './ModalDialog'
import '../styles/audio.css'

export default function AudioControls() {
  const [open, setOpen] = useState(false)
  const audio = useSyncExternalStore(gameAudio.subscribe, gameAudio.getSnapshot)
  const capabilities = useTtsCapabilities(open)
  const voiceStatus = capabilities?.configured === true
    ? audio.voiceEnabled ? '语音服务已就绪' : '已按你的偏好关闭角色配音'
    : capabilities?.configured === false ? '当前尚未接入 TTS 密钥。你的开关偏好已保存，接入密钥后将按此偏好生效。'
    : capabilities === undefined ? '正在读取语音服务状态…' : '语音服务状态暂不可用。配音偏好仍可保存。'
  const change = patch => { gameAudio.unlock(); gameAudio.configure(patch) }
  return <>
    <button type="button" className={`btn-ghost audio-launcher ${audio.muted ? 'is-muted' : ''}`}
      aria-label="声音设置" title={audio.muted ? '声音已静音' : '音乐与音效'}
      onClick={() => setOpen(true)}>
      <span aria-hidden="true">{audio.muted ? '♩' : '♫'}</span><span>声音</span>
    </button>
    {open && <ModalDialog label="音乐与音效" onClose={() => setOpen(false)} className="audio-dialog">
      <div className="audio-heading">
        <div><span className="audio-eyebrow">冒险之声</span><h2>音乐与音效</h2></div>
        <button type="button" className="btn-ghost" aria-label="关闭声音设置" onClick={() => setOpen(false)}>✕</button>
      </div>
      <p className="audio-description">让旋律陪你探索，让战斗有声有色。</p>
      <button type="button" className="audio-mute" aria-pressed={audio.muted} data-audio-silent
        onClick={() => change({ muted: !audio.muted })}>
        <span>{audio.muted ? '♩ 全部声音已静音' : '♫ 声音已开启'}</span>
        <b>{audio.muted ? '开启声音' : '全部静音'}</b>
      </button>
      {[
        ['musicVolume', '背景音乐', '大厅、探索与战斗配乐'],
        ['sfxVolume', '游戏音效', '按钮、掷骰与战斗反馈'],
      ].map(([key, label, hint]) => <label className="audio-slider" key={key}>
        <span><b>{label}</b><output>{Math.round(audio[key] * 100)}%</output></span>
        <input type="range" min="0" max="100" step="1" value={Math.round(audio[key] * 100)}
          aria-label={label} onChange={event => change({ [key]: Number(event.target.value) / 100 })} />
        <small>{hint}</small>
      </label>)}
      <section className="audio-voice" aria-label="角色配音选项">
        <button type="button" className="audio-mute" aria-label="角色配音（TTS 语音）"
          aria-pressed={audio.voiceEnabled} data-voice-control
          onClick={() => setRoleVoiceEnabled(!audio.voiceEnabled)}>
          <span>角色配音（TTS 语音）</span>
          <b>{audio.voiceEnabled ? '已开启' : '已关闭（仅文字演出）'}</b>
        </button>
        <label className="audio-slider">
          <span><b>配音音量</b><output>{Math.round(audio.voiceVolume * 100)}%</output></span>
          <input type="range" min="0" max="100" step="1" value={Math.round(audio.voiceVolume * 100)}
            aria-label="配音音量" onChange={event => gameAudio.configure({ voiceVolume: Number(event.target.value) / 100 })} />
          <small>开启后，当前对白会发送给已配置的语音服务。</small>
        </label>
        <p className="audio-status" role="status">{voiceStatus}</p>
      </section>
      {audio.track && <div className="audio-now-playing">
        <div>
          <small>{MUSIC_PLAYLISTS[audio.mood]?.title} · {MUSIC_PLAYLISTS[audio.mood]?.tracks.length} 首轮播</small>
          <strong>{audio.track.title}</strong>
          <span role="status">{audio.musicState === 'playing' ? '正在播放' : audio.musicState === 'loading' ? '正在载入' : '等待播放'}</span>
        </div>
        <button type="button" className="btn-ghost" data-audio-silent
          disabled={audio.muted || audio.musicVolume === 0} onClick={() => gameAudio.nextMusic()}>换一首</button>
      </div>}
      <div className="audio-footer">
        <button type="button" className="btn-ghost" data-audio-silent disabled={audio.muted || audio.sfxVolume === 0}
          onClick={() => { gameAudio.unlock(); gameAudio.play('hit') }}>试听战斗音效</button>
        <span>设置自动保存，仅影响你的设备。</span>
      </div>
      {!audio.unlocked && <p className="audio-status" role="status">点击按钮后开启声音。</p>}
      {audio.musicState === 'unavailable' && <p className="audio-status" role="status">
        音乐暂未播放，游戏可以继续。
        <button type="button" className="btn-ghost" onClick={() => gameAudio.unlock()}>重试播放</button>
      </p>}
    </ModalDialog>}
  </>
}
