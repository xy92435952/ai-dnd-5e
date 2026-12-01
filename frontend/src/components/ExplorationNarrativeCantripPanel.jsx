import { useEffect, useState } from 'react'
import { gameApi } from '../api/client'
import './ExplorationApproachPanel.css'
import './ExplorationSleepPanel.css'

const spells = {
  'minor-illusion': { label: '次级幻象', effect: '声响或图像', prompt: '例如一串脚步声' },
  prestidigitation: { label: '魔法伎俩', effect: '清洁小物件', prompt: '例如让污痕慢慢褪去' },
  'mage-hand': { label: '法师之手', effect: '显现幽灵手', prompt: '例如手掌朝上' },
}
const axes = [['x', '横向格'], ['y', '纵向格'], ['z', '高度（尺）']]

export default function ExplorationNarrativeCantripPanel({ sessionId, characterId, userId, revision, disabled, onChanged, viewOnly = false }) {
  const [view, setView] = useState(null)
  const [chosen, setChosen] = useState('')
  const [pointDraft, setPointDraft] = useState({})
  const [illusionMode, setIllusionMode] = useState('sound')
  const [objectId, setObjectId] = useState('')
  const [intent, setIntent] = useState('')
  const [busy, setBusy] = useState(false)
  const [pending, setPending] = useState(() => !viewOnly && gameApi.pendingNarrativeCantrip(sessionId, characterId, userId))
  const [expanded, setExpanded] = useState(pending)
  const [result, setResult] = useState(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)

  useEffect(() => {
    let current = true
    gameApi.narrativeCantripView(sessionId, characterId)
      .then(value => { if (current) setView(value) })
      .catch(cause => { if (current) setError(cause.message || '暂时无法读取探索戏法。') })
    return () => { current = false }
  }, [sessionId, characterId, revision, refresh])

  if (viewOnly && !view?.observed_images?.length) return null
  if (!view?.spells?.length && !view?.observed_images?.length && !view?.dismissible_illusion_id
      && !pending && !result && !error) return null

  const spell = view?.spells?.includes(chosen) ? chosen : view?.spells?.[0]
  const cleaning = spell === 'prestidigitation'
  const image = spell === 'minor-illusion' && illusionMode === 'image'
  const currentObject = view?.cleanable_objects?.some(item => item.id === objectId) ? objectId : ''
  const point = Object.fromEntries(axes.map(([axis]) => [axis, pointDraft[axis] ?? view?.board?.origin?.[axis] ?? 0]))
  const blocked = disabled || busy || pending || Boolean(view?.disabled_reason) || view?.session_revision !== revision

  async function settle(recover, interaction) {
    setBusy(true)
    setError('')
    try {
      const command = interaction || {
        spell, intent: intent.trim(),
        ...(image ? { illusion_mode: 'image' } : {}),
        ...(cleaning ? { object_id: currentObject } : {
          point: Object.fromEntries(axes.map(([axis]) => [axis, Number(point[axis])]))
        }),
      }
      const outcome = recover
        ? await gameApi.recoverNarrativeCantrip(sessionId, characterId, userId)
        : await gameApi.castNarrativeCantrip(sessionId, characterId, userId, {
          ...command, expected_session_revision: view.session_revision, expected_world_tick: view.world_tick,
        })
      setResult(outcome)
      await onChanged?.()
    } catch (cause) {
      setError(cause.message || '无法确认戏法结果。')
      if (cause.status === 409) {
        try {
          await onChanged?.()
        } catch { /* Retain the command error if the scene refresh also fails. */ }
      }
    } finally {
      setPending(gameApi.pendingNarrativeCantrip(sessionId, characterId, userId))
      setRefresh(value => value + 1)
      setBusy(false)
    }
  }

  return <details className="exploration-approach exploration-sleep" open={expanded}
    onToggle={event => setExpanded(event.currentTarget.open)}>
    <summary>{viewOnly ? '战场物件 · 你的视角' : '探索戏法 · AI 主持'}</summary>
    <div className="approach-content">
      {spell && <p>AI 根据你的意图选择表现。施法、物品和计时由游戏规则结算。</p>}
      {error && <p role="alert">{error}</p>}
      {result && <p role="status">{result.narration}</p>}
      {pending && <button type="button" className="btn-gold" disabled={disabled || busy}
        onClick={() => settle(true)}>取回原施法结果</button>}
      {view?.disabled_reason && !pending && <p role="status">{view.disabled_reason}</p>}
      {view?.active?.length > 0 && <ul aria-label="仍在生效的戏法">
        {view.active.map(effect => <li key={effect.spell}>
          {spells[effect.spell].label}{effect.illusion_mode === 'image' && ' · 图像'}，位置 ({effect.point.x}, {effect.point.y})，
          高 {effect.point.z} 尺，剩 {(effect.expires_at_tick - view.world_tick) * 6} 秒
        </li>)}
      </ul>}
      {view?.observed_images?.length > 0 && <ul aria-label="可见的场景物件">
        {view.observed_images.map(item => <li key={item.id}>
          <span>{item.object_name}，位置 ({item.point.x}, {item.point.y}){item.faint && ' · 微弱的幻象'}</span>
          {!viewOnly && !item.faint && <div className="sleep-aim-actions">
            <button type="button" className="btn-ghost" disabled={blocked}
              onClick={() => settle(false, { operation: 'examine', illusion_id: item.id })}>仔细查看</button>
            <button type="button" className="btn-ghost" disabled={blocked || !item.can_touch}
              onClick={() => settle(false, { operation: 'touch', illusion_id: item.id })}>触摸</button>
          </div>}
        </li>)}
      </ul>}
      {!viewOnly && view?.dismissible_illusion_id && <button type="button" className="btn-ghost" disabled={blocked}
        onClick={() => settle(false, { operation: 'dismiss', illusion_id: view.dismissible_illusion_id })}>解消次级幻象</button>}
      {!viewOnly && spell && view?.board && <form onSubmit={event => {
        event.preventDefault()
        if (!blocked && (!cleaning || currentObject)) settle(false)
      }}>
        <div className="sleep-aim-actions">
          <label>探索戏法
            <select value={spell} disabled={blocked} onChange={event => {
              setChosen(event.target.value)
              setIntent('')
            }}>
              {view.spells.map(id => <option key={id} value={id}>{spells[id].label} · {spells[id].effect}</option>)}
            </select>
          </label>
          {spell === 'minor-illusion' && <label>幻象形式
            <select value={illusionMode} disabled={blocked} onChange={event => {
              setIllusionMode(event.target.value)
              setIntent('')
            }}>
              <option value="sound">声响</option>
              <option value="image">物体图像</option>
            </select>
          </label>}
          {cleaning && <label>清洁物件
            <select value={currentObject} required disabled={blocked} onChange={event => setObjectId(event.target.value)}>
              <option value="">{view.cleanable_objects.length ? '选择物件' : '附近无可清洁的物件'}</option>
              {view.cleanable_objects.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
            </select>
          </label>}
        </div>
        {!cleaning && <div className="sleep-aim-controls">
          {axes.map(([axis, label]) => <label key={axis}>{label}
            <input type="number" min={0} required step={axis === 'z' ? 'any' : 1}
              max={axis === 'x' ? view.board.width - 1 : axis === 'y' ? view.board.height - 1 : 10000}
              value={point[axis]} disabled={blocked}
              onChange={event => setPointDraft(previous => ({ ...previous, [axis]: event.target.value }))} />
          </label>)}
        </div>}
        <div className="sleep-aim-actions">
          <label>表现意图（可选）
            <input value={intent} maxLength={200} placeholder={image ? '例如一个木箱' : spells[spell].prompt} disabled={blocked}
              onChange={event => setIntent(event.target.value)} />
          </label>
          <button type="submit" className="btn-gold" disabled={blocked || (cleaning && !currentObject)}>施放戏法</button>
        </div>
      </form>}
    </div>
  </details>
}
