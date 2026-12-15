import { useEffect, useRef, useState } from 'react'
import { charactersApi } from '../api/client'
import { detectWebGlTier } from '../utils/combatRendererMode'
import { miniatureLabels, resolveMiniatureSpec } from '../utils/miniaturePresetResolver'
import { finishes } from '../utils/miniatureFinishes'
import '../styles/character-miniatures.css'

const defaults = { source: 'auto', preset_id: null, asset_id: null, finish: 'paint', scale: 1, facing_deg: 0 }
const modes = { auto: '自动匹配', preset: '内置雕像', upload: '我的 GLB', standee: '2.5D 立牌' }

function Turntable({ spec, label }) {
  const canvas = useRef(null)
  const preview = useRef(null)
  const latest = useRef(spec)
  const [tier] = useState(detectWebGlTier)
  const [status, setStatus] = useState(tier === 'none' ? 'fallback' : 'loading')
  useEffect(() => {
    latest.current = spec
    try { preview.current?.update(spec) }
    catch { preview.current?.dispose(); preview.current = null; setStatus('fallback') }
  }, [spec])
  useEffect(() => {
    if (tier === 'none') return
    let closed = false
    import('../utils/miniaturePreview').then(({ createMiniaturePreview }) => {
      if (closed) return
      preview.current = createMiniaturePreview(canvas.current, tier, setStatus)
      preview.current.update(latest.current)
    }).catch(() => {
      if (closed) return
      preview.current?.dispose()
      preview.current = null
      setStatus('fallback')
    })
    return () => {
      closed = true
      preview.current?.dispose()
      preview.current = null
    }
  }, [tier])
  return <div className="mini-turntable">
    <canvas ref={canvas} aria-label="棋子旋转鉴赏台" hidden={status === 'fallback'} />
    {status === 'fallback' && <strong>✦ {label}</strong>}
    <small>{{ loading: '正在装配棋子…', ready: '拖动旋转 · 360°', failed: '模型读取失败，暂用内置雕像',
      fallback: '当前设备无法预览 3D，仍可设置与保存' }[status]}</small>
  </div>
}

