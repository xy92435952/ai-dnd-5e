import { useState } from 'react'
import { Link } from 'react-router-dom'
import EntityMedallion from '../components/EntityMedallion'
import TokenMark from '../components/TokenMark'
import IsoUnit from '../components/combat/IsoUnit'
import InitiativeRibbon from '../components/combat/InitiativeRibbon'
import { CLASS_EMBLEMS, buildCombatTokenLabels } from '../utils/entityVisual'
import { buildInitiativeChips } from '../utils/combat'
import marks from '../data/tokenMarks.json'
import '../styles/token-art-library.css'

const PREVIEW_ENTITIES = {
  a: { id: 'a', name: '守望者', char_class: 'fighter', hp_current: 18, hp_max: 24 },
  b: { id: 'b', name: '星语者', char_class: 'wizard', hp_current: 12, hp_max: 12 },
  c: { id: 'c', name: '灰狼', is_enemy: true, sprite: 'wolf', hp_current: 11, hp_max: 11 },
  d: { id: 'd', name: '未知来客', is_enemy: true, hp_current: 16, hp_max: 16 },
}
const TURN_ORDER = Object.values(PREVIEW_ENTITIES).map((entity, index) => ({ character_id: entity.id, name: entity.name, is_enemy: Boolean(entity.is_enemy), initiative: 18 - index * 3 }))

export default function TokenArtLibrary() {
  const [selectedClass, setSelectedClass] = useState('fighter')
  const [lifeState, setLifeState] = useState('alive')
  const [selectedTarget, setSelectedTarget] = useState('c')
  const [currentId, setCurrentId] = useState('a')
  const labels = buildCombatTokenLabels(PREVIEW_ENTITIES)
  const actor = { name: '你的冒险者', char_class: selectedClass }
  const chips = buildInitiativeChips({ turnOrder: TURN_ORDER, entities: PREVIEW_ENTITIES, currentTurnIndex: TURN_ORDER.findIndex(item => item.character_id === currentId) })
  return <main className="token-art-page" aria-label="角色与棋子素材库">
    <header className="token-art-header"><div><span>冒险创作工具 · 角色与棋子</span><h1>每位冒险者，都有自己的印记</h1><p>十二职业纹章、通用徽章与战场标记。无需为每个模组重新准备人物素材。</p></div>
      <nav aria-label="美术素材导航"><Link to="/world-art">人物与生物</Link><a href="/assets/character-library-v1/preview.html">角色画册</a><Link to="/scene-art">场景插画</Link><Link to="/">返回主页</Link></nav></header>
    <section className="token-art-workbench" aria-label="角色徽章预览">
      <div className="token-art-hero"><EntityMedallion entity={actor} size="xl" lifeState={lifeState} /><h2>{CLASS_EMBLEMS.find(([key]) => key === selectedClass)?.[1] || '自订职业'}</h2><p>徽章表达职业，角色的种族、性别与长相由故事决定。</p></div>
      <div className="token-art-controls"><h2>从角色卡到先攻条</h2><p>同一套纹章在不同大小下保持一致。自订职业使用罗盘徽章；未知敌人保留通用敌方标识。</p>
        <div className="token-art-scales">{['sm', 'md', 'lg'].map(size => <EntityMedallion key={size} entity={actor} size={size} lifeState={lifeState} />)}</div>
        <label>预览生命状态<select value={lifeState} onChange={event => setLifeState(event.target.value)}><option value="alive">正常</option><option value="dying">濒死</option><option value="stable">稳定</option><option value="dead">已倒下</option></select></label>
        <button className="btn-ghost" type="button" aria-pressed={selectedClass === 'custom'} onClick={() => setSelectedClass('custom')}>预览自订职业</button></div>
    </section>
    <section aria-label="十二职业纹章" className="token-art-class-grid">{CLASS_EMBLEMS.map(([key, label]) => <button key={key} type="button" aria-label={`预览${label}徽章`} aria-pressed={selectedClass === key} onClick={() => setSelectedClass(key)}><EntityMedallion entity={{ char_class: key }} /><strong>{label}</strong></button>)}</section>
    <section className="token-art-combat" aria-label="棋子识别预览"><div className="token-art-combat-heading"><div><h2>在战场上，一眼找到同一个角色</h2><p>A 是友方，E 是敌方；编号在棋子与先攻条上对应。点击棋子或先攻卡试选目标。</p></div><label>预览当前回合<select value={currentId} onChange={event => setCurrentId(event.target.value)}>{Object.values(PREVIEW_ENTITIES).map(entity => <option key={entity.id} value={entity.id}>{entity.name}</option>)}</select></label></div>
      <InitiativeRibbon initiativeChips={chips} tokenLabels={labels} selectedTarget={selectedTarget} onSelectTarget={setSelectedTarget} />
      <div className="token-art-board">{Object.values(PREVIEW_ENTITIES).map(entity => <button type="button" key={entity.id} className="token-art-square" aria-label={`选择预览棋子 ${labels[entity.id]} ${entity.name}`} aria-pressed={selectedTarget === entity.id} onClick={() => setSelectedTarget(entity.id)}><IsoUnit ent={entity} entId={entity.id} playerId="a" isCurTurn={currentId === entity.id} isTarget={selectedTarget === entity.id} tokenLabel={labels[entity.id]} /><span className="token-art-unit-name">{entity.name}</span></button>)}</div>
      <p role="status">已选中：{labels[selectedTarget]} · {PREVIEW_ENTITIES[selectedTarget].name}。此处仅演示显示效果，不影响存档。</p>
    </section>
    <section className="token-art-mark-list" aria-label="战场标记图例"><h2>形状与文字，共同说明状态</h2><div>{Object.entries(marks).map(([key, mark]) => <a key={key} aria-label={`下载${mark.label}标记 SVG`} href={`/assets/token-kit-v1/${key}.svg`} download><TokenMark kind={key} /><span>{mark.label}</span><small>SVG ↓</small></a>)}</div></section>
  </main>
}
