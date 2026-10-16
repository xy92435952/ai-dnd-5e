import { useCallback, useEffect, useRef, useState } from 'react'
import ModalDialog from './ModalDialog'
import { moduleArtApi } from '../api/moduleArt'
import { useModuleArtUrl } from '../hooks/useModuleArtwork'
import { BUILTIN_ART } from '../utils/characterArt'
import scenes from '../data/sceneArtCatalog.json'
import '../styles/module-art.css'

const statuses = { queued: '排队中', generating: '正在绘制', ready: '已完成', reused: '复用内置素材',
  failed: '生成失败', deferred: '超出本次上限', skipped: '保持作者设置', cancelled: '已停止' }
const kinds = { scene: '场景', npc: '人物', monster: '怪物' }

function ArtCard({ asset, onRetry, onPreview, onEdit, busy, canRetry, unlimited }) {
  const generated = useModuleArtUrl(asset.status === 'ready' ? asset.id : null)
  const built = BUILTIN_ART.find(a => a.id === asset.builtin_id)
  const scene = scenes.assets.find(a => a.id === asset.builtin_id)
  const src = generated || built?.path || (scene && `/assets/${scene.library}/${scene.id}-640.webp`)
  return <article className="module-art-card" data-kind={asset.kind}>
    {src ? <button type="button" className="module-art-preview" aria-label={`查看${asset.name}大图`}
      onClick={() => onPreview(asset)}><img src={src} alt={asset.name} loading="lazy" /><span className="module-art-zoom">查看大图</span></button>
      : <div className="module-art-preview"><span>{asset.status === 'generating' ? '✧ 正在绘制…' : kinds[asset.kind]}</span></div>}
    <div className="module-art-card-body"><small>{kinds[asset.kind]} · {statuses[asset.status] || asset.status}</small>
      <h3>{asset.name}</h3>{asset.error && <p>{asset.error}</p>}
      {canRetry && asset.status === 'failed' && (unlimited || asset.attempts < 2) && <button type="button" className="btn-ghost" disabled={busy}
        onClick={() => onRetry(asset.id)}>重试这张图片</button>}
      {['failed', 'deferred', 'cancelled'].includes(asset.status) && <button type="button" className="btn-ghost" disabled={busy} onClick={() => onEdit(asset)}>修改配图描述</button>}
      {generated && <a href={generated} download={`${asset.kind}-${asset.id}.webp`}>下载图片</a>}
    </div>
  </article>
}

function ArtPreview({ asset, onClose }) {
  const generated = useModuleArtUrl(asset.status === 'ready' ? asset.id : null)
  const built = BUILTIN_ART.find(a => a.id === asset.builtin_id)
  const scene = scenes.assets.find(a => a.id === asset.builtin_id)
  const src = generated || built?.path || (scene && `/assets/${scene.library}/${scene.id}-1280.webp`)
  return <ModalDialog label={`${asset.name}大图`} className="module-art-lightbox" onClose={onClose}>
    <header><h2>{asset.name}</h2><button type="button" className="btn-ghost" onClick={onClose}>返回工坊</button></header>
    {src ? <img src={src} alt={asset.name} /> : <p role="status">正在读取图片…</p>}
    {generated && <a href={generated} download={`${asset.kind}-${asset.id}.webp`}>下载原图</a>}
  </ModalDialog>
}

