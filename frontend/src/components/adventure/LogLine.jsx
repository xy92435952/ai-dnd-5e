import LogFeedbackButton from '../LogFeedbackButton'
/**
 * LogLine — chat 模式下日志列表里的单条气泡。
 *
 * 按 entry.role 选样式：dm（金色羊皮纸）/ player（蓝）/ companion（绿）/ dice（金色 mono）/ system（灰小字）
 *
 * 从 Adventure.jsx 抽出，extractNarrative 用于兼容历史 JSON 格式 log。
 */
import { useRef, useState } from 'react'
import { extractNarrative } from '../../utils/dialogue'
import { renderLightMarkdown } from '../../utils/markdown'
import { presentAdventureLog } from '../../utils/adventureLogPresentation'
import { detectLogSpeaker } from '../../utils/adventureSpeakerFocus'

function visibilityLabel(visibility) {
  const scope = visibility?.scope
  if (scope === 'private') return '私密'
  if (scope === 'group') return '分队'
  return ''
}

function VisibilityBadge({ visibility, shared = false }) {
  const label = visibilityLabel(visibility) || (shared ? '已向全队透露' : '')
  if (!label) return null
  return (
    <span className={`dialogue-log-visibility ${visibility?.scope || 'party'}`}>
      {label}
    </span>
  )
}

function LogShell({ flag, role, entryRole, speakerTone, speakerFocused, onFocusSpeaker, children }) {
  return (
    <div
      className={`dialogue-log-item ${role}${speakerFocused ? ' v2-speaker-focused' : ''}`}
      data-speaker-tone={speakerTone || undefined}
      role="listitem"
      aria-label={`日志 ${entryRole}`}
      onClick={onFocusSpeaker ? event => {
        if (!event.target.closest('button[data-whisper-share]')) onFocusSpeaker()
      } : undefined}
    >
      {flag}
      {children}
    </div>
  )
}

export default function LogLine({
  entry,
  people = [],
  partyCharacters = [],
  activeSpeakerKey = '',
  onFocusSpeaker = null,
  onShareWhisper = null,
  onFeedback = null,
}) {
  const [sharing, setSharing] = useState(false)
  const sharingRef = useRef(false)
  const role = entry.role
  const txt = presentAdventureLog(extractNarrative(entry.content), role)
  const flag = !entry.localOnly && <LogFeedbackButton logId={entry.id} content={txt} onFeedback={onFeedback} />
  const detectedSpeaker = (people.length > 0 || partyCharacters.length > 0 || role === 'dm' || role === 'companion' || role === 'whisper')
    ? detectLogSpeaker({ entry, people, partyCharacters })
    : null
  const speakerFocused = Boolean(detectedSpeaker && activeSpeakerKey && detectedSpeaker.key === activeSpeakerKey)
  const handleSelectSpeaker = detectedSpeaker && onFocusSpeaker
    ? () => onFocusSpeaker(detectedSpeaker.key)
    : null

  if (role === 'whisper') {
    const { skill_label: skill, character_name: character, passive_score: score, shared } = entry.dice_result || {}
    const share = async event => {
      event.stopPropagation()
      if (sharingRef.current) return
      sharingRef.current = true
      setSharing(true)
      try {
        await onShareWhisper(entry.id)
      } finally {
        sharingRef.current = false
        setSharing(false)
      }
    }
    const badge = <span>✦ [{skill} · {character} 被动 {score}]</span>
    return (
      <LogShell flag={flag} role="whisper" entryRole="低语" speakerTone="whisper"
        speakerFocused={speakerFocused} onFocusSpeaker={handleSelectSpeaker}>
        <div className="dialogue-whisper-heading">
          {handleSelectSpeaker
            ? <button type="button" className="dialogue-whisper-focus">{badge}</button>
            : badge}
          <VisibilityBadge visibility={entry.visibility} shared={Boolean(shared && entry.visibility?.shared_by_user_id)} />
        </div>
        <p className="dialogue-log-line dialogue-log-line-whisper">{renderLightMarkdown(txt, '#c4b5fd')}</p>
        {onShareWhisper && entry.visibility?.scope === 'private' && (
          <button type="button" className="dialogue-whisper-share" data-whisper-share disabled={sharing} onClick={share}>
            {sharing ? '正在透露…' : '向队友透露这条直觉'}
          </button>
        )}
      </LogShell>
    )
  }
  if (role === 'dm') {
    return (
      <LogShell flag={flag}
        role="dm"
        entryRole="DM"
        speakerTone={detectedSpeaker?.tone}
        speakerFocused={speakerFocused}
        onFocusSpeaker={handleSelectSpeaker}
      >
        <p className="dialogue-log-line dialogue-log-line-dm">
          <VisibilityBadge visibility={entry.visibility} />
          {renderLightMarkdown(txt, 'var(--amber)')}
        </p>
      </LogShell>
    )
  }
  if (role === 'player') {
    return (
      <LogShell flag={flag} role="player" entryRole="玩家">
        <p className="dialogue-log-line dialogue-log-line-player">► {renderLightMarkdown(txt, '#fff8dd')}</p>
      </LogShell>
    )
  }
  if (role === 'companion') {
    const speaker = entry.speaker || entry.companion_speaker || '队友'
    return (
      <LogShell flag={flag}
        role="companion"
        entryRole={`队友 ${speaker}`}
        speakerTone={detectedSpeaker?.tone || 'ally'}
        speakerFocused={speakerFocused}
        onFocusSpeaker={handleSelectSpeaker}
      >
        <p className="dialogue-log-line dialogue-log-line-companion">❖ {speaker}：{renderLightMarkdown(txt, '#a8f0c0')}</p>
      </LogShell>
    )
  }
  if (role === 'dice') {
    return (
      <LogShell flag={flag} role="dice" entryRole="骰子">
        <p className="dialogue-log-line dialogue-log-line-dice">🎲 {txt}</p>
      </LogShell>
    )
  }
  // system / other
  return (
    <LogShell flag={flag} role="system" entryRole="系统">
      <p className="dialogue-log-line dialogue-log-line-system">
        {txt}
      </p>
    </LogShell>
  )
}
