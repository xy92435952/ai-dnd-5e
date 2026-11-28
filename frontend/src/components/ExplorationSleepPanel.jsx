import { useEffect, useState } from 'react'
import { gameApi } from '../api/client'
import './ExplorationApproachPanel.css'
import './ExplorationSleepPanel.css'

const axes = [['x', '横向格'], ['y', '纵向格'], ['z', '高度（尺）']]
const pointLabel = ({ x, y, z }) => `(${x}, ${y}${z ? `，高 ${z} 尺` : ''})`

export default function ExplorationSleepPanel({ sessionId, characterId, userId, revision, disabled, onChanged }) {
  const [view, setView] = useState(null)
  const [draft, setDraft] = useState({})
  const [preview, setPreview] = useState(null)
  const [selectedResource, setSelectedResource] = useState('')
  const [subtle, setSubtle] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)
  const [pending, setPending] = useState(() => gameApi.pendingExplorationSleep(sessionId, characterId, userId))
  const [expanded, setExpanded] = useState(pending)

  useEffect(() => {
    let live = true
    gameApi.explorationSleepView(sessionId, characterId).then(value => {
      if (live) setView(value)
    }).catch(cause => {
      if (live) setError(cause.message || '暂时无法读取睡眠术。')
    })
    return () => { live = false }
  }, [sessionId, characterId, revision])

  if (!view?.board && !view?.slot_levels?.length && !view?.magic_initiate && !pending && !result && !error) return null

  const options = (view?.slot_levels || []).map(level => ({ value: String(level), label: level + ' 环法术位' }))
  if (view?.magic_initiate) options.push({ value: 'feat', label: '魔法学徒免费次数' })
  const resource = options.some(option => option.value === selectedResource) ? selectedResource : options[0]?.value || ''
  const values = Object.fromEntries(axes.map(([axis]) => [axis, draft[axis] ?? view?.board?.origin?.[axis] ?? 0]))
  const point = Object.fromEntries(axes.map(([axis]) => [axis, Number(values[axis])]))
  const pointKey = JSON.stringify(point)
  const verified = preview?.pointKey === pointKey && preview.view.session_revision === view?.session_revision
    ? preview.view : null
  const blocked = disabled || busy || pending || Boolean(view?.disabled_reason)

  async function inspect(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const fresh = await gameApi.explorationSleepView(sessionId, characterId, point)
      setView(fresh)
      setPreview({ pointKey, view: fresh })
    } catch (cause) {
      setPreview(null)
      setError(cause.message || '无法确认此落点。')
    } finally {
      setBusy(false)
    }
  }

  async function settle(recover = false) {
    setBusy(true)
    setError('')
    try {
      const next = recover
        ? await gameApi.recoverExplorationSleep(sessionId, characterId, userId)
        : await gameApi.castExplorationSleep(sessionId, characterId, userId, {
          expected_session_revision: verified.session_revision, expected_world_tick: verified.world_tick,
          center: point, spell_level: resource === 'feat' ? 1 : Number(resource),
          resource: resource === 'feat' ? 'magic_initiate' : 'slot',
          metamagic: subtle && view.subtle ? 'subtle' : null,
        })
      setResult(next)
      setPreview(null)
      await onChanged?.()
    } catch (cause) {
      setError(cause.message || '无法确认施法结果。')
    } finally {
      setPending(gameApi.pendingExplorationSleep(sessionId, characterId, userId))
      setBusy(false)
    }
  }

  return <details className="exploration-approach exploration-sleep" open={expanded}
    onToggle={event => setExpanded(event.currentTarget.open)}>
    <summary>探索施法 · 睡眠术</summary>
    <div className="approach-content">
      {error && <p role="alert">{error}</p>}
      {pending && <div role="status">这次施法还有结果待确认。
        <button type="button" className="btn-gold" disabled={disabled || busy} onClick={() => settle(true)}>取回施法结果</button>
      </div>}
      {result && <p role="status">{result.narration}
        {result.affected_names?.length > 0 && ' 昏睡：' + result.affected_names.join('、') + '。'}
      </p>}
      {view?.disabled_reason && !pending && <p role="status">{view.disabled_reason}</p>}
      {view?.board && <form onSubmit={inspect}>
        <div className="sleep-aim-controls">
          {axes.map(([axis, label]) => <label key={axis}>{label}
            <input name={axis} type="number" min={0} required step={axis === 'z' ? 'any' : 1}
              max={axis === 'x' ? view.board.width - 1 : axis === 'y' ? view.board.height - 1 : 10000}
              value={values[axis]} disabled={blocked}
              onChange={event => setDraft(previous => ({ ...previous, [axis]: event.target.value }))} />
          </label>)}
        </div>
        <div className="sleep-aim-actions">
          <label>施法资源
            <select value={resource} disabled={blocked || !options.length}
              onChange={event => setSelectedResource(event.target.value)}>
              {options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          </label>
          {view.subtle && <label><input type="checkbox" checked={subtle} disabled={blocked}
            onChange={event => setSubtle(event.target.checked)} />精妙超魔</label>}
          <button type="submit" className="btn-ghost" disabled={blocked}>预览睡眠术落点</button>
        </div>
        {verified?.preview && <div className="sleep-aim-result">
          <p role="status">预计落点 {pointLabel(verified.preview.actual_center)}。
            {verified.preview.targets.length > 0
              ? ' 范围内可见生物：' + verified.preview.targets.map(target => target.name).join('、') + '。'
              : '范围内没有可见生物。'}
          </p>
          <button type="button" className="btn-gold" disabled={blocked || !resource}
            onClick={() => settle()}>施放睡眠术</button>
        </div>}
      </form>}
    </div>
  </details>
}
