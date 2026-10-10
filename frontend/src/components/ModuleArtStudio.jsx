import { useCallback, useEffect, useState } from 'react'
import ModalDialog from './ModalDialog'
import { moduleArtApi } from '../api/moduleArt'
import { useModuleArtUrl } from '../hooks/useModuleArtwork'
import { BUILTIN_ART } from '../utils/characterArt'
import scenes from '../data/sceneArtCatalog.json'
import '../styles/module-art.css'

const statuses = { queued: '排队中', generating: '正在绘制', ready: '已完成', reused: '复用内置素材',
  failed: '生成失败', deferred: '超出本次上限', skipped: '保持作者设置', cancelled: '已停止' }
const kinds = { scene: '场景', npc: '人物', monster: '怪物' }

function ArtCard({ asset, onRetry, busy, canRetry }) {
  const generated = useModuleArtUrl(asset.status === 'ready' ? asset.id : null)
  const built = BUILTIN_ART.find(a => a.id === asset.builtin_id)
  const scene = scenes.assets.find(a => a.id === asset.builtin_id)
  const src = generated || built?.path || (scene && `/assets/${scene.library}/${scene.id}-640.webp`)
  return <article className="module-art-card" data-kind={asset.kind}>
    <div className="module-art-preview">{src ? <img src={src} alt={asset.name} loading="lazy" />
      : <span>{asset.status === 'generating' ? '✧ 正在绘制…' : kinds[asset.kind]}</span>}</div>
    <div className="module-art-card-body"><small>{kinds[asset.kind]} · {statuses[asset.status] || asset.status}</small>
      <h3>{asset.name}</h3>{asset.error && <p>{asset.error}</p>}
      {canRetry && asset.status === 'failed' && asset.attempts < 2 && <button type="button" className="btn-ghost" disabled={busy}
        onClick={() => onRetry(asset.id)}>重试这张图片</button>}
      {generated && <a href={generated} download={`${asset.kind}-${asset.id}.webp`}>下载图片</a>}
    </div>
  </article>
}

export default function ModuleArtStudio({ module, capabilities, onClose }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [maxImages, setMaxImages] = useState(Math.min(capabilities?.max_images || 6, 6))
  const refresh = useCallback(async () => setData(await moduleArtApi.get(module.id)), [module.id])
  useEffect(() => {
    let cancelled = false
    let timer
    const load = async () => {
      try {
        const result = await moduleArtApi.get(module.id)
        if (cancelled) return
        setData(result)
        if (['waiting', 'active'].includes(result.status) || result.assets.some(a => a.status === 'generating')) timer = setTimeout(load, 4000)
      } catch (e) { if (!cancelled) setError(e.message) }
    }
    load()
    return () => { cancelled = true; clearTimeout(timer) }
  }, [module.id, data?.status])
  const run = async action => {
    setBusy(true); setError('')
    try { await action(); await refresh() } catch (e) { setError(e.message) }
    finally { setBusy(false) }
  }
  const completed = data?.assets.filter(a => ['ready', 'reused'].includes(a.status)).length || 0
  const pending = data && ['waiting', 'active'].includes(data.status)
  return <ModalDialog label={`${module.name}的美术资产`} className="module-art-dialog" onClose={onClose}>
    <header><div><small>模组美术工坊</small><h2>{module.name}</h2></div>
      <button className="btn-ghost" type="button" onClick={onClose}>关闭</button></header>
    <p>场景、人物和怪物共用一套奇幻插画风格。已有美术会直接复用，头像与棋子使用同一张立绘。</p>
    {error && <p role="alert" className="module-art-error">{error}</p>}
    {data?.error && <p role="alert">{data.error}</p>}
    {!data && !error && <p role="status">正在读取资产…</p>}
    {data?.status === 'none' && <div className="module-art-start">
      <label>本次最多生成 <select value={maxImages} onChange={e => setMaxImages(Number(e.target.value))}>
        {Array.from({ length: capabilities?.max_images || 6 }, (_, i) => <option key={i} value={i + 1}>{i + 1} 张</option>)}
      </select></label>
      <button type="button" className="btn-gold" disabled={busy || !capabilities?.enabled || module.parse_status !== 'done'}
        onClick={() => run(() => moduleArtApi.start(module.id, maxImages))}>生成模组配图</button>
    </div>}
    {data && data.status !== 'none' && <div className="module-art-progress" role="status">
      <span>{data.status === 'waiting' ? '等待模组解析完成' : `已有 ${completed} 项美术可用`}
        {pending ? ' · 后台绘制中，可以先开始冒险' : data.status === 'partial' ? ' · 部分图片需要重试' : ''}</span>
      {pending && <button type="button" className="btn-ghost" disabled={busy}
        onClick={() => run(() => moduleArtApi.cancel(module.id))}>停止后续生成</button>}
    </div>}
    <div className="module-art-grid">{data?.assets.map(asset => <ArtCard key={asset.id} asset={asset} busy={busy} canRetry={capabilities?.enabled && data.status !== 'cancelled'}
      onRetry={id => run(() => moduleArtApi.retry(id))} />)}</div>
    <p className="module-art-note">生成会使用生图额度，每张失败图片最多手动重试一次；超时也可能已计费。停止后，正在处理的一张仍可能完成。缺少人物或怪物绑定编号的模组，图片可在这里下载使用。</p>
  </ModalDialog>
}
