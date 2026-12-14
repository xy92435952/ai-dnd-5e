import { useState } from 'react'
import { gameApi } from '../../api/client'
import { findUserGroup } from '../../utils/multiplayerTimeline'
import { isSceneAbsent } from '../../utils/scenePresence'
import '../../styles/table-dice.css'

const emotes = {
  nat_fire: ['🔥', '天命！'], applause: ['👏', '漂亮'], gasp: ['😱', '悬了'], skull: ['💀', '完蛋'],
}
const suggestions = ['我替你照亮细节', '我从侧面稳住支点', '我留意周围的动静']
const unable = new Set(['incapacitated', 'unconscious', 'paralyzed', 'stunned', 'petrified', 'dead',
  '失能', '昏迷', '麻痹', '石化', '震慑', '死亡'])

export function AssistanceBanner({ assist }) {
  if (!assist) return null
  return <div className="table-help-banner" role="status">
    🤝 {assist.helper_character_name} 已上前协助：「{assist.reason}」
    <strong>{assist.applied_effect === 'canceled_disadvantage' ? '已抵消劣势' : '已获得优势'}</strong>
  </div>
}

export function TableReactions({ sessionId, check, myUserId, onUpdate }) {
  const [sending, setSending] = useState(false)
  const [error, setError] = useState('')
  const react = async emote => {
    if (sending) return
    setSending(true)
    setError('')
    try {
      const response = await gameApi.reactToCheck(sessionId, check.check_id, emote)
      onUpdate({ ...response, type: 'dice_reaction_updated' })
    } catch (e) {
      setError(e.message || '喝彩发送失败')
    } finally {
      setSending(false)
    }
  }
  const mine = check.reactions?.find(row => row.user_id === myUserId)?.emote
  return <div className="table-reactions" onClick={e => e.stopPropagation()}>
    <div className="table-emotes" role="group" aria-label="桌边喝彩">
      {Object.entries(emotes).map(([key, [icon, label]]) => (
        <button key={key} type="button" disabled={sending} aria-pressed={key === mine}
          onClick={() => react(key)}>{icon} {label}</button>
      ))}
    </div>
    <div className="table-bubbles" aria-live="polite">
      {check.reactions?.map(row => <span key={row.user_id}>{row.display_name} {emotes[row.emote]?.[0]}</span>)}
    </div>
    {error && <small role="alert">{error}</small>}
  </div>
}

function helpBlock(character, actor, check, room, myUserId) {
  if (check.help_assist) return '已有队友协助本次检定'
  if (!character || character.id === check.actor_character_id) return '请先选择你操控的队友角色'
  if (isSceneAbsent(character) || isSceneAbsent(actor) || character.scene_presence?.present === false ||
    findUserGroup(room, myUserId)?.id !== findUserGroup(room, check.actor_user_id)?.id) return '需与检定者同在当前场景和分队'
  if (character.hp_current <= 0 || unable.has(character.life_state) ||
    character.conditions?.some(c => unable.has(String(c).toLowerCase()))) return '当前角色失能，无法协助'
  return ''
}

export default function MultiplayerDiceCeremony({
  check, myUserId, sessionId, character, actor, room, disabledReason, onUpdate, onClose,
}) {
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  if (!check) return null
  const pending = check.phase === 'pending'
  if (pending && check.actor_user_id === myUserId) return null
  const block = helpBlock(character, actor, check, room, myUserId) || disabledReason
  const help = async e => {
    e.preventDefault()
    if (block || busy || reason.trim().length < 2) return
    setBusy(true)
    setError('')
    try {
      onUpdate(await gameApi.helpCheck(sessionId, check.check_id, character.id, reason.trim()))
    } catch (err) {
      setError(err.message || '协助未能生效')
    } finally {
      setBusy(false)
    }
  }
  return <section className="table-dice" aria-label="同桌检定" data-phase={check.phase}>
    <header>
      <strong>🎲 {check.actor_name}{pending ? ' 即将进行' : ' · '}【{check.check_type}】检定（DC {check.dc}）</strong>
      {!pending && <button type="button" aria-label="收起桌边喝彩" onClick={onClose}>×</button>}
    </header>
    {pending ? <form onSubmit={help}>
      {check.context && <p>{check.context}</p>}
      <AssistanceBanner assist={check.help_assist} />
      <div className="table-ideas">{suggestions.map(text =>
        <button key={text} type="button" disabled={busy || !!block} onClick={() => setReason(text)}>{text}</button>)}</div>
      <div className="table-help-row">
        <input value={reason} maxLength={160} aria-label="协助理由" placeholder="你会如何帮忙？"
          disabled={busy || !!block} onChange={e => setReason(e.target.value)} />
        <button type="submit" disabled={busy || !!block || reason.trim().length < 2} title={block || undefined}>
          {busy ? '递交协助中…' : check.disadvantage ? '🤝 上前协助（抵消劣势）' : '🤝 上前协助（赋予优势）'}
        </button>
      </div>
      {block && <small>{block}</small>}
      {error && <small role="alert">{error}</small>}
    </form> : <>
      <p>骰面 {check.result?.d20}{check.result?.other_roll != null && ' / ' + check.result.other_roll}
        {' · 总值 '}{check.result?.total} · {check.result?.success ? '成功' : '失败'}
        {check.help_assist && ' · 🤝 ' + check.help_assist.helper_character_name + ' 协助'}</p>
      <TableReactions {...{ sessionId, check, myUserId, onUpdate }} />
    </>}
  </section>
}
