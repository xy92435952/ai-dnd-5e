import { useState } from 'react'
import { Link } from 'react-router-dom'
import CharacterPortrait from '../components/CharacterPortrait'
import EntityMedallion from '../components/EntityMedallion'
import { BUILTIN_ART, defaultPortrait } from '../utils/characterArt'
import '../styles/world-art-library.css'

const KINDS = [['all', '全部素材'], ['character', '冒险者'], ['npc', 'NPC 人物'], ['monster', '生物与敌人']]
const PAGE_SIZE = 12

export default function WorldArtLibrary() {
  const [kind, setKind] = useState('all')
  const [search, setSearch] = useState('')
  const [page, setPage] = useState(0)
  const [selectedId, setSelectedId] = useState('npc-guard-v1')
  const [entityId, setEntityId] = useState('harbor-guard')
  const [scope, setScope] = useState('party')
  const [useAs, setUseAs] = useState('npc')
  const [requiresFact, setRequiresFact] = useState('')
  const [notice, setNotice] = useState('')
  const selected = BUILTIN_ART.find(asset => asset.id === selectedId) || BUILTIN_ART[0]
  const portrait = { source: 'builtin', asset_id: selected.id, crop: selected.crop || defaultPortrait().crop }
  const entity = { name: selected.label, portrait, is_enemy: selected.kind === 'monster' }
  const q = search.trim().toLowerCase()
  const filtered = BUILTIN_ART.filter(asset => (kind === 'all' || (asset.kind || 'character') === kind)
    && [asset.label, asset.id, asset.family, asset.race, asset.class].filter(Boolean).join(' ').toLowerCase().includes(q))
  const pages = Math.max(1, Math.ceil(filtered.length / PAGE_SIZE))
  const currentPage = Math.min(page, pages - 1)
  const visual = { asset_id: selected.id, crop: portrait.crop, visibility: { scope },
    ...(requiresFact.trim() ? { requires_fact: requiresFact.trim() } : {}) }
  const isMonster = useAs === 'monster'
  const config = JSON.stringify({ [isMonster ? 'id' : 'entity_id']: entityId.trim(), visual }, null, 2)
  const valid = /^[a-zA-Z0-9_-]{1,100}$/.test(entityId.trim())
    && (!requiresFact.trim() || /^[a-zA-Z0-9_:-]{1,100}$/.test(requiresFact.trim()))
  const clearNotice = action => { action(); setNotice('') }
  async function copy() {
    try { await navigator.clipboard.writeText(config); setNotice('外观配置已复制。') }
    catch { setNotice('无法自动复制，请选中下方配置复制。') }
  }
  return <main className="world-art-page" aria-label="人物与生物素材库">
    <header><div><span className="world-art-eyebrow">冒险创作工具 · 人物与生物</span><h1>让故事中的相遇，有一张面孔</h1>
      <p>从已有立绘选择外观、查看头像与棋子效果，再把配置加入模组。资源选择不改变规则数值。</p></div>
      <nav aria-label="美术素材导航"><Link to="/scene-art">场景插画</Link><Link to="/token-art">职业纹章与棋子</Link><Link to="/">返回主页</Link></nav>
    </header>
    <section className="world-art-workbench" aria-label="外观配置">
      <div className="world-art-preview"><CharacterPortrait entity={entity} />
        <div className="world-art-tokens">{['lg', 'md', 'sm'].map(size => <EntityMedallion key={size} entity={entity} size={size} />)}</div>
      </div>
      <div className="world-art-config"><h2>{selected.label}</h2><p>{selected.description || '人类冒险者基础外观；具体身份和能力由你的角色决定。'}</p>
        <label>配置用途<select value={useAs} onChange={e => clearNotice(() => setUseAs(e.target.value))}><option value="npc">探索人物（NPC）</option><option value="monster">战斗生物／敌人</option></select></label>
        <label>模组中的人物／生物编号<input value={entityId} maxLength={100} onChange={e => clearNotice(() => setEntityId(e.target.value))} /></label>
        <label>外观公开范围<select value={scope} onChange={e => clearNotice(() => setScope(e.target.value))}><option value="party">已知实体可见</option><option value="dm">仅主持人保留</option></select></label>
        <label>揭示外观所需的线索编号（可选）<input value={requiresFact} maxLength={100} placeholder="例如 mimic-revealed" onChange={e => clearNotice(() => setRequiresFact(e.target.value))} /></label>
        <p>伪装、真身等外观可等待指定线索公开后再显示；人物本身也必须已对玩家公开。没有对应素材时使用通用徽章。</p>
        {!valid && <p role="alert">编号请使用英文字母、数字、短横线或下划线；线索编号还可包含冒号。</p>}
        <textarea aria-label="人物外观配置 JSON" value={config} rows={11} readOnly spellCheck={false} />
        <div className="world-art-actions"><button className="btn-gold" type="button" disabled={!valid} onClick={copy}>复制外观配置</button>
          <a href={selected.path} download>下载 WebP</a></div>
        <p role="status">{notice}</p>
        <details><summary>如何用于模组</summary><p>将配置合并到 content.{isMonster ? 'monsters' : 'npcs'} 中的相应条目，保留原有名称、剧情与数值。
          {!isMonster && ' NPC 的 entity_id 还须指向 gameplay_world.entities 中 kind 为 npc 的同编号实体。'}
          线索编号对应世界 facts 的 ID。导入时会校验资源和人物关联；本页预览不会修改存档。</p></details>
      </div>
    </section>
    <section aria-label="选择基础立绘">
      <div className="world-art-filters"><label>素材类型<select value={kind} onChange={e => { setKind(e.target.value); setPage(0) }}>{KINDS.map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
        <label>寻找立绘<input type="search" value={search} placeholder="名称或英文关键词" onChange={e => { setSearch(e.target.value); setPage(0) }} /></label>
        <span aria-live="polite">{filtered.length} 张符合筛选</span></div>
      <div className="world-art-grid">{filtered.slice(currentPage * PAGE_SIZE, (currentPage + 1) * PAGE_SIZE).map(asset =>
        <button type="button" key={asset.id} aria-label={`选择${asset.label}立绘`} aria-pressed={selectedId === asset.id}
          onClick={() => clearNotice(() => { setSelectedId(asset.id); setUseAs(asset.kind === 'monster' ? 'monster' : 'npc') })}>
          <img src={asset.path} alt="" loading="lazy" width="800" height="1200" /><strong>{asset.label}</strong>
        </button>)}</div>
      {!filtered.length && <p>没有找到对应立绘，试试其他名称或分类。</p>}
      {pages > 1 && <nav className="world-art-pagination" aria-label="素材翻页"><button type="button" className="btn-ghost" disabled={!currentPage} onClick={() => setPage(currentPage - 1)}>上一页</button><span>{currentPage + 1} / {pages}</span><button type="button" className="btn-ghost" disabled={currentPage === pages - 1} onClick={() => setPage(currentPage + 1)}>下一页</button></nav>}
    </section>
    <footer><a href="/assets/world-library-v1/preview.html">怪物与 NPC 完整画册、PNG 原稿</a><a href="/assets/character-library-v1/preview.html">人类十二职业画册</a></footer>
  </main>
}
