import { useEffect, useState } from 'react'
import { charactersApi } from '../../api/client'

export default function BattleMasterObservationPanel({ character, busy, disabled, onObserve }) {
  const [options, setOptions] = useState(null)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)
  const [targetId, setTargetId] = useState('')
  const [method, setMethod] = useState('observe')
  const [fields, setFields] = useState([])
  const revision = character.command_context?.expected_session_revision
  const canLoad = Boolean(character.session_id) && !disabled
  useEffect(() => {
    if (!canLoad) return
    let current = true
    setOptions(null)
    setError('')
    charactersApi.observationOptions(character.id).then(data => {
      if (current) setOptions(data)
    }).catch(e => { if (current) setError(e.message) })
    return () => { current = false }
  }, [character.id, revision, canLoad, refresh])
  const target = options?.targets?.find(item => item.id === targetId)
  const blocked = busy || !canLoad || !options
  const canSubmit = !blocked && target?.methods?.includes(method) && fields.length === 2
  return <section className="inventory-section" aria-label="战斗大师了解敌人">
    <h3>了解敌人</h3>
    <p>战斗外观察或与目标互动1分钟，选择两项能力与你比较。观察会推进游戏内时间。</p>
    {!character.session_id && <p>进入战役后可观察身边的生物。</p>}
    {disabled && <p>战斗结束后可使用了解敌人。</p>}
    {canLoad && <>
      {error && <p role="alert">{error}</p>}
      <button type="button" className="btn-ghost" disabled={busy} onClick={() => setRefresh(n => n + 1)}>刷新可观察目标</button>
      {!options && !error && <p role="status">正在查看周围目标…</p>}
      {options && <>
        {!options.targets.length && <p>当前没有可确认在场的其他生物。</p>}
        <label>目标 <select aria-label="了解敌人的目标" value={target ? targetId : ''} disabled={blocked}
          onChange={e => setTargetId(e.target.value)}>
          <option value="">请选择目标</option>
          {options.targets.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>{' '}
        <label>方式 <select aria-label="了解敌人的方式" value={method} disabled={blocked} onChange={e => setMethod(e.target.value)}>
          <option value="observe" disabled={target && !target.methods.includes('observe')}>观察</option>
          <option value="interact" disabled={target && !target.methods.includes('interact')}>互动</option>
        </select></label>
        <fieldset disabled={blocked}>
          <legend>比较项目（选两项）</legend>
          {options.characteristics.map(field => <label key={field.id} style={{ marginRight: '1rem' }}>
            <input type="checkbox" checked={fields.includes(field.id)}
              disabled={!fields.includes(field.id) && fields.length >= 2}
              onChange={e => setFields(current => e.target.checked ? [...current, field.id] : current.filter(id => id !== field.id))} />
            {field.label}
          </label>)}
        </fieldset>
        {target && !target.methods.includes(method) && <p>当前无法使用此方式接触目标，请改选方式或目标。</p>}
        <button type="button" className="btn-gold" disabled={!canSubmit}
          onClick={() => onObserve({ target_id: targetId, characteristics: fields, method })}>
          {busy ? '正在确认观察结果…' : '花费1分钟了解目标'}
        </button>
        {options.reports?.length > 0 && <div aria-label="我的观察记录">
          <h4>我的观察记录</h4>
          {options.reports.map(report => <p key={report.id}>{report.text}<small>（游戏内第{report.minute}分钟）</small></p>)}
        </div>}
      </>}
    </>}
  </section>
}
