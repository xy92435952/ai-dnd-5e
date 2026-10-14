import { useEffect, useRef, useState } from 'react'
import { moduleArtApi } from '../api/moduleArt'
import { portraitGenerationApi } from '../api/portraitGeneration'
import CharacterPortrait from './CharacterPortrait'
import { defaultPortrait } from '../utils/characterArt'

export default function PortraitGenerator({ value, onChange, disabled, backstory }) {
  const [capabilities, setCapabilities] = useState(null)
  const [job, setJob] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [uncertain, setUncertain] = useState(false)
  const [capabilityError, setCapabilityError] = useState('')
  const [capabilityReload, setCapabilityReload] = useState(0)
  const request = useRef(null)
  const description = value.appearance_description || ''
  const pending = ['queued', 'generating'].includes(job?.status)
  useEffect(() => {
    let cancelled = false
    moduleArtApi.capabilities().then(data => { if (!cancelled) { setCapabilities(data); setCapabilityError('') } })
      .catch(e => { if (!cancelled) setCapabilityError(e.message) })
    return () => { cancelled = true }
  }, [capabilityReload])
  useEffect(() => {
    let cancelled = false
    let timer
    const controller = new AbortController()
    let failures = 0
    const load = async () => {
      try {
        const next = await portraitGenerationApi.latest(value.id, controller.signal)
        if (cancelled) return
        setJob(next); setError(''); failures = 0
        if (['queued', 'generating'].includes(next?.status)) timer = setTimeout(load, 3000)
      } catch (e) {
        if (cancelled) return
        setError(e.message)
        if (e.retryable !== false && (!e.status || e.status >= 500)) {
          timer = setTimeout(load, Math.min(5000 * ++failures, 30000))
        }
      }
    }
    load()
    return () => { cancelled = true; controller.abort(); clearTimeout(timer) }
  }, [value.id, pending])
  const refresh = async () => {
    setBusy(true); setError('')
    try { setJob(await portraitGenerationApi.latest(value.id)); setUncertain(false) }
    catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  const generate = async () => {
    const brief = { character_id: value.id || null, name: value.name || '', race: value.race || '',
      char_class: value.char_class || '', gender: value.gender || 'unspecified', gender_label: value.gender_label || '',
      appearance_description: description.trim() }
    const signature = JSON.stringify(brief)
    if (!request.current || request.current.signature !== signature) request.current = { id: crypto.randomUUID(), signature }
    setBusy(true); setError('')
    try {
      setJob(await portraitGenerationApi.start({ ...brief, request_id: request.current.id }))
      request.current = null; setUncertain(false)
    } catch (e) { setError(e.message); setUncertain(!e.status || e.status >= 500) }
    finally { setBusy(false) }
  }
  const candidate = job?.status === 'ready' && job.asset_id
    ? { ...value, portrait: { ...defaultPortrait(), source: 'upload', asset_id: job.asset_id } } : null
  return <section className="portrait-generator" aria-label="按外貌生成立绘">
    <label className="appearance-field">外貌描述
      <textarea rows={4} maxLength={1800} value={description || (pending ? job?.brief?.appearance_description || '' : '')} disabled={disabled || busy || pending}
        onChange={e => onChange({ ...value, appearance_description: e.target.value })}
        placeholder="例如：银白短发、琥珀色眼睛，左眉有旧伤，穿深绿色旅行斗篷，腰间挂着旧罗盘。" />
    </label>
    <p className="appearance-hint">描述年龄感、体型、发色、服装与标志物；生图会结合当前种族、职业与性别。外貌描述随角色保存。</p>
    {(backstory || value.backstory) && <button type="button" disabled={disabled || busy || pending}
      onClick={() => onChange({ ...value, appearance_description: (backstory || value.backstory).slice(0, 1800) })}>从背景故事复制，再调整外貌</button>}
    {capabilityError && <p role="alert" className="appearance-error">无法读取生图开通状态：{capabilityError}
      <button type="button" onClick={() => setCapabilityReload(n => n + 1)}>重新连接生图功能</button></p>}
    {(capabilities?.enabled || error || job) && <div className="portrait-generation-actions">
      {capabilities?.enabled && <button type="button" disabled={disabled || busy || pending || uncertain || description.trim().length < 6}
        onClick={generate}>{pending ? '立绘正在后台绘制…' : '根据外貌生成立绘'}</button>}
      <button type="button" disabled={busy} onClick={refresh}>刷新生成状态</button>
    </div>}
    {capabilities?.enabled && <p className="appearance-hint">{!capabilities.unlimited && `每次生成使用 1 次生图请求，与模组共用每日 ${capabilities.daily_limit} 次额度。`}完成后先预览，确认采用并保存角色形象；结果也会保留在“我的自设图片”。</p>}
    {pending && <p role="status">正在绘制，通常需要几十秒。可以离开页面，稍后回来查看。</p>}
    {error && <p role="alert" className="appearance-error">{error}</p>}
    {uncertain && <p className="appearance-hint">提交结果尚未确认，任务可能已在后台开始。请先刷新生成状态；不会自动重复生图。</p>}
    {job?.status === 'failed' && <div><p role="alert" className="appearance-error">{job.error}</p>
      {capabilities?.enabled && (capabilities.unlimited || job.attempts < 2) && <button type="button" disabled={busy || disabled || uncertain} onClick={async () => {
        setBusy(true); setError('')
        try { setJob(await portraitGenerationApi.retry(job.id)); setUncertain(false) } catch (e) { setError(e.message); setUncertain(!e.status || e.status >= 500) }
        finally { setBusy(false) }
      }}>核对用量后重试这张立绘</button>}</div>}
    {candidate && <div className="portrait-generation-result">
      <CharacterPortrait entity={candidate} />
      <div><strong>立绘已完成</strong><p className="appearance-hint">{job.brief?.appearance_description}</p>
        <button type="button" disabled={disabled || busy || value.portrait?.asset_id === job.asset_id}
          onClick={() => onChange({ ...value, appearance_description: description || job.brief?.appearance_description || '', portrait: candidate.portrait })}>
          {value.portrait?.asset_id === job.asset_id ? '已选用，保存角色后生效' : '使用这张立绘'}</button></div>
    </div>}
  </section>
}
