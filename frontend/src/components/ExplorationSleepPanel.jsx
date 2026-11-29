import { useEffect, useState } from 'react'
import { gameApi } from '../api/client'
import './ExplorationApproachPanel.css'
import './ExplorationSleepPanel.css'

const axes = [['x', '横向格'], ['y', '纵向格'], ['z', '高度（尺）']]
const directions = [
  ['0_-1', '北'], ['1_-1', '东北'], ['1_0', '东'], ['1_1', '东南'],
  ['0_1', '南'], ['-1_1', '西南'], ['-1_0', '西'], ['-1_-1', '西北'],
]
const spells = {
  sleep: { name: '睡眠术', effect: '昏睡', view: 'explorationSleepView',
    cast: 'castExplorationSleep', recover: 'recoverExplorationSleep', pending: 'pendingExplorationSleep' },
  'color-spray': { name: '七彩喷射', effect: '失明', view: 'explorationColorSprayView',
    cast: 'castExplorationColorSpray', recover: 'recoverExplorationColorSpray', pending: 'pendingExplorationColorSpray' },
}
const pointLabel = ({ x, y, z }) => `(${x}, ${y}${z ? `，高 ${z} 尺` : ''})`

export default function ExplorationAreaSpellPanel({ sessionId, characterId, userId, revision, disabled, onChanged,
  spell = 'sleep' }) {
  const actions = spells[spell]
  const cone = spell === 'color-spray'
  const [view, setView] = useState(null)
  const [draft, setDraft] = useState({})
  const [direction, setDirection] = useState('')
  const [includeOrigin, setIncludeOrigin] = useState(false)
  const [preview, setPreview] = useState(null)
  const [selectedResource, setSelectedResource] = useState('')
  const [subtle, setSubtle] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [result, setResult] = useState(null)
  const [pending, setPending] = useState(() => gameApi[actions.pending](sessionId, characterId, userId))
  const [expanded, setExpanded] = useState(pending)

  useEffect(() => {
    let live = true
    gameApi[actions.view](sessionId, characterId).then(value => {
      if (live) setView(value)
    }).catch(cause => {
      if (live) setError(cause.message || `暂时无法读取${actions.name}。`)
    })
    return () => { live = false }
  }, [actions, sessionId, characterId, revision])

  if (!view?.board && !view?.slot_levels?.length && !view?.magic_initiate && !pending && !result && !error) return null

  const options = (view?.slot_levels || []).map(level => ({ value: String(level), label: level + ' 环法术位' }))
  if (view?.magic_initiate) options.push({ value: 'feat', label: '魔法学徒免费次数' })
  const resource = options.some(option => option.value === selectedResource) ? selectedResource : options[0]?.value || ''
  const castLevel = resource === 'feat' ? 1 : Number(resource)
  const values = Object.fromEntries(axes.map(([axis]) => [axis, draft[axis] ?? view?.board?.origin?.[axis] ?? 0]))
  const point = Object.fromEntries(axes.map(([axis]) => [axis, Number(values[axis])]))
  const choice = cone ? { direction, include_origin: includeOrigin } : point
  const pointKey = JSON.stringify(choice)
  const verified = preview?.pointKey === pointKey && preview.view.session_revision === view?.session_revision
    ? preview.view : null
  const blocked = disabled || busy || pending || Boolean(view?.disabled_reason)

  async function inspect(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const fresh = await gameApi[actions.view](sessionId, characterId, choice)
      setView(fresh)
      setPreview({ pointKey, view: fresh })
    } catch (cause) {
      setPreview(null)
      setError(cause.message || '无法确认此次瞄准。')
    } finally {
      setBusy(false)
    }
  }

  async function settle(recover = false) {
    setBusy(true)
    setError('')
    try {
      const next = recover
        ? await gameApi[actions.recover](sessionId, characterId, userId)
        : await gameApi[actions.cast](sessionId, characterId, userId, {
          expected_session_revision: verified.session_revision, expected_world_tick: verified.world_tick,
          ...(cone ? choice : { center: point }), spell_level: castLevel,
          resource: resource === 'feat' ? 'magic_initiate' : 'slot',
          metamagic: subtle && view.subtle ? 'subtle' : null,
        })
      setResult(next)
      setPreview(null)
      await onChanged?.()
    } catch (cause) {
      setError(cause.message || '无法确认施法结果。')
    } finally {
      setPending(gameApi[actions.pending](sessionId, characterId, userId))
      setBusy(false)
    }
  }

  return <details className="exploration-approach exploration-sleep" open={expanded}
    onToggle={event => setExpanded(event.currentTarget.open)}>
    <summary>探索施法 · {actions.name}</summary>
    <div className="approach-content">
      {error && <p role="alert">{error}</p>}
      {pending && <div role="status">这次施法还有结果待确认。
        <button type="button" className="btn-gold" disabled={disabled || busy} onClick={() => settle(true)}>取回施法结果</button>
      </div>}
      {result && <p role="status">{result.narration}
        {result.affected_names?.length > 0 && ` ${actions.effect}：` + result.affected_names.join('、') + '。'}
      </p>}
      {view?.disabled_reason && !pending && <p role="status">{view.disabled_reason}</p>}
      {view?.board && <form onSubmit={inspect}>
        {cone ? <div className="sleep-aim-actions">
          <label>锥形方向
            <select value={direction} disabled={blocked} required onChange={event => setDirection(event.target.value)}>
              <option value="">选择方向</option>
              {directions.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <label><input type="checkbox" checked={includeOrigin} disabled={blocked}
            onChange={event => setIncludeOrigin(event.target.checked)} />包含施法者所在格</label>
        </div> : <div className="sleep-aim-controls">
          {axes.map(([axis, label]) => <label key={axis}>{label}
            <input name={axis} type="number" min={0} required step={axis === 'z' ? 'any' : 1}
              max={axis === 'x' ? view.board.width - 1 : axis === 'y' ? view.board.height - 1 : 10000}
              value={values[axis]} disabled={blocked}
              onChange={event => setDraft(previous => ({ ...previous, [axis]: event.target.value }))} />
          </label>)}
        </div>}
        <div className="sleep-aim-actions">
          <label>施法资源
            <select value={resource} disabled={blocked || !options.length}
              onChange={event => setSelectedResource(event.target.value)}>
              {options.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
            </select>
          </label>
          {view.subtle && <label><input type="checkbox" checked={subtle} disabled={blocked}
            onChange={event => setSubtle(event.target.checked)} />精妙超魔</label>}
          <button type="submit" className="btn-ghost" disabled={blocked || (cone && !direction)}>{cone ? '预览七彩喷射范围' : '预览睡眠术落点'}</button>
        </div>
        {cone && castLevel > 0 && <p>{6 + 2 * (castLevel - 1)}d10 生命池按当前生命值从低到高分配。失明持续至下一个六秒时段。</p>}
        {verified?.preview && <div className="sleep-aim-result">
          <p role="status">{cone ? '锥形原点' : '预计落点'} {pointLabel(verified.preview.actual_center)}。
            {cone && `向${directions.find(([value]) => value === direction)?.[1]}延伸 15 尺。`}
            {verified.preview.targets.length > 0
              ? ' 范围内可见生物：' + verified.preview.targets.map(target => target.name).join('、') + '。'
              : '范围内没有可见生物。'}
          </p>
          <button type="button" className="btn-gold" disabled={blocked || !resource}
            onClick={() => settle()}>施放{actions.name}</button>
        </div>}
      </form>}
    </div>
  </details>
}
