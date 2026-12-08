import { useSyncExternalStore } from 'react'
import { SILENT_VOICE } from '../../audio/voiceActing'
import CharacterPortrait from '../CharacterPortrait'

const silentSnapshot = () => SILENT_VOICE
const subscribeSilent = () => () => {}

/**
 * AdventureSpeakerStage — 《极乐迪斯科》式左侧动态说话人立绘舞台 + 四重阵营/情绪光晕
 */
export default function AdventureSpeakerStage({ stageFocus, onSelectFocus, voiceMeter }) {
  const voice = useSyncExternalStore(voiceMeter?.subscribe || subscribeSilent, voiceMeter?.getSnapshot || silentSnapshot)
  const speaker = stageFocus?.speaker
  const candidates = stageFocus?.candidates || []
  const activeKey = stageFocus?.activeKey || 'scene'

  if (!speaker && candidates.length === 0) return null

  return (
    <div className="v2-speaker-stage-shell" data-mode={stageFocus?.mode || 'scene'}>
      {speaker && (
        <div
          className="v2-speaker-portrait-stage"
          data-tone={speaker.tone || 'neutral'}
          data-aura={speaker.tone || 'neutral'}
          data-voice-active={voice.active}
          style={voice.active ? { '--speaker-voice-level': voice.level } : undefined}
          aria-label={`当前焦点人物 ${speaker.name}`}
        >
          <div className="v2-speaker-stance-crown">{speaker.crownLabel}</div>
          <div className="v2-speaker-frame">
            <CharacterPortrait entity={speaker.entity} className="v2-speaker-portrait-img" />
            <div className="v2-speaker-nameplate">
              <div className="v2-speaker-name-group">
                <strong>{speaker.name}</strong>
                <span>{speaker.roleLabel}</span>
              </div>
              <em className="v2-speaker-attitude">{speaker.moodLabel}</em>
            </div>
          </div>
        </div>
      )}

      {candidates.length > 0 && (
        <div className="v2-stage-focus-switcher" role="group" aria-label="舞台镜头焦点切换">
          {candidates.map(candidate => (
            <button
              key={candidate.key}
              type="button"
              className={`v2-focus-pill${activeKey === candidate.key ? ' active' : ''}`}
              data-tone={candidate.tone}
              aria-pressed={activeKey === candidate.key}
              onClick={() => onSelectFocus?.(candidate.key)}
            >
              {candidate.name}
            </button>
          ))}
          <button
            type="button"
            className={`v2-focus-pill${activeKey === 'scene' ? ' active' : ''}`}
            aria-pressed={activeKey === 'scene'}
            onClick={() => onSelectFocus?.('scene')}
          >
            纯环境远景
          </button>
        </div>
      )}
    </div>
  )
}