function Workshop({ character, onChange, disabled, run, miniature, spec, label }) {
  const filePicker = useRef(null)
  const request = useRef(null)
  const libraryRequest = useRef(null)
  const [library, setLibrary] = useState(null)
  const [browsing, setBrowsing] = useState(miniature.source === 'upload')
  const [removing, setRemoving] = useState(null)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const mode = browsing ? 'upload' : miniature.source
  const change = patch => onChange({ ...miniature, ...patch })
  const select = (source, asset = null) => {
    setBrowsing(source === 'upload')
    setError('')
    setMessage('')
    setRemoving(null)
    if (source === 'upload' && !asset) return
    const preset = spec.variant === 'cube' ? 'gelatinous_cube' : spec.preset
    change({ source, preset_id: source === 'preset' ? (preset || 'fighter') : null, asset_id: asset?.asset_id ?? null })
  }
  function browse() {
    const controller = new AbortController()
    libraryRequest.current?.abort()
    libraryRequest.current = controller
    setError('')
    charactersApi.miniatureLibrary(controller.signal).then(items => {
      if (!controller.signal.aborted) setLibrary(items)
    }).catch(e => { if (!controller.signal.aborted) setError(e.message || '模型库读取失败') })
  }
  useEffect(() => {
    if (browsing) browse()
    return () => libraryRequest.current?.abort()
  }, [browsing])
  useEffect(() => () => request.current?.abort(), [])
  const perform = action => {
    if (disabled || request.current) return
    const controller = new AbortController()
    request.current = controller
    setMessage('')
    setError('')
    void run(async () => {
      try { await action(controller.signal) }
      catch (e) {
        if (!controller.signal.aborted) setError(e.message || '棋子操作失败，请重试')
      } finally { request.current = null }
    }, '棋子')
  }
  const upload = file => {
    if (!file) return
    perform(async signal => {
      const { inspectGlb, MAX_GLB_BYTES } = await import('../utils/miniatureModels')
      if (!/\.glb$/i.test(file.name)) throw new Error('请选择 .glb 文件')
      if (file.size > MAX_GLB_BYTES) throw new Error('模型不能超过 8 MB')
      inspectGlb(await file.arrayBuffer())
      signal.throwIfAborted()
      const asset = await charactersApi.uploadMiniature(file, signal)
      signal.throwIfAborted()
      libraryRequest.current?.abort()
      setLibrary(items => [asset, ...(items || []).filter(item => item.asset_id !== asset.asset_id)])
      select('upload', asset)
      setMessage('已选用「' + asset.label + '」，保存角色后生效。')
    })
  }
  const remove = item => {
    if (removing !== item.asset_id) { setRemoving(item.asset_id); return }
    perform(async signal => {
      await charactersApi.deleteMiniature(item.asset_id, signal)
      signal.throwIfAborted()
      libraryRequest.current?.abort()
      setRemoving(null)
      setLibrary(items => items.filter(other => other.asset_id !== item.asset_id))
    })
  }
  return <div className="mini-workshop">
    {spec.format === 'sculpt' ? <Turntable spec={spec} label={label} /> :
      <div className="mini-turntable"><strong>✦ {label}</strong><small>按角色形象显示亚克力立牌</small></div>}
    <div className="mini-options">
      <div className="mini-tabs" role="group" aria-label="棋子来源">
        {Object.entries(modes).map(([id, title]) => <button key={id} type="button" disabled={disabled}
          aria-pressed={mode === id} onClick={() => select(id)}>{title}</button>)}
      </div>
      {mode === 'preset' && <label className="mini-choice">雕像预设
        <select value={miniature.preset_id} disabled={disabled} onChange={e => change({ preset_id: e.target.value })}>
          {Object.entries(miniatureLabels).map(([id, title]) => <option key={id} value={id}>{title}</option>)}
        </select></label>}
      {browsing && <>
        <div className="mini-drop" onDragOver={e => e.preventDefault()} onDrop={e => {
          e.preventDefault()
          upload(e.dataTransfer.files[0])
        }}>
          <input ref={filePicker} hidden type="file" aria-label="上传自设 GLB" accept=".glb,model/gltf-binary"
            onChange={e => { upload(e.target.files?.[0]); e.target.value = '' }} />
          <button type="button" disabled={disabled} onClick={() => filePicker.current.click()}>上传 .GLB</button>
          <span>拖入单个模型 · ≤ 8 MB · ≤ 40 万面<br/>纹理须内嵌，绑定后同桌成员可下载</span>
        </div>
        <div className="mini-library" aria-label="我的棋子库">
          <div><b>个人模型库 · {library?.length ?? '…'}</b><button type="button" onClick={browse} disabled={disabled}>刷新模型库</button></div>
          {library?.map(item => <div key={item.asset_id}>
            <button type="button" aria-pressed={item.asset_id === miniature.asset_id} disabled={disabled}
              onClick={() => select('upload', item)}>{item.label} · {item.triangle_count.toLocaleString()} 面</button>
            <button type="button" disabled={disabled || item.asset_id === miniature.asset_id}
              onClick={() => remove(item)}>{removing === item.asset_id ? '确认删除' : '删除'}</button>
          </div>)}
          {miniature.source !== 'upload' && <small>未选择文件时，仍保留当前棋子。</small>}
        </div>
      </>}
      {spec.format === 'sculpt' && <>
        <div className="mini-finishes" role="group" aria-label="桌面涂装">
          {Object.entries(finishes).map(([id, [name]]) =>
            <button key={id} type="button" disabled={disabled} aria-pressed={miniature.finish === id}
              onClick={() => change({ finish: id })}><i data-metal={id}/>{name}</button>)}
        </div>
        <label>棋子尺寸<input aria-label="棋子尺寸" type="range" min=".6" max="1.6" step=".05" value={miniature.scale}
          disabled={disabled} onChange={e => change({ scale: Number(e.target.value) })} />
          <span>{Math.round(miniature.scale * 100)}%</span></label>
        <label>正面校准<input aria-label="正面校准" type="range" min="-180" max="180" step="1" value={miniature.facing_deg}
          disabled={disabled} onChange={e => change({ facing_deg: Number(e.target.value) })} />
          <span>{miniature.facing_deg}°</span></label>
        <div className="mini-commands">
          <button type="button" disabled={disabled} onClick={() => change({ scale: 1, facing_deg: 0 })}>复位尺寸与朝向</button>
          <button type="button" disabled={disabled} onClick={() => perform(async signal => {
            const { exportMiniature } = await import('../utils/miniaturePreview')
            await exportMiniature(spec, character.name || label, signal)
          })}>导出棋子 .GLB</button>
        </div>
      </>}
      {error && <p role="alert" className="appearance-error">{error}</p>}
      {message && <p role="status">{message}</p>}
    </div>
  </div>
}

export default function CharacterMiniatureEditor(props) {
  const [expanded, setExpanded] = useState(false)
  const miniature = { ...defaults, ...props.character.miniature }
  const spec = resolveMiniatureSpec(props.character)
  const preset = spec.variant === 'cube' ? 'gelatinous_cube' : spec.preset
  const label = spec.assetId ? '自设 GLB' : miniatureLabels[preset] || '2.5D 立牌'
  return <section className="mini-studio" aria-label="战斗棋子">
    <button type="button" className="mini-studio-title" aria-expanded={expanded} disabled={props.disabled}
      onClick={() => setExpanded(value => !value)}>
      <b>✦ 棋子铸造工坊</b><span>{label}{spec.format === 'sculpt' && ' · ' + finishes[miniature.finish][0]}</span>
      <span aria-hidden="true">{expanded ? '−' : '＋'}</span>
    </button>
    {expanded && <Workshop {...props} miniature={miniature} spec={spec} label={label} />}
  </section>
}
