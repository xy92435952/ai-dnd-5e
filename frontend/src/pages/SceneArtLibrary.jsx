import { useState } from 'react'
import { Link } from 'react-router-dom'
import catalog from '../data/sceneArtCatalog.json'
import { getAdventureSceneArt } from '../utils/adventurePresentation'
import AdventureSceneArt from '../components/adventure/AdventureSceneArt'
import '../styles/adventure-art.css'
import '../styles/scene-art-library.css'
import '../styles/token-art-library.css'

export default function SceneArtLibrary() {
  const [location, setLocation] = useState('旅人的歇脚处')
  const [environment, setEnvironment] = useState('tavern')
  const [assetId, setAssetId] = useState('')
  const [time, setTime] = useState('白天')
  const [notice, setNotice] = useState('')
  const visual = { ...(environment ? { environment } : {}), ...(assetId ? { asset_id: assetId } : {}) }
  const art = getAdventureSceneArt({ location, time_of_day: time }, '', {
    current_location_id: 'preview',
    nodes: [{ id: 'preview', name: location, visual }],
  })
  const config = JSON.stringify({ visual }, null, 2)
  async function copyConfig() {
    try {
      await navigator.clipboard.writeText(config)
      setNotice('已复制场景配置。')
    } catch {
      setNotice('无法自动复制，请选中下方配置手动复制。')
    }
  }
  return <main className="scene-library-page" aria-label="场景素材库">
    <header className="scene-library-header">
      <div><span className="scene-library-eyebrow">冒险创作工具 · 通用场景</span><h1>为故事选择一个地方</h1>
        <p>九类场景插画，沿用同一套笔触与色彩。可跨模组复用，也可以保留中性背景。</p></div>
      <nav className="scene-library-nav" aria-label="美术素材导航"><Link to="/world-art">人物与生物</Link><Link to="/token-art">角色与棋子</Link><Link className="btn-ghost" to="/">返回主页</Link></nav>
    </header>
    <div className="scene-library-workbench">
      <section className="scene-library-preview" aria-label="场景效果预览">
        <div className="scene-library-stage">
          <AdventureSceneArt key={art.id || 'neutral'} art={art} />
          <div><span>{time} · 氛围预览</span><h2>{location || '未命名地点'}</h2>
            <p>{art.id ? catalog.assets.find(item => item.id === art.id)?.label : '中性背景'}</p></div>
        </div>
        <p className="scene-library-hint">插画只提供氛围。图中的家具、船只和帐篷不自动成为可交互对象。预览时段不会写入模组，也不会改变游戏里的光照规则。</p>
      </section>
      <section className="scene-library-settings" aria-label="作者场景配置">
        <h2>场景配置</h2>
        <label>地点名称<input value={location} maxLength={200} onChange={event => setLocation(event.target.value)} /></label>
        <label>环境类型<select value={environment} onChange={event => { setEnvironment(event.target.value); setNotice('') }}>
          <option value="">按地点名称匹配</option><option value="neutral">中性环境</option>
          {catalog.assets.map(item => <option key={item.environment} value={item.environment}>{item.label}</option>)}
        </select></label>
        <label>指定插画<select value={assetId} onChange={event => { setAssetId(event.target.value); setNotice('') }}>
          <option value="">按环境选择</option><option value="none">不使用插画</option>
          {catalog.assets.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </select></label>
        <label>预览时段<select value={time} onChange={event => setTime(event.target.value)}><option>白天</option><option>黄昏</option><option>夜晚</option></select></label>
        <p>指定插画优先于环境类型。将下面的 visual 字段加入 JSON 模组包中对应的 content.scenes 场景，再从主页导入模组。</p>
        <textarea aria-label="场景配置 JSON" value={config} readOnly rows={6} spellCheck={false} />
        <button type="button" className="btn-gold" onClick={copyConfig}>复制场景配置</button>
        <p role="status" className="scene-library-notice">{notice}</p>
      </section>
    </div>
    <section aria-label="内置场景插画" className="scene-library-grid">
      {catalog.assets.map(item => <button type="button" key={item.id} aria-label={`选择${item.label}插画`} aria-pressed={assetId === item.id}
        onClick={() => { setAssetId(item.id); setEnvironment(item.environment); setNotice('') }}>
        <img src={`/assets/${item.library}/${item.id}-640.webp`} alt="" width="640" height="360" loading="lazy" />
        <span><strong>{item.label}</strong><small>{item.library === 'scene-library-v2' ? '第二批' : '第一批'}</small></span>
      </button>)}
    </section>
  </main>
}