export default function ModuleArtStudio({ module, capabilities, onClose }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [filter, setFilter] = useState('all')
  const [preview, setPreview] = useState(null)
  const [editing, setEditing] = useState(null)
  const [description, setDescription] = useState('')
  const busyRef = useRef(false)
  const unlimited = capabilities?.unlimited
  const [maxImages, setMaxImages] = useState(Math.min(capabilities?.max_images || 6, 6))
  const refresh = useCallback(async () => setData(await moduleArtApi.get(module.id)), [module.id])
  useEffect(() => {
    let cancelled = false
    let timer
    let failures = 0
    const controller = new AbortController()
    const load = async () => {
      try {
        const result = await moduleArtApi.get(module.id, controller.signal)
        if (cancelled) return
        setData(result); setError(''); failures = 0
        if (['waiting', 'active'].includes(result.status) || result.assets.some(a => a.status === 'generating')) timer = setTimeout(load, 4000)
      } catch (e) {
        if (cancelled) return
        setError(e.message)
        if (e.retryable !== false && (!e.status || e.status >= 500)) timer = setTimeout(load, Math.min(5000 * ++failures, 30000))
      }
    }
    load()
    return () => { cancelled = true; controller.abort(); clearTimeout(timer) }
  }, [module.id, data?.status])
  const run = async action => {
    if (busyRef.current) return
    busyRef.current = true
    setBusy(true); setError('')
    try { await action(); await refresh() } catch (e) { setError(e.message) }
    finally { busyRef.current = false; setBusy(false) }
  }
  const completed = data?.assets.filter(a => ['ready', 'reused'].includes(a.status)).length || 0
  const pending = data && ['waiting', 'active'].includes(data.status)
  const total = data?.assets.filter(a => a.status !== 'skipped').length || 0
  const remaining = data?.assets.filter(a => ['deferred', 'cancelled', 'failed'].includes(a.status)).length || 0
  const failed = data?.assets.filter(a => a.status === 'failed').length || 0
  return <ModalDialog label={`${module.name}的美术资产`} className="module-art-dialog" onClose={onClose}>
    <header><div><small>模组美术工坊</small><h2>{module.name}</h2></div>
      <button className="btn-ghost" type="button" onClick={onClose}>关闭</button></header>
    <p>场景、人物和怪物共用一套奇幻插画风格。已有美术会直接复用，头像与棋子使用同一张立绘。</p>
    {error && <p role="alert" className="module-art-error">{error}</p>}
    {error && <button type="button" className="btn-ghost" disabled={busy} onClick={() => run(refresh)}>重新读取</button>}
    {data?.preflight && <details className="module-art-note"><summary>开局检查 · {data.preflight.playable ? '基本内容已具备' : '需要补充内容'} · {data.preflight.art_total ? `配图 ${data.preflight.art_ready}/${data.preflight.art_total}` : '尚未准备配图'}</summary>
      <p>{data.preflight.scope}</p><ul>{data.preflight.issues.map((item, index) => <li key={index}>{item.level === 'error' ? '需修正：' : '请核对：'}{item.text}</li>)}</ul>
    </details>}
    {data?.error && <p role="alert">{data.error}</p>}
    {!data && !error && <p role="status">正在读取资产…</p>}
    {data?.status === 'none' && !capabilities?.enabled && <p className="module-art-note">这个模组还没有生成配图，冒险中会使用基础素材。</p>}
    {data?.status === 'none' && capabilities?.enabled && <div className="module-art-start">
      {unlimited ? <span>为所有场景、人物和怪物准备配图</span> : <label>本次最多生成 <select value={maxImages} onChange={e => setMaxImages(Number(e.target.value))}>
        {Array.from({ length: capabilities?.max_images || 6 }, (_, i) => <option key={i} value={i + 1}>{i + 1} 张</option>)}
      </select></label>}
      <button type="button" className="btn-gold" disabled={busy || !capabilities?.enabled || module.parse_status !== 'done'}
        onClick={() => run(() => moduleArtApi.start(module.id, unlimited ? undefined : maxImages))}>生成模组配图</button>
    </div>}
    {data && data.status !== 'none' && <div className="module-art-progress">
      <div className="module-art-progress-summary"><span role="status">{data.status === 'waiting' ? '等待模组解析完成' : `${completed} / ${total} 项美术已就绪`}
        {pending ? ' · 后台绘制中，可以先开始冒险' : failed ? ` · ${failed} 项需要重试` : remaining ? ' · 可以继续补齐配图' : ''}</span>
        {total > 0 && <progress aria-label="模组配图完成进度" value={completed} max={total} />}</div>
      {pending && <button type="button" className="btn-ghost" disabled={busy}
        onClick={() => run(() => moduleArtApi.cancel(module.id))}>停止后续生成</button>}
      {!pending && unlimited && capabilities.enabled && remaining > 0 && <button type="button" className="btn-gold" disabled={busy}
        onClick={() => run(() => moduleArtApi.resume(module.id))}>补全剩余 {remaining} 项配图</button>}
    </div>}
    {!!data?.assets.length && <nav className="module-art-filters" aria-label="素材分类">{Object.entries({ all: '全部', ...kinds }).map(([key, label]) =>
      <button key={key} type="button" aria-pressed={filter === key} onClick={() => setFilter(key)}>{label} <span>{data.assets.filter(a => key === 'all' || a.kind === key).length}</span></button>)}</nav>}
    <div className="module-art-grid">{data?.assets.filter(a => filter === 'all' || a.kind === filter).map(asset => <ArtCard key={asset.id} asset={asset} busy={busy} unlimited={unlimited} onPreview={setPreview} onEdit={asset => { setEditing(asset); setDescription(asset.art_brief || '') }} canRetry={capabilities?.enabled && data.status !== 'cancelled'}
      onRetry={id => run(() => moduleArtApi.retry(id))} />)}</div>
    {capabilities?.enabled && <p className="module-art-note">{unlimited ? '内部版不限生成张数与重试次数。补全时保留已完成图片；' : '每张失败图片最多手动重试一次；'}失败重试会再次调用生图服务。停止后，正在处理的一张仍可能完成。</p>}
    {editing && <ModalDialog label="修改配图描述" onClose={() => { if (!busy) setEditing(null) }}>
      <h2>{editing.name} · 配图描述</h2><p>只写玩家能看到的外观，避免秘密身份与剧情答案。保存不会开始生成；随后手动重试或补全配图。</p>
      <label>公开外观<textarea value={description} maxLength={1800} rows={6} disabled={busy} onChange={event => setDescription(event.target.value)} /></label>
      <button type="button" className="btn-gold" disabled={busy || !description.trim()} onClick={() => run(async () => { await moduleArtApi.editBrief(editing.id, description, editing.brief_revision); setEditing(null) })}>保存描述</button>
      <button type="button" className="btn-ghost" disabled={busy} onClick={() => setEditing(null)}>取消</button>
    </ModalDialog>}
    {preview && <ArtPreview asset={preview} onClose={() => setPreview(null)} />}
  </ModalDialog>
}
